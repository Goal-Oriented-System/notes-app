from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.template.response import TemplateResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe
from django.contrib.staticfiles.storage import staticfiles_storage
from django.middleware.csrf import get_token

from .links import link
from .policy import policy, require_scope
from .services import NoteError, browse, read
from .url_context import url_context


def page(request, actor, scope_id, template, *, status=200, write=False, **values):
    require_scope(actor, scope_id, write=write)
    context = dict(values, scope=policy().display_scope(actor, scope_id), request=request,
                   user=request.user, csrf_token=get_token(request),
                   static_url=staticfiles_storage.url('notes/notes.css'),
                   base_template=getattr(settings, 'NOTES_BASE_TEMPLATE', 'notes/base.html'))
    response = TemplateResponse(request, template, context, status=status, using='jinja2')
    response.render()
    require_scope(actor, scope_id, write=write)
    return response


@never_cache
@login_required
@require_safe
def documents(request, scope_id=None, scope=None, note_id=None, section='notes', **route_values):
    context = url_context(request, scope=scope, scope_id=scope_id)
    if route_values.keys() - context.reverse_kwargs.keys():
        raise Http404
    scope, scope_id = context.scope, context.scope_id
    actor = policy().reader(request, scope_id, scope)
    require_scope(actor, scope_id)
    editable = policy().allowed(actor, scope_id, write=True) is True
    values = dict(section=section, editable=editable)
    try:
        if section == 'labels':
            values['labels'] = read(actor, scope_id, 'labels')
        elif note_id is not None:
            values['note'] = read(actor, scope_id, 'notes', note_id)
        else:
            query = request.GET.get('q', '')
            number = request.GET.get('page', '1')
            if (len(query) > 200 or '\x00' in query or not number.isascii() or not number.isdecimal()
                    or len(number) > 10):
                raise Http404
            values.update(query=query, notes=browse(actor, scope_id, query, int(number)))
    except NoteError:
        raise Http404 from None
    links = dict(index=link(request, 'index'), labels=link(request, 'labels'),
                 create_note=link(request, 'create_note'), create_label=link(request, 'create_label'))
    values['links'] = links
    if section == 'labels':
        values['label_rows'] = [dict(label=row, rename=link(request, 'rename_label', label_id=row['id']),
                                     delete=link(request, 'delete_label', label_id=row['id']))
                                for row in values.get('labels', [])]
    elif note_id is not None:
        note = values['note']
        values['note_links'] = dict(edit=link(request, 'edit_note', note_id=note['id']),
                                    membership=link(request, 'membership', note_id=note['id']),
                                    add_section=link(request, 'add_section', note_id=note['id']),
                                    delete=link(request, 'delete_note', note_id=note['id']))
        values['section_rows'] = [dict(part=part,
                                       edit=link(request, 'edit_section', note_id=note['id'],
                                                 section_id=part['id']),
                                       delete=link(request, 'delete_section', note_id=note['id'],
                                                   section_id=part['id']))
                                  for part in note['sections']]
    else:
        notes = values['notes']
        values['has_notes'] = notes.paginator.count > 0
        values['note_rows'] = [dict(item=item, url=link(request, 'detail', note_id=item['id']),
                                    preview=item['snippet'][:140] + ('...' if len(item['snippet']) > 140 else ''))
                               for item in notes]
        count = notes.paginator.count
        values['note_count_label'] = f"{count} note{'s' if count != 1 else ''}"
        values['has_pages'] = notes.has_other_pages()
        values['page_number'] = notes.number
        values['page_count'] = notes.paginator.num_pages
        previous = notes.previous_page_number() if notes.has_previous() else None
        following = notes.next_page_number() if notes.has_next() else None
        values['previous_url'] = _page_url(request, previous) if previous else None
        values['next_url'] = _page_url(request, following) if following else None
    response = page(request, actor, scope_id, 'notes/documents.html', **values)
    if editable and policy().allowed(actor, scope_id, write=True) is not True:
        raise PermissionDenied
    return response


def _page_url(request, number):
    query = request.GET.copy()
    query['page'] = str(number)
    return f'{request.path}?{query.urlencode()}'
