from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from unittest.mock import patch
from uuid import UUID, uuid4

from django.contrib.auth.models import Group
from django.core.exceptions import ImproperlyConfigured
from django.db import connection, connections, transaction
from django.test import TransactionTestCase, override_settings, skipUnlessDBFeature
from rest_framework.test import APIClient, APITestCase

from api.access import AccessDenied, provision_team
from api.graph import create_project, write_node
from api.identity import authenticate_bearer, issue_credential
from api.models import WorkSession
from api.sessions import close_session, expire_session, open_session

from apps.notes.models import Label, Note, NoteLabel, NoteSection
from apps.notes.services import NoteError, apply, read, receipt
from work_history.models import Change, Operation
from work_history.operations import OperationError
from work_history.tracking import TrackableMixin, record_changes, validate_roots

from .fixtures import HistoryFixture


@override_settings(SECURE_SSL_REDIRECT=False)
class HistoryTests(HistoryFixture, APITestCase):
    def test_every_registered_write_replays_across_http_and_django(self):
        for method, url, action, targets, data in self.cases():
            with self.subTest(method=method, action=action, data=data), transaction.atomic():
                key = str(uuid4())
                command = data | {'reason': 'Review'}
                response = getattr(self.client, method)(url, command, format='json', **self.headers(key))
                self.assertIn(response.status_code, (200, 201, 204))
                counts = self.counts()
                changes = list(Change.objects.order_by('pk').values())
                replay = self.submit(action, command, key, **targets)
                self.assertEqual(replay['operation_id'], int(response['Operation-Id']))
                self.assertEqual((replay['status'], replay['result']), (response.status_code, response.data))
                self.assertEqual(self.lookup(action, key).json(), replay)
                self.assertEqual(self.counts(), counts)
                self.assertEqual(list(Change.objects.order_by('pk').values()), changes)
                transaction.set_rollback(True)
        self.assert_clock(2, [(2, 'open')])

    def test_create_combined_edit_independent_rename_and_cascaded_deletion(self):
        create = Operation.objects.get(action='notes.create_note')
        self.assertIsNone(create.revision.before)
        self.assertEqual(create.revision.after['id'], self.nid)
        self.assertEqual(self.event_set(create), {('notes.note', self.nid, 'create')})
        change = dict(version=2, title='Revised', body='Edited', label_ids=[self.lid], reason='Correction')
        response = self.client.patch(self.url, change, format='json', **self.headers('combined'))
        self.assertEqual(response.status_code, 200)
        operation = Operation.objects.get(pk=response['Operation-Id'])
        self.assertEqual((operation.session, operation.principal, operation.project, operation.reason),
                         (self.session, self.bot, self.project, 'Correction'))
        self.assertEqual(operation.revision.before, self.note)
        self.assertEqual(operation.revision.after, response.json())
        self.assertEqual(self.event_set(operation), {
            ('notes.note', self.nid, 'update'), ('notes.label', self.lid, 'add'),
        })
        self.assertEqual(operation.changes.filter(
            project=self.project, root_id=self.nid, before_version=2, after_version=3,
        ).count(), 2)
        rename = self.submit('rename_label', {'name': 'Blue', 'version': 1}, 'rename', label_id=self.lid)
        label_op = Operation.objects.get(pk=rename['operation_id'])
        self.assertEqual(self.event_set(label_op), {('notes.label', self.lid, 'update')})
        self.assertEqual(str(label_op.changes.get().root_id), self.lid)
        self.assertEqual(label_op.revision.before, self.label)
        deleted = self.client.delete(self.url, {'version': 3}, format='json', **self.headers('delete'))
        self.assertEqual(deleted.status_code, 204)
        removal = Operation.objects.get(pk=deleted['Operation-Id'])
        self.assertEqual(self.event_set(removal), {
            ('notes.note', self.nid, 'delete'), ('notes.notesection', self.section, 'delete'),
            ('notes.label', self.lid, 'remove'),
        })
        self.assertEqual(removal.changes.filter(before_version=3, after_version=4).count(), 3)
        self.assertEqual(removal.revision.before['sections'], self.note['sections'])
        self.assertEqual(removal.revision.before['labels'], [rename['result']])
        self.assertIsNone(removal.revision.after)
        self.assertFalse(NoteSection.objects.exists())
        self.assertFalse(NoteLabel.objects.exists())
        self.assertFalse(Note.objects.exists())
        self.submit('delete_label', {'version': 2}, 'drop', label_id=self.lid)
        self.assertFalse(Label.objects.exists())
        self.assertEqual(Operation.objects.get(action='notes.delete_label').revision.before, rename['result'])
        # A replay returns the original label text even after rename and both deletions.
        replay = self.submit('edit_note', change, 'combined', note_id=self.nid)
        self.assertEqual(replay['result'], response.json())
        self.assertEqual(replay['operation_id'], operation.pk)
        self.assertEqual(self.lookup('delete_note', 'delete').data['version'], 4)
        self.assert_clock(2, [(2, 'open')])

    def test_membership_change_sets_and_noop_receipts(self):
        second = self.write('create_label', {'name': 'Green'})['id']
        version = 2
        for mode, labels, expected in (
            ('add', [self.lid], [(self.lid, 'add')]),
            ('add', [self.lid], []),
            ('set', [second], [(self.lid, 'remove'), (second, 'add')]),
            ('remove', [self.lid], []),
            ('remove', [second], [(second, 'remove')]),
            ('set', [self.lid, second], [(self.lid, 'add'), (second, 'add')]),
            ('clear', None, [(self.lid, 'remove'), (second, 'remove')]),
            ('clear', None, []),
        ):
            data = dict(version=version, mode=mode)
            if labels is not None:
                data['label_ids'] = labels
            key = str(uuid4())
            result = self.submit('membership', data, key, note_id=self.nid)
            operation = Operation.objects.get(pk=result['operation_id'])
            self.assertEqual(self.event_set(operation), {('notes.label', pk, kind) for pk, kind in expected})
            version += bool(expected)
            self.assertEqual(result['version'], version)
            if labels:
                data['label_ids'].reverse()
            self.assertEqual(self.submit('membership', data, key, note_id=UUID(self.nid)), result)
        self.assert_clock(2, [(2, 'open')])

    def test_sections_have_one_note_timeline(self):
        for action, version, body, kind in (
            ('edit_section', 2, 'Two', 'update'), ('edit_section', 3, 'Two', None),
            ('delete_section', 3, None, 'delete'),
        ):
            data = {'version': version}
            if body:
                data['body'] = body
            result = self.submit(action, data, str(uuid4()), note_id=self.nid, section_id=self.section)
            op = Operation.objects.get(pk=result['operation_id'])
            if kind:
                self.assertEqual(self.event_set(op), {('notes.notesection', self.section, kind)})
                self.assertEqual(str(op.changes.get().root_id), self.nid)
            else:
                self.assertFalse(op.changes.exists())
        self.assertEqual(op.revision.before['sections'][0]['body'], 'Two')
        self.assertEqual(op.revision.after['sections'], [])
        self.assertEqual(Change.objects.filter(root_id=self.nid, object_id=self.section).count(), 3)
        self.assertFalse(Change.objects.filter(root_id=self.section).exists())

    def test_key_scope_and_payload_conflict_before_stale_check(self):
        command = dict(version=2, title='Updated', reason='Original')
        original = self.submit('edit_note', command, 'same', note_id=self.nid)
        before = self.counts()
        for delta, nid in (({'title': 'Other'}, self.nid), ({'version': 3}, self.nid),
                           ({'reason': 'Other'}, self.nid), ({}, uuid4())):
            with self.assertRaisesRegex(OperationError, 'idempotency_conflict'):
                self.submit('edit_note', command | delta, 'same', note_id=nid)
        self.assertEqual(self.counts(), before)
        response = self.client.patch(self.url, command, format='json', **self.headers('same'))
        self.assertEqual(response.json(), original['result'])
        self.assertEqual(int(response['Operation-Id']), original['operation_id'])
        self.assertEqual(self.client.patch(self.url, command | {'body': 'Other'}, format='json',
                                           **self.headers('same')).status_code, 409)
        second, _ = open_session(self.actor, self.pid, 'other', **dict(self.payload, based_on_rev=2))
        with self.assertRaisesRegex(OperationError, 'idempotency_conflict'):
            apply(self.actor, self.pid, second.pk, 'edit_note', command, key='same', note_id=self.nid)
        self.assertEqual(self.lookup('edit_note', 'same', sid=second.pk).status_code, 404)
        # Same key, different action, principal or project.
        self.submit('create_note', {'title': 'More'}, 'same')
        human, _ = open_session(self.human, self.pid, 'human', **dict(self.payload, based_on_rev=3))
        apply(self.human, self.pid, human.pk, 'create_note', {'title': 'More'}, key='same')
        other = create_project(owner=self.owner, slug='other', title='Other')
        other.teamgrant_set.first().team.members.add(self.bot)
        write_node(self.owner, other, 'goal', value='Elsewhere')
        remote, _ = open_session(self.actor, other.pk, 'other', **self.payload)
        apply(self.actor, other.pk, remote.pk, 'create_note', {'title': 'More'}, key='same')
        self.assertEqual(Operation.objects.filter(action='notes.create_note').count(), 4)

    def test_missing_invalid_key_and_reason(self):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION='Bearer ' + self.token)
        before = self.counts()
        for key in (None, '', 'a b', 'x' * 256):
            headers = {'HTTP_X_WORK_SESSION': str(self.sid)}
            if key is not None:
                headers['HTTP_IDEMPOTENCY_KEY'] = key
            self.assertEqual(client.post(self.base + 'notes', {'title': 'No'}, format='json', **headers).status_code, 400)
            with self.assertRaises(OperationError):
                self.submit('create_note', {'title': 'No'}, key)
        for reason in (True, None, 'x' * 501, '\x00'):
            with self.assertRaises(NoteError):
                self.submit('create_note', {'title': 'Bad', 'reason': reason}, 'unused')
        self.assertEqual(self.counts(), before)

    def test_scope_revocation_and_wrong_sponsorship_block_history_and_replay(self):
        token = issue_credential(self.bot, sponsor=self.owner, project=self.project)[1]
        delegated = authenticate_bearer(token)
        session, _ = open_session(delegated, self.pid, 'delegate', **dict(self.payload, based_on_rev=2))
        data = {'title': 'Private'}
        original = apply(delegated, self.pid, session.pk, 'create_note', data, key='key')
        client = self.client_for(token)
        self.assertEqual(self.lookup('create_note', 'key', client, session.pk).data, original)
        for wrong in (self.client, self.client_for(self.human_token)):
            self.assertEqual(self.lookup('create_note', 'key', wrong, session.pk).status_code, 404)
        before = self.counts()
        for user in (self.owner, self.bot):
            self.team.members.remove(user)
            self.assertEqual(self.lookup('create_note', 'key', client, session.pk).status_code, 403)
            with self.assertRaises(AccessDenied):
                apply(delegated, self.pid, session.pk, 'create_note', data, key='key')
            self.team.members.add(user)
        self.team.members.remove(self.bot)
        provision_team(self.project, 'read', [self.bot.pk])
        with self.assertRaises(AccessDenied):
            receipt(delegated, self.pid, session.pk, 'create_note', key='key')
        self.assertEqual(self.counts(), before)

    def test_missing_relationship_snapshot_cannot_fabricate_removals(self):
        before = self.counts()

        def omit_sections(operation, root, old, new):
            record_changes(operation, root, old, {k: v for k, v in new.items() if k != 'sections'})

        with patch('apps.notes.services.record_changes', side_effect=omit_sections), self.assertRaises(KeyError):
            self.submit('edit_note', {'title': 'Lost', 'version': 2}, 'invalid', note_id=self.nid)
        self.assertEqual(self.counts(), before)
        self.assertEqual(read(self.actor, self.pid, 'notes', self.nid), self.note)

    def test_tracking_requires_explicit_ownership(self):
        validate_roots(Note, Label)
        for untracked in (NoteSection, NoteLabel, Group):
            self.assertFalse(issubclass(untracked, TrackableMixin))
            with self.assertRaises(ImproperlyConfigured):
                validate_roots(untracked)
        missing = dict(Note.tracking_relations)
        del missing['sections']
        for bad in (missing, dict(Note.tracking_relations, missing='owned'),
                    dict(Note.tracking_relations, labels='owned'),
                    dict(Note.tracking_relations, project='membership')):
            with patch.object(Note, 'tracking_relations', bad), self.assertRaises(ImproperlyConfigured):
                validate_roots(Note, Label)
        # The through row has two candidate parents. Both cannot claim it.
        with patch.dict(Note.tracking_relations, notelabel='owned'), patch.dict(Label.tracking_relations, notelabel='owned'):
            with self.assertRaisesRegex(ImproperlyConfigured, 'Conflicting owners'):
                validate_roots(Note, Label)
        before = self.counts()
        Group.objects.create(name='Not tracked')
        self.assertEqual(self.counts(), before)


