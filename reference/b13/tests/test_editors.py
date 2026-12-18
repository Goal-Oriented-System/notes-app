"""HTML transport, retention and target checks on real Notes commands."""
from itertools import permutations, product
from uuid import uuid4

from django.test import TestCase
from django.urls import reverse
from django.utils.html import escape

from api.graph import write_node
from api.identity import authenticate_bearer, issue_credential
from api.models import WorkSession
from api.sessions import open_session
from api.workspaces import create_shared, invite, join, revoke
from apps.notes.editor import EditForm
from apps.notes.models import Label, Note, NoteSection
from apps.notes.services import apply
from work_history.models import Change, Operation
from .test_documents import Documents, User


class Editors(Documents, TestCase):
    def setUp(self):
        super().setUp()
        self.actor = authenticate_bearer(issue_credential(self.user)[1])
        self.session, _ = open_session(self.actor, self.pid, 'seed', goal_id='routine', based_on_rev=1,
                                       brief='Seed', instruction='Prepare', source='human', expected_seconds=600)

    def seed(self, action, data, **targets):
        return apply(self.actor, self.pid, self.session.pk, action, data,
                     key=uuid4().hex, **targets)['result']

    def test_editor_navigation_and_target_lifetime(self):
        nid = self.seed('create_note', dict(title='First'))['id']
        part = self.seed('add_section', dict(body='Text', version=1), note_id=nid)['sections'][0]['id']
        label = self.seed('create_label', dict(name='Label'))['id']
        routes = [('create_note',), ('create_label',), ('edit_note', nid), ('delete_note', nid),
                  ('membership', nid), ('rename_label', label), ('delete_label', label),
                  ('add_section', nid), ('edit_section', nid, part), ('delete_section', nid, part)]
        paths = [reverse('documents:' + route[0], args=[self.space.key, self.pid, *route[1:]])
                 for route in routes]
        paths.append(paths[2] + '?correction=1')
        owner = User.objects.create_user('elsewhere')
        org = create_shared(owner, 'Other private space')

        def proofs():
            for path in paths:
                response = self.client.get(path)
                self.assertNotContains(response, org.name)
                self.assertContains(response, 'All workspaces')
                check = response.context['login_check']
                yield dict(HTTP_X_DESK_PAGE=check['binding'], HTTP_X_DESK_STAMP=check['stamp'])

        def verify(headers, expected):
            for path, proof, code in zip(paths, headers, expected, strict=True):
                with self.subTest(path=path, code=code):
                    self.assertEqual(self.client.head(path, **proof).status_code, code)

        original = list(proofs())
        join(self.user, org.pk, invite(owner, org.pk, self.user).pk)
        verify(original, [204] * len(paths))
        joined = list(proofs())
        revoke(owner, org.pk, self.user)
        verify(joined, [204] * len(paths))
        self.clock(2, 3)
        self.seed('delete_section', dict(version=2), note_id=nid, section_id=part)
        verify(original, [204] * 8 + [404, 404, 204])
        self.seed('delete_note', dict(version=3), note_id=nid)
        self.seed('delete_label', dict(version=1), label_id=label)
        verify(original, [204, 204] + [404] * 9)
        self.clock(2, 6)
        self.client.logout()
        self.client.force_login(self.user)
        verify(original, [403] * len(paths))

    def test_note_edits_preserve_untouched_fields_and_exact_evidence(self):
        for separator, edit_title, edit_body in product(('\r', '\n', '\r\n', '\n\r\r\n'), (False, True), (False, True)):
            with self.subTest(separator=separator, title=edit_title, body=edit_body):
                value = separator + ' <a>😀 ' + separator
                browser = value.replace('\r\n', '\n').replace('\r', '\n').replace('\n', '\r\n')
                before = self.seed('create_note', dict(title=value, body=value))
                self.save('edit_note', before['id'], title='Title' if edit_title else browser,
                          body='Body' if edit_body else browser)
                expected = dict(before, title='Title' if edit_title else value, body='Body' if edit_body else value,
                                version=2 if edit_title or edit_body else 1)
                row = Note.objects.get(pk=before['id'])
                self.assertEqual((row.title, row.body, row.version),
                                 (expected['title'], expected['body'], expected['version']))
                op = Operation.objects.latest('pk')
                self.assertEqual((op.revision.before, op.revision.after), (before, expected))
                self.assertEqual(op.changes.count(), int(edit_title or edit_body))
        self.clock(3, 32)

    def test_label_and_section_noops_then_real_edits(self):
        for separator in ('\r', '\n', '\r\n', '\r\n\n\r'):
            with self.subTest(separator=separator):
                value = 'Start' + separator + 'End'
                browser = value.replace('\r\n', '\n').replace('\r', '\n').replace('\n', '\r\n')
                label = self.seed('create_label', dict(name=value))
                note = self.seed('create_note', dict(title='Title', body=value))
                full = self.seed('add_section', dict(body=value, version=1), note_id=note['id'])
                sid = full['sections'][0]['id']
                for action, args, data, expected in (
                        ('rename_label', [label['id']], dict(name=browser), label),
                        ('edit_section', [note['id'], sid], dict(body=browser), full)):
                    self.save(action, *args, **data)
                    op = Operation.objects.latest('pk')
                    self.assertEqual((op.revision.before, op.revision.after), (expected, expected))
                    self.assertFalse(op.changes.exists())
                self.save('edit_section', note['id'], sid, body='Changed\r\ntext')
                self.save('rename_label', label['id'], name='Changed\r\nname')
                self.assertEqual(NoteSection.objects.get(pk=sid).body, 'Changed\ntext')
                self.assertEqual(Label.objects.get(pk=label['id']).name, 'Changed\nname')
                self.assertEqual(Note.objects.get(pk=note['id']).body, value)
                # Bearer commands can still change just the encoding of a line break.
                explicit = self.seed('rename_label', dict(version=2, name='Changed\r\nname'), label_id=label['id'])
                self.assertEqual((explicit['name'], explicit['version']), ('Changed\r\nname', 3))

    def test_browser_lengths_after_line_conversion(self):
        for field, actions, limit in [('title', ('create_note', 'edit_note'), 200),
                                      ('name', ('create_label', 'rename_label'), 120)]:
            for action, end, delta in product(actions, ('\r', '\n', '\r\n'), (-1, 0, 1)):
                with self.subTest(action=action, end=end, delta=delta):
                    text = '😀' * (limit - 1 + delta) + end
                    form = EditForm(action, {field: text})
                    self.assertEqual(form.is_valid(), delta <= 0)
                    if delta <= 0:
                        self.assertEqual(form.cleaned_data[field], text[:-len(end)] + '\n')


