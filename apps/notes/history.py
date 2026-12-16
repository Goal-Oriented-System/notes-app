"""Project-wide Notes history rights, scoped identity and app-owned projections."""

from uuid import UUID

from django.conf import settings
from django.urls import reverse

from api.access import require_access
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


def complete(actor, project, operation):
    # The same project policy covers every field, including unchanged values.
    return True


def authorize(actor, project):
    # Notes history, including tombstones, requires both view and change grants.
    require_access(actor, project, write=True)


def masked(actor):
    restricted = settings.NOTES_HISTORY_MASKED_PRINCIPALS
    return actor.principal.pk in restricted or (actor.sponsor is not None and actor.sponsor.pk in restricted)


def visible(actor, project, operations, changes):
    return (
        operations.filter(action__in=ACTIONS),
        changes.filter(root_model__in=[NOTE, LABEL], object_model__in=RESOURCES.values()),
    )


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
