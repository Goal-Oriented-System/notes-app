from django.contrib.auth.management.commands.createsuperuser import Command as CreateSuperuser
from django.db import transaction
from django.db.models.signals import post_save

from apps.desk.accounts import register


class Command(CreateSuperuser):
    """Only the explicit operator command confirms human registration."""

    @transaction.atomic
    def handle(self, *args, **options):
        def provision(sender, instance, created, **kwargs):
            if created and instance.is_superuser:
                register(instance)

        post_save.connect(provision, sender=self.UserModel)
        try:
            return super().handle(*args, **options)
        finally:
            post_save.disconnect(provision, sender=self.UserModel)