class LabelDrafts(Documents, TestCase):
    reason = '"Keep <this> & that"'

    def label(self, name):
        self.save('create_label', name=name)
        return Label.objects.get(project=self.project, name=name).pk

    def rejected(self, note, submission, *, status=409, hidden=(), selected=()):
        def state():
            note.refresh_from_db()
            self.project.refresh_from_db()
            return (note.version, note.title, note.body, set(note.labels.values_list('pk', flat=True)),
                    self.project.head_rev, WorkSession.objects.count(), Operation.objects.count(), Change.objects.count())

        before = state()
        response = self.client.post(*submission)
        self.assertEqual(state(), before)
        self.assertEqual(response.status_code, status)
        main = response.content.decode().split('<main>')[1].split('</main>')[0]
        self.assertIn('id_reason', main)
        self.assertIn(escape(submission[1]['reason']), main)
        self.assertNotIn('<this>', main)
        self.assertIn('Reload in a new tab', main)
        self.assertNotIn('<form', main)  # No implicit submission of a reduced set by pressing Enter.
        for value in hidden:
            self.assertNotIn(str(value), main)
        options = response.context['form']['label_ids']
        self.assertEqual({str(choice.data['value']) for choice in options if choice.data['selected']},
                         {str(pk) for pk in selected})
        return response

    def test_last_label_disappears_and_empty_first_visit(self):
        note = self.create()
        lost = self.label('Vanished')
        submission = self.form('membership', note.pk, label_ids=[lost], reason=self.reason)
        self.save('delete_label', lost)
        first = self.client.get(submission[0])
        self.assertContains(first, 'There are no labels to choose from.')
        self.assertContains(first, 'Create a label')
        self.assertNotContains(first, 'id_reason')
        for reason in (self.reason, '', 'x' * 500, 'x' * 501):
            with self.subTest(length=len(reason)):
                data = dict(submission[1], reason=reason)
                self.rejected(note, (submission[0], data), hidden=[lost, 'Vanished'],
                              status=400 if len(reason) > 500 else 409)
        self.clock(2, 3)

    def test_missing_selection_never_becomes_an_unlink_or_partial_save(self):
        note = self.create()
        linked, free, lost = [self.label(name) for name in ('Linked', 'Free', 'Gone')]
        self.save('membership', note.pk, label_ids=[linked])
        url, fields = self.form('membership', note.pk, reason=self.reason)
        self.save('delete_label', lost)
        for keep, choose in product((False, True), repeat=2):
            live = ([linked] if keep else []) + ([free] if choose else [])
            for ids in permutations([lost, *live]):
                with self.subTest(keep=keep, choose=choose, order=ids):
                    self.rejected(note, (url, dict(fields, label_ids=ids)), hidden=[lost, 'Gone'], selected=live)
        for invalid in (['invalid'], [lost, lost], [free, free, lost]):
            with self.subTest(invalid=invalid):
                self.rejected(note, (url, dict(fields, label_ids=invalid)), status=400,
                              hidden=[lost, 'Gone'], selected=[free] if free in invalid else [])
        self.clock(2, 6)
        # Deliberately clearing from a fresh editor still works.
        fresh = self.form('membership', note.pk)
        self.assertNotEqual(fresh[1]['intent'], fields['intent'])
        self.assertEqual(self.client.post(*fresh).status_code, 302)
        self.assertFalse(note.labels.exists())
        self.clock(2, 7)

    def test_foreign_and_stale_choices(self):
        personal = self.space
        self.shared()
        foreign = self.label('Foreign')
        self.select(personal)
        note = self.create()
        local = self.label('Local')
        bad = self.form('membership', note.pk, reason=self.reason, label_ids=[foreign, local])
        stale = self.form('membership', note.pk, reason=self.reason, label_ids=[local])
        self.save('rename_label', local, name='Current')
        self.save('edit_note', note.pk, title='Updated', body='')
        for submission in (bad, stale):
            page = self.rejected(note, submission, hidden=[foreign, 'Foreign', 'Local'], selected=[local])
            self.assertContains(page, 'Current', status_code=409)
            self.assertContains(page, 'Based on version 1', status_code=409)
        self.clock(2, 4)

    def test_deleted_choice_replay_and_revocation(self):
        org = self.shared()
        guest = self.member('editor')
        self.project.teamgrant_set.get(permission__codename='change_project').team.members.add(guest)
        note = self.create()
        label = self.label('Removed')
        self.client.force_login(guest)
        saved, failed = [self.form('membership', note.pk, label_ids=[label], reason=self.reason) for _ in range(2)]
        original = self.client.post(*saved)
        self.assertEqual(original.status_code, 302)
        self.save('membership', note.pk)
        self.save('delete_label', label)
        self.assertEqual(self.client.post(*saved).url, original.url)
        changed = (saved[0], dict(saved[1], reason='Different'))
        self.rejected(note, changed, hidden=[label, 'Removed'])
        page = self.rejected(note, failed, hidden=[label, 'Removed'])
        proof = page.context['login_check']
        revoke(self.user, org.pk, guest)
        self.assertEqual(self.client.head(proof['url'], HTTP_X_DESK_PAGE=proof['binding'],
                         HTTP_X_DESK_STAMP=proof['stamp']).status_code, 403)
        for submission in (saved, failed):
            self.assertNotContains(self.client.post(*submission), 'Keep', status_code=403)
        self.clock(3, 5)


