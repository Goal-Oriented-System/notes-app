"""Project-wide Notes history rights, scoped identity and app-owned projections."""

import json
from uuid import UUID

from django.conf import settings
from django.db.models import Q
from django.urls import reverse

from api.access import AccessDenied, require_access, require_history
from apps.desk.navigation import default
from work_history.history import operation_detail
from work_history.inspection import Comparison, Destination
from work_history.operations import OperationError

from .models import Label, Note, NoteSection, Revision
from .services import COMMANDS


NOTE = Note._meta.label_lower
LABEL = Label._meta.label_lower
SECTION = NoteSection._meta.label_lower
RESOURCES = {'notes': NOTE, 'labels': LABEL, 'sections': SECTION}


NAMESPACE = 'notes'
ACTIONS = {'notes.' + name for name in COMMANDS}
ROOTS = {NOTE, LABEL}
REVISION = Revision


def hidden(actor, project):
    """Synthetic history-only restrictions on typed objects, in this project."""
    rules = getattr(settings, 'NOTES_HISTORY_HIDDEN', {})
    return {(model, str(pk)) for user in (actor.principal, actor.sponsor) if user
            for model, pk in rules.get((user.pk, project.pk), ())}


def complete(actor, project, operation):
    # A receipt includes unchanged children. Checking changed rows alone would
    # expose them, and a reason could identify any of the hidden siblings.
    denied = hidden(actor, project)
    if not denied:
        return True
    revision = operation.revision
    return all(denied.isdisjoint(_values(side)) for side in (revision.before, revision.after))


def authorize(actor, project):
    if getattr(settings, 'NOTES_HISTORY_AUDITORS', False):
        require_history(actor, project)
    else:
        require_access(actor, project, write=True)


def masked(actor):
    restricted = settings.NOTES_HISTORY_MASKED_PRINCIPALS
    return actor.principal.pk in restricted or (actor.sponsor is not None and actor.sponsor.pk in restricted)


def visible(actor, project, operations, changes):
    operations = operations.filter(action__in=ACTIONS)
    changes = changes.filter(root_model__in=ROOTS, object_model__in=RESOURCES.values())
    for model, pk in hidden(actor, project):
        changes = changes.exclude(Q(root_model=model, root_id=pk) | Q(object_model=model, object_id=pk))
        if model in ROOTS:
            # Include no-ops in the root restriction even without a Change.
            actions = {a for a in ACTIONS if a.endswith('_label') == (model == LABEL)}
            operations = operations.exclude(action__in=actions, revision__before__id=pk)
    return operations, changes


def attach_links(actor, project, resource, records):
    try:
        require_history(actor, project)
        authorize(actor, project)
    except AccessDenied:
        return
    denied = hidden(actor, project)
    for record in records:
        if (RESOURCES[resource], record['id']) not in denied:
            record['history_url'] = reverse('audit:object', args=[
                project.organization.key, project.pk, resource, record['id'],
            ])


def match(changes, resource, object_id):
    if not isinstance(resource, str) or resource not in RESOURCES:
        raise OperationError('unknown_resource', 404)
    if isinstance(object_id, str):
        try:
            object_id = UUID(object_id)
        except ValueError:
            raise OperationError('invalid_id', 400) from None
    if not isinstance(object_id, UUID):
        raise OperationError('invalid_id', 400)
    if resource == 'notes':
        return changes.filter(root_model=NOTE, root_id=object_id)
    return changes.filter(object_model=RESOURCES[resource], object_id=object_id)


def _values(snapshot):
    """Index one side once, even when deleting a note with many child rows."""
    if snapshot is None:
        return {}
    if 'title' not in snapshot:
        return {(LABEL, snapshot['id']): dict(name=snapshot['name'])}
    values = {(NOTE, snapshot['id']): dict(title=snapshot['title'], body=snapshot['body'])}
    for row in snapshot['sections']:
        values[SECTION, row['id']] = dict(body=row['body'])
    for row in snapshot['labels']:
        values[LABEL, row['id']] = dict(name=row['name'], version=row['version'])
    return values


def live_links(project, events):
    notes = {row.root_id for row in events if row.root_model == NOTE}
    labels = {row.object_id for row in events if row.object_model == LABEL}
    links = {}
    for model, ids, route in ((Note, notes, 'notes:note-detail'), (Label, labels, 'notes:label-detail')):
        live = model.objects.filter(project=project, pk__in=ids).values_list('pk', flat=True)
        for pk in live:
            links[model._meta.label_lower, pk] = reverse(route, args=[project.pk, pk])

    return links


def session_history_url(project, session_id):
    return reverse('notes:session-history', args=[project.pk, session_id])


def details(project, page):
    links = live_links(project, [row for op in page for row in op.events])
    revisions = {rev.operation_id: rev for rev in Revision.objects.filter(operation__in=page)}
    result = {}
    for op in page:
        revision = revisions[op.pk]
        before, after = _values(revision.before), _values(revision.after)
        for row in op.events:
            key = row.object_model, str(row.object_id)
            result[row.pk] = dict(
                revision_id=str(revision.pk), before=before.get(key), after=after.get(key),
                root_url=links.get((row.root_model, row.root_id)),
                object_url=links.get((row.object_model, row.object_id)),
            )
    return result


def _text(value):
    # Field labels alone are ambiguous when a title can contain a newline
    # followed by the next label. Quote each value before shared excerpting.
    if value is None:
        return None
    return '\n'.join(f'{field.capitalize()} {json.dumps(item, ensure_ascii=False)}'
                     for field, item in value.items())


def _saved_side(snapshot):
    if snapshot is None:
        return None
    # Line endings normalize in HTML. Keep an exact view of the same
    # disclosed fields alongside the readable, whitespace-preserving view.
    fields = _values(snapshot)
    exact = '\n\n'.join(f'{model} · {pk}\n{_text(value)}' for (model, pk), value in fields.items())
    return dict(snapshot, exact=exact)


def inspect_changes(actor, project, operations):
    """Only called with disclosed events. Compare snapshots, never live text."""
    routes = dict(key=project.organization.key, pid=project.pk)
    resources = {model: resource for resource, model in RESOURCES.items()}
    current = {}
    if default(project.organization, actor) == project:
        events = [row for op in operations for row in op.events]
        for model, pk in live_links(project, events):
            if model == NOTE:
                current[model, pk] = Destination('desk-note', dict(routes, note_id=pk))
            else:
                current[model, pk] = Destination('desk-label', dict(routes, label_id=pk))
    revisions = {r.operation_id: r for r in Revision.objects.filter(operation__in=operations)}
    comparisons = {}
    for op in operations:
        revision = revisions[op.pk]
        before, after = _values(revision.before), _values(revision.after)
        for row in op.events:
            key = row.object_model, str(row.object_id)
            comparisons[row.pk] = Comparison(
                resources[row.object_model], _text(before.get(key)), _text(after.get(key)),
                current.get((row.root_model, row.root_id)),
                Destination('desk-saved', dict(routes, operation_id=op.pk, change_id=row.pk)),
            )
    return comparisons


def saved(actor, project, operation_id, change_id):
    """Authorize the exact event and whole receipt before reading either side."""
    op = operation_detail(actor, project.pk, operation_id, change_id=change_id)
    event, = op['changes']
    if not event['detail'] or op['action'] not in ACTIONS:
        raise AccessDenied()
    revision = Revision.objects.get(pk=event['detail']['revision_id'], operation_id=operation_id,
                                    operation__project=project)
    return dict(operation_id=operation_id, change_id=change_id,
                versions=[('Before', _saved_side(revision.before)), ('After', _saved_side(revision.after))])
