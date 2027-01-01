import unicodedata
import uuid

from django.db import models


def normalize_search_text(value: str) -> str:
    """Lowercase, strip diacritics, and collapse whitespace for accent-insensitive search."""
    if not value:
        return ""
    decomposed = unicodedata.normalize("NFKD", value)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(stripped.lower().split())


_SECONDARY_CATEGORY_KEYWORDS = (
    ("gymnazium", ("gymnaz", "gymnasi")),
    ("lyceum", ("lyce",)),
    ("sou", ("stredni odborne uciliste", "stredne odborne uciliste", "uciliste", "sou ")),
    (
        "sos",
        (
            "stredni prumyslova",
            "stredna priemyselna",
            "stredni umeleckoprumyslova",
            "stredni odborna",
            "stredna odborna",
            "stredni pedagogicka",
            "stredni skola",
            "stredna skola",
            "sps ",
            "spsch",
            "sos ",
            "akademie",
        ),
    ),
)


def infer_school_category(x_code: str = "", full_name: str = "") -> str:
    """Infer school category; prefer secondary types over ZŠ for combined entities."""
    name = normalize_search_text(full_name)
    best_pos = None
    best_cat = None
    for cat, keywords in _SECONDARY_CATEGORY_KEYWORDS:
        for kw in keywords:
            pos = name.find(kw)
            if pos != -1 and (best_pos is None or pos < best_pos):
                best_pos = pos
                best_cat = cat
    if best_cat:
        return best_cat
    if any(kw in name for kw in ("zakladni skola", "zakladna skola")):
        return School.Category.ZS

    # C00 marks all CZ secondary schools (including SPŠ/SOŠ), so only use narrower fallback codes.
    code = (x_code or "").upper()
    if "E00" in code or "H2" in code:
        return School.Category.SOS
    if "B00" in code:
        return School.Category.ZS
    return School.Category.OTHER


class School(models.Model):
    class Country(models.TextChoices):
        CZ = "cz", "Česká republika"
        SK = "sk", "Slovensko"

    class Category(models.TextChoices):
        GYMNAZIUM = "gymnazium", "Gymnázium"
        SOS = "sos", "SOŠ"
        SOU = "sou", "SOU"
        LYCEUM = "lyceum", "Lyceum"
        ZS = "zs", "ZŠ"
        OTHER = "other", "Jiná"

    class Source(models.TextChoices):
        SEED = "seed", "Import (CSV)"
        MANUAL = "manual", "Ručně"
        PARTICIPANT = "participant", "Od účastníka"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    country = models.CharField(
        verbose_name="Stát",
        max_length=2,
        choices=Country.choices,
        default=Country.CZ,
        db_index=True,
    )
    external_id = models.CharField(
        verbose_name="Externí kód (RED_IZO / SK)",
        max_length=32,
        null=True,
        blank=True,
        db_index=True,
    )
    ico = models.CharField(
        verbose_name="IČO",
        max_length=16,
        null=True,
        blank=True,
        db_index=True,
    )
    full_name = models.CharField(verbose_name="Plný název", max_length=255)
    display_name = models.CharField(
        verbose_name="Zobrazovaný název",
        max_length=255,
        blank=True,
        default="",
        help_text="Pokud zůstane prázdný, použije se plný název.",
    )
    envelope_name = models.CharField(
        verbose_name="Název pro obálky",
        max_length=255,
        blank=True,
        default="",
    )
    school_category = models.CharField(
        verbose_name="Kategorie školy",
        max_length=20,
        choices=Category.choices,
        default=Category.OTHER,
        db_index=True,
    )
    street = models.CharField(
        verbose_name="Ulice a číslo",
        max_length=150,
        blank=True,
        default="",
    )
    city = models.CharField(verbose_name="Obec", max_length=100, db_index=True)
    zip_code = models.CharField(verbose_name="PSČ", max_length=12)
    email = models.EmailField(verbose_name="E-mail", null=True, blank=True)
    website = models.URLField(verbose_name="Web", null=True, blank=True)
    phone = models.CharField(verbose_name="Telefon", max_length=40, null=True, blank=True)
    is_listed = models.BooleanField(
        verbose_name="Zobrazovat v nabídce",
        default=True,
        db_index=True,
    )
    receive_envelopes = models.BooleanField(
        verbose_name="Zasílat obálky",
        default=True,
    )
    source = models.CharField(
        verbose_name="Zdroj",
        max_length=20,
        choices=Source.choices,
        default=Source.MANUAL,
    )
    search_text = models.CharField(
        max_length=512,
        blank=True,
        default="",
        editable=False,
    )
    created_at = models.DateTimeField(verbose_name="Přidáno", auto_now_add=True)
    updated_at = models.DateTimeField(verbose_name="Upraveno", auto_now=True)

    class Meta:
        verbose_name = "Škola"
        verbose_name_plural = "Školy"
        ordering = ("country", "city", "full_name")
        permissions = (
            ("review_school_requests", "Může schvalovat a slučovat uživatelem zadané školy"),
            ("export_schools", "Může exportovat školy do CSV"),
            ("import_schools", "Může importovat a porovnávat školy z CSV"),
        )

    @property
    def label(self) -> str:
        return self.display_name or self.full_name

    @property
    def envelope_display(self) -> str:
        return self.envelope_name or self.label

    def build_search_text(self) -> str:
        zip_compact = (self.zip_code or "").replace(" ", "")
        return normalize_search_text(
            f"{self.display_name} {self.full_name} {self.city} {self.zip_code} {zip_compact}"
        )[:512]

    def _normalize_fields(self):
        self.full_name = (self.full_name or "").strip()
        self.display_name = (self.display_name or "").strip()
        self.envelope_name = (self.envelope_name or "").strip()
        self.street = (self.street or "").strip()
        self.city = (self.city or "").strip()
        self.zip_code = (self.zip_code or "").strip()
        if self.external_id is not None:
            self.external_id = self.external_id.strip() or None
        if self.ico is not None:
            self.ico = self.ico.strip() or None
        if self.phone is not None:
            self.phone = self.phone.strip() or None
        if self.display_name and self.display_name == self.full_name:
            self.display_name = ""

    def clean(self):
        super().clean()
        self._normalize_fields()

    def save(self, *args, **kwargs):
        self._normalize_fields()
        self.search_text = self.build_search_text()
        if "update_fields" in kwargs and kwargs["update_fields"] is not None:
            fields = set(kwargs["update_fields"])
            if fields & {"full_name", "display_name", "city", "zip_code"}:
                fields.add("search_text")
            if "full_name" in fields or "display_name" in fields:
                fields.add("display_name")
            kwargs["update_fields"] = list(fields)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.city} | {self.label}"


class IgnoredSchoolDuplicate(models.Model):
    """Dismissed duplicate cluster key so verified distinct campuses stop reappearing."""

    pair_key = models.CharField(max_length=64, unique=True)
    label = models.CharField(max_length=255, blank=True, default="")
    created_by = models.ForeignKey(
        "core.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ignored_school_duplicates",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Ignorovaná duplicita školy"
        verbose_name_plural = "Ignorované duplicity škol"
        ordering = ("-created_at",)

    def __str__(self):
        return self.label or self.pair_key
