from django.urls import reverse


def link(request, name, *keys):
    match = request.resolver_match
    parent = match.kwargs
    args = [parent['scope']] if 'scope' in parent else []
    return reverse(f'{match.namespace}:{name}', args=[*args, parent['folder_id'], *keys])
