import hashlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from unittest.mock import patch
from uuid import uuid4

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import connection, connections, transaction
from django.db.models.deletion import ProtectedError
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature

from standalone.models import Folder, Label, Note, NoteLabel, NoteSection, StandaloneCommand, StandaloneIdentity
from notes.services import COMMANDS, NoteError, apply, read


class Example:
    def setUp(self):
        self.user = get_user_model().objects.create_user('local')
        self.folder = Folder.objects.create(owner=self.user, name='Local')
        self.pid = self.folder.pk
        self.nid = self.write('create_note', title='First')['id']
        self.note = self.write('add_section', note_id=self.nid, version=1, body='Original')
        self.sid = self.note['sections'][0]['id']
        self.lid = self.write('create_label', name='Label')['id']

    def write(self, action, key=None, **fields):
        ids = {k: fields.pop(k) for k in COMMANDS[action][0]}
        return apply(self.user, self.pid, action, fields, key=key or uuid4().hex, **ids)['result']


class Commands(Example, TestCase):
    def test_distribution(self):
        self.assertFalse(apps.is_installed('api'))
        self.assertFalse(any(m == 'api' or m.startswith(('api.', 'apps.desk', 'rest_framework')) for m in sys.modules))
        self.assertFalse(any(t.startswith(('api_', 'session_history_')) for t in connection.introspection.table_names()))

    def test_idempotency_keys_are_validated_before_admission(self):
        invalid = (None, 42, '', ' ', 'bad key', 'x' * 256, '\x00', '\x7f', 'é')
        commands_before = StandaloneCommand.objects.count()
        notes_before = Note.objects.count()
        with patch('notes.services.integration') as resolve_integration:
            for key in invalid:
                with self.subTest(key=repr(key)), self.assertRaises(NoteError) as error:
                    apply(self.user, self.pid, 'create_note', {'title': 'Rejected'}, key=key)
                self.assertEqual((error.exception.code, error.exception.status),
                                 ('invalid_idempotency_key', 400))
                self.assertEqual(StandaloneCommand.objects.count(), commands_before)
                self.assertEqual(Note.objects.count(), notes_before)
            resolve_integration.assert_not_called()

        first = apply(self.user, self.pid, 'create_note', {'title': 'One-char key'}, key='!')
        last = apply(self.user, self.pid, 'create_note', {'title': 'Max key'}, key='~' * 255)
        self.assertEqual((first['status'], last['status']), (201, 201))

    def test_replay_combined_and_relationship_effects(self):
        command = dict(note_id=self.nid, title='Second', body='Text', version=2, label_ids=[self.lid])
        result = self.write('replace_note', key='replace', **command)
        op = StandaloneCommand.objects.latest('pk')
        self.assertEqual((op.before, op.after), (self.note, result))
        self.assertEqual(op.before['id'], self.nid)
        self.assertEqual(op.after['labels'], [{'id': self.lid, 'name': 'Label', 'version': 1}])
        for mode, kind in [('add', None), ('remove', 'remove'), ('remove', None),
                           ('set', 'add'), ('set', None), ('clear', 'remove'), ('clear', None)]:
            version = read(self.user, self.pid, 'notes', self.nid)['version']
            row = self.write('membership', note_id=self.nid, version=version, mode=mode,
                             **({} if mode == 'clear' else {'label_ids': [self.lid]}))
            self.assertEqual(row['version'], version + bool(kind))
            changed = StandaloneCommand.objects.latest('pk').before != StandaloneCommand.objects.latest('pk').after
            self.assertEqual(changed, bool(kind))
        self.assertEqual(self.write('replace_note', key='replace', **command), result)
        with self.assertRaisesRegex(NoteError, 'idempotency_conflict'):
            self.write('replace_note', key='replace', **dict(command, body='Changed'))
        self.write('delete_note', note_id=self.nid, version=row['version'])
        self.assertEqual(self.write('replace_note', key='replace', **command), result)
        self.assertEqual(StandaloneCommand.objects.filter(action='notes.delete_note').latest('pk').before['id'],
                         self.nid)

    def test_folder_and_principal_isolation(self):
        other = Folder.objects.create(owner=self.user, name=self.folder.name)
        outsider = get_user_model().objects.create_superuser(username='admin')
        for model, pk in [('notes', self.nid), ('labels', self.lid)]:
            with self.assertRaisesRegex(NoteError, 'not_found'):
                read(self.user, other.pk, model, pk)
            with self.assertRaises(PermissionDenied):
                read(outsider, self.pid, model, pk)
        for action, data, ids in [
            ('create_note', dict(title='X', label_ids=[self.lid]), {}),
            ('delete_note', dict(version=2), dict(note_id=self.nid)),
            ('rename_label', dict(version=1, name='X'), dict(label_id=self.lid)),
        ]:
            with self.assertRaisesRegex(NoteError, 'not_found'):
                apply(self.user, other.pk, action, data, key='local', **ids)
            with self.assertRaises(PermissionDenied):
                apply(outsider, self.pid, action, data, key='local', **ids)
        nid = self.write('create_note', title='Another', key='known')['id']
        with self.assertRaisesRegex(NoteError, 'not_found'):
            self.write('delete_section', version=1, note_id=nid, section_id=self.sid)
        Folder.objects.filter(pk=self.pid).update(owner=None)
        for key in ('known', 'missing'):
            with self.assertRaises(PermissionDenied):
                self.write('create_note', title='Another', key=key)
        self.assertEqual(StandaloneCommand.objects.count(), 4)

    def test_deleted_id_cannot_be_reassigned(self):
        self.write('delete_note', note_id=self.nid, version=2)
        with patch.object(Note._meta.pk, 'get_default', return_value=self.nid), self.assertRaisesRegex(
                NoteError, 'identity_reused'):
            self.write('create_note', title='Replacement')
        self.assertFalse(Note.objects.exists())
        self.assertEqual(StandaloneCommand.objects.count(), 4)

    def test_standalone_journal_is_immutable_after_finalization(self):
        original = self.write('create_note', title='Receipt target', key='immutable-create')
        self.write('delete_note', note_id=original['id'], version=1, key='immutable-delete')
        command = StandaloneCommand.objects.get(action='notes.create_note', key_digest__isnull=False,
                                                after__id=original['id'])
        command_snapshot = (command.fingerprint, command.before, command.after, command.root_model, command.root_id)
        identity = StandaloneIdentity.objects.get(model_label='notes.note', object_id=original['id'])

        command.fingerprint = 'changed'
        for attempt in (
            command.save,
            command.delete,
            lambda: StandaloneCommand.objects.filter(pk=command.pk).update(fingerprint='changed'),
            lambda: StandaloneCommand.objects.filter(pk=command.pk).delete(),
            lambda: StandaloneCommand._base_manager.filter(pk=command.pk).update(fingerprint='changed'),
            lambda: StandaloneCommand._base_manager.filter(pk=command.pk).delete(),
        ):
            with self.assertRaises(RuntimeError), transaction.atomic():
                attempt()

        identity.object_id = 'changed'
        for attempt in (
            identity.save,
            identity.delete,
            lambda: StandaloneIdentity.objects.filter(pk=identity.pk).update(object_id='changed'),
            lambda: StandaloneIdentity.objects.filter(pk=identity.pk).delete(),
            lambda: StandaloneIdentity._base_manager.filter(pk=identity.pk).update(object_id='changed'),
            lambda: StandaloneIdentity._base_manager.filter(pk=identity.pk).delete(),
        ):
            with self.assertRaises(RuntimeError), transaction.atomic():
                attempt()

        with self.assertRaises(ProtectedError), transaction.atomic():
            Folder.objects.filter(pk=self.pid).delete()

        command.refresh_from_db()
        identity.refresh_from_db()
        self.assertEqual((command.fingerprint, command.before, command.after, command.root_model, command.root_id),
                         command_snapshot)
        self.assertEqual(identity.object_id, original['id'])
        self.assertEqual(self.write('create_note', title='Receipt target', key='immutable-create'), original)
        self.assertFalse(Note.objects.filter(pk=original['id']).exists())
        with patch.object(Note._meta.pk, 'get_default', return_value=original['id']), self.assertRaisesRegex(
                NoteError, 'identity_reused'):
            self.write('create_note', title='Cannot reuse reserved ID')
        self.assertFalse(Note.objects.filter(pk=original['id']).exists())

    def test_replays_standalone_command_fingerprint_from_notes_22(self):
        key = 'notes-22-replay'
        data = {'title': 'Saved in Notes 22', 'body': 'Keep this note'}
        commands_before = StandaloneCommand.objects.count()
        notes_before = Note.objects.filter(folder_id=self.pid).count()
        original = self.write('create_note', key=key, **data.copy())
        command = StandaloneCommand.objects.get(
            key_digest=hashlib.sha256(key.encode()).hexdigest(), action='notes.create_note')

        # Notes #22 fingerprinted this exact command shape. #23 uses `scope`
        # internally, but an installed standalone journal still stores `folder`.
        legacy_command = dict(folder=self.pid, browser=False, targets={}, data=data)
        material = ['notes.note', '', legacy_command]
        fingerprint = hashlib.sha256(json.dumps(
            material, sort_keys=True, separators=(',', ':'), allow_nan=False
        ).encode()).hexdigest()
        with connection.cursor() as cursor:
            cursor.execute(
                f'UPDATE {connection.ops.quote_name(StandaloneCommand._meta.db_table)} '
                'SET fingerprint = %s WHERE id = %s', [fingerprint, command.pk])

        replay = self.write('create_note', key=key, **data.copy())
        self.assertEqual(replay, original)
        self.assertEqual(StandaloneCommand.objects.count(), commands_before + 1)
        self.assertEqual(Note.objects.filter(folder_id=self.pid).count(), notes_before + 1)

    def test_standalone_journal_creation_requires_integration_reservation(self):
        command_values = dict(folder=self.folder, actor=self.user, key_digest='a' * 64,
                              fingerprint='b' * 64, action='notes.create_note')
        identity_values = dict(model_label='notes.note', object_id=str(uuid4()))
        for model, values in ((StandaloneCommand, command_values), (StandaloneIdentity, identity_values)):
            attempts = (
                lambda: model.objects.create(**values),
                lambda: model.objects.get_or_create(**values),
                lambda: model.objects.update_or_create(defaults={}, **values),
                lambda: model.objects.bulk_create([model(**values)]),
                lambda: model.objects._reserve(None, **values),
                lambda: model(**values).save(),
            )
            for attempt in attempts:
                with self.assertRaises(RuntimeError), transaction.atomic():
                    attempt()

        self.assertEqual(StandaloneCommand.objects.count(), 3)
        self.assertFalse(StandaloneIdentity.objects.exists())

    def test_no_implicit_or_alternate_admission(self):
        with self.settings(NOTES_POLICY=None), self.assertRaises(PermissionDenied):
            self.write('create_label', name='Denied')
        with self.assertRaises(PermissionDenied):
            apply(self.user, self.pid, 'create_label', {'name': 'Denied'}, context='forged', key='other')
        self.assertEqual(StandaloneCommand.objects.count(), 3)

    def test_rollback_and_guards(self):
        def submit():
            self.write('edit_note', note_id=self.nid, version=2, body='tentative', key='save')
        with self.assertRaisesRegex(ValueError, 'undo'), transaction.atomic():
            submit()
            raise ValueError('undo')
        with transaction.atomic():
            with self.assertRaises(ValueError), transaction.atomic():
                submit()
                raise ValueError
            with patch('standalone.notes_integration.StandaloneIntegration.record', side_effect=ValueError), \
                    self.assertRaises(ValueError):
                submit()
            self.assertEqual(read(self.user, self.pid, 'notes', self.nid), self.note)
            self.assertEqual(StandaloneCommand.objects.count(), 3)
            submit()
        note = Note.objects.get()
        self.assertEqual(note.version, 3)
        for attempt in (note.save, note.delete, note.labels.clear, lambda: Note.objects.update(title='X'),
                        lambda: NoteSection.objects.all().delete(), lambda: NoteLabel.objects.all().delete()):
            with self.assertRaises(RuntimeError), transaction.atomic():
                attempt()

    def test_text_and_version_rejections_leave_no_evidence(self):
        for action, (targets, required, optional) in COMMANDS.items():
            ids = {k: dict(note_id=self.nid, label_id=self.lid, section_id=self.sid)[k] for k in targets}
            defaults = dict(version=1 if 'label_id' in targets else 2, title='n', body='b',
                            label_ids=[], name='x', mode='clear')
            data = {k: defaults[k] for k in required}
            if action == 'edit_note':
                data['body'] = 'x'
            for field in (set(required + optional) & {'title', 'name', 'body'}) | {'reason'}:
                for invalid in ('\ud800', '\udfff', 'x\udc00y', '\x00', None, 4):
                    with self.subTest(action=action, field=field, value=repr(invalid)), self.assertRaisesRegex(
                            NoteError, 'invalid_' + field):
                        apply(self.user, self.pid, action, dict(data, **{field: invalid}), key='retry', **ids)
            if 'version' in required:
                for version in (False, 0, -1, 2**63, '1', 42):
                    with self.assertRaisesRegex(NoteError, 'stale_version' if version == 42 else 'invalid_version'):
                        apply(self.user, self.pid, action, dict(data, version=version), key='retry', **ids)
        self.assertEqual(StandaloneCommand.objects.count(), 3)


