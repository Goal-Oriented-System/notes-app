"""Resolve the installation-owned scope and route parameters for this request."""

from dataclasses import dataclass

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.utils.module_loading import import_string


@dataclass(frozen=True)
class URLContext:
    scope: str | None
    scope_id: object
    reverse_kwargs: dict


def url_context(request, *, scope=None, scope_id=None):
    """Return scope and reverse parameters, with the legacy folder route as default.

    A host may set NOTES_URL_CONTEXT to a callable taking the request and
    returning ``scope``, ``scope_id`` and ``reverse_kwargs``. The latter are
    named parameters from the host's mount route, so Notes links can reverse
    directly beneath a project or workspace path.
    """
    resolver = getattr(settings, 'NOTES_URL_CONTEXT', None)
    if resolver:
        values = import_string(resolver)(request)
        if not isinstance(values, dict) or 'scope_id' not in values:
            raise ImproperlyConfigured('NOTES_URL_CONTEXT must return scope_id and route context.')
        resolved_scope = values.get('scope', scope)
        resolved_id = values['scope_id']
        reverse_kwargs = values.get('reverse_kwargs')
        if reverse_kwargs is None:
            reverse_kwargs = {'scope_id': resolved_id}
        if not isinstance(reverse_kwargs, dict):
            raise ImproperlyConfigured('NOTES_URL_CONTEXT reverse_kwargs must be a mapping.')
        return URLContext(resolved_scope, resolved_id, dict(reverse_kwargs))

    route_values = request.resolver_match.kwargs
    if scope_id is None:
        scope_id = route_values.get('scope_id')
    if scope_id is None:
        raise ImproperlyConfigured('A scoped Notes URL needs scope_id or NOTES_URL_CONTEXT.')
    if scope is None:
        scope = route_values.get('scope')
    reverse_kwargs = {'scope_id': scope_id}
    if scope is not None:
        reverse_kwargs['scope'] = scope
    return URLContext(scope, scope_id, reverse_kwargs)
