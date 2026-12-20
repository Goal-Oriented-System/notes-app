"""Prove the reusable command service against a second, test-owned adapter."""

import hashlib
import json
from contextlib import contextmanager

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import connection, models, transaction
from django.test import TransactionTestCase, override_settings

from standalone.models import Folder, Note
from notes.integration import IntegrationError
from notes.policy import policy
from notes.services import NoteError, apply


class IndependentReceipt(models.Model):
    folder_id = models.BigIntegerField()
    actor_id = models.BigIntegerField()
    action = models.CharField(max_length=64)
    key_digest = models.CharField(max_length=64)
    fingerprint = models.CharField(max_length=64)
    before = models.JSONField(null=True)
    after = models.JSONField(null=True)

    class Meta:
        app_label = 'notes'
        db_table = 'notes_independent_test_receipt'
        constraints = [models.UniqueConstraint(
            fields=['folder_id', 'actor_id', 'action', 'key_digest'],
            name='notes_independent_test_command_key',
        )]


class IndependentIdentity(models.Model):
    model_label = models.CharField(max_length=128)
    object_id = models.CharField(max_length=64)

    class Meta:
        app_label = 'notes'
        db_table = 'notes_independent_test_identity'
        constraints = [models.UniqueConstraint(
            fields=['model_label', 'object_id'], name='notes_independent_test_identity_key',
        )]


class _Receipt:
    def __init__(self, row):
        self.pk = row.pk
        self.action = row.action
        self.before = row.before
        self.after = row.after
        self.row = row


class IndependentTrackingIntegration:
    """A second adapter with its own receipt and identity storage."""

    @staticmethod
    def scope_queryset(resource, scope_id):
        model = Note if resource == 'notes' else apps.get_model('notes', 'Label')
        return model.objects.filter(folder_id=scope_id)

    @staticmethod
    def scope_fields(resource, scope_id):
        return {'folder_id': scope_id}

    def identity_exists(self, model, object_id):
        return IndependentIdentity.objects.filter(
            model_label=model._meta.label_lower, object_id=str(object_id)
        ).exists()

    def protect_identity(self, model, object_id):
        IndependentIdentity.objects.get_or_create(
            model_label=model._meta.label_lower, object_id=str(object_id)
        )

    @contextmanager
    def admit(self, actor, folder_id, context, *, action, key, reason, command, root):
        if context is not None:
            raise PermissionDenied
        if policy().allowed(actor, folder_id, write=True) is not True:
            raise PermissionDenied
        fingerprint = hashlib.sha256(json.dumps(
            [root._meta.label_lower, reason, command], sort_keys=True,
            separators=(',', ':'), allow_nan=False,
        ).encode()).hexdigest()
        key_digest = hashlib.sha256(key.encode()).hexdigest()
        with transaction.atomic():
            row, created = IndependentReceipt.objects.get_or_create(
                folder_id=folder_id, actor_id=actor.pk, action=action, key_digest=key_digest,
                defaults={'fingerprint': fingerprint},
            )
            if row.fingerprint != fingerprint:
                raise IntegrationError('idempotency_conflict', 409)
            receipt = _Receipt(row)
            yield receipt, created
            if policy().allowed(actor, folder_id, write=True) is not True:
                raise PermissionDenied

    @staticmethod
    def record(receipt, root, before, after):
        receipt.row.before = before
        receipt.row.after = after
        receipt.row.save(update_fields=['before', 'after'])
        receipt.before, receipt.after = before, after


@override_settings(NOTES_INTEGRATION='standalone.tests.test_independent_tracking.IndependentTrackingIntegration')
class IndependentTrackingTests(TransactionTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with connection.schema_editor() as editor:
            editor.create_model(IndependentReceipt)
            editor.create_model(IndependentIdentity)

    @classmethod
    def tearDownClass(cls):
        try:
            with connection.schema_editor() as editor:
                editor.delete_model(IndependentIdentity)
                editor.delete_model(IndependentReceipt)
        finally:
            super().tearDownClass()

    def test_notes_runs_through_independent_tracking_without_goose(self):
        self.assertFalse(apps.is_installed('work_history'))
        self.assertFalse(apps.is_installed('api'))
        actor = get_user_model().objects.create_user('independent-owner')
        folder = Folder.objects.create(owner=actor, name='Independent')
        data = {'title': 'One', 'body': 'Draft'}

        first = apply(actor, folder.pk, 'create_note', data.copy(), key='same-create')
        replay = apply(actor, folder.pk, 'create_note', data.copy(), key='same-create')
        self.assertEqual(replay, first)
        with self.assertRaises(NoteError) as error:
            apply(actor, folder.pk, 'create_note', {'title': 'Other', 'body': 'Draft'}, key='same-create')
        self.assertEqual((error.exception.code, error.exception.status), ('idempotency_conflict', 409))

        note = Note.objects.get(folder=folder)
        updated = apply(actor, folder.pk, 'edit_note', {'version': 1, 'body': 'Saved'},
                        key='edit-one', note_id=note.pk)
        receipt = IndependentReceipt.objects.get(action='notes.edit_note')
        self.assertEqual(receipt.before['body'], 'Draft')
        self.assertEqual(receipt.after['body'], 'Saved')
        self.assertEqual(updated['result']['body'], receipt.after['body'])

        apply(actor, folder.pk, 'delete_note', {'version': 2}, key='delete-one', note_id=note.pk)
        self.assertTrue(IndependentIdentity.objects.filter(
            model_label='notes.note', object_id=str(note.pk)
        ).exists())
