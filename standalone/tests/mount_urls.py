"""Test host URL configuration for Notes mounted without a scope path segment."""

from django.urls import include, path

from notes import urls as notes_urls


def mounted_context(request):
    values = request.resolver_match.kwargs
    return {
        'scope': None,
        'scope_id': values['folder_id'],
        'reverse_kwargs': {
            'workspace_key': values['workspace_key'],
            'folder_id': values['folder_id'],
        },
    }


urlpatterns = [
    path('', include('standalone.urls')),
    path('o/<slug:workspace_key>/projects/<notes_scope:folder_id>/notes/',
         include(notes_urls, namespace='shared_notes')),
    path('p/<slug:workspace_key>/projects/<notes_scope:folder_id>/notes/',
         include(notes_urls, namespace='personal_notes')),
]
