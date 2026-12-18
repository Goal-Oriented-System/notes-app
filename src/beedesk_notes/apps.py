from django.apps import AppConfig


class NotesConfig(AppConfig):
    name = 'beedesk_notes'
    label = 'notes'
    default_auto_field = 'django.db.models.BigAutoField'

    def ready(self):
        from work_history.tracking import validate_roots
        from .models import Label, Note

        validate_roots(Note, Label)
