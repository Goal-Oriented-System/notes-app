import sys
from uuid import uuid4

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.test import TestCase

from config.models import Folder, Label, Note, NoteLabel, NoteSection
from beedesk_notes.model_resolution import (
    get_folder_model, get_label_model, get_note_label_model, get_note_model,
    get_note_section_model,
)
from beedesk_notes.integration import integration
from beedesk_notes.services import NoteError, apply, read


class StandaloneArchitectureTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('owner')
        self.other = get_user_model().objects.create_user('other')
        self.folder = Folder.objects.create(owner=self.user, name='Private')

    def write(self, action, *, key=None, **data):
        targets = {name: data.pop(name) for name in ('note_id', 'section_id', 'label_id') if name in data}
        return apply(self.user, self.folder.pk, action, data, key=key or uuid4().hex, **targets)

    def test_concrete_models_resolve_under_notes_label_without_tracking_app(self):
        self.assertIs(get_folder_model(), Folder)
        self.assertIs(get_note_model(), Note)
        self.assertIs(get_note_section_model(), NoteSection)
        self.assertIs(get_label_model(), Label)
        self.assertIs(get_note_label_model(), NoteLabel)
        for model in (Folder, Note, NoteSection, Label, NoteLabel):
            self.assertEqual(model._meta.label_lower, f'notes.{model.__name__.lower()}')
            self.assertFalse(model._meta.abstract)
        self.assertFalse(apps.is_installed('work_history'))
        self.assertFalse(apps.is_installed('api'))
        self.assertNotIn('work_history', sys.modules)

    def test_command_replay_conflict_and_identity_tombstone(self):
        created = self.write('create_note', key='create-1', title='First', body='Text')
        self.assertEqual(created['status'], 201)
        self.assertEqual(self.write('create_note', key='create-1', title='First', body='Text'), created)
        with self.assertRaises(NoteError) as error:
            self.write('create_note', key='create-1', title='Different', body='Text')
        self.assertEqual(error.exception.code, 'idempotency_conflict')

        note_id = created['result']['id']
        self.write('delete_note', note_id=note_id, version=1)
        self.assertTrue(integration().identity_exists(Note, note_id))

    def test_folder_owner_is_checked_for_reads_and_writes(self):
        with self.assertRaises(PermissionDenied):
            read(self.other, self.folder.pk, 'notes')
        with self.assertRaises(PermissionDenied):
            apply(self.other, self.folder.pk, 'create_note', {'title': 'No'}, key='nope')
