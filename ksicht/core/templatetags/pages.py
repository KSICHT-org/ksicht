from django import template
from django.contrib.flatpages.models import FlatPage
from django.core.cache import cache


register = template.Library()


@register.simple_tag(takes_context=True)
def pages_by_prefix(context, prefix):
    cache_key = f"pages_by_prefix::{prefix}"
    matching_pages = cache.get(cache_key)

    if matching_pages is None:
        matching_pages = list(
            FlatPage.objects.filter(url__startswith=prefix).prefetch_related(
                "metadata__allowed_groups"
            )
        )
        cache.set(cache_key, matching_pages, 120)

    return [
        p
        for p in matching_pages
        if not hasattr(p, "metadata") or p.metadata.is_accessible_for(context["user"])
    ]


@register.simple_tag
def group_pages_by_visibility(pages):
    public_pages = []
    internal_pages = []
    for p in pages:
        meta = getattr(p, "metadata", None)
        if meta and meta.allowed_groups.all():
            internal_pages.append(p)
        else:
            public_pages.append(p)
    return {"public": public_pages, "internal": internal_pages}
