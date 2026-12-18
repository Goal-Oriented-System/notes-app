"""Exercise real login bindings, automatic admission and Notes transactions."""
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from threading import Barrier, Event
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection, connections, transaction
from django.test import Client, TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse

from api.access import provision_team
from api.graph import write_node
from api.identity import authenticate_bearer, issue_credential
from api.models import BotIdentity, WorkSession
from api.sessions import expire_session, open_session
from api.workspaces import create_shared, invite, join, revoke, setup_workspace, workspaces
from apps.desk.accounts import register
from apps.notes.models import Label, Note, NoteSection, Revision
from apps.notes.services import apply
from work_history.models import Change, Operation

User = get_user_model()


class Documents:
    def setUp(self):
        self.user = User.objects.create_user('owner')
        register(self.user)
        self.select(workspaces(self.user).get())
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.user)

    def select(self, space):
        self.space = space
        self.project = space.workspacedefault.project
        self.pid = self.project.pk
        self.index = reverse('desk-notes', args=[space.key])

    def shared(self):
        org = create_shared(self.user, 'Design')
        setup_workspace(self.user, org.pk)
        self.select(org)
        return org

    def member(self, name):
        member = User.objects.create_user(name)
        join(member, self.space.pk, invite(self.user, self.space.pk, member).pk)
        return member

    def form(self, action, *args, correction=False, **values):
        url = reverse('documents:' + action, args=[self.space.key, self.pid, *args])
        if correction:
            url += '?correction=1'
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertIn('no-store', response['Cache-Control'])
        return url, dict(response.context['fields'], csrfmiddlewaretoken=self.client.cookies['csrftoken'].value,
                         **values)

    def save(self, *args, **kwargs):
        url, data = self.form(*args, **kwargs)
        page = self.client.post(url, data)
        self.assertEqual(page.status_code, 302)
        self.assertEqual(self.client.post(url, data).url, page.url)
        return page.url

    def clock(self, rev, operations):
        self.project.refresh_from_db()
        self.assertEqual(self.project.head_rev, rev)
        self.assertEqual(Operation.objects.filter(project=self.project).count(), operations)
        self.assertEqual(Revision.objects.filter(operation__project=self.project).count(), operations)

    def create(self):
        self.save('create_note', title='Ideas', body='Original')
        return Note.objects.get(project=self.project)


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class DocumentTests(Documents, TestCase):
    def test_lifecycle_and_replays_including_deleted_targets(self):
        self.assertContains(self.client.get(self.index), 'No notes')
        note = self.create()
        self.clock(2, 1)
        self.save('edit_note', note.pk, title='Edited', body='  a\r\nb  ', reason='First draft')
        self.save('add_section', note.pk, body='First')
        section = NoteSection.objects.get()
        self.save('edit_section', note.pk, section.pk, body='Second')
        self.save('create_label', name='Plan')
        label = Label.objects.get()
        link = self.form('membership', note.pk, label_ids=[label.pk])
        self.assertEqual(self.client.post(*link).status_code, 302)
        for bad in (['invalid'], [label.pk, label.pk]):
            invalid = self.form('membership', note.pk, label_ids=bad)
            self.assertEqual(self.client.post(*invalid).status_code, 400)
        self.save('rename_label', label.pk, name='Renamed')
        note.refresh_from_db()
        self.assertEqual((note.version, note.title, note.body), (5, 'Edited', '  a\nb  '))
        self.assertEqual(note.labels.get().name, 'Renamed')
        self.assertEqual(note.sections.get().body, 'Second')
        self.assertContains(self.client.post(*self.form('delete_label', label.pk)), 'still linked', status_code=409)
        self.clock(2, 7)
        self.save('membership', note.pk)
        self.save('delete_label', label.pk)
        # Neither the original association nor its label still exists.
        self.assertEqual(self.client.post(*link).status_code, 302)
        self.assertFalse(note.labels.exists())
        self.save('delete_section', note.pk, section.pk)
        self.save('delete_note', note.pk)
        self.assertFalse(Note.objects.exists() or Label.objects.exists() or NoteSection.objects.exists())
        self.clock(2, 11)
        self.assertEqual(WorkSession.objects.get().principal, self.user)
        self.assertEqual(Operation.objects.get(action='notes.edit_note').reason, 'First draft')

    def test_reason_is_not_a_change_and_edits_identify_their_actual_target(self):
        note = self.create()
        self.save('add_section', note.pk, body='June <draft>')
        self.save('add_section', note.pk, body='Other section')
        note.refresh_from_db()
        self.save('create_label', name='Dates')
        label = Label.objects.get()

        def check(target, kind, action, *args, **fields):
            root = label if action == 'rename_label' else note
            version = root.version
            count = Operation.objects.count()
            self.save(action, *args, **fields)  # Includes an identical retry.
            self.assertEqual(Operation.objects.count(), count + 1)
            op = Operation.objects.latest('pk')
            self.assertEqual((op.action, op.reason, op.principal), ('notes.' + action, fields['reason'], self.user))
            root.refresh_from_db()
            self.assertEqual(root.version, version + bool(kind))
            self.assertEqual((op.revision.before['version'], op.revision.after['version']), (version, root.version))
            self.assertEqual(list(op.changes.values_list('object_model', 'object_id', 'kind')),
                             [(target._meta.label_lower, target.pk, kind)] if kind else [])
            if not kind:
                self.assertEqual(op.revision.before, op.revision.after)

        for reason in ('', '   ', 'Year is unresolved.'):
            for correction, title, body in product((False, True), repeat=3):
                with self.subTest(reason=reason, correction=correction, title=title, body=body):
                    check(note, 'update' if title or body else None, 'edit_note', note.pk,
                          title=note.title + '!' * title, body=note.body + '!' * body,
                          correction=correction, reason=reason)
            for section in note.sections.order_by('pk'):
                for edit in (False, True):
                    with self.subTest(reason=reason, section=section.pk, edit=edit):
                        value = section.body + '!' * edit
                        check(section, 'update' if edit else None, 'edit_section', note.pk, section.pk,
                              body=value, reason=reason)
                        section.refresh_from_db()
                        self.assertEqual(section.body, value)
            for edit in (False, True):
                with self.subTest(reason=reason, rename=edit):
                    check(label, 'update' if edit else None, 'rename_label', label.pk,
                          name=label.name + '!' * edit, reason=reason)
            for selected, kind in ((True, 'add'), (True, None), (False, 'remove'), (False, None)):
                with self.subTest(reason=reason, selected=selected, kind=kind):
                    check(label, kind, 'membership', note.pk, label_ids=[label.pk] if selected else [], reason=reason)

    def test_search_paging_scope_and_read_only(self):
        other = self.shared()
        self.save('create_note', title='Find', body='Hidden snippet')
        self.select(workspaces(self.user).exclude(pk=other.pk).get())
        for i in range(13):
            self.save('create_note', title=f'Item {i:02}', body='Find & <code>')
        note = Note.objects.filter(project=self.project).order_by('title').first()
        self.save('add_section', note.pk, body='Unique phrase')
        for term, count in [('find', 13), ('unique', 1), ('Item 11', 1), ('Hidden', 0)]:
            page = self.client.get(self.index, {'q': term})
            self.assertEqual(page.context['notes'].paginator.count, count)
            self.assertNotContains(page, 'Hidden snippet')
            proof = page.context['login_check']
            self.assertEqual(self.client.head(proof['url'], HTTP_X_DESK_PAGE=proof['binding'],
                HTTP_X_DESK_STAMP=proof['stamp']).status_code, 204)
        first = self.client.get(self.index, {'q': 'Find &'})
        self.assertContains(first, 'Find &amp; &lt;code&gt;', count=12)
        self.assertNotContains(first, 'Item 12')
        self.assertContains(self.client.get(self.index, {'q': 'Find &', 'page': 2}), 'Item 12')
        for params in ({'page': 'bad'}, {'page': 0}, {'page': 3}, {'q': 'a' * 201}):
            self.assertEqual(self.client.get(self.index, params).status_code, 404)
        self.form('edit_note', note.pk)
        self.clock(2, 14)

    def test_login_csrf_binding_and_current_project(self):
        personal = self.space
        org = self.shared()
        guest = self.member('joiner')
        url, fields = self.form('create_note', title='Private', body='')
        for key in fields.keys() - {'title', 'body'}:
            self.assertEqual(self.client.post(url, {k: v for k, v in fields.items() if k != key}).status_code, 403)
        for name in ('intent', 'assignment', 'version', 'work_binding'):
            self.assertEqual(self.client.post(url, dict(fields, **{name: 'x'})).status_code, 403)
            self.assertEqual(self.client.post(url, dict(fields, **{name: [fields[name]] * 2})).status_code, 403)
        for headers in ({'HTTP_AUTHORIZATION': 'Bearer x'}, {'HTTP_X_GOS_TOKEN': 'x'}):
            self.assertEqual(self.client.post(url, fields, **headers).status_code, 403)
        other = reverse('documents:create_note', args=[personal.key, personal.workspacedefault.project_id])
        self.assertEqual(self.client.post(other, fields).status_code, 403)
        self.assertEqual(self.client.post(url, dict(fields, session_id=99)).status_code, 403)
        self.client.force_login(guest)
        self.assertEqual(self.client.get(url).status_code, 403)
        provision_team(self.project, 'read', [guest.pk])
        self.assertNotContains(self.client.get(self.index), 'New note')
        self.assertEqual(self.client.get(url).status_code, 403)
        self.project.teamgrant_set.filter(permission__codename='change_project').get().team.members.add(guest)
        fresh_url, fresh = self.form('create_note', title='First shared', body='')
        fields['csrfmiddlewaretoken'] = fresh['csrfmiddlewaretoken']
        self.assertEqual(self.client.post(url, fields).status_code, 403)
        self.clock(1, 0)
        self.assertEqual(self.client.post(fresh_url, fresh).status_code, 302)
        proof = self.client.get(url).context['login_check']
        headers = dict(HTTP_X_DESK_PAGE=proof['binding'], HTTP_X_DESK_STAMP=proof['stamp'])
        self.assertEqual(self.client.head(url, **headers).status_code, 204)
        revoke(self.user, org.pk, guest)
        self.assertEqual(self.client.head(url, **headers).status_code, 403)
        for body in (fresh, dict(fresh, title='Another')):
            self.assertNotContains(self.client.post(url, body), 'First shared', status_code=403)
        self.assertEqual(self.client.get(self.index).status_code, 404)
        self.clock(2, 1)

    def test_invalid_form_and_cold_rollback(self):
        url, fields = self.form('create_note', title='  ', body='<draft>')
        invalid = self.client.post(url, fields)
        self.assertContains(invalid, '&lt;draft&gt;', status_code=400)
        self.assertEqual(invalid.context['fields']['intent'], fields['intent'])
        proof = invalid.context['login_check']
        self.assertEqual(self.client.head(proof['url'], HTTP_X_DESK_PAGE=proof['binding'],
            HTTP_X_DESK_STAMP=proof['stamp']).status_code, 204)
        self.clock(1, 0)
        self.assertEqual(self.client.get(url + '?correction=1').status_code, 404)
        fields['title'] = 'Fixed'
        from apps.notes.services import record_changes

        def fail_after_evidence(*args):
            record_changes(*args)
            self.assertTrue(Change.objects.exists())
            raise RuntimeError('rollback')

        with patch('apps.notes.services.record_changes', side_effect=fail_after_evidence):
            with self.assertRaisesRegex(RuntimeError, 'rollback'):
                self.client.post(url, fields)
        self.assertFalse(Note.objects.exists() or WorkSession.objects.exists() or Change.objects.exists())
        self.clock(1, 0)
        self.assertEqual(self.client.post(url, fields).status_code, 302)
        self.clock(2, 1)

    def test_basis_expiry_retry_mask_and_correction(self):
        url, fields = self.form('create_note', title='Note', body='A', reason='Draft')
        first = self.client.post(url, fields)
        self.clock(2, 1)
        note = Note.objects.get()
        edit = self.form('edit_note', note.pk, title='Note', body='B')
        write_node(self.user, self.project, 'other', value='Unrelated')
        self.assertEqual(self.client.post(*edit).status_code, 302)
        self.clock(3, 2)
        stale = self.form('edit_note', note.pk, title='Note', body='Draft')
        session = WorkSession.objects.get()
        with patch('api.sessions.timezone.now', return_value=session.expires_at):
            self.assertTrue(expire_session(self.pid, session.pk))
        write_node(self.user, self.project, 'routine', value='Revised')
        self.assertEqual(self.client.post(url, fields).url, first.url)
        for changed in (dict(reason='Changed'), dict(body='New')):
            self.assertEqual(self.client.post(url, dict(fields, **changed)).status_code, 409)
        with self.settings(NOTES_HISTORY_MASKED_PRINCIPALS={self.user.pk}):
            for data in (fields, dict(fields, reason='Changed')):
                self.assertNotContains(self.client.post(url, data), 'Draft', status_code=403)
        self.assertContains(self.client.post(*stale), 'assignment changed', status_code=409)
        self.clock(5, 2)
        self.save('edit_note', note.pk, title='Note', body='Corrected', correction=True)
        self.assertEqual(WorkSession.objects.latest('pk').brief, 'Correction')
        self.clock(6, 3)

    def test_cross_project_membership_and_section_parent(self):
        one = self.space
        note = self.create()
        self.shared()
        other = self.create()
        self.save('add_section', other.pk, body='Private')
        self.save('create_label', name='Hidden')
        self.select(one)
        label = Label.objects.get()
        url, fields = self.form('membership', note.pk)
        page = self.client.post(url, dict(fields, label_ids=[label.pk]))
        self.assertNotContains(page, 'Hidden', status_code=409)
        for command in ('edit_section', 'delete_section'):
            page = self.client.get(reverse('documents:' + command,
                args=[one.key, self.pid, note.pk, NoteSection.objects.get().pk]))
            self.assertNotContains(page, 'Private', status_code=404)
        self.clock(2, 1)

    def test_command_replay_requires_same_version_assignment_and_reason(self):
        from api.browser import browser_write
        from apps.notes.editor import scope
        from apps.notes.services import apply_human
        from work_history.operations import OperationError

        note = self.create()
        url, fields = self.form('edit_note', note.pk, title='Updated', body='B', reason='Edit')
        saved = self.client.post(url, fields)
        request = saved.wsgi_request
        _, correction = self.form('edit_note', note.pk, correction=True)
        data = dict(version=1, title='Updated', body='B', reason='Edit')
        for assignment, changes in ((fields['assignment'], {'version': 2}),
                                    (fields['assignment'], {'reason': 'Other'}),
                                    (correction['assignment'], {})):
            with self.assertRaisesRegex(OperationError, 'idempotency_conflict'):
                with browser_write(request, self.pid, scope(request, fields)) as actor:
                    apply_human(actor, self.pid, assignment, 'edit_note', data | changes,
                                key=fields['intent'], note_id=note.pk)
        self.clock(2, 2)


