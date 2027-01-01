from django import template


register = template.Library()


@register.inclusion_tag("core/includes/sticker.html", takes_context=True)
def sticker(
    context,
    sticker,
    grayed_out=False,
    limit_label="",
    force_link_color=False,
    after_publication=False,
    remove_url="",
    remove_assignment_id="",
):
    return {
        "nr": sticker.nr,
        "title": sticker.title,
        "automatic": not sticker.handpicked,
        "grayed_out": grayed_out,
        "limit_label": limit_label,
        "force_link_color": force_link_color,
        "after_publication": after_publication,
        "remove_url": remove_url,
        "remove_assignment_id": remove_assignment_id,
        "csrf_token": context.get("csrf_token"),
    }
