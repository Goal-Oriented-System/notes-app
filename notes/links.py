from django.urls import reverse

from .url_context import url_context


_POSITIONAL_KEYS = {
    'detail': ('note_id',), 'edit_note': ('note_id',), 'delete_note': ('note_id',),
    'add_section': ('note_id',), 'edit_section': ('note_id', 'section_id'),
    'delete_section': ('note_id', 'section_id'), 'membership': ('note_id',),
    'rename_label': ('label_id',), 'delete_label': ('label_id',),
}


def link(request, name, *keys, **route_kwargs):
    match = request.resolver_match
    context = url_context(request)
    names = _POSITIONAL_KEYS.get(name, ())
    if len(keys) > len(names):
        raise TypeError(f'{name} accepts at most {len(names)} object keys')
    route_kwargs = {**dict(zip(names, keys)), **route_kwargs}
    kwargs = {**context.reverse_kwargs, **route_kwargs}
    return reverse(f'{match.namespace}:{name}', kwargs=kwargs)
