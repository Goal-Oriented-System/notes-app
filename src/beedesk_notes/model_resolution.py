"""Resolve the concrete Notes model set registered by the current installation."""

from django.apps import apps
from django.core.exceptions import ImproperlyConfigured


def _get(name):
    try:
        model = apps.get_model('notes', name)
    except LookupError as exc:
        raise ImproperlyConfigured(
            f'No concrete Notes {name} model is configured for app label "notes".'
        ) from exc
    if model._meta.abstract:
        raise ImproperlyConfigured(
            f'Notes {name} is abstract; configure the installation-owned concrete model module.'
        )
    return model


def get_folder_model():
    return _get('Folder')


def get_note_model():
    return _get('Note')


def get_note_section_model():
    return _get('NoteSection')


def get_label_model():
    return _get('Label')


def get_note_label_model():
    return _get('NoteLabel')


def get_command_model():
    return _get('StandaloneCommand')


def get_identity_model():
    return _get('StandaloneIdentity')
