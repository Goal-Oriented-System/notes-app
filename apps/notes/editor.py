"""One bound form per intent. Targets and command names come from named routes."""
import json
from uuid import uuid4

from django import forms
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from api.access import AccessDenied, require_access
from api.browser import browser_actor, browser_write, form_binding
from api.models import WorkspaceDefault
from api.sessions import SessionError
from apps.desk.views import binding, post, private_page
from work_history.automatic import assignment
from work_history.operations import OperationError
from .services import NoteError, apply_human, browser_text, read

TITLES = {
    'create_note': 'New note', 'edit_note': 'Edit note', 'delete_note': 'Delete note',
    'add_section': 'Add section', 'edit_section': 'Edit section', 'delete_section': 'Delete section',
    'create_label': 'New label', 'rename_label': 'Rename label', 'delete_label': 'Delete label',
    'membership': 'Choose labels',
}
CONFLICTS = {
    'stale_version': 'This document changed while you were editing. Your changes were not saved.',
    'stale_assignment': 'The assignment changed. Review the current version before saving.',
    'idempotency_conflict': 'This form already saved a different change. No second change was made.',
    'label_in_use': 'This label is still linked. Remove it from all notes before deleting it.',
    'not_found': 'An item is no longer available. Check your selections.',
}


class DocumentText(forms.CharField):
    """Normalize the wire format before applying Unicode length limits."""
    def __init__(self, *, rows=2, **kwargs):
        super().__init__(strip=False, widget=forms.Textarea(attrs={'rows': rows}), **kwargs)
        # HTML maxlength counts UTF-16 units. The command counts code points.
        self.widget.attrs.pop('maxlength', None)

    def to_python(self, value):
        return browser_text(super().to_python(value))


class EditForm(forms.Form):
    def __init__(self, action, *args, labels=(), **kwargs):
        super().__init__(*args, **kwargs)
        if action in ('create_note', 'edit_note'):
            self.fields['title'] = DocumentText(max_length=200)
        if action in ('create_note', 'edit_note', 'add_section', 'edit_section'):
            self.fields['body'] = DocumentText(label='Text', required=False, rows=10)
        if action in ('create_label', 'rename_label'):
            self.fields['name'] = DocumentText(label='Label name', max_length=120)
        if action == 'membership':
            # Collect the UUID list even if an old option no longer exists.
            # The shared service validates IDs, rejects duplicates and locks
            # the actual project labels for a new command after replay lookup.
            options = [(row['id'], row['name']) for row in labels]
            self.fields['label_ids'] = forms.Field(
                label='Labels', required=False, widget=forms.CheckboxSelectMultiple(choices=options))
        self.fields['reason'] = forms.CharField(label='Reason for change (optional)', max_length=500,
                                               required=False, strip=False)

    def clean(self):
        data = super().clean()
        for key in ('title', 'name'):
            if key in data and not data[key].strip():
                self.add_error(key, 'Enter a name with visible text.')
        return data


def scope(request, fields):
    return json.dumps([request.get_full_path(), fields['intent'], fields['version'], fields['assignment']])


def target(actor, key, pid):
    try:
        item = WorkspaceDefault.objects.select_related('project', 'organization').get(
            organization__key=key, project_id=pid, project__organization__key=key)
    except WorkspaceDefault.DoesNotExist:
        raise Http404 from None
    require_access(actor, item.project, write=True)
    return item


def load_document(actor, pid, ids):
    if 'label_id' in ids:
        return read(actor, pid, 'labels', ids['label_id'])
    if 'note_id' not in ids:
        return {}
    note = read(actor, pid, 'notes', ids['note_id'])
    initial = dict(note, label_ids=[row['id'] for row in note['labels']])
    if 'section_id' in ids:
        for row in note['sections']:
            if row['id'] == str(ids['section_id']):
                initial['body'] = row['body']
                break
        else:
            raise Http404
    return initial


def destination(key, pid, action, note_id):
    if action.endswith('_label'):
        return reverse('desk-labels', args=[key, pid])
    if note_id and action != 'delete_note':
        return reverse('desk-note', args=[key, pid, note_id])
    return reverse('desk-notes', args=[key])


