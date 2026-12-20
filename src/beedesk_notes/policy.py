"""Set NOTES_POLICY explicitly. Integrated hosts provide their own admission."""
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.utils.module_loading import import_string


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
