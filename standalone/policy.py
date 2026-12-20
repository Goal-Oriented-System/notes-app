"""Private folder ownership and browser session policy for the standalone site."""

from contextlib import contextmanager

from django.core.exceptions import PermissionDenied
from django.db import transaction

from notes.policy import require_scope
from standalone.models import Folder


class OwnerPolicy:
    def allowed(self, actor, scope_id, *, write):
        return bool(actor and actor.is_authenticated and actor.pk and actor.is_active and
                    Folder.objects.filter(pk=scope_id, owner_id=actor.pk, owner__is_active=True).exists())

    def reader(self, request, scope_id, scope):
        if (scope is not None or 'Authorization' in request.headers
                or 'X-GOS-Token' in request.headers or not request.session.session_key):
            raise PermissionDenied
        return request.user

    def prepare(self, actor, scope_id, correction):
        return ''

    def display_scope(self, actor, scope_id):
        return Folder.objects.get(pk=scope_id)

    @contextmanager
    def writer(self, request, scope_id, scope, basis):
        if basis:
            raise PermissionDenied
        with transaction.atomic():
            actor = self.reader(request, scope_id, scope)
            yield actor, None
            require_scope(actor, scope_id, write=True)
