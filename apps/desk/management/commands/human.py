from getpass import getpass

from django.contrib.auth import get_user_model
from django.contrib.auth.forms import UserCreationForm
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.desk.accounts import register


class Command(BaseCommand):
    help = 'Register a human, or explicitly provision an existing human by name.'

    def add_arguments(self, parser):
        parser.add_argument('username')
        parser.add_argument('--backfill-confirmed-human', action='store_true')

    def handle(self, username, backfill_confirmed_human, **options):
        if backfill_confirmed_human:
            try:
                user = get_user_model().objects.get(username=username)
            except get_user_model().DoesNotExist as exc:
                raise CommandError('Unknown account.') from exc
        else:
            form = UserCreationForm(dict(username=username, password1=getpass('Password: '),
                                         password2=getpass('Confirm password: ')))
            if not form.is_valid():
                raise CommandError(form.errors.as_text())
        with transaction.atomic():
            register(user if backfill_confirmed_human else form.save())
        self.stdout.write('Personal workspace ready.')
