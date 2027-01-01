import logging

from cuser.models import AbstractCUser
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.dispatch import receiver
from django.utils import timezone
from django_registration.signals import user_activated

from ..constants import SCHOOL_YEAR_CHOICES

logger = logging.getLogger(__name__)


class User(AbstractCUser):
    def __str__(self):
        return f"{self.get_full_name()} <{self.get_username()}>"

    def is_participant(self):
        return Participant.objects.filter(user=self).exists()

    def is_applied_in_current_grade(self):
        from .grades import Grade
        from .submissions import GradeApplication

        if not self.is_participant():
            return False
        current_grade = Grade.objects.get_current()
        if not current_grade:
            return False
        return GradeApplication.objects.filter(
            grade=current_grade, participant=self.participant_profile
        ).exists()


@receiver(user_activated)
def create_grade_application(sender, user: User, **kwargs):
    from .grades import Grade

    if not user.is_participant():
        logger.error("User %r has been activated but has no participant profile", user)
        return

    participant = user.participant_profile
    if participant.school_year == Participant.GRADE_CHOICES[0][0]:
        return

    if current_grade := Grade.objects.get_current():
        participant.applications.add(
            current_grade,
            through_defaults={"participant_current_grade": participant.school_year},
        )


class ParticipantManager(models.Manager):
    def active_in_series(self, current_series):
        """Return active participants for series.

        - Everyone who has submitted a solution
        - Everyone who has filed a GradeApplication after the previous
          GradeSeries deadline and before the current GradeSeries deadline
        """
        from .submissions import GradeApplication

        grade = current_series.grade
        grade.prefetch_series()
        grade_series = list(grade.series.all())

        current_series_index = grade_series.index(current_series)

        # All applications in grade with some submission
        applications_with_submission = GradeApplication.objects.filter(
            grade=grade,
        ).exclude(solution_submissions=None)

        # Has applied in this grade and has some submission
        query = models.Q(gradeapplication__in=applications_with_submission)

        if current_series_index != 0:
            previous_series = grade_series[current_series_index - 1]

            # Has applied after previous series
            applications_in_deadline_range = GradeApplication.objects.filter(
                grade=grade,
                created_at__range=(
                    previous_series.submission_deadline,
                    current_series.submission_deadline,
                ),
            )

            query = query | models.Q(
                gradeapplication__in=applications_in_deadline_range
            )

        return self.filter(query).distinct()


class Participant(models.Model):
    COUNTRY_CHOICES = (
        ("other", "-- jiný --"),
        ("cz", "Česká republika"),
        ("sk", "Slovensko"),
    )
    GRADE_CHOICES = SCHOOL_YEAR_CHOICES

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        primary_key=True,
        related_name="participant_profile",
    )

    phone = models.CharField(
        verbose_name="Telefon", max_length=20, null=True, blank=True
    )
    birth_date = models.DateField(
        verbose_name="Datum narození",
        max_length=20,
        null=True,
        blank=True,
    )
    street = models.CharField(
        verbose_name="Ulice a číslo popisné/orientační", max_length=100, null=False
    )
    city = models.CharField(verbose_name="Obec", max_length=100, null=False)
    zip_code = models.CharField(verbose_name="PSČ", max_length=10, null=False)
    country = models.CharField(
        verbose_name="Stát", max_length=10, null=False, choices=COUNTRY_CHOICES
    )

    school = models.ForeignKey(
        "core.School",
        verbose_name="Škola",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="participants",
    )
    school_year = models.CharField(
        verbose_name="Ročník",
        max_length=5,
        null=False,
        choices=GRADE_CHOICES,
    )

    school_alt_name = models.CharField(
        verbose_name="Název školy", max_length=80, null=True, blank=True
    )
    school_alt_street = models.CharField(
        verbose_name="Ulice školy", max_length=100, null=True, blank=True
    )
    school_alt_city = models.CharField(
        verbose_name="Obec školy", max_length=100, null=True, blank=True
    )
    school_alt_zip_code = models.CharField(
        verbose_name="PSČ školy", max_length=10, null=True, blank=True
    )

    brochures_by_mail = models.BooleanField(
        verbose_name="Zasílat brožury poštou", default=True
    )

    applications = models.ManyToManyField(
        "Grade",
        verbose_name="Přihlášky",
        related_name="participants",
        blank=True,
        through="GradeApplication",
    )

    objects = ParticipantManager()

    class Meta:
        verbose_name = "Řešitel"
        verbose_name_plural = "Řešitelé"
        permissions = (
            ("can_hijack", "Může se přepnout na jiného uživatele"),
            ("send_email", "Může odesílat e-maily"),
        )

    @property
    def school_name(self):
        if self.school_id:
            return self.school.label
        return self.school_alt_name or ""

    @property
    def school_display(self):
        if self.school_id:
            return f"{self.school.city} | {self.school.label}"
        if self.school_alt_city and self.school_alt_name:
            return f"{self.school_alt_city} | {self.school_alt_name}"
        return self.school_alt_city or self.school_alt_name or ""

    def __str__(self):
        return f"Profil účastníka pro <{self.user}>"

    def get_full_name(self):
        return f"{self.user.get_full_name() or self.user.email}"


def parse_user_agent(ua: str) -> tuple[str, bool]:
    """Return (short 'Browser · OS' label, is_mobile) with zero external deps."""
    raw = ua or ""
    low = raw.lower()
    if "edg/" in low:
        browser = "Edge"
    elif "opr/" in low or "opera" in low:
        browser = "Opera"
    elif "chrome/" in low or "crios/" in low:
        browser = "Chrome"
    elif "firefox/" in low or "fxios/" in low:
        browser = "Firefox"
    elif "safari/" in low:
        browser = "Safari"
    else:
        browser = ""

    is_mobile = False
    if "iphone" in low or "ipad" in low or "ipod" in low:
        os_name = "iPadOS" if "ipad" in low else "iOS"
        is_mobile = "ipad" not in low
    elif "android" in low:
        os_name = "Android"
        is_mobile = True
    elif "windows" in low:
        os_name = "Windows"
    elif "mac os x" in low or "macintosh" in low:
        os_name = "macOS"
    elif "linux" in low:
        os_name = "Linux"
    else:
        os_name = ""

    if browser and os_name:
        return f"{browser} · {os_name}", is_mobile
    return browser or os_name or "Neznámé zařízení", is_mobile


class UserSession(models.Model):
    session = models.OneToOneField(
        "sessions.Session",
        on_delete=models.CASCADE,
        primary_key=True,
        related_name="user_session",
    )
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="user_sessions",
    )
    user_agent = models.CharField(max_length=512, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ("-last_seen_at",)
        verbose_name = "Aktivní relace"
        verbose_name_plural = "Aktivní relace"

    @property
    def device_label(self) -> str:
        return parse_user_agent(self.user_agent)[0]

    @property
    def is_mobile(self) -> bool:
        return parse_user_agent(self.user_agent)[1]

    def __str__(self):
        return f"{self.user} – {self.device_label}"


class UserSpark(models.Model):
    users = models.ManyToManyField(
        User,
        related_name="ui_sparks",
        blank=True,
    )
    emoji = models.CharField(max_length=16)
    messages = models.JSONField(default=list, blank=True)
    chance_pct = models.PositiveSmallIntegerField(
        default=25,
        validators=[MinValueValidator(1), MaxValueValidator(100)],
    )
    is_enabled = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Spark"
        verbose_name_plural = "Sparks"
        ordering = ("-updated_at",)

    def __str__(self):
        return self.emoji