@override_settings(SECURE_SSL_REDIRECT=False)
class TransactionTests(HistoryFixture, TransactionTestCase):
    def lost_response(self, terminal):
        commands = [
            ('post', self.base + 'notes', 'create_note', {'title': 'One'}),
            ('patch', self.url, 'edit_note', {'version': 2, 'title': 'Edited'}),
            ('delete', self.url, 'delete_note', {'version': 3}),
        ]
        results = {}
        for method, url, action, data in commands:
            response = getattr(self.client, method)(url, data, format='json', **self.headers(action))
            self.assertIn(response.status_code, (200, 201, 204))
            results[action] = (int(response['Operation-Id']), response.status_code, response.data)
        if terminal == 'closed':
            close_session(self.actor, self.pid, self.sid)
        else:
            with patch('api.sessions.timezone.now', return_value=self.session.expires_at):
                self.assertTrue(expire_session(self.pid, self.sid))
        before = self.counts()
        for method, url, action, data in commands:
            denied = getattr(self.client, method)(url, data, format='json', **self.headers(action))
            self.assertEqual((denied.status_code, denied.data['error']), (409, 'session_inactive'))
            original = receipt(self.actor, self.pid, self.sid, action, key=action)
            self.assertEqual(self.lookup(action, action).json(), original)
            self.assertEqual((original['operation_id'], original['status'], original['result']), results[action])
        self.assertEqual(self.lookup('create_note', 'unknown').status_code, 404)
        self.team.members.remove(self.bot)
        self.assertEqual(self.lookup('edit_note', 'edit_note').status_code, 403)
        self.assertEqual(Note.objects.count(), 1)
        self.assertEqual(self.counts(), before)
        self.assert_clock(3, [(2, 'open'), (3, terminal)])

    def test_lost_response_after_close(self):
        self.lost_response('closed')

    def test_lost_response_after_expiry(self):
        self.lost_response('expired')

    def test_failure_after_history_and_stale_edits_leave_no_reservation_or_context(self):
        counts = self.counts()

        def fail(*args):
            record_changes(*args)
            self.assertGreater(Change.objects.count(), counts[1])
            raise RuntimeError('forced after history')

        for action, data, targets in (
            ('create_note', {'title': 'Extra'}, {}),
            ('edit_note', {'version': 2, 'title': 'New', 'label_ids': [self.lid]}, {'note_id': self.nid}),
            ('delete_section', {'version': 2}, {'note_id': self.nid, 'section_id': self.section}),
            ('delete_note', {'version': 2}, {'note_id': self.nid}),
            ('rename_label', {'version': 1, 'name': 'New'}, {'label_id': self.lid}),
        ):
            with patch('apps.notes.services.record_changes', side_effect=fail), self.assertRaisesRegex(
                RuntimeError, 'forced after history',
            ):
                self.submit(action, data, 'retry', **targets)
            self.assertEqual(read(self.actor, self.pid, 'notes', self.nid), self.note)
            self.assertFalse(NoteLabel.objects.exists())
            self.assertEqual(Note.objects.count(), 1)
            self.assertEqual(read(self.actor, self.pid, 'labels', self.lid), self.label)
            self.assertEqual(self.counts(), counts)
            with self.assertRaises(RuntimeError):
                Note.objects.update(title='escaped')
        with self.assertRaisesRegex(NoteError, 'stale_version'):
            self.submit('edit_note', dict(version=1, title='Next'), 'retry', note_id=self.nid)
        self.assertEqual(self.counts(), counts)
        self.submit('edit_note', dict(version=2, title='Next'), 'retry', note_id=self.nid)
        self.assertEqual(self.counts(), tuple(n + 1 for n in counts))
        self.assert_clock(2, [(2, 'open')])


