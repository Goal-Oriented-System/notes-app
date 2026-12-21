"""One bound form per intent. Targets and command names come from named routes."""
import json
from uuid import uuid4

from django import forms
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import redirect
from django.core.exceptions import PermissionDenied
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from .integration import IntegrationError
from .keys import LabelKey
from .links import link
from .pages import page
from .policy import policy, require_scope
from .services import NoteError, apply, browser_text, read
from .url_context import url_context

TITLES = {
    'create_note': 'New note', 'edit_note': 'Edit note', 'delete_note': 'Delete note',
    'add_section': 'Add section', 'edit_section': 'Edit section', 'delete_section': 'Delete section',
    'create_label': 'New label', 'rename_label': 'Rename label', 'delete_label': 'Delete label',
    'membership': 'Choose labels',
}
CONFLICTS = {
    'stale_version': 'This document changed while you were editing. Your changes were not saved.',
    'stale_basis': 'The assignment changed. Review the current version before saving.',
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
            # Collect the public keys even if an old option no longer exists.
            # The shared service validates IDs, rejects duplicates and locks
            # the actual in-scope labels for a new command after replay lookup.
            options = [(LabelKey().to_url(row['id']), row['name']) for row in labels]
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


def binding(request, fields):
    material = [request.session.session_key, request.user.pk, request.get_full_path(),
                fields['intent'], fields['version'], fields['basis']]
    return salted_hmac('notes.editor.v1', json.dumps(material), algorithm='sha256').hexdigest()


def load_document(actor, pid, ids):
    if 'label_id' in ids:
        return read(actor, pid, 'labels', ids['label_id'])
    if 'note_id' not in ids:
        return {}
    note = read(actor, pid, 'notes', ids['note_id'])
    initial = dict(note, label_ids=[LabelKey().to_url(row['id']) for row in note['labels']])
    if 'section_id' in ids:
        for row in note['sections']:
            if row['id'] == str(ids['section_id']):
                initial['body'] = row['body']
                break
        else:
            raise Http404
    return initial


def destination(request, action, note_id):
    if action.endswith('_label'):
        return link(request, 'labels')
    if note_id and action != 'delete_note':
        return link(request, 'detail', note_id=note_id)
    return link(request, 'index')


def present_field(bound):
    """Return data-only field metadata for the shared Jinja/Nunjucks editor."""
    widget = bound.field.widget
    attrs = dict(widget.attrs)
    label = str(bound.label)
    suffix = bound.form.label_suffix
    if label and suffix and label[-1] not in ':?.!':
        label += suffix
    kind = 'checkboxes' if isinstance(widget, forms.CheckboxSelectMultiple) else (
        'textarea' if isinstance(widget, forms.Textarea) else 'input')
    value = bound.value()
    result = dict(name=bound.html_name, id=bound.auto_id, label=label, kind=kind,
                  value='' if value is None else value, required=bound.field.required,
                  readonly='readonly' in attrs, disabled='disabled' in attrs,
                  input_type=getattr(widget, 'input_type', 'text'), has_errors=bool(bound.errors),
                  rows=attrs.get('rows', 2), errors=[str(error) for error in bound.errors])
    max_length = getattr(bound.field, 'max_length', None)
    if max_length and not isinstance(bound.field, DocumentText):
        result['maxlength'] = max_length
    if kind == 'checkboxes':
        result['choices'] = [dict(value=str(item.data['value']), label=str(item.data['label']),
                                  id=item.data['attrs'].get('id'), selected=item.data['selected'],
                                  disabled=bool(item.data['attrs'].get('disabled')))
                             for item in bound.subwidgets]
    return result


def display(request, actor, scope_id, action, ids, *, fields=None, error=None):
    require_scope(actor, scope_id, write=True)
    initial = load_document(actor, scope_id, ids)
    labels = read(actor, scope_id, 'labels') if action == 'membership' else []
    correction = request.GET.get('correction') == '1'
    if fields is None:
        fields = dict(intent=uuid4().hex, version=str(initial.get('version', '')),
                      basis=policy().prepare(actor, scope_id, correction))
        fields['work_binding'] = binding(request, fields)
    form = EditForm(action, request.POST if request.method == 'POST' else None, initial=initial, labels=labels)
    message = CONFLICTS.get(error, 'Check the fields below and try again.') if error else ''
    status = 409 if error in CONFLICTS else 400 if error else 200
    reconcile = status == 409
    if action == 'membership' and status == 400:
        # A reason error can precede label validation. Allow correction only
        # when the current checkboxes can represent the entire submission.
        selected = request.POST.getlist('label_ids')
        available = {LabelKey().to_url(row['id']) for row in labels}
        reconcile = not available or len(set(selected) & available) != len(selected)
    if reconcile:
        # Keep the bound draft for comparison without a submittable command.
        for name, field in form.fields.items():
            field.widget.attrs['disabled' if name == 'label_ids' else 'readonly'] = True
    back = destination(request, 'edit_note' if action == 'delete_note' else action,
                       ids.get('note_id'))
    form_fields = [present_field(form[name]) for name in form.fields]
    links = dict(back=back, reload=request.get_full_path(), compare=back,
                 cancel=back, create_label=link(request, 'create_label'))
    hidden_fields = [dict(name=name, value=value) for name, value in fields.items()]
    return page(request, actor, scope_id, 'notes/editor.html', status=status, write=True,
                title=TITLES[action], correction=correction, action=action,
                back=back, links=links, has_form=True, form_fields=form_fields,
                reason_field=next((item for item in form_fields if item['name'] == 'reason'), None),
                fields=fields, hidden_fields=hidden_fields, message=message,
                has_labels=bool(labels),
                initial=initial, reconcile=reconcile, deleting=action.startswith('delete_'), labels=labels)


def submit(request, scope, scope_id, action, ids):
    data = request.POST
    fields = {}
    for name in ('intent', 'basis', 'version', 'work_binding'):
        if len(data.getlist(name)) != 1:
            raise PermissionDenied
        fields[name] = data[name]
    if not constant_time_compare(fields['work_binding'], binding(request, fields)):
        raise PermissionDenied
    try:
        with policy().writer(request, scope_id, scope, fields['basis']) as (actor, context):
            # A replay can outlive its note, section or label. Validate syntax
            # here and let the locked writer resolve live targets on fresh keys.
            form = EditForm(action, data)
            if (set(data) - fields.keys() - form.fields.keys() - {'csrfmiddlewaretoken'}
                    or any(len(data.getlist(k)) > 1 for k in form.fields if k != 'label_ids')
                    or ('body' in form.fields and 'body' not in data)):
                raise PermissionDenied
            if not form.is_valid():
                raise NoteError('invalid_form')
            command = form.cleaned_data
            if fields['version']:
                command['version'] = int(fields['version'])
            if action == 'membership':
                command['mode'] = 'set'
                try:
                    command['label_ids'] = [LabelKey().to_python(v) for v in command['label_ids']]
                except ValueError:
                    raise NoteError('invalid_label_ids') from None
            receipt = apply(actor, scope_id, action, command, key=fields['intent'],
                            browser=True, context=context, **ids)
    except (NoteError, IntegrationError) as exc:
        # Render the bound draft only after rollback and fresh authorization.
        actor = policy().reader(request, scope_id, scope)
        return display(request, actor, scope_id, action, ids, fields=fields, error=exc.code)
    return redirect(destination(request, action, receipt['root_id']))


@never_cache
@login_required
@csrf_protect
@require_http_methods(['GET', 'HEAD', 'POST'])
def editor(request, scope_id=None, action=None, scope=None, **ids):
    context = url_context(request, scope=scope, scope_id=scope_id)
    scope, scope_id = context.scope, context.scope_id
    ids = {name: value for name, value in ids.items() if name not in context.reverse_kwargs}
    if request.GET and (action != 'edit_note' or dict(request.GET) != {'correction': ['1']}):
        raise Http404
    try:
        if request.method == 'POST':
            return submit(request, scope, scope_id, action, ids)
        actor = policy().reader(request, scope_id, scope)
        return display(request, actor, scope_id, action, ids)
    except NoteError:
        raise Http404 from None
