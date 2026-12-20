"""Standalone-owned Notes tables and the local command journal."""

from contextlib import contextmanager
from contextvars import ContextVar

from django.conf import settings
from django.db import models

from notes.models import Label as AbstractLabel
from notes.models import Note as AbstractNote
from notes.models import NoteLabel as AbstractNoteLabel
from notes.models import NoteSection as AbstractNoteSection


_command_finalization = ContextVar('notes_command_finalization', default=False)
_journal_reservation = ContextVar('notes_journal_reservation', default=None)
_JOURNAL_RESERVATION_KEY = object()


@contextmanager
def _reserve_journal_row(model, capability):
    if capability is not _JOURNAL_RESERVATION_KEY:
        raise RuntimeError('Standalone journal rows must be reserved by the integration')
    token = _journal_reservation.set(model)
    try:
        yield
    finally:
        _journal_reservation.reset(token)


@contextmanager
def _finalize_command_once():
    token = _command_finalization.set(True)
    try:
        yield
    finally:
        _command_finalization.reset(token)


class _ProtectedJournalQuerySet(models.QuerySet):
    def _require_reservation(self):
        if _journal_reservation.get() is not self.model:
            raise RuntimeError('Standalone journal rows must be reserved by the integration')

    def create(self, **kwargs):
        self._require_reservation()
        return super().create(**kwargs)

    def get_or_create(self, defaults=None, **kwargs):
        self._require_reservation()
        return super().get_or_create(defaults=defaults, **kwargs)

    def update_or_create(self, defaults=None, create_defaults=None, **kwargs):
        raise RuntimeError('Standalone journal rows cannot be updated or created this way')

    def bulk_create(self, objs, **kwargs):
        raise RuntimeError('Standalone journal rows must be reserved individually by the integration')

    def update(self, **kwargs):
        raise RuntimeError('Standalone journal rows are immutable')

    def delete(self):
        raise RuntimeError('Standalone journal rows are immutable')

    def bulk_update(self, objs, fields, batch_size=None):
        raise RuntimeError('Standalone journal rows are immutable')


class _ProtectedJournalManager(models.Manager.from_queryset(_ProtectedJournalQuerySet)):
    def _reserve(self, capability, defaults=None, **kwargs):
        with _reserve_journal_row(self.model, capability):
            return self.get_queryset().get_or_create(defaults=defaults, **kwargs)


class Folder(models.Model):
    """Standalone-owned private scope for a local notebook."""
    name = models.CharField(max_length=120)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)

    class Meta:
        app_label = 'notes'


class Label(AbstractLabel):
    folder = models.ForeignKey(Folder, on_delete=models.PROTECT)
    class Meta(AbstractLabel.Meta):
        app_label = 'notes'
        abstract = False


class Note(AbstractNote):
    folder = models.ForeignKey(Folder, on_delete=models.PROTECT)
    class Meta(AbstractNote.Meta):
        app_label = 'notes'
        abstract = False


class NoteSection(AbstractNoteSection):
    class Meta(AbstractNoteSection.Meta):
        app_label = 'notes'
        abstract = False


class NoteLabel(AbstractNoteLabel):
    class Meta(AbstractNoteLabel.Meta):
        app_label = 'notes'
        abstract = False


class StandaloneCommand(models.Model):
    """Standalone idempotency receipt; unrelated to a host tracking package."""

    folder = models.ForeignKey(Folder, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    key_digest = models.CharField(max_length=64)
    fingerprint = models.CharField(max_length=64)
    action = models.CharField(max_length=64)
    reason = models.CharField(max_length=500, blank=True)
    root_model = models.CharField(max_length=128, blank=True)
    root_id = models.CharField(max_length=64, blank=True)
    before = models.JSONField(null=True)
    after = models.JSONField(null=True)
    legacy_operation_id = models.BigIntegerField(null=True, unique=True)

    objects = _ProtectedJournalManager()

    def save(self, *args, **kwargs):
        if self._state.adding:
            if _journal_reservation.get() is not type(self):
                raise RuntimeError('Standalone command receipts must be reserved by the integration')
        else:
            fields = set(kwargs.get('update_fields') or ())
            if (not _command_finalization.get()
                    or fields != {'before', 'after', 'root_model', 'root_id'}):
                raise RuntimeError('Standalone command receipts are immutable')
            previous = type(self)._base_manager.filter(pk=self.pk).values('before', 'after').first()
            if previous is None or previous['before'] is not None or previous['after'] is not None:
                raise RuntimeError('Standalone command receipts can only be finalized once')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise RuntimeError('Standalone command receipts are immutable')

    class Meta:
        app_label = 'notes'
        base_manager_name = 'objects'
        constraints = [
            models.UniqueConstraint(fields=['folder', 'actor', 'action', 'key_digest'],
                                    name='notes_local_command_key'),
        ]


class StandaloneIdentity(models.Model):
    """Retain identities after deletion so a UUID is never reused."""

    model_label = models.CharField(max_length=128)
    object_id = models.CharField(max_length=64)

    class Meta:
        app_label = 'notes'
        base_manager_name = 'objects'
        constraints = [
            models.UniqueConstraint(fields=['model_label', 'object_id'], name='notes_local_identity_unique'),
        ]

    objects = _ProtectedJournalManager()

    def save(self, *args, **kwargs):
        if self._state.adding:
            if _journal_reservation.get() is not type(self):
                raise RuntimeError('Standalone identity reservations must be reserved by the integration')
        else:
            raise RuntimeError('Standalone identity reservations are immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise RuntimeError('Standalone identity reservations are immutable')
