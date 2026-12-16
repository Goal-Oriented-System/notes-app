from django.urls import include, path

from work_history import inspection_urls
from apps.desk import views

# Keep the installed names, converters and view. Add the host login shell
# at the route boundary, including direct bookmarks and fragments.
history = [
    path(str(route.pattern), views.inspection_page(route.callback), name=route.name)
    for route in inspection_urls.urlpatterns
]

urlpatterns = [
    path('', views.page, name='home'),
    path('login/', views.SignIn.as_view(), name='login'),
    path('logout/', views.sign_out, name='logout'),
    path('new/<uuid:nonce>/', views.create, name='create'),
    path('join/<uuid:invitation>/', views.accept, name='accept'),
    path('api/v1/projects/<int:project_id>/', include('apps.notes.urls')),
    path('api/v1/', include('api.project_urls')),
    path('<slug:key>/', views.page, {'section': 'workspace'}, name='workspace'),
    path('<slug:key>/setup/', views.setup, name='setup'),
    path('<slug:key>/invite/', views.send_invite, name='invite'),
    path('<slug:key>/remove/<int:membership_id>/', views.remove, name='remove'),
    path('<slug:key>/cancel/<uuid:invitation>/', views.remove, name='cancel'),
    path('<slug:key>/grant/<int:membership_id>/<int:pid>/', views.grant, name='grant'),
    path('<slug:key>/goose/projects/', views.page, {'section': 'projects'}, name='desk-projects'),
    path('<slug:workspace>/history/', include((history, inspection_urls.app_name), namespace='audit')),
    path('<slug:key>/notes/<int:pid>/saved/<int:operation_id>/<int:change_id>/',
         views.page, {'section': 'saved'}, name='desk-saved'),
    path('<slug:key>/notes/<int:pid>/labels/<uuid:label_id>/',
         views.page, {'section': 'labels'}, name='desk-label'),
    path('<slug:key>/notes/', views.page, {'section': 'notes'}, name='desk-notes'),
    path('<slug:key>/notes/<int:pid>/<uuid:note_id>/', views.page, {'section': 'notes'}, name='desk-note'),
    path('<slug:key>/notes/<int:pid>/labels/', views.page, {'section': 'labels'}, name='desk-labels'),
    path('<slug:key>/notes/<int:pid>/', include('apps.notes.browser_urls')),
]
