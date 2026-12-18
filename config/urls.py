from django.contrib.auth import views
from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.urls import include, path, register_converter
from django.views.decorators.cache import never_cache

from beedesk_notes.keys import FolderKey
from beedesk_notes.models import Folder


@never_cache
@login_required
def home(request):
    return render(request, 'home.html', {'folders': Folder.objects.filter(owner=request.user).order_by('name', 'pk')})


register_converter(FolderKey, 'notes_folder')
urlpatterns = [
    path('', home, name='home'),
    path('login/', views.LoginView.as_view(template_name='login.html'), name='login'),
    path('logout/', views.LogoutView.as_view(next_page='login'), name='logout'),
    path('folders/<notes_folder:folder_id>/', include('beedesk_notes.urls')),
]
