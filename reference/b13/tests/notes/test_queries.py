from unittest.mock import patch
from uuid import UUID, uuid4

from django.db import connection, transaction
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from api.access import AccessDenied, provision_team
from api.graph import create_project, write_node
from api.identity import authenticate_bearer, issue_credential
from api.sessions import close_session, expire_session, open_session
from work_history.history import history
from work_history.models import Operation
from work_history.operations import OperationError

from apps.notes.models import Label, Note, NoteSection
from apps.notes.services import COMMANDS, apply

from .fixtures import HistoryFixture


@override_settings(SECURE_SSL_REDIRECT=False, GOS_TOKEN='legacy')
class QueryTests(HistoryFixture, APITestCase):
    def setUp(self):
        super().setUp()
        self.by_session = self.base + f'sessions/{self.sid}/history'
        self.by_note = self.base + 'history/notes/' + self.nid
        self.by_label = self.base + 'history/labels/' + self.lid
        self.by_section = self.base + 'history/sections/' + self.section

    def page(self, url, client=None, **params):
        response = (client or self.client).get(url, params)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response['Cache-Control'], 'private, no-store')
        return response.json()

    def walk(self, url, limit):
        results = []
        params = dict(limit=limit)
        while True:
            page = self.page(url, **params)
            self.assertLessEqual(len(page['results']), limit)
            results.extend(page['results'])
            cursor = page['next_before_id']
            if cursor is None:
                return results
            self.assertEqual(len(page['results']), limit)
            self.assertEqual(cursor, results[-1]['operation_id'])
            self.assertNotIn(cursor, [row['operation_id'] for row in results[:-1]])
            params['before_id'] = cursor

    def test_two_sessions_both_directions_and_deletion(self):
        self.write('edit_note', dict(version=2, title='Revised', reason='Fix typo',
                                     label_ids=[self.lid]), note_id=self.nid)
        other = self.write('create_note', {'title': 'Other'})
        self.write('edit_note', dict(version=1, body='Second'), note_id=other['id'])
        self.write('edit_note', dict(version=3, title='Revised'), note_id=self.nid)  # no-op
        self.write('rename_label', dict(version=1, name='New'), label_id=self.lid)
        close_session(self.actor, self.pid, self.sid)
        second, _ = open_session(self.human, self.pid, 'next', **(self.payload | {'based_on_rev': 3}))
        apply(self.human, self.pid, second.pk, 'edit_section', dict(version=3, body='Two'),
              note_id=self.nid, section_id=self.section, key='update')
        second_url = self.base + f'sessions/{second.pk}/history'
        human = self.client_for(self.human_token)
        before = self.page(self.by_note, human)
        self.assertEqual(before, history(self.human, self.pid, resource='notes', object_id=self.nid))
        self.assertEqual(self.page(self.by_session, human), history(self.human, self.pid, session_id=self.sid))
        edit, combined, section, create = before['results']
        self.assertEqual((edit['principal_id'], edit['actor_kind'], edit['session_id']),
                         (self.owner.pk, 'human', second.pk))
        self.assertEqual((combined['principal_id'], combined['actor_kind'], combined['reason']),
                         (self.bot.pk, 'bot', 'Fix typo'))
        self.assertEqual(edit['reason'], '')
        self.assertEqual(combined['at'], Operation.objects.get(pk=combined['operation_id']).at.isoformat())
        self.assertEqual({row['kind'] for row in combined['changes']}, {'update', 'add'})
        change, = edit['changes']
        self.assertEqual((change['before_version'], change['after_version']), (3, 4))
        self.assertEqual(change['detail']['before'], {'body': 'One'})
        self.assertEqual(change['detail']['after'], {'body': 'Two'})
        self.assertEqual(change['detail']['root_url'], self.url + '/detail')
        self.assertEqual(self.client.get(edit['session_url']).json()['id'], second.pk)
        write_node(self.owner, self.project, 'goal', value='Changed')
        self.assertEqual(self.client.get(edit['goal']['url']).json()['value'], 'Original goal')
        self.assertEqual(section['changes'][0]['object_id'], self.section)
        self.assertEqual(create['changes'][0]['detail']['after']['title'], 'First')

        apply(self.human, self.pid, second.pk, 'delete_note', dict(version=4), note_id=self.nid, key='delete')
        apply(self.human, self.pid, second.pk, 'delete_label', dict(version=2), label_id=self.lid, key='drop')
        expected = {
            self.by_session: ['rename_label', 'edit_note', 'edit_note', 'create_note', 'edit_note',
                              'add_section', 'create_note', 'create_label'],
            second_url: ['delete_label', 'delete_note', 'edit_section'],
            self.by_note: ['delete_note', 'edit_section', 'edit_note', 'add_section', 'create_note'],
            self.by_section: ['delete_note', 'edit_section', 'add_section'],
            self.by_label: ['delete_label', 'delete_note', 'rename_label', 'edit_note', 'create_label'],
        }
        for url, actions in expected.items():
            rows = self.page(url)['results']
            self.assertEqual([row['action'] for row in rows], ['notes.' + name for name in actions])
            for limit in (1, 2, len(rows), 100):
                with self.subTest(url=url, limit=limit):
                    self.assertEqual(self.walk(url, limit), rows)
        self.assertEqual(self.page(self.by_session)['results'][1]['changes'], [])
        note_rows = self.page(self.by_note)['results']
        self.assertEqual(len(note_rows[0]['changes']), 3)
        self.assertEqual([row['operation_id'] for row in note_rows[1:]],
                         [row['operation_id'] for row in before['results']])
        for row in note_rows:
            for event in row['changes']:
                self.assertEqual(event['root_id'], self.nid)
                self.assertIsNone(event['detail']['root_url'])
                self.assertIsNone(event['detail']['object_url'])
        for url, target in ((self.by_label, self.lid), (self.by_section, self.section)):
            for row in self.page(url)['results']:
                event, = row['changes']
                self.assertEqual(event['object_id'], target)
        removed = self.page(self.by_label)['results'][1]['changes'][0]
        self.assertEqual(removed['detail']['before'], {'name': 'New', 'version': 2})
        self.assertIsNone(removed['detail']['after'])
        self.assertEqual(self.page(self.by_section)['results'][0]['changes'][0]['detail']['before'],
                         {'body': 'Two'})

    def test_tied_timestamps_and_intervening_insert(self):
        now = timezone.now()
        with patch('django.utils.timezone.now', return_value=now):
            for version in (2, 3, 4):
                self.write('edit_note', dict(body=str(version), version=version), note_id=self.nid)
        for url in (self.by_session, self.by_note):
            rows = self.page(url)['results']
            self.assertEqual(self.walk(url, 1), rows)
            ids = [row['operation_id'] for row in rows]
            self.assertEqual(ids, sorted(ids, reverse=True))
            self.write('add_section', dict(body='New', version=5 if url == self.by_session else 6),
                       note_id=self.nid)
            self.assertEqual(self.page(url, before_id=ids[0])['results'], rows[1:])

    def test_same_uuid_different_project_and_model(self):
        self.write('delete_note', {'version': 2}, note_id=self.nid)
        other = create_project(owner=self.owner, slug='two', title='Two')
        write_node(self.owner, other, 'goal', value='Two')
        remote, _ = open_session(self.human, other.pk, 'test', **self.payload)
        # Force a UUID collision across scopes using the normal operation writer.
        for model, action, data in ((Note, 'create_note', {'title': 'Remote'}),
                                    (Label, 'create_label', {'name': 'Remote label'})):
            with patch.object(model._meta.pk, 'get_default', return_value=UUID(self.nid)):
                result = apply(self.human, other.pk, remote.pk, action, data, key=action)
                self.assertEqual(result['root_id'], self.nid)
        for resource, field, value in [('notes', 'title', 'Remote'), ('labels', 'name', 'Remote label')]:
            row, = history(self.human, other.pk, resource=resource, object_id=self.nid)['results']
            self.assertEqual(row['changes'][0]['detail']['after'][field], value)
        local = self.page(self.by_note, self.client_for(self.human_token))
        self.assertNotIn('Remote', str(local))
        self.assertIsNone(local['results'][-1]['changes'][0]['detail']['root_url'])
        self.assertEqual(self.client.get(self.base + f'sessions/{remote.pk}/history').status_code, 404)
        self.assertEqual(self.page(self.base + 'history/labels/' + self.nid)['results'], [])
        self.assertEqual(self.client.get(f'/api/v1/projects/{other.pk}/history/notes/{self.nid}').status_code, 403)

    def test_masking_is_a_read_projection_including_sponsors_and_deletions(self):
        self.write('edit_note', dict(version=2, body='Confidential', label_ids=[self.lid],
                                     reason='Sensitive'), note_id=self.nid)
        delegated = self.client_for(issue_credential(self.bot, sponsor=self.owner, project=self.project)[1])
        for deleted in (False, True):
            if deleted:
                self.write('delete_note', {'version': 3}, note_id=self.nid)
            for url in (self.by_session, self.by_note, self.by_label, self.by_section):
                original = self.page(url)
                self.assertFalse(original['masked'])
                for principal, viewer in ((self.bot, self.client), (self.owner, delegated)):
                    with self.settings(NOTES_HISTORY_MASKED_PRINCIPALS={principal.pk}):
                        masked = self.page(url, viewer)
                        self.assertTrue(masked['masked'])
                        self.assertEqual(len(masked['results']), len(original['results']))
                        for row in masked['results']:
                            for field in ('reason', 'session_url', 'goal'):
                                self.assertIsNone(row[field])
                            for event in row['changes']:
                                self.assertIsNone(event['detail'])
                        for secret in ('Confidential', 'Sensitive', 'First', 'One', 'Red', '/api/'):
                            self.assertNotIn(secret, str(masked))
                self.assertEqual(self.page(url), original)

    def test_current_rights_on_history_and_link_targets(self):
        sponsor_token = issue_credential(self.bot, sponsor=self.owner, project=self.project)[1]
        delegated = self.client_for(sponsor_token)
        actor = authenticate_bearer(sponsor_token)
        row = self.page(self.by_note, delegated)['results'][-1]
        urls = [self.by_session, self.by_note, self.by_section, self.by_label]
        targets = [row['session_url'], row['goal']['url'], row['changes'][0]['detail']['root_url'],
                   self.page(self.by_label)['results'][0]['changes'][0]['detail']['object_url']]
        for url in targets:
            self.assertEqual(delegated.get(url).status_code, 200)
        for participant in (self.owner, self.bot):
            self.team.members.remove(participant)
            for url in urls + targets:
                response = delegated.get(url)
                self.assertEqual(response.status_code, 403)
                self.assertNotIn(b'First', response.content)
                self.assertNotIn(b'Original goal', response.content)
            for scope in (dict(session_id=self.sid), dict(resource='notes', object_id=self.nid)):
                with self.assertRaises(AccessDenied):
                    history(actor, self.pid, **scope)
            self.team.members.add(participant)
        self.write('delete_note', {'version': 2}, note_id=self.nid)
        provision_team(self.project, 'read', [self.bot.pk])
        self.team.members.remove(self.bot)
        self.assertEqual(self.client.get(row['session_url']).status_code, 200)
        for url in urls:
            for params in ({}, {'limit': 1}, {'before_id': row['operation_id']}):
                response = self.client.get(url, params)
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.json(), {'error': 'access_denied'})
            for suffix in ('/export', '/preview'):
                self.assertEqual(self.client.get(url + suffix).status_code, 404)
            for params in ({'export': 'csv'}, {'preview': 1}):
                self.assertEqual(self.client.get(url, params).status_code, 400)

    def test_credentials_and_revocation_between_pages(self):
        for url in (self.by_session, self.by_note):
            for headers in ({}, {'HTTP_X_GOS_TOKEN': 'legacy'}):
                self.assertEqual(APIClient().get(url, **headers).status_code, 403)
        cursor = self.page(self.by_note, limit=1)['next_before_id']
        self.key.revoked_at = timezone.now()
        self.key.save()
        for url in (self.by_session, self.by_note):
            self.assertEqual(self.client.get(url, {'before_id': cursor}).status_code, 403)
        with self.assertRaises(AccessDenied):
            history(self.actor, self.pid, session_id=self.sid)

    def test_invalid_scopes_cursors_and_write_methods(self):
        label = self.page(self.by_label)['results'][0]['operation_id']
        for suffix in ('?limit=0', '?limit=101', '?limit=01', '?limit=1&limit=2',
                       '?before_id=0', '?before_id=-1', '?before_id=9223372036854775808',
                       '?before_id=99999999', f'?before_id={label}', '?project_id=2', '?masked=false'):
            with self.subTest(suffix=suffix):
                self.assertEqual(self.client.get(self.by_note + suffix).status_code, 400)
        for url in (self.by_note, self.by_session):
            for method in ('post', 'put', 'patch', 'delete'):
                self.assertEqual(getattr(self.client, method)(url).status_code, 405)
        self.assertEqual(self.client.get(self.base + 'history/users/' + self.nid).status_code, 404)
        self.assertEqual(self.page(self.base + 'history/notes/' + str(uuid4()))['results'], [])
        for bad in (dict(session_id=True), dict(session_id=self.sid, resource='notes'),
                    dict(resource='notes', object_id='bad'), dict(session_id=self.sid, limit=True),
                    dict(session_id=self.sid, before_id=False), {}):
            with self.assertRaises(OperationError):
                history(self.actor, self.pid, **bad)

    def test_no_read_writes(self):
        counts = self.counts()
        with CaptureQueriesContext(connection) as queries:
            for i in range(100):
                page = self.page(self.by_note if i % 2 else self.by_session)
                self.assertTrue(page['results'])
                self.assertNotIn('fingerprint', str(page))
                self.assertNotIn('key_digest', str(page))
        self.assertEqual({q['sql'].split()[0].upper() for q in queries}, {'SELECT'})
        self.assertEqual(self.counts(), counts)
        self.assert_clock(2, [(2, 'open')])

    def test_delegated_receipts_do_not_reveal_key_existence_after_access_loss(self):
        credential, token = issue_credential(self.bot, sponsor=self.owner, project=self.project)
        actor = authenticate_bearer(token)
        client = self.client_for(token)
        session, _ = open_session(actor, self.pid, 'delegated', **(self.payload | dict(based_on_rev=2)))

        def pair(action, statuses):
            hit, miss = [self.lookup(action, key, client, session.pk) for key in ('known', 'unknown')]
            self.assertEqual((hit.status_code, miss.status_code), statuses)
            if statuses == (403, 403):
                self.assertEqual(hit.content, miss.content)
                self.assertNotIn(b'operation_id', hit.content)
            return hit.json()

        actions = set()
        for method, url, action, targets, data in self.cases():
            with self.subTest(method=method, action=action, data=data), transaction.atomic():
                actions.add(action)
                response = getattr(client, method)(url, data, format='json', **self.headers('known', session.pk))
                self.assertIn(response.status_code, (200, 201, 204))
                original = pair(action, (200, 404))
                self.assertEqual(original['operation_id'], int(response['Operation-Id']))
                counts = self.counts()
                for participant in (self.bot, self.owner):
                    with self.settings(NOTES_HISTORY_MASKED_PRINCIPALS={participant.pk}):
                        pair(action, (403, 403))
                    with transaction.atomic():
                        self.team.members.remove(participant)
                        pair(action, (403, 403))
                        transaction.set_rollback(True)
                self.assertEqual(pair(action, (200, 404)), original)
                type(credential).objects.filter(pk=credential.pk).update(revoked_at=timezone.now())
                pair(action, (403, 403))
                self.assertEqual(self.counts(), counts)
                transaction.set_rollback(True)
        self.assertEqual(actions, set(COMMANDS))

    def test_masked_receipt_and_mutation_replay_do_not_reveal_prior_content(self):
        data = {'title': 'Old value'}
        for participant in (self.owner, self.bot):
            token = issue_credential(self.bot, sponsor=self.owner, project=self.project)[1]
            actor = authenticate_bearer(token)
            client = self.client_for(token)
            key = str(uuid4())
            self.project.refresh_from_db()
            session, _ = open_session(actor, self.pid, key, **(self.payload | {'based_on_rev': self.project.head_rev}))
            args = (actor, self.pid, session.pk, 'create_note', data)
            original = apply(*args, key=key)
            apply(actor, self.pid, session.pk, 'delete_note', {'version': 1},
                  key=key, note_id=original['root_id'])
            counts = self.counts()
            with self.settings(NOTES_HISTORY_MASKED_PRINCIPALS={participant.pk}):
                with self.assertRaises(AccessDenied):
                    apply(*args, key=key)
                for response in (self.lookup('create_note', key, client, session.pk),
                                 client.post(self.base + 'notes', data, format='json',
                                             **self.headers(key, session.pk))):
                    self.assertEqual(response.status_code, 403)
                    self.assertNotIn(b'Old value', response.content)
            self.assertEqual(self.lookup('create_note', key, client, session.pk).json(), original)
            self.assertEqual(apply(*args, key=key), original)
            self.assertEqual(self.counts(), counts)

    def test_expired_delegated_session_keeps_attribution_and_unsafe_goal_has_no_link(self):
        token = issue_credential(self.bot, sponsor=self.owner, project=self.project)[1]
        actor = authenticate_bearer(token)
        write_node(self.owner, self.project, '../another', value='Assignment')
        session, _ = open_session(actor, self.pid, 'delegated',
                                  **(self.payload | dict(goal_id='../another', based_on_rev=3)))
        url = self.base + f'sessions/{session.pk}/history'
        self.assertEqual(self.page(url)['results'], [])
        apply(actor, self.pid, session.pk, 'edit_note', dict(version=2, title='Delegated'),
              note_id=self.nid, key='edit')
        with patch('django.utils.timezone.now', return_value=session.expires_at):
            self.assertTrue(expire_session(self.pid, session.pk))
        row, = self.page(url, self.client_for(self.human_token))['results']
        self.assertEqual(row, self.page(self.by_note)['results'][0])
        self.assertEqual((row['principal_id'], row['actor_kind'], row['sponsor_id']),
                         (self.bot.pk, 'bot', self.owner.pk))
        self.assertEqual(row['goal'], dict(project_id=self.pid, node_id='../another', as_of=3, url=None))

    def test_deleted_id_cannot_reopen_an_existing_timeline(self):
        self.write('delete_section', {'version': 2}, note_id=self.nid, section_id=self.section)
        self.write('delete_label', {'version': 1}, label_id=self.lid)
        for model, pk, path, payload in (
            (NoteSection, self.section, self.url + '/sections', dict(version=3, body='New')),
            (Label, self.lid, self.base + 'labels', dict(name='New')),
            (Note, self.nid, self.base + 'notes', dict(title='New')),
        ):
            if model is Note:
                self.write('delete_note', {'version': 3}, note_id=self.nid)
            before = self.page(self.by_session)
            with self.subTest(model=model), transaction.atomic():
                with patch.object(model._meta.pk, 'get_default', return_value=UUID(pk)):
                    result = self.client.post(path, payload, format='json', **self.headers('collision'))
                self.assertEqual(result.status_code, 409)
                self.assertFalse(model.objects.filter(pk=pk).exists())
                self.assertEqual(self.page(self.by_session), before)
                retry = self.client.post(path, payload, format='json', **self.headers('collision'))
                self.assertEqual(retry.status_code, 201)
                self.assertFalse(model.objects.filter(pk=pk).exists())
                transaction.set_rollback(True)
