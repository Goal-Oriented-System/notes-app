from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

from django.db import connection, connections, transaction
from django.test import TransactionTestCase, override_settings, skipUnlessDBFeature
from rest_framework.test import APIClient, APITestCase

from api.access import AccessDenied, provision_team
from api.graph import create_project, write_node
from api.identity import authenticate_bearer, issue_credential
from api.sessions import SessionError, close_session, open_session
from api.users import get_api_user

from apps.notes.models import Label, Note, NoteLabel
from apps.notes.services import COMMANDS, NoteError, read

from .fixtures import NotesFixture, write_result


@override_settings(GOS_TOKEN='legacy', SECURE_SSL_REDIRECT=False)
class NotesTests(NotesFixture, APITestCase):
    def test_all_commands_require_the_session_owner_and_current_access(self):
        self.assertEqual({row[2] for row in self.cases()}, set(COMMANDS))
        wrong = self.client_for(self.human_token)
        for method, url, action, targets, data in self.cases():
            with self.subTest(action=action, method=method, data=data):
                self.assertEqual(getattr(self.client, method)(url, data, format='json').status_code, 400)
                self.assertEqual(getattr(wrong, method)(
                    url, data, format='json', HTTP_X_WORK_SESSION=str(self.sid),
                ).status_code, 403)
                with self.assertRaises(NoteError):
                    write_result(self.actor, self.pid, None, action, data, **targets)
                with self.assertRaises(AccessDenied):
                    write_result(self.human, self.pid, self.sid, action, data, **targets)
        self.assertEqual(read(self.actor, self.pid, 'notes', self.nid), self.note)
        self.assertEqual(Note.objects.count(), 1)
        self.assertEqual(Label.objects.count(), 1)
        self.assert_clock(2, [(2, 'open')])

    def test_unsupported_verbs_and_identity_overrides(self):
        allowed = {}
        for method, url, *_ in self.cases():
            allowed.setdefault(url, set()).add(method)
        for path in (self.url, self.label_url):
            allowed[path + '/detail'] = set()
        for url, methods in allowed.items():
            for verb in {'post', 'put', 'patch', 'delete'} - methods:
                with self.subTest(verb=verb, url=url):
                    response = getattr(self.client, verb)(
                        url, {'title': 'New'}, format='json', HTTP_X_WORK_SESSION=str(self.sid),
                    )
                    self.assertEqual(response.status_code, 405)
        for field in ('project_id', 'note_id', 'actor', 'session_id', 'sponsor_id', '_method', 'sections'):
            response = self.client.patch(
                self.url, {'version': 2, 'body': 'edit', field: 'override'},
                format='json', HTTP_X_WORK_SESSION=str(self.sid),
            )
            self.assertEqual(response.status_code, 400)
        for value in ('', '0', '-1', '1,2', '1.0', str(2**63)):
            response = self.client.post(self.base + 'notes', {'title': 'New'}, format='json',
                                        HTTP_X_WORK_SESSION=value)
            self.assertEqual(response.status_code, 400)
        self.assertEqual(read(self.actor, self.pid, 'notes', self.nid), self.note)

    def test_human_opens_without_session_then_uses_same_endpoints_as_bot(self):
        human = self.client_for(self.human_token)
        new = human.post(self.base + 'sessions', dict(self.payload, based_on_rev=2),
                         HTTP_IDEMPOTENCY_KEY='human', format='json')
        self.assertEqual(new.status_code, 201)
        for client, sid in ((human, new.data['id']), (self.client, self.sid)):
            headers = dict(HTTP_X_WORK_SESSION=str(sid), format='json')
            created = client.post(self.base + 'labels', {'name': '<Blue>'}, **headers)
            self.assertEqual(created.status_code, 201)
            lid = created.data['id']
            label = self.base + 'labels/' + lid
            self.assertIn(created.json(), client.get(self.base + 'labels').json())
            self.assertEqual(client.get(label).json(), created.json())
            created = client.post(self.base + 'notes', {
                'title': '<Test>', 'body': '<script>bad()</script>', 'label_ids': [lid],
            }, **headers)
            self.assertEqual(created.status_code, 201)
            url = self.base + 'notes/' + created.data['id']
            self.assertEqual(client.get(url).json(), created.json())
            self.assertEqual(len(client.get(self.base + 'notes').json()), 2)
            section = client.post(url + '/sections', {'version': 1, 'body': '<One>'}, **headers)
            self.assertEqual(section.status_code, 201)
            child = url + '/sections/' + section.data['sections'][0]['id']
            page = client.get(url + '/detail', HTTP_ACCEPT='text/html')
            self.assertTrue(page['Content-Type'].startswith('text/html'))
            self.assertEqual(page['Cache-Control'], 'private, no-store')
            for value in ('&lt;Test&gt;', '&lt;script&gt;', '&lt;One&gt;', '&lt;Blue&gt;'):
                self.assertContains(page, value)
            self.assertNotContains(page, '<script>')
            self.assertContains(page, f'href="{label}/detail"')
            label_page = client.get(label + '/detail')
            self.assertContains(label_page, '&lt;Blue&gt;')
            for resource, detail in (('note', page), ('label', label_page)):
                with self.subTest(resource=resource, session=sid):
                    self.assertContains(detail, '<title>Notes · BeeDesk</title>', count=1)
            for version, method in enumerate(('put', 'patch'), 2):
                updated = getattr(client, method)(child, {'version': version, 'body': method}, **headers)
                self.assertEqual(updated.data['version'], version + 1)
                renamed = getattr(client, method)(label, {'version': version - 1, 'name': method}, **headers)
                self.assertEqual(renamed.data['version'], version)
                self.assertEqual(client.get(url).data['version'], version + 1)
            self.assertEqual(client.delete(label, {'version': 3}, **headers).status_code, 409)
            self.assertEqual(client.delete(child, {'version': 4}, **headers).data['sections'], [])
            self.assertEqual(client.patch(url, {'version': 5, 'body': 'Edited'}, **headers).data['version'], 6)
            replaced = client.put(url, {
                'version': 6, 'title': 'Replacement', 'body': '', 'label_ids': [lid],
            }, **headers)
            self.assertEqual(replaced.data['version'], 7)
            self.assertEqual(client.delete(url, {'version': 7}, **headers).status_code, 204)
            self.assertEqual(client.delete(label, {'version': 3}, **headers).status_code, 204)
            for path in (url, label, url + '/detail', label + '/detail'):
                self.assertEqual(client.get(path).status_code, 404)
        self.assert_clock(3, [(2, 'open'), (3, 'open')])

    def test_combined_change_membership_and_noops(self):
        note = self.write('edit_note', {
            'version': 2, 'title': 'Edited', 'label_ids': [self.lid],
        }, note_id=self.nid)
        self.assertEqual(note['version'], 3)
        self.assertEqual(note['labels'], [self.label])
        for mode, version, expected in [
            ('add', 3, 3), ('remove', 3, 4), ('remove', 4, 4),
            ('set', 4, 5), ('set', 5, 5), ('clear', 5, 6), ('clear', 6, 6), ('add', 6, 7),
        ]:
            data = dict(version=version, mode=mode)
            if mode != 'clear':
                data['label_ids'] = [self.lid]
            result = self.client.post(self.url + '/labels', data, format='json',
                                      HTTP_X_WORK_SESSION=str(self.sid))
            self.assertEqual(result.data['version'], expected)
            self.assertEqual(result.data['labels'], [] if mode in ('clear', 'remove') else [self.label])
        self.assertEqual(self.write('edit_section', {'version': 7, 'body': 'One'},
                                    note_id=self.nid, section_id=self.section)['version'], 7)
        self.assertEqual(self.write('rename_label', {'version': 1, 'name': 'Red'}, label_id=self.lid), self.label)
        self.assert_clock(2, [(2, 'open')])

    def test_invalid_and_stale_versions_on_every_existing_root_action(self):
        for method, url, action, targets, data in self.cases():
            if 'version' not in data:
                continue
            for version, expected in [(None, 400), (0, 400), (True, 400), ('1', 400), (99, 409)]:
                payload = dict(data, version=version)
                if version is None:
                    del payload['version']
                with self.subTest(action=action, method=method, version=version):
                    with self.assertRaises(NoteError) as error:
                        self.write(action, payload, **targets)
                    self.assertEqual(error.exception.status, expected)
                    response = getattr(self.client, method)(url, payload, format='json',
                                                            HTTP_X_WORK_SESSION=str(self.sid))
                    self.assertEqual(response.status_code, expected)
        self.assertEqual(read(self.actor, self.pid, 'notes', self.nid), self.note)
        self.assertEqual(read(self.actor, self.pid, 'labels', self.lid), self.label)

    def test_scope_applies_to_roots_memberships_sections_and_sessions(self):
        other = create_project(owner=self.owner, slug='two', title='Two')
        other.teamgrant_set.first().team.members.add(self.bot)
        write_node(self.owner, other, 'goal', value='Two')
        remote, _ = open_session(self.actor, other.pk, 'test', **self.payload)
        other_label = write_result(self.actor, other.pk, remote.pk, 'create_label', {'name': 'Red'})['id']
        other_note = write_result(self.actor, other.pk, remote.pk, 'create_note', {'title': 'First'})['id']
        other_section = write_result(self.actor, other.pk, remote.pk, 'add_section',
                              {'version': 1, 'body': 'Two'}, note_id=other_note)['sections'][0]['id']
        headers = dict(HTTP_X_WORK_SESSION=str(self.sid), format='json')
        for path in ('notes/' + other_note, 'labels/' + other_label):
            for suffix in ('', '/detail'):
                self.assertEqual(self.client.get(self.base + path + suffix).status_code, 404)
        self.assertEqual(self.client.get(self.base + 'labels').json(), [self.label])
        self.assertEqual([row['id'] for row in self.client.get(self.base + 'notes').json()], [self.nid])
        for method, url, action, targets, data in self.cases():
            with self.subTest(action=action, data=data):
                with self.assertRaises(SessionError):
                    write_result(self.actor, self.pid, remote.pk, action, data, **targets)
                if not targets:
                    continue
                wrong = {name: {'note_id': other_note, 'label_id': other_label,
                                'section_id': other_section}[name] for name in targets}
                with self.assertRaisesRegex(NoteError, 'not_found'):
                    self.write(action, data, **wrong)
                remote_url = url.replace(self.nid, other_note).replace(self.lid, other_label)
                self.assertEqual(getattr(self.client, method)(remote_url, data, **headers).status_code, 404)
        for mode in ('add', 'remove', 'set'):
            self.assertEqual(self.client.post(self.url + '/labels', {
                'version': 2, 'mode': mode, 'label_ids': [self.lid, other_label],
            }, **headers).status_code, 404)
        with self.assertRaisesRegex(NoteError, 'not_found'):
            self.write('create_note', {'title': 'Bad', 'label_ids': [other_label]})
        with self.assertRaisesRegex(NoteError, 'not_found'):
            self.write('edit_note', {'version': 2, 'label_ids': [other_label]}, note_id=self.nid)
        same_project = self.write('create_note', {'title': 'Another'})['id']
        for nid, version, section in [(same_project, 1, self.section), (self.nid, 2, other_section)]:
            for method in ('put', 'patch', 'delete'):
                payload = {'version': version}
                if method != 'delete':
                    payload['body'] = 'Bad'
                path = self.base + 'notes/' + nid + '/sections/' + section
                self.assertEqual(getattr(self.client, method)(path, payload, **headers).status_code, 404)
        self.assertEqual(self.client.patch(self.section_url, {
            'version': 2, 'note_id': same_project, 'body': 'move',
        }, **headers).status_code, 400)
        self.assertEqual(read(self.actor, self.pid, 'notes', self.nid), self.note)
        self.assertEqual(Note.objects.count(), 3)
        self.assert_clock(2, [(2, 'open')])

    def test_revoked_readonly_shared_and_inactive_sessions(self):
        headers = dict(HTTP_X_WORK_SESSION=str(self.sid), format='json')
        self.project.organization.membership_set.create(user=get_api_user())
        self.team.members.add(get_api_user())
        shared = APIClient()
        shared.credentials(HTTP_X_GOS_TOKEN='legacy')
        self.team.members.remove(self.bot)
        pages = [self.url + '/detail', self.label_url + '/detail']
        for client in (shared, APIClient(), self.client):
            for path in [self.url, self.label_url, self.base + 'notes', self.base + 'labels', *pages]:
                self.assertEqual(client.get(path).status_code, 403)
            self.assertEqual(client.post(self.base + 'notes', {'title': 'Bad'}, **headers).status_code, 403)
        provision_team(self.project, 'read', [self.bot.pk])
        for path in pages:
            self.assertEqual(self.client.get(path).status_code, 200)
        self.assertEqual(self.client.post(self.base + 'notes', {'title': 'Bad'}, **headers).status_code, 403)
        with self.assertRaises(AccessDenied):
            self.write('edit_note', {'version': 2, 'title': 'Bad'}, note_id=self.nid)
        self.team.members.add(self.bot)
        with patch('api.sessions.timezone.now', return_value=self.session.expires_at):
            self.assertEqual(self.client.post(self.base + 'notes', {'title': 'Bad'}, **headers).status_code, 409)
        close_session(self.actor, self.pid, self.sid)
        for method, url, action, targets, data in self.cases():
            with self.subTest(action=action):
                with self.assertRaisesRegex(SessionError, 'session_inactive'):
                    self.write(action, data, **targets)
                self.assertEqual(getattr(self.client, method)(url, data, **headers).status_code, 409)
        self.assert_clock(3, [(2, 'open'), (3, 'closed')])

    def test_sponsor_rechecked_on_service_and_http(self):
        token = issue_credential(self.bot, project=self.project, sponsor=self.owner)[1]
        actor = authenticate_bearer(token)
        session, _ = open_session(actor, self.pid, 'delegated', **dict(self.payload, based_on_rev=2))
        data = {'version': 2, 'body': 'New'}
        with self.assertRaises(AccessDenied):
            write_result(actor, self.pid, self.sid, 'edit_note', data, note_id=self.nid)
        self.team.members.remove(self.owner)
        with self.assertRaises(AccessDenied):
            write_result(actor, self.pid, session.pk, 'edit_note', data, note_id=self.nid)
        response = self.client_for(token).patch(self.url, data, format='json', HTTP_X_WORK_SESSION=str(session.pk))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(read(self.actor, self.pid, 'notes', self.nid), self.note)

    def test_rollback_and_no_orm_shortcut_after_success_or_failure(self):
        with patch.object(Note, 'save', side_effect=RuntimeError('fail after links')), self.assertRaises(RuntimeError):
            self.write('edit_note', dict(version=2, label_ids=[self.lid]), note_id=self.nid)
        self.assertFalse(NoteLabel.objects.exists())
        row = Note.objects.get(pk=self.nid)
        label = Label.objects.get(pk=self.lid)
        other = Note.objects.get(pk=self.write('create_note', {'title': 'Second'})['id'])
        section = row.sections.get()
        second_project = create_project(owner=self.owner, slug='other', title='Two')
        for mutate in (
            lambda: Note.objects.create(project=self.project, title='Bad'),
            lambda: Note.objects.update(title='Bad'),
            lambda: Note.objects.bulk_create([Note(project=self.project, title='Bad')]),
            lambda: Note.objects.bulk_update([row], ['title']),
            lambda: Note.objects.all().delete(),
            lambda: row.save(), lambda: row.delete(), lambda: row.labels.add(label),
            lambda: label.notes.add(row), lambda: row.labels.set([label]),
            lambda: label.notes.set([row]), lambda: other.sections.add(section),
            lambda: other.sections.set([section]), lambda: other.sections.add(section, bulk=False),
            lambda: second_project.note_set.add(row), lambda: second_project.label_set.add(label),
            lambda: second_project.note_set.set([row]), lambda: second_project.label_set.set([label]),
        ):
            with self.subTest(line=mutate.__code__.co_firstlineno), self.assertRaises(RuntimeError), transaction.atomic():
                mutate()
            # Reverse managers may update the Python object before attempting SQL.
            row.refresh_from_db()
            section.refresh_from_db()
            label.refresh_from_db()
        self.assertEqual(read(self.actor, self.pid, 'notes', self.nid), self.note)
        self.assert_clock(2, [(2, 'open')])

    def test_existing_memberships_cannot_be_removed_outside_the_service(self):
        self.write('membership', dict(version=2, mode='add', label_ids=[self.lid]), note_id=self.nid)
        note = Note.objects.get(pk=self.nid)
        label = Label.objects.get(pk=self.lid)
        for manager, target in ((note.labels, label), (label.notes, note)):
            for operation, args in (('clear', ()), ('remove', (target,)), ('set', ([],))):
                with self.subTest(operation=operation, root=target.pk), self.assertRaises(RuntimeError), transaction.atomic():
                    getattr(manager, operation)(*args)
        self.assertEqual(read(self.actor, self.pid, 'notes', self.nid)['labels'], [self.label])

    def test_invalid_membership_commands_and_cross_action_payloads(self):
        for payload in (
            {'mode': 'add'}, {'mode': 'remove'}, {'mode': 'replace'}, {'mode': 'set'},
            {'mode': 'clear', 'label_ids': []}, {'mode': 'set', 'label_ids': 'bad'},
            {'mode': 'add', 'label_ids': [True]}, {'mode': 'set', 'label_ids': [self.lid, self.lid]},
        ):
            with self.subTest(payload=payload), self.assertRaises(NoteError):
                self.write('membership', dict(payload, version=2), note_id=self.nid)
        with self.assertRaises(NoteError):
            self.write('create_note', {'title': 'bad'}, label_id=self.lid)
        with self.assertRaises(NoteError):
            self.write('unknown', {})
        self.assertEqual(read(self.actor, self.pid, 'notes', self.nid), self.note)


