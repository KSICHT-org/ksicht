from django import template

from ksicht.core.models.grades import Grade


register = template.Library()


@register.simple_tag
def grade_list(count=5):
    return Grade.objects.all()[:count]


@register.simple_tag
def elided_pages(paginator, number):
    return paginator.get_elided_page_range(number, on_each_side=2, on_ends=1)


@register.filter
def dict_get(d, key):
    """Look up a value in a dictionary by key."""
    if isinstance(d, dict):
        return d.get(key)
    return None


@register.filter
def negate(value):
    """Negate a numeric value."""
    try:
        return -value  # type: ignore
    except (TypeError, ValueError):
        return value
