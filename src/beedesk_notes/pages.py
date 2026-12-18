from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .models import Folder
from .policy import policy, require_folder
from .services import NoteError, browse, read


def page(request, actor, folder_id, template, *, status=200, write=False, **values):
    require_folder(actor, folder_id, write=write)
    context = dict(values, folder=Folder.objects.get(pk=folder_id),
                   base_template=getattr(settings, 'NOTES_BASE_TEMPLATE', 'notes/base.html'))
    response = render(request, template, context, status=status)
    require_folder(actor, folder_id, write=write)
    return response


@never_cache
@login_required
@require_safe
def documents(request, folder_id, scope=None, note_id=None, section='notes'):
    actor = policy().reader(request, folder_id, scope)
    require_folder(actor, folder_id)
    editable = policy().allowed(actor, folder_id, write=True) is True
    values = dict(section=section, editable=editable)
    try:
        if section == 'labels':
            values['labels'] = read(actor, folder_id, 'labels')
        elif note_id is not None:
            values['note'] = read(actor, folder_id, 'notes', note_id)
        else:
            query = request.GET.get('q', '')
            number = request.GET.get('page', '1')
            if (len(query) > 200 or '\x00' in query or not number.isascii() or not number.isdecimal()
                    or len(number) > 10):
                raise Http404
            values.update(query=query, notes=browse(actor, folder_id, query, int(number)))
    except NoteError:
        raise Http404 from None
    response = page(request, actor, folder_id, 'notes/documents.html', **values)
    if editable and policy().allowed(actor, folder_id, write=True) is not True:
        raise PermissionDenied
    return response
