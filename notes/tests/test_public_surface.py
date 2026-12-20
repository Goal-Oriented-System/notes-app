"""Keep domain models abstract and the wheel independent of host packages."""

import ast
from pathlib import Path

from django.test import SimpleTestCase

import notes
from notes import model_resolution
from notes.models import Label, Note, NoteLabel, NoteSection


class ReusableNotesSurfaceTests(SimpleTestCase):
    def test_domain_models_are_abstract_and_have_no_installation_scope(self):
        for model in (Note, NoteSection, Label, NoteLabel):
            self.assertTrue(model._meta.abstract)
            self.assertNotIn('folder', {field.name for field in model._meta.get_fields()})

    def test_model_resolution_has_no_standalone_or_folder_helpers(self):
        self.assertFalse(hasattr(model_resolution, 'get_folder_model'))
        self.assertFalse(hasattr(model_resolution, 'get_command_model'))
        self.assertFalse(hasattr(model_resolution, 'get_identity_model'))

    def test_package_imports_no_host_tracking_or_standalone_modules(self):
        package = Path(notes.__file__).parent
        forbidden = {'standalone', 'work_history', 'goose_api', 'main_server', 'django_trusts'}
        for path in package.rglob('*.py'):
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name.split('.')[0] for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    names = [node.module.split('.')[0]]
                else:
                    continue
                self.assertFalse(forbidden.intersection(names), f'host import in {path}')
