from django.urls import path

from .editor import editor

app_name = 'documents'


def command(route, action):
    return path(route, editor, {'action': action}, name=action)


urlpatterns = [
    command('new/', 'create_note'),
    command('<uuid:note_id>/edit/', 'edit_note'),
    command('<uuid:note_id>/delete/', 'delete_note'),
    command('<uuid:note_id>/sections/new/', 'add_section'),
    command('<uuid:note_id>/sections/<uuid:section_id>/edit/', 'edit_section'),
    command('<uuid:note_id>/sections/<uuid:section_id>/delete/', 'delete_section'),
    command('<uuid:note_id>/labels/', 'membership'),
    command('labels/new/', 'create_label'),
    command('labels/<uuid:label_id>/edit/', 'rename_label'),
    command('labels/<uuid:label_id>/delete/', 'delete_label'),
]
