import sys
from datetime import datetime, timezone
from uuid import uuid4

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.test import TestCase, TransactionTestCase
from django.db import connection, models
from django.db.migrations.executor import MigrationExecutor

from config.models import Folder, Label, Note, NoteLabel, NoteSection
from beedesk_notes.model_resolution import (
    get_folder_model, get_label_model, get_note_label_model, get_note_model,
    get_note_section_model,
)
from beedesk_notes.integration import integration
from beedesk_notes.services import NoteError, apply, read


class LegacyOperation(models.Model):
    id = models.BigAutoField(primary_key=True)
    scope = models.CharField(max_length=200)
    actor_key = models.CharField(max_length=200)
    action = models.CharField(max_length=80)
    reason = models.CharField(max_length=500, blank=True)
    at = models.DateTimeField()
    key_digest = models.CharField(max_length=64)
    fingerprint = models.CharField(max_length=64)

    class Meta:
        app_label = 'notes'
        db_table = 'work_history_operation'


class LegacyRevision(models.Model):
    id = models.UUIDField(primary_key=True)
    operation = models.OneToOneField(LegacyOperation, on_delete=models.PROTECT)
    before = models.JSONField(null=True)
    after = models.JSONField(null=True)

    class Meta:
        app_label = 'notes'
        db_table = 'notes_revision'


class LegacyChange(models.Model):
    id = models.BigAutoField(primary_key=True)
    object_model = models.CharField(max_length=128)
    object_id = models.CharField(max_length=200)

    class Meta:
        app_label = 'notes'
        db_table = 'work_history_change'


class StandaloneArchitectureTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('owner')
        self.other = get_user_model().objects.create_user('other')
        self.folder = Folder.objects.create(owner=self.user, name='Private')

    def write(self, action, *, key=None, **data):
        targets = {name: data.pop(name) for name in ('note_id', 'section_id', 'label_id') if name in data}
        return apply(self.user, self.folder.pk, action, data, key=key or uuid4().hex, **targets)

    def test_concrete_models_resolve_under_notes_label_without_tracking_app(self):
        self.assertIs(get_folder_model(), Folder)
        self.assertIs(get_note_model(), Note)
        self.assertIs(get_note_section_model(), NoteSection)
        self.assertIs(get_label_model(), Label)
        self.assertIs(get_note_label_model(), NoteLabel)
        for model in (Folder, Note, NoteSection, Label, NoteLabel):
            self.assertEqual(model._meta.label_lower, f'notes.{model.__name__.lower()}')
            self.assertFalse(model._meta.abstract)
        self.assertFalse(apps.is_installed('work_history'))
        self.assertFalse(apps.is_installed('api'))
        self.assertNotIn('work_history', sys.modules)

    def test_command_replay_conflict_and_identity_tombstone(self):
        created = self.write('create_note', key='create-1', title='First', body='Text')
        self.assertEqual(created['status'], 201)
        self.assertEqual(self.write('create_note', key='create-1', title='First', body='Text'), created)
        with self.assertRaises(NoteError) as error:
            self.write('create_note', key='create-1', title='Different', body='Text')
        self.assertEqual(error.exception.code, 'idempotency_conflict')

        note_id = created['result']['id']
        self.write('delete_note', note_id=note_id, version=1)
        self.assertTrue(integration().identity_exists(Note, note_id))

    def test_folder_owner_is_checked_for_reads_and_writes(self):
        with self.assertRaises(PermissionDenied):
            read(self.other, self.folder.pk, 'notes')
        with self.assertRaises(PermissionDenied):
            apply(self.other, self.folder.pk, 'create_note', {'title': 'No'}, key='nope')


class LegacyUpgradeTests(TransactionTestCase):
    def test_legacy_receipt_replays_after_upgrade_without_a_duplicate(self):
        user = get_user_model().objects.create_user('legacy-owner')
        folder = Folder.objects.create(owner=user, name='Existing')
        key = 'legacy-create-key'
        data = {'title': 'Existing note', 'body': 'Saved body'}
        original = apply(user, folder.pk, 'create_note', data.copy(), key=key)
        note_id = original['result']['id']

        executor = MigrationExecutor(connection)
        executor.migrate([('notes', '0001_initial')])
        with connection.schema_editor() as editor:
            editor.create_model(LegacyOperation)
            editor.create_model(LegacyChange)
            editor.create_model(LegacyRevision)

        import hashlib
        import json
        old_operation_ids = (4, 23, 81)
        historical_receipts = [
            (old_operation_ids[0], key, data),
            (old_operation_ids[1], 'legacy-sparse-23', {'title': 'Older 23', 'body': 'Saved 23'}),
            (old_operation_ids[2], 'legacy-sparse-81', {'title': 'Older 81', 'body': 'Saved 81'}),
        ]
        for old_operation_id, receipt_key, receipt_data in historical_receipts:
            command = {'folder': folder.pk, 'browser': False, 'targets': {}, 'data': receipt_data}
            old_material = [['notes.note', 'notes.revision'], '', command]
            old_fingerprint = hashlib.sha256(json.dumps(
                old_material, sort_keys=True, separators=(',', ':'), allow_nan=False
            ).encode()).hexdigest()
            old_operation = LegacyOperation.objects.create(
                id=old_operation_id, scope=f'notes.folder:{folder.pk}', actor_key=f'user:{user.pk}',
                action='notes.create_note', reason='', at=datetime.now(timezone.utc),
                key_digest=hashlib.sha256(receipt_key.encode()).hexdigest(), fingerprint=old_fingerprint,
            )
            LegacyRevision.objects.create(id=uuid4(), operation=old_operation,
                                          before=None, after=original['result'])
        LegacyChange.objects.create(object_model='notes.note', object_id=note_id)

        executor = MigrationExecutor(connection)
        executor.migrate([('notes', '0002_standalone_integration')])
        saved_snapshot = LegacyRevision.objects.get(operation_id=old_operation_ids[0]).after
        connection.close()  # Force the replay through a reopened connection after the migration.
        user = get_user_model().objects.get(pk=user.pk)

        replay = apply(user, folder.pk, 'create_note', data.copy(), key=key)
        self.assertEqual(replay['operation_id'], old_operation_ids[0])
        self.assertEqual(replay['result'], saved_snapshot)
        self.assertEqual(Note.objects.filter(folder=folder).count(), 1)

        new_operation_ids = []
        for index in range(5):
            created = apply(user, folder.pk, 'create_note',
                            {'title': f'Post-upgrade {index}', 'body': 'New'},
                            key=f'post-upgrade-{index}')
            new_operation_ids.append(created['operation_id'])
        self.assertEqual(len(new_operation_ids), len(set(new_operation_ids)))
        self.assertTrue(set(new_operation_ids).isdisjoint(old_operation_ids))
        self.assertGreater(min(new_operation_ids), max(old_operation_ids))
        self.assertEqual(apply(user, folder.pk, 'create_note', data.copy(), key=key), replay)

        from beedesk_notes.integration import integration
        self.assertTrue(integration().identity_exists(Note, note_id))

        with self.assertRaises(NoteError) as error:
            apply(user, folder.pk, 'create_note', {'title': 'Changed', 'body': 'Saved body'}, key=key)
        self.assertEqual((error.exception.code, error.exception.status), ('idempotency_conflict', 409))
        self.assertEqual(Note.objects.filter(folder=folder).count(), 6)
