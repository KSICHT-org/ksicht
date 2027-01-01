import pytest

from ksicht.core.templatetags.czech_plurals import cz_plural


FORMS = "řešitel,řešitelé,řešitelů"


@pytest.mark.parametrize(
    ("count", "expected"),
    [
        (0, "řešitelů"),
        (1, "řešitel"),
        (2, "řešitelé"),
        (3, "řešitelé"),
        (4, "řešitelé"),
        (5, "řešitelů"),
        (11, "řešitelů"),
        (12, "řešitelů"),
        (21, "řešitelů"),
        (22, "řešitelů"),
        (100, "řešitelů"),
        (-1, "řešitel"),
        (-2, "řešitelé"),
        (-5, "řešitelů"),
        (None, "řešitelů"),
        ("3", "řešitelé"),
        ("invalid", "řešitelů"),
    ],
)
def test_cz_plural(count, expected):
    assert cz_plural(count, FORMS) == expected


def test_cz_plural_trims_whitespace():
    assert cz_plural(2, "úloha, úlohy, úloh") == "úlohy"


def test_cz_plural_invalid_forms_raises():
    with pytest.raises(ValueError):
        cz_plural(1, "úloha,úlohy")
