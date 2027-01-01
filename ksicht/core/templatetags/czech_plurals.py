from django import template

register = template.Library()


@register.filter
def cz_plural(count, forms):
    """Return the Czech plural form from 'one,few,many' for count."""
    parts = [part.strip() for part in forms.split(",")]
    if len(parts) != 3:
        raise ValueError("cz_plural requires 3 comma-separated forms: 'one,few,many'")

    if count is None:
        n = 0
    else:
        try:
            n = abs(int(count))
        except (TypeError, ValueError):
            n = 0

    if n == 1:
        return parts[0]
    if 2 <= n <= 4:
        return parts[1]
    return parts[2]