@skipUnlessDBFeature('has_select_for_update')
class Races(Example, TransactionTestCase):
    def race(self, first, second, model, expected):
        waiting = Event()

        def observe(execute, sql, params, many, context):
            if model._meta.db_table in sql and 'FOR UPDATE' in sql.upper():
                waiting.set()
            return execute(sql, params, many, context)

        def worker():
            try:
                with connection.execute_wrapper(observe):
                    second()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic():
                first()
                future = pool.submit(worker)
                self.assertTrue(waiting.wait(10))
                self.assertFalse(future.done())
            with self.assertRaisesRegex(NoteError, expected) if expected else self.assertRaises(PermissionDenied):
                future.result(timeout=10)

    def edit_section(self):
        self.write('edit_section', note_id=self.nid, section_id=self.sid, version=2, body='Won')

    def link(self):
        self.write('membership', note_id=self.nid, mode='add', label_ids=[self.lid], version=2)

    def drop(self):
        self.write('delete_label', label_id=self.lid, version=1)

    def test_section_vs_note(self):
        self.race(self.edit_section, lambda: self.write('edit_note', note_id=self.nid, title='Lost', version=2),
                  Note, 'stale_version')
        self.assertEqual(Note.objects.get().title, 'First')
        self.assertEqual(NoteSection.objects.get().body, 'Won')

    def test_membership_vs_section(self):
        self.race(self.link, self.edit_section, Note, 'stale_version')
        self.assertEqual(NoteSection.objects.get().body, 'Original')

    def test_concurrent_renames(self):
        def rename():
            self.write('rename_label', label_id=self.lid, version=1, name='New')
        self.race(rename, rename, Label, 'stale_version')

    def test_link_first(self):
        self.race(self.link, self.drop, Label, 'label_in_use')

    def test_delete_first(self):
        self.race(self.drop, self.link, Label, 'not_found')

    def test_revocation_after_wait(self):
        def revoke():
            Note.objects.select_for_update().get()
            Folder.objects.update(owner=None)
        self.race(revoke, self.edit_section, Note, None)
        self.assertEqual(NoteSection.objects.get().body, 'Original')

    def test_simultaneous_duplicate_and_conflicting_submits(self):
        for index, names in enumerate((('A', 'A'), ('B', 'C'))):
            barrier = Barrier(2)

            def save(name):
                try:
                    barrier.wait(timeout=10)
                    return self.write('create_label', key=str(index), name=name)['id']
                except NoteError as error:
                    return error.code
                finally:
                    connections.close_all()

            with ThreadPoolExecutor(2) as pool:
                outcomes = list(pool.map(save, names))
            self.assertEqual(outcomes.count('idempotency_conflict'), index)
            self.assertEqual(len(set(outcomes)), 1 + index)
            self.assertEqual(Label.objects.count(), 2 + index)
            self.assertEqual(StandaloneCommand.objects.count(), 4 + index)
