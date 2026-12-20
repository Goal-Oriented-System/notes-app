from django.apps import AppConfig
from django.conf import settings
from importlib import import_module


class NotesConfig(AppConfig):
    name = 'beedesk_notes'
    label = 'notes'
    default_auto_field = 'django.db.models.BigAutoField'

    def import_models(self):
        super().import_models()
        module = getattr(settings, 'NOTES_MODEL_MODULE', None)
        if module:
            import_module(module)
        else:
            raise RuntimeError('Set NOTES_MODEL_MODULE to the installation-owned concrete Notes models.')
