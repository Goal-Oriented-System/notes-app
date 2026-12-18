import tempfile
from copy import deepcopy
from pathlib import Path

from django.conf import settings
from django.test import TestCase
from django.urls import reverse

from beedesk_notes.models import Folder, Note
from work_history.models import Operation
from .test_documents import Documents, User


class BrowserBoundary(Documents, TestCase):
    def test_login_intent_csrf_and_current_access(self):
        note = self.create()
        url, fields = self.form('edit_note', note.pk, title='Changed', body='Draft')
        for header in ('HTTP_AUTHORIZATION', 'HTTP_X_GOS_TOKEN'):
            self.assertEqual(self.client.get(url, **{header: 'mixed'}).status_code, 403)
            self.assertEqual(self.client.post(url, fields, **{header: 'mixed'}).status_code, 403)
        other = self.another()
        for path, data in [(url, dict(fields, csrfmiddlewaretoken='')), (url, dict(fields, intent='other')),
                           (url, dict(fields, version='2')), (url, dict(fields, basis='new')),
                           (url, dict(fields, title=['a', 'b'])),
                           (reverse('documents:edit_note', args=[other.pk, note.pk]), fields)]:
            self.assertEqual(self.client.post(path, data).status_code, 403)
        self.assertEqual(self.client.get(reverse('documents:detail', args=[other.pk, note.pk])).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(User.objects.create_superuser('outsider'))
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.user)
        self.client.get(url)
        fields['csrfmiddlewaretoken'] = self.client.cookies['csrftoken'].value
        self.assertEqual(self.client.post(url, fields).status_code, 403)
        self.assertEqual(Operation.objects.count(), 1)
        self.assertEqual(Note.objects.get().title, 'Ideas')

    def test_host_action_is_optional_and_permitted(self):
        note = self.create()
        url = reverse('documents:detail', args=[self.pid, note.pk])
        self.assertNotContains(self.client.get(url), 'History')
        with tempfile.TemporaryDirectory() as tmp:
            templates = deepcopy(settings.TEMPLATES)
            templates[1]['DIRS'].insert(0, tmp)
            action = Path(tmp, 'notes/actions.html')
            action.parent.mkdir()
            action.write_text("""{% if folder.owner_id == user.pk and resource == 'notes' %}
                <a href="{{ url('home') }}">Folder overview</a>{% endif %}""")
            with self.settings(TEMPLATES=templates):
                self.assertContains(self.client.get(url), '<a href="/">Folder overview</a>')
                Folder.objects.update(owner=None)
                self.assertNotContains(self.client.get(url), 'Folder overview', status_code=403)
