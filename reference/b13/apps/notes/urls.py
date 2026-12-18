from django.urls import path

from .views import DetailRenderer, NotesViewSet

app_name = 'notes'


def route(resource=None, **commands):
    # Only explicitly listed verbs are routable. Every mutation enters the same service.
    methods = {verb: 'mutate' for verb in commands}
    if resource:
        methods['get'] = 'inspect'
    return NotesViewSet.as_view(methods, resource=resource, commands=commands)


def detail(resource):
    return NotesViewSet.as_view({'get': 'current_record'}, resource=resource, renderer_classes=[DetailRenderer])


history = NotesViewSet.as_view({'get': 'history'})

urlpatterns = [
    path('sessions/<int:session_id>/history', history, name='session-history'),
    path('history/<str:resource>/<uuid:object_id>', history, name='object-history'),
    path('receipts/<str:action>', NotesViewSet.as_view({'get': 'receipt'}), name='receipt'),
    path('notes/<uuid:object_id>/detail', detail('notes'), name='note-detail'),
    path('labels/<uuid:object_id>/detail', detail('labels'), name='label-detail'),
    path('notes', route('notes', post='create_note'), name='notes'),
    path('notes/<uuid:note_id>', route(
        'notes', put='replace_note', patch='edit_note', delete='delete_note',
    ), name='note'),
    path('notes/<uuid:note_id>/labels', route(post='membership'), name='membership'),
    path('notes/<uuid:note_id>/sections', route(post='add_section'), name='sections'),
    path('notes/<uuid:note_id>/sections/<uuid:section_id>', route(
        put='edit_section', patch='edit_section', delete='delete_section',
    ), name='section'),
    path('labels', route('labels', post='create_label'), name='labels'),
    path('labels/<uuid:label_id>', route(
        'labels', put='rename_label', patch='rename_label', delete='delete_label',
    ), name='label'),
]
