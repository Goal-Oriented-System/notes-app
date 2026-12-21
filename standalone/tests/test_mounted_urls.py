from django.contrib.auth import get_user_model
from django.template import Context, Template
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import resolve, reverse
from uuid import uuid4

from notes.keys import NoteKey, ScopeKey
from notes.links import link
from standalone.models import Folder, Note, StandaloneCommand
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
        self.project_key = 'p-public-17'
        self.mount = f'/o/bee/{self.project_key}/notes/'
        self.personal_mount = f'/p/bee/{self.project_key}/notes/'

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

    def test_signed_retry_uses_original_mount_and_rejects_changed_path(self):
        response = self.client.get(self.mount + 'new/')
        self.assertEqual(response.status_code, 200)
        self.assertIn('method="post" class="paper editor"', response.content.decode())
        data = dict(context(response)['fields'], title='Mounted once', body='Body',
                    csrfmiddlewaretoken=self.client.cookies['csrftoken'].value)
        first = self.client.post(self.mount + 'new/', data)
        retry = self.client.post(self.mount + 'new/', data)
        note_key = NoteKey().to_url(Note.objects.get(folder_id=self.pid).pk)
        self.assertEqual(first.status_code, 302)
        self.assertEqual(retry.status_code, 302)
        self.assertEqual(first['Location'], self.mount + note_key + '/')
        self.assertEqual(retry['Location'], first['Location'])
        self.assertEqual(Note.objects.filter(folder_id=self.pid).count(), 1)
        self.assertEqual(self.client.post(self.personal_mount + 'new/', data).status_code, 403)
        self.assertEqual(Note.objects.filter(folder_id=self.pid).count(), 1)
        self.assertEqual(StandaloneCommand.objects.filter(folder_id=self.pid).count(), 1)

    def test_mounted_reverse_uses_named_parent_route_arguments(self):
        self.assertEqual(reverse('shared_notes:index', kwargs={'workspace_key': 'bee', 'project_key': self.project_key}),
                         self.mount)
        self.assertEqual(reverse('personal_notes:index',
                                 kwargs={'workspace_key': 'bee', 'project_key': self.project_key}), self.personal_mount)

        request = RequestFactory().get(self.mount)
        request.user = self.user
        request.resolver_match = resolve(self.mount)
        tag = Template("{% load notes_links %}{% notes_url 'detail' note_id %}")
        note_id = uuid4()
        self.assertEqual(tag.render(Context({'request': request, 'note_id': note_id})),
                         reverse('shared_notes:detail', kwargs={
                             'workspace_key': 'bee', 'project_key': self.project_key, 'note_id': note_id,
                         }))
        section_id = uuid4()
        tag = Template("{% load notes_links %}{% notes_url 'edit_section' note_id section_id %}")
        self.assertEqual(tag.render(Context({'request': request, 'note_id': note_id, 'section_id': section_id})),
                         reverse('shared_notes:edit_section', kwargs={
                             'workspace_key': 'bee', 'project_key': self.project_key,
                             'note_id': note_id, 'section_id': section_id,
                         }))

    @override_settings(NOTES_URL_CONTEXT=None)
    def test_default_url_context_preserves_folder_only_and_scope_plus_id(self):
        folder_url = reverse('documents:index', args=[self.pid])
        request = RequestFactory().get(folder_url)
        request.resolver_match = resolve(folder_url)
        self.assertEqual(link(request, 'index'), folder_url)

        scoped_url = f'/scoped/project/{ScopeKey().to_url(self.pid)}/notes/'
        request = RequestFactory().get(scoped_url)
        request.resolver_match = resolve(scoped_url)
        self.assertEqual(link(request, 'index'), scoped_url)