@skipUnlessDBFeature('has_select_for_update')
@override_settings(SECURE_SSL_REDIRECT=False)
class WriterTests(NotesFixture, TransactionTestCase):
    def setUp(self):
        super().setUp()
        second, _ = open_session(self.human, self.pid, 'human', **dict(self.payload, based_on_rev=2))
        self.headers = dict(HTTP_X_WORK_SESSION=str(second.pk), format='json')
        self.human_client = self.client_for(self.human_token)

    def race(self, first, second, model=Note):
        """Keep a service transaction open until a distinct REST session requests its row."""
        attempted = Event()

        def observe(execute, sql, params, many, context):
            if model._meta.db_table in sql and 'FOR UPDATE' in sql.upper():
                attempted.set()
            return execute(sql, params, many, context)

        def worker():
            try:
                with connection.execute_wrapper(observe):
                    return second()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                first()
                waiting = pool.submit(worker)
                self.assertTrue(attempted.wait(10))
                self.assertFalse(waiting.done())
            response = waiting.result(timeout=10)
        self.assert_clock(3, [(2, 'open'), (3, 'open')])
        return response

    def test_section_wins_over_whole_note(self):
        response = self.race(
            lambda: self.write('edit_section', {'version': 2, 'body': 'Won'},
                               note_id=self.nid, section_id=self.section),
            lambda: self.human_client.put(self.url, {
                'version': 2, 'title': 'Lost', 'body': 'Lost', 'label_ids': [self.lid],
            }, **self.headers),
        )
        self.assertEqual(response.status_code, 409)
        row = read(self.actor, self.pid, 'notes', self.nid)
        self.assertEqual(row['sections'][0]['body'], 'Won')
        self.assertEqual((row['version'], row['title'], row['labels']), (3, 'First', []))

    def test_membership_wins_over_section(self):
        response = self.race(
            lambda: self.write('membership', dict(version=2, mode='add', label_ids=[self.lid]), note_id=self.nid),
            lambda: self.human_client.patch(self.section_url, {'version': 2, 'body': 'Lost'}, **self.headers),
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(read(self.actor, self.pid, 'notes', self.nid), dict(self.note, version=3, labels=[self.label]))

    def test_concurrent_renames(self):
        response = self.race(
            lambda: self.write('rename_label', {'version': 1, 'name': 'Won'}, label_id=self.lid),
            lambda: self.human_client.patch(self.label_url, {'version': 1, 'name': 'Lost'}, **self.headers),
            Label,
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(read(self.actor, self.pid, 'labels', self.lid), dict(self.label, version=2, name='Won'))

    def test_link_wins_over_label_delete(self):
        response = self.race(
            lambda: self.write('edit_note', {'version': 2, 'label_ids': [self.lid]}, note_id=self.nid),
            lambda: self.human_client.delete(self.label_url, {'version': 1}, **self.headers),
            Label,
        )
        self.assertEqual((response.status_code, response.data['error']), (409, 'label_in_use'))

    def test_label_delete_wins_over_link(self):
        response = self.race(
            lambda: self.write('delete_label', {'version': 1}, label_id=self.lid),
            lambda: self.human_client.patch(self.url, {
                'title': 'Lost', 'version': 2, 'label_ids': [self.lid],
            }, **self.headers),
            Label,
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(read(self.actor, self.pid, 'notes', self.nid), self.note)

    def test_grant_revoked_while_waiting_for_note(self):
        def revoke():
            Note.objects.select_for_update().get(pk=self.nid)
            self.team.members.remove(self.owner)

        response = self.race(
            revoke,
            lambda: self.human_client.patch(self.url, {'version': 2, 'title': 'Lost'}, **self.headers),
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(read(self.actor, self.pid, 'notes', self.nid), self.note)
