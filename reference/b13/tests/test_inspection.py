"""Exercise the installed inspector through the host, including direct bookmarks."""
import json
from datetime import timedelta
from itertools import product

from django.contrib.auth.models import Permission
from django.test import Client
from django.urls import reverse
from django.utils.html import escape
from rest_framework.test import APITestCase

from api.access import provision_team
from api.graph import write_node
from api.identity import issue_credential
from api.models import TeamGrant, WorkspaceDefault
from apps.notes.history import NOTE, SECTION, _text
from work_history.models import Operation

from .notes.fixtures import HistoryFixture


class InspectionTests(HistoryFixture, APITestCase):
    def setUp(self):
        super().setUp()
        org = self.project.organization
        WorkspaceDefault.objects.create(project=self.project, organization=org, goal_id='goal')
        self.scope = [org.key, self.pid]
        self.web = Client()
        self.web.force_login(self.owner)
        self.current = self.route('desk-note', self.nid)
        self.timeline = self.route('audit:object', 'notes', self.nid)
        self.session_url = self.route('audit:session', self.sid)
        self.api = self.base + 'history/notes/' + self.nid
        self.refresh = self.base + f'sessions/{self.sid}/briefing'

    def route(self, name, *args):
        return reverse(name, args=[*self.scope, *args])

    def get(self, url, **params):
        response = self.web.get(url, params)
        self.assertEqual(response.status_code, 200, response.content[:120])
        self.assertIn('no-store', response['Cache-Control'])
        self.assertContains(response, 'data-stamp=')
        return response.content.decode()

    def edit(self):
        row = self.submit('edit_section', dict(version=2, body='<script>Two</script>',
                          reason='Check <date>'), 'edit', note_id=self.nid, section_id=self.section)
        op = Operation.objects.get(pk=row['operation_id'])
        change = op.changes.get(object_id=self.section)
        return [self.route('audit:operation', op.pk), self.route('audit:change', op.pk, change.pk),
                self.route('desk-saved', op.pk, change.pk)]

    def test_routes_saved_versions_membership_pinned_goal_and_deletion(self):
        operation, change, saved = self.edit()
        member = self.submit('membership', dict(mode='add', version=3, label_ids=[self.lid]),
                             'link', note_id=self.nid)
        linked = Operation.objects.get(pk=member['operation_id'])
        self.write('rename_label', dict(version=1, name='Blue'), label_id=self.lid)
        write_node(self.owner, self.project, 'goal', value='Current goal text')
        graph = self.route('audit:project')
        goal = self.route('audit:goal') + '?goal=goal'
        before = self.counts()
        self.assertIn(self.timeline, self.get(self.current))
        section = self.route('audit:object', 'sections', self.section)
        self.assertIn(section, self.get(self.current))
        for url in (section, self.timeline, self.session_url):
            self.assertIn(operation, self.get(url))
        self.assertIn(change, self.get(operation))
        for url in (change, operation):
            html = self.get(url)
            for link in (saved, self.current, goal, self.session_url):
                self.assertIn(link, html)
        self.assertIn(goal, self.get(graph))
        self.assertIn(self.session_url, self.get(goal))
        for value in ('Original goal', 'Current goal text', 'Inspect item 3.', 'Check &lt;date&gt;'):
            self.assertIn(value, self.get(self.session_url))
        label = self.route('desk-label', self.lid)
        self.assertIn('Blue', self.get(label))
        self.assertIn(self.route('audit:object', 'labels', self.lid), self.get(label))
        old = self.get(self.route('desk-saved', linked.pk, linked.changes.get(object_id=self.lid).pk))
        self.assertIn('Saved label · v1 · Red', old)
        self.assertNotIn('Blue', old)
        self.assertIn('Blue', self.get(self.current))
        self.assertEqual(before, self.counts())
        self.write('delete_note', dict(version=4), note_id=self.nid)
        self.assertEqual(self.web.get(self.current).status_code, 404)
        self.assertIn('Deleted in this operation', self.get(self.timeline))
        self.assertIn('Current record unavailable', self.get(change))
        for url in (saved, change):
            html = self.get(url)
            self.assertIn('&lt;script&gt;Two&lt;/script&gt;', html)
            self.assertNotIn('<script>Two', html)
            self.assertIn('One', html)

    def test_login_grant_matrix_at_every_hop(self):
        detail = [self.timeline, *self.edit()]
        graph = [self.route('audit:project'), self.route('audit:goal') + '?goal=goal', self.session_url]
        reader = self.client_for(self.human_token)
        for url in [self.current, *graph, *detail]:
            self.assertEqual(Client().get(url).status_code, 302)
            self.assertEqual(self.web.post(url).status_code, 405)
            self.assertEqual(self.web.head(url).status_code, 403)
            self.assertEqual(self.web.get(url, HTTP_AUTHORIZATION='Bearer invalid').status_code, 404)
            self.assertEqual(self.web.get(url.replace(self.scope[0], 'elsewhere')).status_code, 404)
        for fragment in ('1', '0'):
            self.assertIn('data-binding=', self.get(self.timeline, fragment=fragment))
        for query in ('fragment=2', 'fragment=1&fragment=0', 'actor=-1', 'since=bogus'):
            self.assertEqual(self.web.get(self.timeline + '?' + query).status_code, 404)
        self.team.members.remove(self.owner)
        team = provision_team(self.project, 'read', [self.owner.pk])
        self.assertNotIn(self.timeline, self.get(self.current))
        self.assertIn('History unavailable', self.get(self.session_url))
        self.assertEqual(reader.get(self.api).status_code, 403)
        for url in detail:
            self.assertIn(self.web.get(url).status_code, (403, 404))
        grant = TeamGrant.objects.create(team=team, project=self.project, permission=Permission.objects.get(
            content_type__app_label='api', content_type__model='project', codename='view_history'))
        self.assertIn(self.timeline, self.get(self.current))
        self.assertNotIn('Edit note', self.get(self.current))
        self.assertEqual(reader.get(self.api).status_code, 200)
        for url in detail:
            self.get(url)
        with self.settings(NOTES_HISTORY_AUDITORS=False):
            self.assertNotIn(self.timeline, self.get(self.current))
            self.assertEqual(reader.get(self.api).status_code, 403)
        grant.delete()
        self.assertNotIn('Check &lt;date&gt;', self.get(self.session_url))
        for url in detail:
            self.assertIn(self.web.get(url).status_code, (403, 404))
        grant.pk = None
        grant.save()
        team.teamgrant_set.filter(permission__codename='view_project').delete()
        for url in [self.current, *graph, *detail]:
            self.assertIn(self.web.get(url).status_code, (403, 404))
        for url in (self.api, self.refresh):
            self.assertEqual(reader.get(url).status_code, 403)

    def test_partial_hidden_unchanged_and_all_hidden_including_cursors(self):
        self.write('edit_note', dict(version=2, body='Private text'), note_id=self.nid)
        noop = self.submit('edit_note', dict(version=3, body='Private text'), 'noop', note_id=self.nid)
        op = self.submit('delete_note', dict(version=3, reason='Deleted One and Private text'),
                         'delete', note_id=self.nid)
        operation = Operation.objects.get(pk=op['operation_id'])
        root = operation.changes.get(object_id=self.nid)
        sibling = operation.changes.get(object_id=self.section)
        url = self.route('audit:operation', operation.pk)
        change = self.route('audit:change', operation.pk, root.pk)
        saved = self.route('desk-saved', operation.pk, root.pk)
        self.assertIn('Private text', self.get(saved))
        self.assertEqual(self.lookup('edit_note', 'noop').status_code, 200)
        policy = {(u.pk, self.pid): {(SECTION, self.section)} for u in (self.owner, self.bot)}
        with self.settings(NOTES_HISTORY_HIDDEN=policy):
            for path in (url, change, self.session_url, self.timeline):
                html = self.get(path)
                self.assertIn('Comparison unavailable', html)
                for hidden in (self.section, 'Private text', 'Deleted One', saved):
                    self.assertNotIn(hidden, html)
            self.assertEqual(self.web.get(saved).status_code, 404)
            self.assertEqual(self.web.get(self.route('audit:change', operation.pk, sibling.pk)).status_code, 404)
            self.assertEqual(self.web.get(url, {'after': sibling.pk}).status_code, 404)
            self.assertEqual(self.lookup('edit_note', 'noop').status_code, 403)
            self.assertEqual(self.lookup('delete_note', 'delete').status_code, 403)
            page = self.client.get(self.api).json()
            self.assertNotIn('Private text', str(page))
            self.assertNotIn(self.section, str(page))
            self.assertEqual(len(page['results'][0]['changes']), 1)
            self.assertIsNone(self.client.get(self.refresh).json()['assignment']['last_change'])
        policy = {(u.pk, self.pid): {(NOTE, self.nid)} for u in (self.owner, self.bot)}
        with self.settings(NOTES_HISTORY_HIDDEN=policy):
            self.assertIn('0 on this page', self.get(self.timeline))
            self.assertEqual(self.client.get(self.api).json()['results'], [])
            for pk in (noop['operation_id'], operation.pk):
                self.assertEqual(self.web.get(self.route('audit:operation', pk)).status_code, 404)
                self.assertEqual(self.web.get(self.session_url, {'before': pk}).status_code, 404)
                self.assertEqual(self.client.get(self.base + f'sessions/{self.sid}/history',
                                                 {'before_id': pk}).status_code, 400)
            self.assertNotIn(self.nid, str(self.client.get(self.refresh).json()))

    def test_masking_and_revocation_on_either_side_of_delegation(self):
        paths = self.edit()
        delegated = self.client_for(issue_credential(self.bot, sponsor=self.owner, project=self.project)[1])
        for user in (self.bot, self.owner):
            with self.settings(NOTES_HISTORY_MASKED_PRINCIPALS={user.pk}):
                data = delegated.get(self.api).json()
                self.assertTrue(data['masked'])
                self.assertNotIn('Check <date>', str(data))
                self.assertIsNone(delegated.get(self.refresh).json()['assignment']['last_change'])
                if user == self.owner:
                    for path in (*paths[:-1], self.timeline, self.session_url):
                        html = self.get(path)
                        self.assertIn('Restricted', html)
                        self.assertNotIn('Check &lt;date&gt;', html)
                        self.assertNotIn('Earlier version', html)
                    self.assertEqual(self.web.get(paths[-1]).status_code, 404)
                    self.assertIn('Two', self.get(self.current))
            self.team.members.remove(user)
            for url in (self.api, self.refresh, self.url):
                self.assertEqual(delegated.get(url).status_code, 403)
            self.team.members.add(user)
            self.assertIn('Check <date>', delegated.get(self.api).json()['results'][0]['reason'])

    def test_reason_matrix_and_filtered_pages(self):
        missing = 'No reason recorded.'
        whitespace = ' \t\n\r\v\f\x1c\x1d\x1e\x1f\x85\xa0\u1680' + ''.join(
            chr(i) for i in range(0x2000, 0x200b)
        ) + '\u2028\u2029\u202f\u205f\u3000'
        cases = [
            (None, missing), ('', missing), ('   ', missing), (whitespace, missing),
            (' ' * 500, missing), ('0', '0'), ('\tLeft', 'Left'), ('Right\n', 'Right'),
            ('\xa0A  B\nC\u3000', 'A  B\nC'), (' <b>& ', '&lt;b&gt;&amp;'),
            ('x' * 500, 'x' * 500),
        ]
        expected, originals = {}, {}
        for source in ('django', 'rest'):
            for raw, display in cases:
                version = len(expected) + 2
                command = dict(version=version, body=f'Revision {version}')
                if raw is not None:
                    command['reason'] = raw
                if source == 'django':
                    pk = self.submit('edit_note', command, str(version), note_id=self.nid)['operation_id']
                else:
                    result = self.client.patch(self.url, command, format='json', **self.headers(str(version)))
                    self.assertEqual(result.status_code, 200)
                    pk = int(result['Operation-Id'])
                expected[pk] = display
                originals[pk] = raw or ''
        ids = list(reversed(expected))
        day = Operation.objects.get(pk=ids[-1]).at.date()
        filters = dict(actor=self.bot.pk, action='notes.edit_note', since=day.isoformat(),
                       until=(day + timedelta(days=2)).isoformat())
        before = self.counts()
        for path in (self.timeline, self.session_url):
            for offset in (0, 10, 20):
                cursor = {'before': ids[offset - 1]} if offset else {}
                html = self.get(path, **filters, **cursor)
                rows = html.split('<tbody>')[-1].split('</tbody>')[0].split('<tr>')[1:]
                self.assertEqual(len(rows), min(10, 22 - offset))
                for pk, row in zip(ids[offset:], rows):
                    with self.subTest(path=path, pk=pk):
                        self.assertIn(f'Operation #{pk}<', row)
                        reason = row.split('<strong>Stated reason</strong>')[1].split('class="text">')[1]
                        self.assertEqual(reason.split('</p>')[0], expected[pk])
                if offset < 20:
                    self.assertIn(f'before={ids[offset+9]}', html)
                    self.assertIn('Older entries', html)
            for excluded in ({'actor': self.owner.pk}, {'until': day.isoformat()}, {'action': 'notes.delete_note'}):
                self.assertIn('0 on this page', self.get(path, **excluded))
        self.assertEqual(before, self.counts())
        self.assertEqual(dict(Operation.objects.filter(pk__in=ids).values_list('id', 'reason')), originals)
        api = self.client.get(self.api, {'limit': 30}).json()
        self.assertEqual({r['operation_id']: r['reason'] for r in api['results'] if r['operation_id'] in ids},
                         originals)

    def test_child_continuation_and_revoked_bookmarks(self):
        for version in range(2, 12):
            self.write('add_section', dict(version=version, body=f'Line {version}'), note_id=self.nid)
        result = self.submit('delete_note', dict(version=12, reason='Includes Line 11'),
                             'many', note_id=self.nid)
        op = Operation.objects.get(pk=result['operation_id'])
        changes = list(op.changes.order_by('pk'))
        cursor = changes[9]
        url = self.route('audit:operation', op.pk)
        first = self.get(url)
        self.assertIn(f'?after={cursor.pk}', first)
        self.assertIn('View more changes', self.get(self.session_url))
        self.assertIn('Includes Line 11', self.get(self.route('audit:object', 'sections', self.section)))
        second = self.get(url, after=cursor.pk)
        self.assertNotIn('Next changes', second)
        for i, row in enumerate(changes):
            self.assertIn(f'Change #{row.pk}<', first if i < 10 else second)
            self.assertNotIn(f'Change #{row.pk}<', second if i < 10 else first)
        with self.settings(NOTES_HISTORY_HIDDEN={(self.owner.pk, self.pid): {
                (cursor.object_model, str(cursor.object_id))}}):
            self.assertEqual(self.web.get(url, {'after': cursor.pk}).status_code, 404)
            self.assertNotIn('Includes Line 11', self.get(url))
        wrong = Operation.objects.exclude(pk=op.pk).first()
        for name in ('desk-saved', 'audit:change'):
            self.assertEqual(self.web.get(self.route(name, wrong.pk, cursor.pk)).status_code, 404)
        self.assertEqual(self.web.get(self.route('desk-saved', 2**63, cursor.pk)).status_code, 404)

    def test_one_hidden_root_keeps_unrelated_creations(self):
        new = self.write('create_note', dict(title='Another'))
        with self.settings(NOTES_HISTORY_HIDDEN={(self.bot.pk, self.pid): {(NOTE, self.nid)}}):
            result = self.client.get(self.base + f'sessions/{self.sid}/history').json()['results']
            self.assertEqual({row['changes'][0]['root_id'] for row in result}, {new['id'], self.lid})

    def test_inspection_does_not_persist_reads_or_advance_clocks(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        paths = [self.route('audit:project'), self.session_url, self.timeline, *self.edit()]
        with CaptureQueriesContext(connection) as queries:
            for path in paths:
                self.get(path)
        writes = [q['sql'][:80] for q in queries if q['sql'].split()[0].upper()
                  in {'INSERT', 'UPDATE', 'DELETE', 'REPLACE'}]
        self.assertEqual(writes, [])
        self.assert_clock(2, [(2, 'open')])

    def test_every_embedded_screen_allows_same_origin_logout(self):
        # With no-referrer, Chromium sends Origin: null for the account POST.
        # Assert the response policy for full and fragment bookmarks alike.
        paths = [reverse('audit:projects', args=self.scope[:1]), self.route('audit:project'),
                 self.route('audit:goal') + '?goal=goal', self.session_url, self.timeline, *self.edit()]
        for path in paths:
            for params in ({}, {'fragment': 0}, {'fragment': 1}):
                with self.subTest(path=path, params=params):
                    joiner = '&' if '?' in path else '?'
                    suffix = joiner + 'fragment=' + str(params['fragment']) if params else ''
                    response = self.web.get(path + suffix)
                    self.assertContains(response, 'action="/logout/"')
                    self.assertEqual(response['Referrer-Policy'], 'same-origin')

    def test_field_boundaries_survive_moving_text_between_title_and_body(self):
        note = self.write('create_note', dict(title='Plan\nA', body='B'))
        result = self.submit('edit_note', dict(version=1, title='Plan', body='A\nB'),
                             'move', note_id=note['id'])
        op = Operation.objects.get(pk=result['operation_id'])
        event = op.changes.get()
        for path in (self.route('audit:change', op.pk, event.pk),
                     self.route('audit:operation', op.pk), self.session_url,
                     self.route('audit:object', 'notes', note['id'])):
            with self.subTest(path=path):
                html = self.get(path).split(f'Change #{event.pk}<', 1)[1]
                sides = [html.split(f'<strong>{side}</strong>\n', 1)[1].split('</p>', 1)[0]
                         for side in ('Before', 'After')]
                self.assertNotEqual(*sides)
        self.assertEqual(self.client.get(self.base + 'history/notes/' + note['id']).json()
                         ['results'][0]['changes'][0]['detail']['before'],
                         dict(title='Plan\nA', body='B'))

    def test_identical_label_swap_keeps_typed_ids_in_saved_bookmarks(self):
        a, b = [self.write('create_label', dict(name='Dates'))['id'] for _ in range(2)]
        self.write('membership', dict(version=2, mode='add', label_ids=[a]), note_id=self.nid)
        result = self.submit('membership', dict(version=3, mode='set', label_ids=[b]),
                             'swap', note_id=self.nid)
        op = Operation.objects.get(pk=result['operation_id'])
        urls = [self.route('desk-saved', op.pk, event.pk) for event in op.changes.all()]
        self.assertEqual(len(urls), 2)
        for stage in ('live', 'renamed', 'deleted'):
            if stage == 'renamed':
                for pk in (a, b):
                    self.write('rename_label', dict(version=1, name='Later'), label_id=pk)
            if stage == 'deleted':
                self.write('delete_note', dict(version=4), note_id=self.nid)
                for pk in (a, b):
                    self.write('delete_label', dict(version=2), label_id=pk)
            for path in urls:
                with self.subTest(stage=stage, path=path):
                    html = self.get(path)
                    self.assertNotIn('Later', html)
                    before, after = html.split('<h2>After</h2>')
                    for panel, selected, excluded in ((before, a, b), (after, b, a)):
                        self.assertIn('Saved label · v1 · Dates', panel)
                        self.assertIn('notes.label · ' + selected, panel)
                        self.assertNotIn(excluded, panel)

    def test_current_record_requires_live_bound_goal(self):
        self.write('membership', dict(version=2, mode='add', label_ids=[self.lid]), note_id=self.nid)
        label = self.route('desk-label', self.lid)
        for stage in ('live', 'deleted', 'restored'):
            if stage == 'deleted':
                write_node(self.owner, self.project, 'goal', deleted=True)
            elif stage == 'restored':
                write_node(self.owner, self.project, 'goal', value='Restored goal')
            live = stage != 'deleted'
            for url in (label, self.current):
                self.assertEqual(self.web.get(url).status_code, 200 if live else 404)
            session = self.get(self.session_url)
            self.assertIn('Original goal', session)
            self.assertIn('Inspect item 3.', session)
            self.assertEqual(session.count('Current record unavailable'), 0 if live else 4)
            for resource, pk, expected in (('notes', self.nid, 3), ('sections', self.section, 1),
                                           ('labels', self.lid, 2)):
                timeline = self.get(self.route('audit:object', resource, pk))
                self.assertEqual(timeline.count('Current record unavailable'), 0 if live else expected)
            # The existing bearer destinations use project scope, independent
            # of the browser's configured workspace default.
            for url in (self.url, self.label_url):
                self.assertEqual(self.client.get(url).status_code, 200)
            for op in Operation.objects.all():
                event = op.changes.get()
                current = label if op.action == 'notes.create_label' else self.current
                saved = self.route('desk-saved', op.pk, event.pk)
                change = self.route('audit:change', op.pk, event.pk)
                self.get(saved)
                html = self.get(change)
                self.assertIn(saved, html)
                with self.subTest(stage=stage, action=op.action):
                    self.assertEqual(current in html, live)
                    self.assertEqual('Current record unavailable' in html, not live)
        # Neither an absent default nor a different (missing) goal may be
        # replaced by the original goal of the operation's session.
        binding = WorkspaceDefault.objects.get(project=self.project)
        binding.goal_id = 'missing'
        binding.save()
        self.assertEqual(self.get(self.session_url).count('Current record unavailable'), 4)
        binding.delete()
        self.assertEqual(self.get(self.session_url).count('Current record unavailable'), 4)
        for url in (label, self.current):
            self.assertEqual(self.web.get(url).status_code, 404)

    def test_quoted_comparisons_preserve_each_field_without_separator_collisions(self):
        samples = [' ', '  ', '\t', '\r', '\n', '\r\n', '\n\n', '\xa0', '\u2028', '\u3000',
                   '😄', '<b>&', '"', '\\n', '\nBody "B"', '\nTitle ', 'x' * 200]
        # Round-trip rather than matching one choice of escaped punctuation.
        for title, body in product(samples, ['', *samples]):
            values = [dict(title='A' + title[:199], body=body), dict(body=body)]
            for row in values:
                decoded = {}
                for line in _text(row).split('\n'):
                    name, raw = line.split(' ', 1)
                    decoded[name.lower()] = json.loads(raw)
                self.assertEqual(decoded, row)
        for token, version in product(samples, [None, 1, 2]):
            row = dict(name='Dates' + token[:115])
            if version:
                row['version'] = version
            self.assertEqual(_text(row).split('\n')[0], 'Name ' + json.dumps(row['name'], ensure_ascii=False))
        self.assertIsNone(_text(None))

    def test_full_escaped_fields_survive_excerpt_limits_and_deletion(self):
        title = '  A\t<B>  \r\nC  '
        name = '  Dates\r<em>  & "quoted"\t '
        body = '\n' + 'x' * 4096 + '\r\n</code><script>tail</script> '
        label = self.submit('rename_label', dict(version=1, name=name), 'rename', label_id=self.lid)
        self.write('edit_section', dict(version=2, body=title), note_id=self.nid, section_id=self.section)
        edit = self.submit('edit_note', dict(title=title, version=3, body=body, label_ids=[self.lid]),
                           'both', note_id=self.nid)
        op = Operation.objects.get(pk=edit['operation_id'])
        event = op.changes.get(object_id=self.nid)
        bookmark = self.route('desk-saved', op.pk, event.pk)
        renamed = Operation.objects.get(pk=label['operation_id'])
        label_bookmark = self.route('desk-saved', renamed.pk, renamed.changes.get().pk)
        original = op.revision.after
        self.assertEqual((original['title'], original['body'], original['labels'][0]['name']), (title, body, name))
        for path in (self.route('audit:operation', op.pk), self.route('audit:change', op.pk, event.pk)):
            html = self.get(path)
            self.assertIn(bookmark, html)
            self.assertIn('…', html)
            self.assertNotIn('tail&lt;/script&gt;', html)
        for deleted in (False, True):
            if deleted:
                self.write('delete_note', dict(version=4), note_id=self.nid)
                self.write('delete_label', dict(version=2), label_id=self.lid)
            for url, fields in ((bookmark, [title, body, name]), (label_bookmark, [name])):
                page = self.get(url)
                for value in fields:
                    self.assertIn(escape(value), page)
                    self.assertIn(escape(json.dumps(value, ensure_ascii=False)), page)
                self.assertNotIn('<script>tail', page)
                self.assertNotIn('<em>', page)
                self.assertIn('notes.label · ' + self.lid, page)
        self.assertEqual(Operation.objects.get(pk=op.pk).revision.after, original)
        self.assertEqual(self.lookup('edit_note', 'both').json()['result'], original)
