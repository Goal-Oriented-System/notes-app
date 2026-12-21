"""Test host URL configuration for Notes mounted without a scope path segment."""

from django.urls import include, path

from notes import urls as notes_urls


def mounted_context(request):
    values = request.resolver_match.kwargs
    from standalone.models import Folder
    folder = Folder.objects.get(owner=request.user)
    return {
        'scope': None,
        'scope_id': folder.pk,
        'reverse_kwargs': {
            'workspace_key': values['workspace_key'],
            'project_key': values['project_key'],
        },
    }


urlpatterns = [
    path('', include('standalone.urls')),
    path('o/<slug:workspace_key>/<slug:project_key>/notes/',
         include(notes_urls, namespace='shared_notes')),
    path('p/<slug:workspace_key>/<slug:project_key>/notes/',
         include(notes_urls, namespace='personal_notes')),
    path('scoped/<str:scope>/<notes_scope:scope_id>/notes/',
         include(notes_urls, namespace='scoped_notes')),
]
