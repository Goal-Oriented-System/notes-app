"""Private folder ownership and browser session policy for the standalone site."""

from contextlib import contextmanager

from django.core.exceptions import PermissionDenied
from django.db import transaction

from beedesk_notes.model_resolution import get_folder_model
from beedesk_notes.policy import require_folder


class OwnerPolicy:
    def allowed(self, actor, folder_id, *, write):
        Folder = get_folder_model()
        return bool(actor and actor.is_authenticated and actor.pk and actor.is_active and
                    Folder.objects.filter(pk=folder_id, owner_id=actor.pk, owner__is_active=True).exists())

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