def display(request, actor, key, pid, action, ids, *, fields=None, error=None):
    item = target(actor, key, pid)
    initial = load_document(actor, pid, ids)
    labels = read(actor, pid, 'labels') if action == 'membership' else []
    correction = request.GET.get('correction') == '1'
    if fields is None:
        instruction = 'Correct the selected record.' if correction else None
        fields = dict(intent=uuid4().hex, version=str(initial.get('version', '')),
                      assignment=assignment(actor, pid, item.goal_id, correction=instruction))
        fields['work_binding'] = form_binding(request, pid, scope(request, fields))
    form = EditForm(action, request.POST if request.method == 'POST' else None, initial=initial, labels=labels)
    message = CONFLICTS.get(error, 'Check the fields below and try again.') if error else ''
    status = 409 if error in CONFLICTS else 400 if error else 200
    reconcile = status == 409
    if action == 'membership' and status == 400:
        # A reason error can precede label validation. Allow correction only
        # when the current checkboxes can represent the entire submission.
        selected = request.POST.getlist('label_ids')
        available = {row['id'] for row in labels}
        reconcile = not available or len(set(selected) & available) != len(selected)
    if reconcile:
        # Keep the bound draft for comparison without a submittable command.
        for name, field in form.fields.items():
            field.widget.attrs['disabled' if name == 'label_ids' else 'readonly'] = True
    # Keep the access check stable as another writer advances a version. A
    # draft must reach the stale-edit check, never auto-reload with a new basis.
    # Never embed an unrelated workspace name here. Changing membership
    # elsewhere must not invalidate the page proof and discard this form.
    context = dict(current=item.organization, routine=item.project, projects=True, section='notes',
                   spaces=(item.organization,), sign_out=post(request, 'logout'),
                   title=TITLES[action], correction=correction, action=action,
                   back=destination(key, pid, 'edit_note' if action == 'delete_note' else action,
                                    ids.get('note_id')))
    return private_page(request, 'notes/editor.html', context, status=status, extra=dict(
        form=form, fields=fields, message=message, initial=initial, reconcile=reconcile,
        deleting=action.startswith('delete_'), labels=labels))


def submit(request, key, pid, action, ids):
    data = request.POST
    fields = {}
    for name in ('intent', 'assignment', 'version', 'work_binding'):
        if len(data.getlist(name)) != 1:
            raise AccessDenied()
        fields[name] = data[name]
    purpose = scope(request, fields)
    try:
        with browser_write(request, pid, purpose) as actor:
            target(actor, key, pid)
            # A replay can outlive its note, section or label. Validate syntax
            # here and let the locked writer resolve live targets on fresh keys.
            form = EditForm(action, data)
            if (set(data) - fields.keys() - form.fields.keys() - {'csrfmiddlewaretoken'}
                    or any(len(data.getlist(k)) > 1 for k in form.fields if k != 'label_ids')
                    or ('body' in form.fields and 'body' not in data)):
                raise AccessDenied()
            if not form.is_valid():
                raise NoteError('invalid_form')
            command = form.cleaned_data
            if fields['version']:
                command['version'] = int(fields['version'])
            if action == 'membership':
                command['mode'] = 'set'
            receipt = apply_human(actor, pid, fields['assignment'], action, command,
                                  key=fields['intent'], **ids)
    except (NoteError, OperationError, SessionError) as exc:
        # The failed transaction (including any provisional open) is gone.
        # Verify this login again before returning even the submitted draft.
        with browser_write(request, pid, purpose) as actor:
            return display(request, actor, key, pid, action, ids, fields=fields, error=exc.code)
    return redirect(destination(key, pid, action, receipt['root_id']))


@never_cache
@login_required
@require_http_methods(['GET', 'HEAD', 'POST'])
def editor(request, key, pid, action, **ids):
    try:
        if request.GET and (action != 'edit_note' or dict(request.GET) != {'correction': ['1']}):
            raise Http404
        if pid <= 0 or pid >= 2**63:
            raise Http404
        if request.method == 'POST':
            return submit(request, key, pid, action, ids)
        if request.method == 'HEAD' and not constant_time_compare(
                request.headers.get('X-Desk-Page', ''), binding(request, request.path)):
            raise AccessDenied()
        return display(request, browser_actor(request), key, pid, action, ids)
    except AccessDenied:
        return HttpResponse('Access unavailable. Sign in again or ask the workspace owner for access.', status=403)
    except (Http404, NoteError, SessionError):
        return HttpResponse('Page unavailable.', status=404)
