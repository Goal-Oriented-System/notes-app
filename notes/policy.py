"""Installation-owned access and browser session policy."""
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.utils.module_loading import import_string


def policy():
    path = getattr(settings, 'NOTES_POLICY', None)
    if not path:
        raise PermissionDenied
    return import_string(path)()


def require_scope(actor, scope_id, *, write=False):
    if type(scope_id) is not int or not 0 < scope_id < 2**63:
        raise PermissionDenied
    if policy().allowed(actor, scope_id, write=write) is not True:
        raise PermissionDenied
