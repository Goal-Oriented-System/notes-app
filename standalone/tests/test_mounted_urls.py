from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from notes.keys import NoteKey, ScopeKey
from standalone.models import Folder, Note
from .test_documents import context


@override_settings(ROOT_URLCONF='standalone.tests.mount_urls',
                   NOTES_URL_CONTEXT='standalone.tests.mount_urls.mounted_context')
class MountedNotesURLTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('mounted-owner')
        self.folder = Folder.objects.create(name='Mounted folder', owner=self.user)
        self.pid = self.folder.pk
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.user)
        self.scope_key = ScopeKey().to_url(self.pid)
        self.mount = f'/o/bee/projects/{self.scope_key}/notes/'
        self.personal_mount = f'/p/bee/projects/{self.scope_key}/notes/'

    def create(self, title, mount=None):
        mount = mount or self.mount
        response = self.client.get(mount + 'new/')
        data = dict(context(response)['fields'], title=title, body='Body',
                    csrfmiddlewaretoken=self.client.cookies['csrftoken'].value)
        saved = self.client.post(mount + 'new/', data)
        self.assertEqual(saved.status_code, 302,
                         f"{saved.context_data.get('form_fields') if hasattr(saved, 'context_data') else None}\n"
                         + saved.content.decode())
        return saved

    def test_direct_mount_renders_actions_pagination_and_details(self):
        for index in range(13):
            response = self.create(f'Mounted {index}')
            self.assertTrue(response['Location'].startswith(self.mount))

        response = self.client.get(self.mount)
        self.assertEqual(response.status_code, 200)
        self.assertIn(self.mount + 'new/', response.content.decode())
        self.assertIn(self.mount + '?page=2', response.content.decode())

        note = Note.objects.filter(folder_id=self.pid).first()
        note_key = NoteKey().to_url(note.pk)
        response = self.client.get(self.mount + note_key + '/')
        self.assertEqual(response.status_code, 200)
        self.assertIn(self.mount + note_key + '/edit/', response.content.decode())

    def test_mounted_form_action_and_retry_target_keep_original_mount(self):
        response = self.client.get(self.mount + 'new/')
        self.assertEqual(response.status_code, 200)
        self.assertIn('method="post" class="paper editor"', response.content.decode())
        response = self.create('Mounted once')
        note_key = NoteKey().to_url(Note.objects.get(folder_id=self.pid).pk)
        self.assertEqual(response['Location'], self.mount + note_key + '/')

        personal = self.create('Personal mount', self.personal_mount)
        self.assertTrue(personal['Location'].startswith(self.personal_mount))

    def test_mounted_reverse_uses_named_parent_route_arguments(self):
        self.assertEqual(reverse('shared_notes:index', kwargs={'workspace_key': 'bee', 'folder_id': self.pid}),
                         self.mount)
        self.assertEqual(reverse('personal_notes:index',
                                 kwargs={'workspace_key': 'bee', 'folder_id': self.pid}), self.personal_mount)
