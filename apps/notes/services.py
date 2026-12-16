"""Shared commands for authenticated Django callers and the private REST routes."""

from uuid import UUID

from django.core.paginator import EmptyPage, Paginator
from django.db import transaction
from django.db.models import Q
from django.db.models.functions import Substr

from api.access import require_access, require_individual
from api.graph import get_project
from work_history.automatic import human_write
from work_history.models import Change
from work_history.operations import recover, tracked_write
from work_history.tracking import record_changes

from .models import Label, Note, NoteSection, Revision, _service_writes


class NoteError(Exception):
    def __init__(self, code, status=400):
        self.code = code
        self.status = status
        super().__init__(code)


# Exact target fields, required payload fields, optional payload fields.
COMMANDS = {
    'create_note': ((), ('title',), ('body', 'label_ids')),
    'replace_note': (('note_id',), ('version', 'title', 'body', 'label_ids'), ()),
    'edit_note': (('note_id',), ('version',), ('title', 'body', 'label_ids')),
    'delete_note': (('note_id',), ('version',), ()),
    'membership': (('note_id',), ('version', 'mode'), ('label_ids',)),
    'add_section': (('note_id',), ('version', 'body'), ()),
    'edit_section': (('note_id', 'section_id'), ('version', 'body'), ()),
    'delete_section': (('note_id', 'section_id'), ('version',), ()),
    'create_label': ((), ('name',), ()),
    'rename_label': (('label_id',), ('version', 'name'), ()),
    'delete_label': (('label_id',), ('version',), ()),
}


def _positive(value):
    return type(value) is int and 0 < value < 2**63


def _uuid(value):
    if isinstance(value, UUID):
        return value
    if isinstance(value, str):
        try:
            return UUID(value)
        except ValueError:
            pass
    raise NoteError('invalid_id')


def _validate_text(field, value, limit=None):
    if (not isinstance(value, str) or '\x00' in value or (limit and len(value) > limit)
            or (field in ('title', 'name') and not value.strip())):
        raise NoteError('invalid_' + field)
    # JSON escapes can decode to isolated surrogates that SQL text cannot store.
    try:
        value.encode('utf-8')
    except UnicodeEncodeError:
        raise NoteError('invalid_' + field) from None


def _validate(action, data, targets):
    if not isinstance(action, str) or action not in COMMANDS or not isinstance(data, dict):
        raise NoteError('invalid_command')
    ids, required, optional = COMMANDS[action]
    if (set(ids) != set(targets) or not set(required) <= data.keys()
            or set(data) - set(required) - set(optional)):
        raise NoteError('invalid_fields')
    if 'version' in data and not _positive(data['version']):
        raise NoteError('invalid_version')
    if action == 'edit_note' and len(data) == 1:
        raise NoteError('empty_edit')
    if action == 'membership':
        mode = data['mode']
        if mode not in ('add', 'remove', 'set', 'clear') or ('label_ids' in data) != (mode != 'clear'):
            raise NoteError('invalid_membership')
    for key, limit in (('title', 200), ('name', 120), ('body', None)):
        if key in data:
            _validate_text(key, data[key], limit)
    return {name: _uuid(value) for name, value in targets.items()}


def _get(rows, pk):
    try:
        return rows.get(pk=pk)
    except rows.model.DoesNotExist:
        raise NoteError('not_found', 404) from None


def _label(label):
    return dict(id=str(label.pk), name=label.name, version=label.version)


def _note(note):
    labels = note.labels.filter(project_id=note.project_id).order_by('pk')
    return dict(
        id=str(note.pk), title=note.title, version=note.version, body=note.body,
        labels=[_label(row) for row in labels],
        sections=[dict(id=str(row.pk), body=row.body) for row in note.sections.order_by('pk')],
    )


@transaction.atomic
def read(actor, project_id, resource, object_id=None):
    require_individual(actor)
    if not _positive(project_id) or resource not in ('notes', 'labels'):
        raise NoteError('invalid_scope')
    project = get_project(actor, project_id)
    if resource == 'labels':
        rows = Label.objects.filter(project=project)
        if object_id is not None:
            return _label(_get(rows, _uuid(object_id)))
        return [_label(row) for row in rows.order_by('pk')]
    rows = Note.objects.filter(project=project)
    if object_id is None:
        return [dict(id=str(row.pk), title=row.title, version=row.version)
                for row in rows.defer('body').order_by('pk')]
    # Keep the root version, owned sections and memberships consistent across queries.
    note = _get(rows.select_for_update(), _uuid(object_id))
    require_access(actor, project)
    return _note(note)


def browse(actor, project_id, query, number):
    """Count and page only current documents in the authorized project."""
    require_individual(actor)
    project = get_project(actor, project_id)
    rows = Note.objects.filter(project=project)
    if query:
        rows = rows.filter(Q(title__icontains=query) | Q(body__icontains=query)
                           | Q(sections__body__icontains=query) | Q(labels__name__icontains=query)).distinct()
    rows = rows.order_by('title', 'pk').values('id', 'title', 'version', snippet=Substr('body', 1, 150))
    try:
        page = Paginator(rows, 12).page(number)
    except EmptyPage:
        raise NoteError('not_found', 404) from None
    page.object_list = list(page.object_list)
    require_access(actor, project)
    return page


def _label_ids(values):
    if not isinstance(values, list):
        raise NoteError('invalid_label_ids')
    ids = {_uuid(value) for value in values}
    if len(ids) != len(values):
        raise NoteError('duplicate_label')
    return sorted(str(pk) for pk in ids)


def _labels(project, values):
    ids = {UUID(pk) for pk in values}
    rows = Label.objects.select_for_update().filter(project=project, pk__in=ids).order_by('pk')
    if len(rows) != len(ids):
        raise NoteError('not_found', 404)
    return ids


