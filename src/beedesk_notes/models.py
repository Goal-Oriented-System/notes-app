"""Private example. The service is the only supported writer."""

import uuid
from contextlib import contextmanager
from contextvars import ContextVar

from django.conf import settings
from django.db import models, transaction

from work_history.models import Evidence
from work_history.tracking import TrackableMixin


_writing = ContextVar('notes_writing', default=None)


@contextmanager
def _service_writes():
    # A context copy shares the same grant. Revoke it on every exit, including rollback.
    grant = {transaction.get_connection()}
    token = _writing.set(grant)
    try:
        yield
    finally:
        grant.clear()
        _writing.reset(token)


def _require_service():
    grant = _writing.get()
    if not grant or transaction.get_connection() not in grant:
        raise RuntimeError('Use beedesk_notes.services.apply for mutations')


class NotesQuerySet(models.QuerySet):
    def update(self, **kwargs):
        _require_service()
        return super().update(**kwargs)

    def bulk_create(self, objs, **kwargs):
        _require_service()
        return super().bulk_create(objs, **kwargs)

    def delete(self):
        _require_service()
        return super().delete()


class NotesRow(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    objects = NotesQuerySet.as_manager()

    class Meta:
        abstract = True
        base_manager_name = 'objects'

    def save_base(self, **kwargs):
        _require_service()
        return super().save_base(**kwargs)

    def delete(self, **kwargs):
        _require_service()
        return super().delete(**kwargs)


class Folder(models.Model):
    name = models.CharField(max_length=120)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)


class Label(NotesRow, TrackableMixin):
    tracking_relations = {'notes': 'exclude', 'notelabel': 'exclude', 'folder': 'exclude'}

    folder = models.ForeignKey(Folder, on_delete=models.PROTECT)
    name = models.CharField(max_length=120)
    version = models.PositiveBigIntegerField(default=1)


class Note(NotesRow, TrackableMixin):
    tracking_relations = {
        'sections': 'owned', 'labels': 'membership', 'notelabel': 'exclude', 'folder': 'exclude',
    }

    folder = models.ForeignKey(Folder, on_delete=models.PROTECT)
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True)
    version = models.PositiveBigIntegerField(default=1)
    labels = models.ManyToManyField(Label, related_name='notes', through='NoteLabel')


class NoteSection(NotesRow):
    note = models.ForeignKey(Note, related_name='sections', on_delete=models.CASCADE)
    body = models.TextField(blank=True)


class NoteLabel(NotesRow):
    # The single membership table uses the same write guard as the app rows.
    note = models.ForeignKey(Note, on_delete=models.CASCADE)
    label = models.ForeignKey(Label, on_delete=models.PROTECT)

    class Meta(NotesRow.Meta):
        constraints = [
            models.UniqueConstraint(fields=['note', 'label'], name='notes_note_label_unique'),
        ]


class Revision(Evidence):
    """One app-owned snapshot pair per command, independent of surviving live rows."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    operation = models.OneToOneField('work_history.Operation', on_delete=models.PROTECT)
    before = models.JSONField(null=True)
    after = models.JSONField(null=True)
