from django import template

from ..links import link

register = template.Library()


@register.simple_tag(takes_context=True)
def notes_url(context, name, *keys):
    return link(context['request'], name, *keys)
