"""Load the installation-owned scope and command adapter."""

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.utils.module_loading import import_string

from .errors import NoteError


class IntegrationError(NoteError):
    pass


class Integration:
    """Small adapter used by Notes without naming a host or storage backend.

    Implementations provide ``scope_queryset(resource, scope_id)`` for
    ``notes`` and ``labels`` and ``scope_fields(resource, scope_id)`` for new
    rows. They also implement admission/replay, recording and identity
    reservation methods used by the transactional command service.
    """

    def scope_queryset(self, resource, scope_id):
        raise NotImplementedError

    def scope_fields(self, resource, scope_id):
        raise NotImplementedError


def integration():
    path = getattr(settings, 'NOTES_INTEGRATION', None)
    if not path:
        raise ImproperlyConfigured('Set NOTES_INTEGRATION to the installation-owned Notes integration.')
    return import_string(path)()
