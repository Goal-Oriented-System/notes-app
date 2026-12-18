from itertools import product
from uuid import UUID

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from beedesk_notes.keys import LabelKey
from beedesk_notes.models import Folder, Label, Note, NoteSection, Revision
from work_history.models import Operation

User = get_user_model()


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
        scope = f'notes.folder:{self.pid}'
        self.assertEqual(Operation.objects.filter(scope=scope).count(), operations)
        self.assertEqual(Revision.objects.filter(operation__scope=scope).count(), operations)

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
            self.assertEqual((op.action, op.reason, op.actor_key),
                             ('notes.' + action, fields['reason'], f'user:{self.user.pk}'))
            root.refresh_from_db()
            self.assertEqual(root.version, version + bool(kind))
            self.assertEqual((op.revision.before['version'], op.revision.after['version']), (version, root.version))
            self.assertEqual(list(op.changes.values_list('object_model', 'object_id', 'kind')),
                             [(target._meta.label_lower, str(target.pk), kind)] if kind else [])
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
