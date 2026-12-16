"""HTML transport, retention and target checks on real Notes commands."""
from itertools import product
from uuid import uuid4

from django.test import TestCase
from django.urls import reverse

from api.identity import authenticate_bearer, issue_credential
from api.sessions import open_session
from api.workspaces import create_shared, invite, join, revoke
from apps.notes.editor import EditForm
from apps.notes.models import Label, Note, NoteSection
from apps.notes.services import apply
from work_history.models import Operation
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
