from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import override_settings
from rest_framework.test import APITestCase

from api.access import provision_team
from api.briefings import briefing
from api.identity import issue_credential
from api.models import BotIdentity
from api.sessions import expire_session

from .fixtures import HistoryFixture


@override_settings(SECURE_SSL_REDIRECT=False)
class HandoffTests(HistoryFixture, APITestCase):
    def setUp(self):
        super().setUp()
        self.other = get_user_model().objects.create_user('worker-b')
        BotIdentity.objects.create(user=self.other, provider='example')
        self.project.organization.membership_set.create(user=self.other)
        self.team.members.add(self.other)
        self.worker = self.client_for(issue_credential(self.other)[1])
        self.refresh = self.base + f'sessions/{self.sid}/briefing'

    def resume(self):
        # B starts with a project URL and its own credential, no session or object IDs.
        guide = self.worker.get(self.base + 'sessions/guide').json()
        page = self.worker.get(guide['assignments_url']).json()
        task, = page['results']
        self.assertEqual(task['outcome'], 'unknown')
        prior = self.worker.get(task['session_url']).json()
        response = self.worker.post(guide['sessions_url'], dict(
            goal_id=task['goal_id'], based_on_rev=page['as_of'], brief=prior['brief'],
            instruction=prior['instruction'], source='inference', source_ref=task['session_url'],
            expected_seconds=600,
        ), format='json', HTTP_IDEMPOTENCY_KEY='resume')
        self.assertEqual(response.status_code, 201)
        self.assertNotEqual(response.data['id'], prior['id'])
        self.assertEqual(response.data['principal_id'], self.other.pk)
        self.assertEqual(response.data['instruction'], self.payload['instruction'])
        return response.json()['briefing']

    def test_resume_open_question_and_commit_as_second_bot(self):
        self.write('edit_note', dict(version=2, title='Revised', reason='Check date'), note_id=self.nid)
        self.assert_clock(2, [(2, 'open')])
        self.assertEqual(self.client.post(self.base + 'nodes', dict(
            node_id='question', value='Which date?', metadata={'state': 'missing'}, based_on_rev=2,
        ), format='json').status_code, 201)
        edge = dict(edge_type='requires', from_name='goal', to_name='question')
        for rev, expected in ((2, 409), (3, 201)):
            self.assertEqual(self.client.post(self.base + 'edges', edge | dict(based_on_rev=rev),
                                              format='json').status_code, expected)
        self.assertEqual(self.client.post(self.base + f'sessions/{self.sid}/close',
                                         {'handoff': 'Confirm the date.'}, format='json').status_code, 200)
        packet = self.resume()
        self.assertEqual(packet['graph_rev'], 6)
        self.assertEqual(packet['work']['outstanding']['items'][0]['node_id'], 'question')
        self.assertIn('Which date?', [row['value'] for row in packet['pick']['nodes']])
        self.assertEqual(packet['handoff']['excerpt'], 'Confirm the date.')
        self.assertEqual(packet['handoff']['principal_id'], self.bot.pk)
        last = packet['previous']['last_change']
        self.assertEqual(last['principal_id'], self.bot.pk)
        self.assertEqual(last['stated_reason'], 'Check date')
        change, = last['changes']
        self.assertEqual(self.worker.get(change['root_url']).status_code, 200)
        url = self.base + 'notes/' + change['root_id']
        command = dict(version=change['after_version'], body='Follow-up')
        sid = packet['assignment']['session_id']
        for session, expected in ((last['session_id'], 403), (sid, 200)):
            self.assertEqual(self.worker.patch(url, command, format='json',
                                               **self.headers('followup', session)).status_code, expected)
        updated = self.worker.get(packet['refresh_url']).json()
        self.assertEqual(updated['previous'], packet['previous'])
        self.assertEqual(updated['assignment']['last_change']['principal_id'], self.other.pk)
        self.assertEqual(updated['assignment']['last_change']['changes'][0]['after_version'], 4)
        self.assert_clock(6, [(2, 'open'), (5, 'closed'), (6, 'open')])

    def test_crash_and_noop_preserve_last_actual_change(self):
        committed = self.submit('edit_note', dict(version=2, body='Committed'), 'edit', note_id=self.nid)
        self.write('edit_note', dict(version=3, body='Committed'), note_id=self.nid)
        with patch('api.sessions.timezone.now', return_value=self.session.expires_at):
            expired = self.worker.get(self.refresh).json()['assignment']
            self.assertTrue(expired['deadline_passed'])
            self.assertEqual(expired['status'], 'open')
            self.assert_clock(2, [(2, 'open')])
            self.assertTrue(expire_session(self.pid, self.sid))
        packet = self.resume()
        self.assertIsNone(packet['handoff'])
        self.assertEqual(packet['previous']['status'], 'expired')
        self.assertEqual(packet['previous']['outcome'], 'unknown')
        last = packet['previous']['last_change']
        self.assertEqual(last['operation_id'], committed['operation_id'])
        self.assertNotIn('Committed', str(packet))
        self.assertEqual(self.worker.get(last['history_url']).json()['results'][1]['changes'][0]
                         ['detail']['after']['body'], 'Committed')
        self.assert_clock(4, [(2, 'open'), (3, 'expired'), (4, 'open')])

    def test_links_and_reasons_follow_present_permissions_and_masking(self):
        self.write('edit_note', dict(version=2, title='Draft', reason='Private rationale'), note_id=self.nid)
        delegated = self.client_for(issue_credential(self.other, sponsor=self.owner, project=self.project)[1])
        packet = self.resume()
        self.assertEqual(self.client.get(self.refresh).json(), briefing(self.actor, self.pid, self.sid))
        paths = [(self.refresh, 'assignment'), (packet['refresh_url'], 'previous')]
        for url, section in paths:
            self.assertEqual(delegated.get(url).json()[section]['last_change']['stated_reason'], 'Private rationale')
            for participant in (self.other, self.owner):
                with self.settings(NOTES_HISTORY_MASKED_PRINCIPALS={participant.pk}):
                    response = delegated.get(url)
                    self.assertIsNone(response.json()[section]['last_change'])
                    self.assertNotIn(b'Private rationale', response.content)
                    self.assertNotIn(self.nid.encode(), response.content)
        provision_team(self.project, 'read', [self.other.pk])
        self.team.members.remove(self.other)
        for url, section in paths:
            self.assertIsNone(delegated.get(url).json()[section]['last_change'])
        self.team.members.remove(self.owner)
        for url, _ in paths:
            self.assertEqual(delegated.get(url).status_code, 403)

    def test_many_effects_and_deleted_root(self):
        for version in range(2, 7):
            self.write('add_section', dict(version=version, body='x' * 30000), note_id=self.nid)
        self.write('delete_note', dict(version=7, reason='y' * 500), note_id=self.nid)
        page = self.client.get(self.refresh)
        self.assertLessEqual(len(page.content), 32768)
        last = page.data['assignment']['last_change']
        self.assertTrue(last['more_changes'])
        self.assertTrue(last['reason_truncated'])
        self.assertEqual(len(last['changes']), 3)
        self.assertTrue(all(row['root_url'] is None for row in last['changes']))
        self.assertEqual(len(self.client.get(last['history_url']).data['results'][0]['changes']), 7)

    def test_membership_links_follow_live_and_deleted_targets(self):
        self.write('membership', dict(version=2, mode='add', label_ids=[self.lid]), note_id=self.nid)
        last = self.worker.get(self.refresh).json()['assignment']['last_change']
        change, = last['changes']
        row = self.worker.get(last['history_url']).json()['results'][0]
        effect, = row['changes']
        for field, url, value in (('root_url', self.url, 'First'), ('object_url', self.label_url, 'Red')):
            target = change[field]
            self.assertEqual(target, url + '/detail')
            self.assertEqual(effect['detail'][field], target)
            self.assertContains(self.worker.get(target), value)
        self.write('delete_note', dict(version=3), note_id=self.nid)
        deleted = self.worker.get(self.refresh).json()['assignment']['last_change']
        removed, = [item for item in deleted['changes'] if item['kind'] == 'remove']
        self.assertIsNone(removed['root_url'])
        self.assertContains(self.worker.get(removed['object_url']), 'Red')
        self.write('delete_label', dict(version=1), label_id=self.lid)
        last = self.worker.get(self.refresh).json()['assignment']['last_change']
        self.assertIsNone(last['changes'][0]['object_url'])
        page = self.worker.get(last['history_url']).json()['results']
        self.assertEqual(page[0]['changes'][0]['detail']['before'], {'name': 'Red'})
        for field in ('root_url', 'object_url'):
            self.assertIsNone(page[2]['changes'][0]['detail'][field])
            self.assertEqual(self.worker.get(change[field]).status_code, 404)
        self.team.members.remove(self.other)
        for path in (self.refresh, last['history_url'], change['root_url'], change['object_url']):
            self.assertEqual(self.worker.get(path).status_code, 403)
