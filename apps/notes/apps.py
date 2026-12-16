from django.apps import AppConfig


class NotesConfig(AppConfig):
    name = 'apps.notes'

    def ready(self):
        from work_history.tracking import validate_roots
        from .models import Label, Note

        validate_roots(Note, Label)
