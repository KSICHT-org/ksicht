from django import template

from ksicht.markdown import markdownify

register = template.Library()


@register.filter(name="markdown")
def markdown_filter(value):
    return markdownify(value)
