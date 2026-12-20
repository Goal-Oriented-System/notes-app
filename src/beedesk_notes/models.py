"""Abstract Notes domain models shared by installation-owned model sets."""

from contextlib import contextmanager
from contextvars import ContextVar
import uuid

from django.db import models, transaction


_writing = ContextVar('notes_writing', default=None)


@contextmanager
def service_writes():
    """Grant ORM writes only to the domain command service in this transaction."""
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
    """Write guard and queryset shared by installation-owned concrete rows."""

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
    """Abstract domain shape. Ownership and permissions belong to each host."""

    name = models.CharField(max_length=120)

    class Meta:
        abstract = True


class Label(NotesRow):
    folder = models.ForeignKey('notes.Folder', on_delete=models.PROTECT)
    name = models.CharField(max_length=120)
    version = models.PositiveBigIntegerField(default=1)

    class Meta(NotesRow.Meta):
        abstract = True


class Note(NotesRow):
    folder = models.ForeignKey('notes.Folder', on_delete=models.PROTECT)
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True)
    version = models.PositiveBigIntegerField(default=1)
    labels = models.ManyToManyField('notes.Label', related_name='notes', through='notes.NoteLabel')

    class Meta(NotesRow.Meta):
        abstract = True


class NoteSection(NotesRow):
    note = models.ForeignKey('notes.Note', related_name='sections', on_delete=models.CASCADE)
    body = models.TextField(blank=True)

    class Meta(NotesRow.Meta):
        abstract = True


class NoteLabel(NotesRow):
    note = models.ForeignKey('notes.Note', on_delete=models.CASCADE)
    label = models.ForeignKey('notes.Label', on_delete=models.PROTECT)

    class Meta(NotesRow.Meta):
        abstract = True
        constraints = [
            models.UniqueConstraint(fields=['note', 'label'], name='notes_note_label_unique'),
        ]
