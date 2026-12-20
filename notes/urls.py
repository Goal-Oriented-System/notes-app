from django.urls import path, register_converter

from .editor import editor
from .keys import LabelKey, NoteKey, SectionKey
from .pages import documents

app_name = 'documents'
register_converter(NoteKey, 'notes_key')
register_converter(SectionKey, 'notes_section')
register_converter(LabelKey, 'notes_label')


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
    command('<notes_key:note_id>/sections/<notes_section:section_id>/edit/', 'edit_section'),
    command('<notes_key:note_id>/sections/<notes_section:section_id>/delete/', 'delete_section'),
    command('<notes_key:note_id>/labels/', 'membership'),
    command('labels/new/', 'create_label'),
    command('labels/<notes_label:label_id>/edit/', 'rename_label'),
    command('labels/<notes_label:label_id>/delete/', 'delete_label'),
]
