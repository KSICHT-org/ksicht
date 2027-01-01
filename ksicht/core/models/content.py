from django.contrib.auth.models import Group as UserGroup
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone
from imagekit.models import ImageSpecField
from imagekit.processors import ResizeToFill


class FlatPageMeta(models.Model):
    flatpage = models.OneToOneField(
        to="flatpages.FlatPage",
        on_delete=models.CASCADE,
        verbose_name="Stránka",
        related_name="metadata",
    )
    title = models.CharField("Titulek", max_length=255, blank=True)
    keywords = models.CharField(
        "Klíčová slova", help_text="Oddělujte čárkou", max_length=150, blank=True
    )
    description = models.TextField("Krátký popis", blank=True)
    allowed_groups = models.ManyToManyField(
        UserGroup,
        verbose_name="Povoleno pro tyto skupiny",
        help_text="Pokud zde něco zvolíte, stránka bude dostupná pouze pro "
        "uvedené skupiny. Pokud chcete nechat stránku dostupnou pro řešitele, "
        "nevyplňujte zde nic.",
        blank=True,
    )

    class Meta:
        verbose_name = "Metadata statické stránky"
        verbose_name_plural = "Metadata statických stránek"

    def __str__(self):
        return f"Metadata pro {self.flatpage}"

    def is_accessible_for(self, user):
        """Decide whether user should be allowed to display this page."""
        allowed_groups = self.allowed_groups.all()

        if len(allowed_groups) > 0 and (
            not user.is_authenticated
            or (
                not user.is_superuser
                and all(g not in allowed_groups for g in user.groups.all())
            )
        ):
            return False

        return True


class TeamMember(models.Model):
    name = models.CharField("Jméno", max_length=255)
    role = models.CharField("Role", blank=True, max_length=150)
    bio = models.TextField("Krátké představení", null=False, blank=False)
    image = models.ImageField(
        verbose_name="Obrázek",
        help_text="Použijte čtvercový formát",
        upload_to="lide/",
        null=False,
        blank=False,
    )
    image_thumbnail = ImageSpecField(
        source="image",
        processors=[ResizeToFill(700, 700)],
        format="JPEG",
        options={"quality": 70},
    )
    order = models.PositiveIntegerField(
        verbose_name="Pořadí",
        help_text="Čím nižší, tím dříve v seznamu.",
        default=0,
    )
    url_fb = models.URLField("Odkaz Facebook", blank=True)
    url_ig = models.URLField("Odkaz na Instagram", blank=True)
    url_other = models.URLField("Odkaz na vlastní web", blank=True)

    class Meta:
        verbose_name = "Člen KSICHT týmu"
        verbose_name_plural = "Členové KSICHT týmu"
        ordering = ("order",)

    def __str__(self):
        return str(self.name)


class AnnouncementQuerySet(models.QuerySet):
    def active(self, user=None):
        now = timezone.now()
        qs = (
            self.filter(is_active=True)
            .filter(models.Q(valid_from__isnull=True) | models.Q(valid_from__lte=now))
            .filter(models.Q(valid_to__isnull=True) | models.Q(valid_to__gte=now))
            .order_by("-created_at")
        )
        if user is None or not user.is_authenticated:
            qs = qs.filter(only_authenticated=False)
        return qs


class Announcement(models.Model):
    STYLE_CHOICES = (
        ("info", "Informace (modrá)"),
        ("warning", "Varování (žlutá / oranžová)"),
        ("danger", "Důležité upozornění (červená)"),
        ("success", "Úspěch (zelená)"),
        ("neutral", "Neutrální (světle šedá)"),
    )

    message = models.TextField(
        verbose_name="Zpráva oznámení",
        help_text="Podporuje formátování Markdown (tučné písmo, kurzíva, odkazy).",
    )
    style = models.CharField(
        verbose_name="Barevný styl",
        max_length=20,
        choices=STYLE_CHOICES,
        default="info",
    )
    is_active = models.BooleanField(
        verbose_name="Aktivní",
        default=True,
        db_index=True,
        help_text="Zaškrtněte pro zobrazení oznámení na webu.",
    )
    only_authenticated = models.BooleanField(
        verbose_name="Pouze pro přihlášené uživatele",
        default=False,
        help_text="Pokud je zaškrtnuto, banner se zobrazí pouze přihlášeným uživatelům.",
    )
    valid_from = models.DateTimeField(
        verbose_name="Zobrazovat od",
        null=True,
        blank=True,
        help_text="Volitelné. Ponechte prázdné pro okamžité zobrazení.",
    )
    valid_to = models.DateTimeField(
        verbose_name="Zobrazovat do",
        null=True,
        blank=True,
        help_text="Volitelné. Ponechte prázdné pro neomezenou platnost.",
    )
    dismissible = models.BooleanField(
        verbose_name="Lze skrýt křížkem",
        default=True,
        help_text="Uživatel si může banner skrýt kliknutím na křížek.",
    )
    link_url = models.CharField(
        verbose_name="Odkaz tlačítka (URL)",
        max_length=255,
        blank=True,
        help_text="Volitelné. Např. '/akce/' nebo celá URL.",
    )
    link_text = models.CharField(
        verbose_name="Text tlačítka",
        max_length=100,
        blank=True,
        help_text="Např. 'Více informací' nebo 'Přejít na přihlášku'.",
    )
    created_at = models.DateTimeField(
        verbose_name="Vytvořeno",
        auto_now_add=True,
    )
    updated_at = models.DateTimeField(
        verbose_name="Upraveno",
        auto_now=True,
    )

    objects = AnnouncementQuerySet.as_manager()

    class Meta:
        verbose_name = "Oznámení (banner)"
        verbose_name_plural = "Oznámení (bannery)"
        ordering = ("-created_at",)

    def clean(self):
        super().clean()
        url = (self.link_url or "").strip()
        if url and not (
            url.startswith(("http://", "https://", "/", "#"))
            and not url.startswith("//")
        ):
            raise ValidationError(
                {"link_url": "Odkaz musí začínat na http://, https:// nebo relativní cestou /."}
            )
        self.link_url = url

    def __str__(self):
        msg = self.message.strip()
        if len(msg) > 60:
            return msg[:57] + "..."
        return msg