@skipUnlessDBFeature('has_select_for_update')
class DocumentRaces(Documents, TransactionTestCase):
    def submit(self, form, barrier=None, waiting=None):
        def observe(execute, sql, params, many, context):
            if waiting and Note._meta.db_table in sql and 'FOR UPDATE' in sql:
                waiting.set()
            return execute(sql, params, many, context)

        try:
            client = Client(enforce_csrf_checks=True)
            client.cookies.update(self.client.cookies)
            if barrier:
                barrier.wait(10)
            with connection.execute_wrapper(observe):
                return client.post(*form)
        finally:
            connections.close_all()

    def test_parallel_first_submit_and_competing_versions(self):
        first = self.form('create_note', title='Once', body='Body')
        with ThreadPoolExecutor(max_workers=2) as pool:
            barrier = Barrier(2)
            results = [pool.submit(self.submit, first, barrier) for _ in range(2)]
            one, two = [f.result(timeout=25) for f in results]
            self.assertEqual(one.url, two.url)
            self.clock(2, 1)
            note = Note.objects.get()
            barrier = Barrier(2)
            edits = [self.form('edit_note', note.pk, title=title, body='Body') for title in ('A', 'B')]
            results = [pool.submit(self.submit, edit, barrier) for edit in edits]
            self.assertEqual(sorted(f.result(timeout=25).status_code for f in results), [302, 409])
            self.clock(2, 2)
            self.assertEqual(Note.objects.get().version, 2)
            self.assertEqual(WorkSession.objects.count(), 1)

    def blocked(self, form, winner):
        waiting = Event()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                Note.objects.select_for_update().get()
                future = pool.submit(self.submit, form, None, waiting)
                self.assertTrue(waiting.wait(15))
                self.assertFalse(future.done())
                winner()
            return future.result(timeout=20)

    def test_logout_wins_during_first_save(self):
        from tests.workspace_data import make_note
        note = make_note(self.space)
        form = self.form('edit_note', note, title='Lost', body='Draft')
        def logout():
            action = self.client.get('/').context['sign_out']
            response = self.client.post(action['url'], dict(binding=action['binding'],
                csrfmiddlewaretoken=self.client.cookies['csrftoken'].value))
            self.assertEqual(response.status_code, 302)

        self.assertEqual(self.blocked(form, logout).status_code, 403)
        self.clock(2, 1)
        self.assertEqual(WorkSession.objects.count(), 1)
        self.assertEqual(Note.objects.get().version, 1)
        self.assertEqual(Change.objects.count(), 1)

    def test_bot_section_wins_then_explicit_reconciliation(self):
        self.shared()
        note = self.create()
        self.save('add_section', note.pk, body='Before')
        section = NoteSection.objects.get()
        bot = self.member('worker')
        BotIdentity.objects.create(user=bot, provider='example')
        self.project.teamgrant_set.filter(permission__codename='change_project').get().team.members.add(bot)
        actor = authenticate_bearer(issue_credential(bot)[1])
        session, _ = open_session(actor, self.pid, 'worker', goal_id='routine', based_on_rev=2,
                                  brief='Edit', instruction='Amend', source='human', expected_seconds=300)
        form = self.form('edit_note', note.pk, title='After', body='My draft')
        def edit():
            apply(actor, self.pid, session.pk, 'edit_section', dict(version=2, body='Bot edit'),
                  key='section', note_id=note.pk, section_id=section.pk)

        conflict = self.blocked(form, edit)
        self.assertContains(conflict, 'My draft', status_code=409)
        self.assertContains(conflict, 'Reload in a new tab', status_code=409)
        self.assertEqual(self.client.post(*form).status_code, 409)
        self.clock(3, 3)
        self.assertEqual(Note.objects.get().title, 'Ideas')
        fresh = self.form('edit_note', note.pk, title='After', body='My draft')
        self.assertNotEqual(fresh[1]['intent'], form[1]['intent'])
        self.assertEqual(self.client.post(*fresh).status_code, 302)
        self.assertEqual(NoteSection.objects.get().body, 'Bot edit')
        self.clock(3, 4)
