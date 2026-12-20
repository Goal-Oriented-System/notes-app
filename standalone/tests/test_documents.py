from itertools import product
from inspect import unwrap
from types import SimpleNamespace
from uuid import UUID

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import resolve, reverse
from unittest.mock import patch

from notes.keys import LabelKey
from standalone.models import Folder, Label, Note, NoteSection, StandaloneCommand

User = get_user_model()


class RenderPolicy:
    rendered = False
    revoke_write = False

    def allowed(self, actor, folder_id, *, write):
        return not type(self).rendered or (type(self).revoke_write and not write)

    def reader(self, request, folder_id, scope):
        return request.user

    def prepare(self, actor, folder_id, correction):
        return ''

    def display_scope(self, actor, scope_id):
        return Folder.objects.get(pk=scope_id)


def context(response):
    return response.context or response.context_data


def label_keys(ids):
    return [LabelKey().to_url(pk) if isinstance(pk, UUID) else pk for pk in ids]


class Documents:
    def setUp(self):
        self.user = User.objects.create_user('owner')
        self.select(Folder.objects.create(name='Local', owner=self.user))
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.user)

    def select(self, folder):
        self.folder = folder
        self.pid = folder.pk
        self.index = reverse('documents:index', args=[folder.pk])

    def another(self):
        folder = Folder.objects.create(owner=self.user, name='Local')
        self.select(folder)
        return folder

    def form(self, action, *args, correction=False, **values):
        if 'label_ids' in values:
            values['label_ids'] = label_keys(values['label_ids'])
        url = reverse('documents:' + action, args=[self.pid, *args])
        if correction:
            url += '?correction=1'
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertIn('no-store', response['Cache-Control'])
        return url, dict(context(response)['fields'], csrfmiddlewaretoken=self.client.cookies['csrftoken'].value,
                         **values)

    def save(self, *args, **kwargs):
        url, data = self.form(*args, **kwargs)
        page = self.client.post(url, data)
        self.assertEqual(page.status_code, 302)
        self.assertEqual(self.client.post(url, data).url, page.url)
        return page.url

    def receipts(self, operations):
        self.assertEqual(StandaloneCommand.objects.filter(folder_id=self.pid).count(), operations)

    def create(self):
        self.save('create_note', title='Ideas', body='Original')
        return Note.objects.get(folder=self.folder)


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class DocumentTests(Documents, TestCase):
    def test_lifecycle_and_replays_including_deleted_targets(self):
        self.assertContains(self.client.get(self.index), 'No notes')
        note = self.create()
        self.receipts(1)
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
        self.receipts(7)
        self.save('membership', note.pk)
        self.save('delete_label', label.pk)
        # Neither the original association nor its label still exists.
        self.assertEqual(self.client.post(*link).status_code, 302)
        self.assertFalse(note.labels.exists())
        self.save('delete_section', note.pk, section.pk)
        self.save('delete_note', note.pk)
        self.assertFalse(Note.objects.exists() or Label.objects.exists() or NoteSection.objects.exists())
        self.receipts(11)
        self.assertEqual(StandaloneCommand.objects.get(action='notes.edit_note').reason, 'First draft')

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
            count = StandaloneCommand.objects.count()
            self.save(action, *args, **fields)  # Includes an identical retry.
            self.assertEqual(StandaloneCommand.objects.count(), count + 1)
            op = StandaloneCommand.objects.latest('pk')
            self.assertEqual((op.action, op.reason, op.actor_id),
                             ('notes.' + action, fields['reason'], self.user.pk))
            root.refresh_from_db()
            self.assertEqual(root.version, version + bool(kind))
            self.assertEqual((op.before['version'], op.after['version']), (version, root.version))
            if not kind:
                self.assertEqual(op.before, op.after)
            elif target._meta.label_lower == 'notes.notesection':
                old = next(row for row in op.before['sections'] if row['id'] == str(target.pk))
                new = next(row for row in op.after['sections'] if row['id'] == str(target.pk))
                self.assertNotEqual(old['body'], new['body'])
            elif action == 'membership':
                self.assertNotEqual(op.before['labels'], op.after['labels'])
            elif action == 'rename_label':
                self.assertNotEqual(op.before['name'], op.after['name'])
            else:
                self.assertTrue(any(op.before[field] != op.after[field] for field in ('title', 'body')))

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
        other = self.another()
        self.save('create_note', title='Find', body='Hidden snippet')
        self.select(Folder.objects.filter(owner=self.user).exclude(pk=other.pk).get())
        for i in range(13):
            self.save('create_note', title=f'Item {i:02}', body='Find & <code>')
        note = Note.objects.filter(folder=self.folder).order_by('title').first()
        self.save('add_section', note.pk, body='Unique phrase')
        for term, count in [('find', 13), ('unique', 1), ('Item 11', 1), ('Hidden', 0)]:
            page = self.client.get(self.index, {'q': term})
            self.assertEqual(context(page)['notes'].paginator.count, count)
            self.assertNotContains(page, 'Hidden snippet')
        first = self.client.get(self.index, {'q': 'Find &'})
        self.assertContains(first, 'Find &amp; &lt;code&gt;', count=12)
        self.assertNotContains(first, 'Item 12')
        self.assertContains(self.client.get(self.index, {'q': 'Find &', 'page': 2}), 'Item 12')
        for params in ({'page': 'bad'}, {'page': 0}, {'page': 3}, {'q': 'a' * 201}):
            self.assertEqual(self.client.get(self.index, params).status_code, 404)
        self.form('edit_note', note.pk)
        self.receipts(14)

    def test_note_preview_keeps_full_snippet_through_140_characters(self):
        for size in range(137, 142):
            self.save('create_note', title=f'Preview {size}', body='x' * size)
        response = self.client.get(self.index)
        previews = {row['item']['title']: row['preview'] for row in context(response)['note_rows']}
        for size in range(137, 142):
            expected = 'x' * min(size, 140) + ('...' if size > 140 else '')
            self.assertEqual(previews[f'Preview {size}'], expected)

    def test_documents_and_editor_recheck_folder_access_after_render(self):
        note = self.create()
        from notes.editor import editor
        from notes.pages import documents

        paths = ((unwrap(documents), self.index),
                 (unwrap(editor), reverse('documents:edit_note', args=[self.pid, note.pk])))
        for view, path in paths:
            for revoke_write in (False, True):
                with self.subTest(view=view.__name__, revoke_write=revoke_write), \
                        override_settings(NOTES_POLICY='standalone.tests.test_documents.RenderPolicy'):
                    RenderPolicy.rendered = False
                    RenderPolicy.revoke_write = revoke_write
                    request = RequestFactory().get(path)
                    request.resolver_match = resolve(path)
                    request.user = self.user
                    request.session = SimpleNamespace(session_key='render-test')

                    class Response:
                        status_code = 200

                        def render(inner_self):
                            RenderPolicy.rendered = True
                            return inner_self

                    with patch('notes.pages.TemplateResponse', return_value=Response()):
                        with self.assertRaises(PermissionDenied):
                            view(request, **request.resolver_match.kwargs)
                    self.assertTrue(RenderPolicy.rendered)
