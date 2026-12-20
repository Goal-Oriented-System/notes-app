"""Load the small command boundary supplied by the installation."""

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.utils.module_loading import import_string

from .errors import NoteError


class IntegrationError(NoteError):
    pass


def integration():
    path = getattr(settings, 'NOTES_INTEGRATION', None)
    if not path:
        raise ImproperlyConfigured('Set NOTES_INTEGRATION to the installation-owned Notes integration.')
    return import_string(path)()
