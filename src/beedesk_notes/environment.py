"""Django Jinja environment for the shared Notes templates."""

from django.contrib.staticfiles.storage import staticfiles_storage
from django.urls import reverse
from jinja2 import ChoiceLoader, Environment, PackageLoader


def environment(**options):
    loader = options.get('loader')
    options['loader'] = ChoiceLoader([loader, PackageLoader('beedesk_notes', 'templates')]
                                     if loader is not None else
                                     [PackageLoader('beedesk_notes', 'templates')])
    env = Environment(**options)
    env.globals.update(static=staticfiles_storage.url, url=reverse)
    return env
