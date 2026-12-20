"""Shared, transaction-bound Notes commands for standalone and embedded hosts."""
from uuid import UUID

from django.core.paginator import EmptyPage, Paginator
from django.db import transaction
from django.db.models import Q
from django.db.models.functions import Substr

from .policy import policy, require_scope
from .integration import integration
from .errors import NoteError
from .models import service_writes
from .model_resolution import get_label_model, get_note_label_model, get_note_model, get_note_section_model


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


def _validate_idempotency_key(key):
    if (not isinstance(key, str) or not 1 <= len(key) <= 255
            or any(not 0x21 <= ord(character) <= 0x7e for character in key)):
        raise NoteError('invalid_idempotency_key')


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


def _scoped(resource, scope_id):
    return integration().scope_queryset(resource, scope_id)


def _note(note, scope_id):
    labels = _scoped('labels', scope_id).filter(notes=note).order_by('pk')
    return dict(
        id=str(note.pk), title=note.title, version=note.version, body=note.body,
        labels=[_label(row) for row in labels],
        sections=[dict(id=str(row.pk), body=row.body) for row in note.sections.order_by('pk')],
    )


@transaction.atomic
def read(actor, scope_id, resource, object_id=None):
    if not _positive(scope_id) or resource not in ('notes', 'labels'):
        raise NoteError('invalid_scope')
    require_scope(actor, scope_id)
    if resource == 'labels':
        rows = _scoped('labels', scope_id)
        if object_id is not None:
            result = _label(_get(rows, _uuid(object_id)))
        else:
            result = [_label(row) for row in rows.order_by('pk')]
    else:
        rows = _scoped('notes', scope_id)
        if object_id is None:
            result = [dict(id=str(row.pk), title=row.title, version=row.version)
                      for row in rows.defer('body').order_by('pk')]
        else:
            # Keep the root, owned sections and memberships consistent.
            result = _note(_get(rows.select_for_update(), _uuid(object_id)), scope_id)
    require_scope(actor, scope_id)
    return result


def browse(actor, scope_id, query, number):
    """Count and page only current documents in the authorized host scope."""
    require_scope(actor, scope_id)
    rows = _scoped('notes', scope_id)
    if query:
        rows = rows.filter(Q(title__icontains=query) | Q(body__icontains=query)
                           | Q(sections__body__icontains=query) | Q(labels__name__icontains=query)).distinct()
    rows = rows.order_by('title', 'pk').values('id', 'title', 'version', snippet=Substr('body', 1, 150))
    try:
        page = Paginator(rows, 12).page(number)
    except EmptyPage:
        raise NoteError('not_found', 404) from None
    page.object_list = list(page.object_list)
    require_scope(actor, scope_id)
    return page


def _label_ids(values):
    if not isinstance(values, list):
        raise NoteError('invalid_label_ids')
    ids = {_uuid(value) for value in values}
    if len(ids) != len(values):
        raise NoteError('duplicate_label')
    return sorted(str(pk) for pk in ids)


def _labels(scope_id, values):
    ids = {UUID(pk) for pk in values}
    rows = _scoped('labels', scope_id).select_for_update().filter(pk__in=ids).order_by('pk')
    if len(rows) != len(ids):
        raise NoteError('not_found', 404)
    return ids


def _create(model, **fields):
    row = model.objects.create(**fields)
    # Check after the insert, which may have waited for a concurrent delete.
    # A live PK constraint alone cannot protect links to deleted objects.
    if integration().identity_exists(model, row.pk):
        raise NoteError('identity_reused', 409)
    return row


def _delete(row):
    integration().protect_identity(type(row), row.pk)
    row.delete()


def _change_section(note, action, data, ids):
    if action == 'add_section':
        _create(get_note_section_model(), note=note, body=data['body'])
    else:
        section = _get(note.sections.all(), ids['section_id'])
        if action == 'delete_section':
            _delete(section)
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


def _mutate(scope_id, note, label, labels, action, data, ids):
    if action == 'create_label':
        fields = integration().scope_fields('labels', scope_id)
        return _label(_create(get_label_model(), **fields, name=data['name']))
    if action == 'delete_label':
        if _scoped('notes', scope_id).filter(labels=label).exists():
            raise NoteError('label_in_use', 409)
        _delete(label)
        return None
    if action == 'rename_label':
        if label.name != data['name']:
            label.name = data['name']
            label.version += 1
            label.save(update_fields=['name', 'version'])
        return _label(label)
    if action == 'create_note':
        fields = integration().scope_fields('notes', scope_id)
        note = _create(get_note_model(), **fields, title=data['title'], body=data.get('body', ''))
        if labels:
            note.labels.set(labels)
    elif action == 'delete_note':
        for section in note.sections.all():
            _delete(section)
        for membership in get_note_label_model().objects.filter(note=note):
            _delete(membership)
        _delete(note)
        return None
    elif _change_note(note, action, data, ids, labels):
        note.version += 1
        note.save(update_fields=['title', 'body', 'version'])
    return _note(note, scope_id)


def _receipt(operation):
    before, after = operation.before, operation.after
    action = operation.action.removeprefix('notes.')
    status = 201 if action in ('create_note', 'create_label', 'add_section') else 200
    return dict(
        operation_id=operation.pk, action=action,
        root_id=(after or before)['id'], version=after['version'] if after else before['version'] + 1,
        status=status if after else 204, result=after,
    )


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


@transaction.atomic
def apply(actor, scope_id, action, data, *, key, context=None, browser=False, **targets):
    """The sole writer. Resolve admission from configuration, never from client input."""
    _validate_idempotency_key(key)
    require_scope(actor, scope_id, write=True)
    if not isinstance(data, dict):
        raise NoteError('invalid_command')
    data = data.copy()
    reason = data.pop('reason', '')
    _validate_text('reason', reason, 500)
    ids = _validate(action, data, targets)
    if 'label_ids' in data:
        data['label_ids'] = _label_ids(data['label_ids'])
    command = dict(scope=scope_id, browser=browser,
                   targets={name: str(value) for name, value in ids.items()}, data=data)
    model = get_label_model() if action.endswith('_label') else get_note_model()
    with integration().admit(
        actor, scope_id, context, action='notes.' + action, key=key, reason=reason,
        command=command, root=model,
    ) as (operation, created):
        if not created:
            return _receipt(operation)

        note = label = labels = None
        if 'note_id' in ids:
            note = _get(_scoped('notes', scope_id).select_for_update(), ids['note_id'])
        if 'label_id' in ids:
            label = _get(_scoped('labels', scope_id).select_for_update(), ids['label_id'])
        if 'label_ids' in data or action == 'membership':
            labels = _labels(scope_id, data.get('label_ids', []))
        require_scope(actor, scope_id, write=True)
        root = note or label
        if root and root.version != data['version']:
            raise NoteError('stale_version', 409)
        before = _note(note, scope_id) if note else _label(label) if label else None
        if browser:
            data = _preserve_originals(action, data, ids, before)
        with service_writes():
            after = _mutate(scope_id, note, label, labels, action, data, ids)
        integration().record(operation, model, before, after)
        return _receipt(operation)
