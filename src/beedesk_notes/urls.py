from django.urls import path, register_converter

from .editor import editor
from .links import PublicKey
from .pages import documents

app_name = 'documents'
register_converter(PublicKey, 'notes_key')


def command(route, action):
    return path(route, editor, {'action': action}, name=action)


urlpatterns = [
    path('', documents, name='index'),
    path('labels/', documents, {'section': 'labels'}, name='labels'),
    path('<notes_key:note_id>/', documents, name='detail'),
    command('new/', 'create_note'),
    command('<notes_key:note_id>/edit/', 'edit_note'),
    command('<notes_key:note_id>/delete/', 'delete_note'),
    command('<notes_key:note_id>/sections/new/', 'add_section'),
    command('<notes_key:note_id>/sections/<notes_key:section_id>/edit/', 'edit_section'),
    command('<notes_key:note_id>/sections/<notes_key:section_id>/delete/', 'delete_section'),
    command('<notes_key:note_id>/labels/', 'membership'),
    command('labels/new/', 'create_label'),
    command('labels/<notes_key:label_id>/edit/', 'rename_label'),
    command('labels/<notes_key:label_id>/delete/', 'delete_label'),
]
