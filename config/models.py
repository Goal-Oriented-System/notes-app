"""Standalone-owned Notes tables and the local command journal."""

from django.conf import settings
from django.db import models

from beedesk_notes.models import Folder as AbstractFolder
from beedesk_notes.models import Label as AbstractLabel
from beedesk_notes.models import Note as AbstractNote
from beedesk_notes.models import NoteLabel as AbstractNoteLabel
from beedesk_notes.models import NoteSection as AbstractNoteSection


class Folder(AbstractFolder):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)

    class Meta:
        app_label = 'notes'


class Label(AbstractLabel):
    class Meta(AbstractLabel.Meta):
        app_label = 'notes'
        abstract = False


class Note(AbstractNote):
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

    folder = models.ForeignKey(Folder, on_delete=models.CASCADE)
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

    class Meta:
        app_label = 'notes'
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
        constraints = [
            models.UniqueConstraint(fields=['model_label', 'object_id'], name='notes_local_identity_unique'),
        ]