class Reconciliation(Documents, TestCase):
    reason = 'Keep <draft> & "compare"'

    def setUp(self):
        super().setUp()
        self.note = self.create()
        self.save('add_section', self.note.pk, body='Original part')
        self.section = NoteSection.objects.get()
        self.save('create_label', name='Tasks')
        self.label = Label.objects.get()

    def submissions(self):
        note, part, label = self.note.pk, self.section.pk, self.label.pk
        for route, values in (
            (('create_note',), dict(title='Title', body='Text')),
            (('create_label',), dict(name='Topic')),
            (('edit_note', note), dict(title='Edit', body='Draft')),
            (('edit_note', note), dict(title='Fix', body='Correction', correction=True)),
            (('delete_note', note), {}),
            (('add_section', note), dict(body='New part')),
            (('edit_section', note, part), dict(body='Replacement')),
            (('delete_section', note, part), {}),
            (('rename_label', label), dict(name='Changed')),
            (('delete_label', label), {}),
            (('membership', note), dict(label_ids=[label])),
        ):
            yield self.form(*route, **values, reason=self.reason)

    def conflict(self, submission, message):
        url, data = submission
        response = self.client.post(url, data)
        self.assertContains(response, message, status_code=409)
        main = response.content.decode().split('<main>')[1].split('</main>')[0]
        self.assertIn(escape(data['reason']), main)
        self.assertIn('Reload in a new tab', main)
        self.assertIn(f'href="{url}"', main)
        if response.context['initial'].get('title'):
            self.assertIn('Compare the current note', main)
        for field in ('body', 'title', 'name'):
            if field in data:
                self.assertIn(escape(data[field]), main)
        if data['version']:
            self.assertIn('Based on version ' + data['version'], main)
        # No implicit submission, command material or active confirmation.
        for forbidden in ('<form', '<button', 'Confirm deletion', data['work_binding'], data['intent']):
            self.assertNotIn(forbidden, main)
        self.assertIn('readonly', main)
        return response

    def test_stale_assignment_all_editors(self):
        forms = list(self.submissions())
        write_node(self.user, self.project, 'routine', value='New instruction')
        for submission in forms:
            with self.subTest(url=submission[0]):
                self.conflict(submission, 'assignment changed')
        self.clock(3, 3)

    def test_stale_versions_all_existing_targets(self):
        forms = list(self.submissions())
        self.save('edit_section', self.note.pk, self.section.pk, body='Concurrent')
        self.save('rename_label', self.label.pk, name='Renamed')
        for url, data in forms:
            if data['version']:
                with self.subTest(url=url):
                    self.conflict((url, data), 'document changed')
        self.clock(2, 5)

    def test_changed_retry_then_exact_replay(self):
        url, data = self.form('create_note', title='New', body='Original')
        result = self.client.post(url, data)
        self.assertEqual(result.status_code, 302)
        self.conflict((url, dict(data, reason=self.reason)), 'different change')
        self.assertEqual(self.client.post(url, data).url, result.url)
        self.clock(2, 4)

    def test_linked_deletion_then_fresh_confirmation(self):
        self.save('create_note', title='Other', body='')
        other = Note.objects.get(title='Other')
        for note in (self.note, other):
            self.save('membership', note.pk, label_ids=[self.label.pk])
        for note in (other, self.note):
            rejected = self.form('delete_label', self.label.pk, reason=self.reason)
            self.conflict(rejected, 'still linked')
            self.save('membership', note.pk)
        self.clock(2, 8)
        self.label.refresh_from_db()
        self.assertEqual(self.label.version, 1)
        fresh = self.form('delete_label', self.label.pk, reason=self.reason)
        self.assertNotEqual(fresh[1]['intent'], rejected[1]['intent'])
        result = self.client.post(*fresh)
        self.assertEqual(result.status_code, 302)
        self.assertEqual(self.client.post(*fresh).url, result.url)
        self.assertFalse(Label.objects.exists())
        self.clock(2, 9)

    def test_correctable_errors_keep_the_editable_command(self):
        corrected = None
        for url, data in self.submissions():
            with self.subTest(url=url):
                invalid = self.client.post(url, dict(data, reason='x' * 501))
                self.assertEqual(invalid.status_code, 400)
                main = invalid.content.decode().split('<main>')[1]
                self.assertIn('<form', main)
                self.assertIn(data['work_binding'], main)
                self.assertIn(data['intent'], main)
                self.assertIn('<button', main)
                self.assertNotIn('readonly', main)
                if 'label_ids' in data:
                    corrected = (url, data)
        self.clock(2, 3)
        self.assertEqual(self.client.post(*corrected).status_code, 302)
        self.assertEqual(self.note.labels.get(), self.label)
        self.clock(2, 4)
