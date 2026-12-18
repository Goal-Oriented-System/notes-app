"""Set NOTES_POLICY explicitly. Integrated hosts provide their own admission."""
from contextlib import contextmanager

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils.module_loading import import_string

from work_history.operations import local_write

from .models import Folder


def policy():
    path = getattr(settings, 'NOTES_POLICY', None)
    if not path:
        raise PermissionDenied
    return import_string(path)()


def require_folder(actor, folder_id, *, write=False):
    if type(folder_id) is not int or not 0 < folder_id < 2**63:
        raise PermissionDenied
    if policy().allowed(actor, folder_id, write=write) is not True:
        raise PermissionDenied


class OwnerPolicy:
    """Private folder example. No implied access for staff or global permissions."""

    def allowed(self, actor, folder_id, *, write):
        return bool(actor and actor.is_authenticated and actor.pk and actor.is_active and
                    Folder.objects.filter(pk=folder_id, owner_id=actor.pk, owner__is_active=True).exists())

    def admit(self, actor, folder_id, context, **command):
        if context is not None:
            raise PermissionDenied
        return local_write(actor_key=f'user:{actor.pk}', scope=f'notes.folder:{folder_id}',
                           authorize=lambda op: self.allowed(actor, folder_id, write=True), **command)

    def reader(self, request, folder_id, scope):
        if (scope is not None or 'Authorization' in request.headers
                or 'X-GOS-Token' in request.headers or not request.session.session_key):
            raise PermissionDenied
        return request.user

    def prepare(self, actor, folder_id, correction):
        return ''

    @contextmanager
    def writer(self, request, folder_id, scope, basis):
        if basis:
            raise PermissionDenied
        with transaction.atomic():
            actor = self.reader(request, folder_id, scope)
            yield actor, None
            require_folder(actor, folder_id, write=True)
