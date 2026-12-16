"""Browser navigation and explicit host administration. No cookie auth on the API."""

from copy import copy
from functools import wraps
from uuid import uuid4

from django import forms
from django.contrib.auth import get_user_model, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.safestring import mark_safe
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from api.access import AccessDenied, active_memberships, permitted_projects, require_access
from api.browser import browser_actor
from api.graph import latest_node
from api.models import Invitation, Organization, Team, TeamGrant, WorkspaceDefault
from api.workspaces import create_shared, invite, join, revoke, setup_workspace, workspaces
from work_history.operations import OperationError
from apps.notes import history
from apps.notes.services import NoteError, browse, read
from .accounts import LoginForm, human

User = get_user_model()


def explicit_credentials(request):
    return 'Authorization' in request.headers or 'X-GOS-Token' in request.headers


class SignIn(LoginView):
    template_name = 'login.html'
    authentication_form = LoginForm

    def dispatch(self, request, *args, **kwargs):
        if explicit_credentials(request):
            raise PermissionDenied
        if request.user.is_authenticated:
            return redirect('home')
        return super().dispatch(request, *args, **kwargs)


def binding(request, url):
    # Sign the route and the login instance without embedding the session key.
    value = f'{request.session.session_key}/{request.user.pk}/{url}'
    return salted_hmac('desk.login', value, algorithm='sha256').hexdigest()


def post(request, name, *args):
    url = reverse(name, args=args)
    return {'url': url, 'binding': binding(request, url)}


def command(view):
    """Only these CSRF-protected setup actions use trusted host authority."""
    @never_cache
    @login_required
    @require_POST
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if explicit_credentials(request) or not request.csrf_processing_done:
            raise PermissionDenied
        try:
            with transaction.atomic():
                key = request.session.session_key
                row = Session.objects.select_for_update().get(pk=key)
                user = User.objects.select_for_update().get(pk=request.user.pk)
                data = row.get_decoded()
                if (row.expire_date <= timezone.now() or not human(user)
                        or data.get('_auth_user_id') != str(user.pk)
                        or data.get('_auth_user_hash') != user.get_session_auth_hash()
                        or len(request.POST.getlist('binding')) != 1
                        or not constant_time_compare(request.POST['binding'], binding(request, request.path))):
                    raise PermissionDenied
                result = view(request, user, *args, **kwargs)
                if row.expire_date <= timezone.now():
                    raise PermissionDenied
                return result
        except (AccessDenied, Session.DoesNotExist, User.DoesNotExist, ValidationError) as exc:
            raise PermissionDenied from exc
    return wrapped


@command
def sign_out(request, user):
    logout(request)
    return redirect('login')


@command
def create(request, user, nonce):
    key = 'w-' + nonce.hex
    name = request.POST.get('name', '').strip()
    org = Organization.objects.filter(key=key).first()
    if org is None:
        org = create_shared(user, name, key=key)
    elif org.owner_id != user.pk or org.name != name or org.kind != Organization.SHARED:
        raise PermissionDenied
    setup_workspace(user, org.pk)
    return redirect('workspace', key)


@command
def accept(request, user, invitation):
    item = get_object_or_404(Invitation, pk=invitation, user=user)
    membership = join(user, item.organization_id, item.pk)
    return redirect('workspace', membership.organization.key)


def owner(user, key):
    return get_object_or_404(Organization.objects.select_for_update(), key=key, owner=user,
                             pk__in=workspaces(user).values('pk'))


@command
def setup(request, user, key):
    org = owner(user, key)
    setup_workspace(user, org.pk)
    return redirect('workspace', key)


@command
def send_invite(request, user, key):
    org = owner(user, key)
    target = get_object_or_404(User, username=request.POST.get('username', ''))
    invite(user, org.pk, target)
    return redirect('workspace', key)


@command
def remove(request, user, key, membership_id=None, invitation=None):
    org = owner(user, key)
    if membership_id:
        target = get_object_or_404(org.membership_set, pk=membership_id)
    else:
        target = get_object_or_404(org.invitation_set, pk=invitation)
    revoke(user, org.pk, target.user)
    return redirect('workspace', key)


def default(org, actor, *, write=False):
    binding = WorkspaceDefault.objects.filter(
        organization=org, project__organization=org,
        project__in=permitted_projects(actor, write=write),
    ).select_related('project').first()
    if binding and latest_node(actor, binding.project, binding.goal_id):
        return binding.project


@command
def grant(request, user, key, membership_id, pid):
    org = owner(user, key)
    project = default(org, user, write=True)
    if not project or project.pk != pid or org.kind != Organization.SHARED:
        raise PermissionDenied
    member = get_object_or_404(active_memberships(), organization=org, pk=membership_id)
    require_access(user, project, write=True)
    # A dedicated pair of grants. Never add a member to a team selected by name.
    if not permitted_projects(member.user, write=True).filter(pk=pid).exists():
        from django.contrib.auth.models import Permission

        team = Team.objects.create(organization=org, name='Editors-' + uuid4().hex)
        team.members.add(member.user)
        for code in ('view_project', 'change_project'):
            permission = Permission.objects.get(content_type__app_label='api',
                                                content_type__model='project', codename=code)
            TeamGrant.objects.create(team=team, project=project, permission=permission)
    return redirect('workspace', key)


