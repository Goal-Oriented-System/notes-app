from django.urls import reverse

from .url_context import url_context


def link(request, name, **route_kwargs):
    match = request.resolver_match
    context = url_context(request)
    kwargs = {**context.reverse_kwargs, **route_kwargs}
    return reverse(f'{match.namespace}:{name}', kwargs=kwargs)
