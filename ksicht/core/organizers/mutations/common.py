from django.core.exceptions import ValidationError


def get_or_error(queryset, error_msg: str, **filters):
    try:
        obj = queryset.filter(**filters).first()
    except (ValidationError, ValueError, TypeError):
        raise ValueError(error_msg)
    if obj is None:
        raise ValueError(error_msg)
    return obj
