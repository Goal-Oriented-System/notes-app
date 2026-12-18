"""Public transport keys stop here. Internal UUIDs belong to snapshots and commands."""

from django.urls import reverse
from django.urls.converters import UUIDConverter


class PublicKey(UUIDConverter):
    def to_python(self, value):
        key = super().to_python(value)
        if self.to_url(key) != value:
            raise ValueError('Noncanonical key')
        return key


def link(request, name, *keys):
    match = request.resolver_match
    parent = match.kwargs
    args = [parent['scope']] if 'scope' in parent else []
    return reverse(f'{match.namespace}:{name}', args=[*args, parent['folder_id'], *keys])