def separate_connection(callback):
    try:
        return callback()
    finally:
        connections.close_all()


@skipUnlessDBFeature('has_select_for_update')
@override_settings(SECURE_SSL_REDIRECT=False)
class OperationRaceTests(HistoryFixture, TransactionTestCase):
    def contend(self, payload, second_session=None):
        attempted = Event()
        original = {'title': 'One', 'reason': 'Test'}

        def observe(execute, sql, params, many, context):
            if second_session:
                waiting = Operation._meta.db_table in sql and 'INSERT INTO' in sql
            else:
                waiting = WorkSession._meta.db_table in sql and 'FOR UPDATE' in sql
            if waiting:
                attempted.set()
            return execute(sql, params, many, context)

        def retry():
            with connection.execute_wrapper(observe):
                return self.client.post(self.base + 'notes', payload, format='json',
                                        **self.headers('overlap', second_session))

        before = self.counts()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                first = self.submit('create_note', original, 'overlap')
                waiting = pool.submit(separate_connection, retry)
                self.assertTrue(attempted.wait(15))
                self.assertFalse(waiting.done())
            response = waiting.result(timeout=15)
        self.assertEqual(self.counts(), tuple(n + 1 for n in before))
        self.assertEqual(Note.objects.count(), 2)
        if second_session or original != payload:
            self.assertEqual((response.status_code, response.data['error']), (409, 'idempotency_conflict'))
        else:
            self.assertEqual(response.status_code, 201)
            self.assertEqual(int(response['Operation-Id']), first['operation_id'])
            self.assertEqual(response.json(), first['result'])

    def test_same_session_retry(self):
        self.contend({'reason': 'Test', 'title': 'One'})
        self.assert_clock(2, [(2, 'open')])

    def test_same_session_changed_payload(self):
        self.contend({'reason': 'Test', 'title': 'Two'})
        self.assert_clock(2, [(2, 'open')])

    def test_unique_reservation_across_sessions(self):
        session, _ = open_session(self.actor, self.pid, 'second', **dict(self.payload, based_on_rev=2))
        self.contend({'reason': 'Test', 'title': 'One'}, session.pk)
        self.assert_clock(3, [(2, 'open'), (3, 'open')])

    def test_parallel_attribution_and_failure_isolation(self):
        human, _ = open_session(self.human, self.pid, 'next', **dict(self.payload, based_on_rev=2))
        rendezvous = Barrier(2, timeout=15)
        before = self.counts()

        in_flight = {}

        def overlap(operation, root, old, new):
            in_flight[operation.session_id] = operation
            rendezvous.wait()
            other = in_flight[human.pk if operation.session_id == self.sid else self.sid]
            with self.assertRaisesRegex(RuntimeError, 'fresh operation'):
                record_changes(other, root, old, new)
            rendezvous.wait()
            record_changes(operation, root, old, new)
            if operation.session_id == self.sid:
                raise RuntimeError('bot interrupted')

        def bot():
            with self.assertRaisesRegex(RuntimeError, 'bot interrupted'):
                self.submit('create_note', {'title': 'Bot'}, 'parallel')
            with self.assertRaises(RuntimeError):
                Note.objects.update(title='escaped')

        with patch('apps.notes.services.record_changes', side_effect=overlap), ThreadPoolExecutor(1) as pool:
            pending = pool.submit(separate_connection, bot)
            result = apply(self.human, self.pid, human.pk, 'create_note', {'title': 'Human'}, key='parallel')
            pending.result(timeout=15)
        self.assertEqual(self.counts(), tuple(n + 1 for n in before))
        op = Operation.objects.get(pk=result['operation_id'])
        self.assertEqual((op.session, op.principal, op.revision.after['title']), (human, self.owner, 'Human'))
        self.assertEqual(str(op.changes.get().root_id), result['root_id'])
        self.assertFalse(Note.objects.filter(title='Bot').exists())
        self.assert_clock(3, [(2, 'open'), (3, 'open')])
