from django.contrib.auth.forms import AuthenticationForm
from django.core.exceptions import ValidationError
from django.core.management.base import CommandError

from api.access import AccessDenied
from api.models import BotIdentity
from api.users import API_USERNAME
from api.workspaces import provision_personal, setup_workspace


def human(user):
    return (user.is_active and user.username not in (API_USERNAME, 'system')
            and not BotIdentity.objects.filter(user=user).exists())


class LoginForm(AuthenticationForm):
    def confirm_login_allowed(self, user):
        if not human(user):
            raise ValidationError('Account unavailable.')


def register(user):
    try:
        setup_workspace(user, provision_personal(user).pk)
    except AccessDenied as exc:
        raise CommandError('Human registration unavailable.') from exc