class Search(forms.Form):
    q = forms.CharField(max_length=200, required=False)
    page = forms.IntegerField(min_value=1, max_value=2**31-1, required=False)


@never_cache
@login_required
@require_safe
def page(request, key=None, section='home', pid=None, note_id=None, **params):
    if request.method == 'HEAD' and (
        explicit_credentials(request) or not constant_time_compare(
            request.headers.get('X-Desk-Page', ''), binding(request, request.path))
    ):
        return HttpResponse(status=403)
    try:
        return show(request, browser_actor(request), key, section, pid, note_id, **params)
    except (AccessDenied, NoteError, OperationError, Http404):
        return HttpResponse("Page unavailable.", status=404)


def show(request, actor, key, section, pid, note_id, **params):
    spaces = list(workspaces(actor))
    org = next((o for o in spaces if o.key == key), None)
    context = dict(spaces=spaces, current=org, section=section, sign_out=post(request, 'logout'))
    if key is None:
        context.update(invites=[
            (item.organization, post(request, 'accept', item.pk))
            for item in Invitation.objects.filter(user=request.user).select_related('organization').order_by('pk')
        ])
    elif not org:
        raise Http404
    else:
        projects = permitted_projects(actor).filter(organization=org).order_by('title', 'pk')
        routine = default(org, actor)
        context.update(projects=projects, routine=routine)
        if section == 'workspace' and org.owner_id == request.user.pk:
            if not WorkspaceDefault.objects.filter(organization=org).exists():
                context['setup'] = post(request, 'setup', key)
            if org.kind == Organization.SHARED:
                can_grant = routine and default(org, actor, write=True)
                context.update(invite=post(request, 'invite', key), people=[
                    (m.user, post(request, 'remove', key, m.pk),
                     post(request, 'grant', key, m.pk, routine.pk) if can_grant and not
                     permitted_projects(m.user, write=True).filter(pk=routine.pk).exists() else None)
                    for m in active_memberships().filter(organization=org).exclude(user=request.user)
                    .select_related('user').order_by('pk')
                ], pending=[(i.user, post(request, 'cancel', key, i.pk))
                            for i in org.invitation_set.select_related('user').order_by('pk')])
        if section == 'history':
            # Request only the trusted server-rendered main element. Preserve
            # malformed and duplicate query parameters for upstream rejection.
            inner = copy(request)
            inner.GET = request.GET.copy()
            if inner.GET.getlist('fragment') in ([], ['0'], ['1']):
                inner.GET['fragment'] = '1'
            response = params.pop('inspector')(inner, workspace=key, **params)
            if response.status_code != 200:
                return response
            context['panel'] = mark_safe(response.content.decode(response.charset))
            return protected(private_page(request, 'inspection.html', context))
        if section == 'saved':
            if not 0 < pid < 2**63:
                raise Http404
            project = get_object_or_404(projects, pk=pid)
            record = history.saved(actor, project, **params)
            context.update(record, project=project)
            response = private_page(request, 'notes/saved.html', context)
            if record != history.saved(actor, project, **params):
                raise Http404
            return protected(response)
        if section in ('notes', 'labels'):
            if not routine or (pid is not None and pid != routine.pk):
                raise Http404
            context['editable'] = permitted_projects(actor, write=True).filter(pk=routine.pk).exists()
            if section == 'labels':
                label_id = params.get('label_id')
                rows = read(actor, routine.pk, 'labels', label_id)
                context['labels'] = [rows] if label_id else rows
                history.attach_links(actor, routine, 'labels', context['labels'])
            elif note_id:
                note = context['note'] = read(actor, routine.pk, 'notes', note_id)
                history.attach_links(actor, routine, 'notes', [note])
                if note.get('history_url'):
                    history.attach_links(actor, routine, 'sections', note['sections'])
            else:
                filters = Search(request.GET)
                if not filters.is_valid():
                    raise Http404
                query = filters.cleaned_data['q']
                context.update(query=query, notes=browse(actor, routine.pk, query, filters.cleaned_data['page'] or 1))
    return private_page(request, 'home.html', context)


def private_page(request, template, context, *, status=200, extra=None):
    # Bind the proof to what this login can see now, including navigation,
    # forms and controls. Both renders share the same resolved data. Omit
    # the per-render CSRF mask and random create command from the comparison.
    login = binding(request, request.path)
    projection = render_to_string(template, dict(context, csrf_token='proof'), request=request)
    stamp = salted_hmac('desk.page', login + projection, algorithm='sha256').hexdigest()
    if request.method == 'HEAD':
        unchanged = constant_time_compare(request.headers.get('X-Desk-Stamp', ''), stamp)
        return HttpResponse(status=204 if unchanged else 409)
    context['login_check'] = dict(url=request.get_full_path(), binding=login, stamp=stamp)
    if not context.get('current'):
        context['create'] = post(request, 'create', uuid4())
    return render(request, template, context | (extra or {}), status=status)


def inspection_page(inspector):
    def mounted(request, workspace, **keys):
        return page(request, workspace, 'history', inspector=inspector, **keys)
    return mounted


def protected(response):
    # Keep the native logout POST origin without forwarding history URLs off-site.
    response['Referrer-Policy'] = 'same-origin'
    response['X-Frame-Options'] = 'DENY'
    response['Content-Security-Policy'] = (
        "default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'self'; "
        "form-action 'self'; frame-ancestors 'none'"
    )
    return response