def _create(model, project_id, **fields):
    row = model.objects.create(**fields)
    # Check after the insert, which may have waited for a concurrent delete.
    # A live PK constraint alone cannot protect links to deleted objects.
    if Change.objects.filter(project_id=project_id, object_model=model._meta.label_lower,
                             object_id=row.pk).exists():
        raise NoteError('identity_reused', 409)
    return row


def _change_section(note, action, data, ids):
    if action == 'add_section':
        _create(NoteSection, note.project_id, note=note, body=data['body'])
    else:
        section = _get(note.sections.all(), ids['section_id'])
        if action == 'delete_section':
            section.delete()
        elif section.body != data['body']:
            section.body = data['body']
            section.save(update_fields=['body'])
        else:
            return False
    return True


def _change_note(note, action, data, ids, labels):
    if action in ('add_section', 'edit_section', 'delete_section'):
        return _change_section(note, action, data, ids)
    changed = False
    for key in ('title', 'body'):
        if key in data and getattr(note, key) != data[key]:
            setattr(note, key, data[key])
            changed = True
    if labels is not None:
        current = set(note.labels.values_list('pk', flat=True))
        mode = data.get('mode', 'set')
        if mode == 'add':
            labels |= current
        elif mode == 'remove':
            labels = current - labels
        if labels != current:
            note.labels.set(labels)
            changed = True
    return changed


def _mutate(project, note, label, labels, action, data, ids):
    if action == 'create_label':
        return _label(_create(Label, project.pk, project=project, name=data['name']))
    if action == 'delete_label':
        if label.notes.exists():
            raise NoteError('label_in_use', 409)
        label.delete()
        return None
    if action == 'rename_label':
        if label.name != data['name']:
            label.name = data['name']
            label.version += 1
            label.save(update_fields=['name', 'version'])
        return _label(label)
    if action == 'create_note':
        note = _create(Note, project.pk, project=project, title=data['title'], body=data.get('body', ''))
        if labels:
            note.labels.set(labels)
    elif action == 'delete_note':
        note.delete()
        return None
    elif _change_note(note, action, data, ids, labels):
        note.version += 1
        note.save(update_fields=['title', 'body', 'version'])
    return _note(note)


def _receipt(revision):
    operation = revision.operation
    before, after = revision.before, revision.after
    action = operation.action.removeprefix('notes.')
    status = 201 if action in ('create_note', 'create_label', 'add_section') else 200
    return dict(
        operation_id=operation.pk, session_id=operation.session_id, action=action,
        root_id=(after or before)['id'], version=after['version'] if after else before['version'] + 1,
        status=status if after else 204, result=after,
    )


def receipt(actor, project_id, session_id, action, *, key):
    if not _positive(project_id) or not _positive(session_id) or action not in COMMANDS:
        raise NoteError('invalid_receipt_scope')
    operation = recover(actor, project_id, session_id, 'notes.' + action, key)
    return _receipt(operation.revision)


def apply(actor, project_id, session_id, action, data, *, key, **targets):
    """Return the committed receipt. Never recompute a replay from today's rows."""
    if not _positive(project_id) or not _positive(session_id):
        raise NoteError('invalid_project_or_session')
    return _apply(actor, project_id, tracked_write, session_id, action, data, key, targets)


def browser_text(value):
    """The text a native textarea can distinguish, before form encoding."""
    return value.replace('\r\n', '\n').replace('\r', '\n')


def _preserve_originals(action, data, ids, before):
    # Only for a fresh browser mutation, after locking and checking the
    # submitted version. Do not change the command fingerprint on replay.
    if action == 'edit_section':
        before = next((part for part in before['sections'] if part['id'] == str(ids['section_id'])), None)
    if action not in ('edit_section', 'edit_note', 'rename_label') or not before:
        return data
    values = data.copy()
    for field in ('title', 'name', 'body'):
        if field in data and data[field] == browser_text(before[field]):
            values[field] = before[field]
    return values


def apply_human(actor, project_id, assignment, action, data, *, key, **targets):
    """Only a bound browser writer can enter automatic admission."""
    return _apply(actor, project_id, human_write, assignment, action, data, key, targets)


def _apply(actor, project_id, admit, context, action, data, key, targets):
    if not isinstance(data, dict):
        raise NoteError('invalid_command')
    data = data.copy()
    reason = data.pop('reason', '')
    _validate_text('reason', reason, 500)
    ids = _validate(action, data, targets)
    if 'label_ids' in data:
        data['label_ids'] = _label_ids(data['label_ids'])
    command = dict(targets={name: str(value) for name, value in ids.items()}, data=data)
    with admit(
        actor, project_id, context, action='notes.' + action, key=key, reason=reason,
        command=command, revision_model=Revision,
    ) as (operation, created):
        if not created:
            return _receipt(operation.revision)

        project = operation.session.project
        note = label = labels = None
        if 'note_id' in ids:
            note = _get(Note.objects.select_for_update().filter(project=project), ids['note_id'])
        if 'label_id' in ids:
            label = _get(Label.objects.select_for_update().filter(project=project), ids['label_id'])
        if 'label_ids' in data or action == 'membership':
            labels = _labels(project, data.get('label_ids', []))
        require_access(actor, project, write=True)
        root = note or label
        if root and root.version != data['version']:
            raise NoteError('stale_version', 409)
        model = Label if label or action == 'create_label' else Note
        before = _note(note) if note else _label(label) if label else None
        if admit is human_write:
            data = _preserve_originals(action, data, ids, before)
        with _service_writes():
            after = _mutate(project, note, label, labels, action, data, ids)
        record_changes(operation, model, before, after)
        return _receipt(operation.revision)
