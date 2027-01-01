from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify

from .accounts import User
from .stickers import Sticker


class EventAttendee(models.Model):
    user = models.ForeignKey(User, verbose_name="Účastník", on_delete=models.CASCADE)
    event = models.ForeignKey(
        "core.Event", verbose_name="Akce", on_delete=models.CASCADE
    )
    signup_date = models.DateTimeField(
        auto_now_add=True,
        verbose_name="Datum přihlášky",
        help_text="Bude využito při vyhodnocování náhradníků.",
    )
    user_birth_date = models.DateField(
        verbose_name="Poskytnuté datum narození",
        help_text="Hodnota v momentě přihlášení na akci.",
        null=True,
        blank=True,
    )
    user_phone = models.CharField(
        verbose_name="Poskytnuté telefonní číslo",
        help_text="Hodnota v momentě přihlášení na akci.",
        max_length=20,
        null=True,
        blank=True,
    )

    class Meta:
        verbose_name = "Přihláška na akci"
        verbose_name_plural = "Přihlášky na akce"
        ordering = ("signup_date",)
        unique_together = ("user", "event")

    def __str__(self):
        return f"{self.user.get_full_name()} chce jet na {self.event}"


class EventQuerySet(models.QuerySet):
    def visible_to(self, user):
        if user is not None and user.is_authenticated:
            return self.filter(models.Q(is_public=True) | models.Q(visible_to=user))
        return self.filter(is_public=True)

    def future(self, current=None):
        current_date = current or timezone.localdate()
        return self.filter(end_date__gte=current_date)

    def past(self, current=None):
        current_date = current or timezone.localdate()
        return self.filter(end_date__lt=current_date)

    def accepting_enlistments(self):
        return self.filter(enlistment_enabled=True)


class Event(models.Model):
    title = models.CharField(verbose_name="Název", max_length=150, null=False)
    description = models.TextField(verbose_name="Popis", null=False, blank=True)
    place = models.CharField(verbose_name="Místo konání", max_length=150, null=True)
    start_date = models.DateField(
        verbose_name="Začíná",
        null=False,
        blank=False,
        db_index=True,
    )
    end_date = models.DateField(
        verbose_name="Končí",
        null=False,
        blank=False,
        db_index=True,
    )
    capacity = models.PositiveSmallIntegerField(
        verbose_name="Doporučený max. počet účastníků", null=True, blank=True
    )
    enlistment_message = models.TextField(
        verbose_name="Zpráva po přihlášení", null=False, blank=True
    )
    enlistment_enabled = models.BooleanField(
        verbose_name="Přihlášení je umožněno", default=False
    )
    require_birth_date = models.BooleanField(
        verbose_name="Vyžadovat vyplnění data narození",
        help_text="Pokud je zaškrtnuto, účastník bude muset nejprve ve svém profilu vyplnit datum narození. Vyplněná "
        "hodnota bude pak uložena u přihlášky pro případ, že účastník hodnotu posléze opět smaže.",
        default=False,
    )
    require_phone_number = models.BooleanField(
        verbose_name="Vyžadovat vyplnění telefonního čísla",
        help_text="Pokud je zaškrtnuto, účastník bude muset nejprve ve svém profilu vyplnit telefonní číslo. Vyplněná "
        "hodnota bude pak uložena u přihlášky pro případ, že účastník hodnotu posléze opět smaže.",
        default=False,
    )
    is_public = models.BooleanField(
        verbose_name="Veřejná akce",
        help_text="Neveřejné akce se zobrazí jen níže uvedeným osobám.",
        default=True,
    )
    publish_occupancy = models.BooleanField(
        verbose_name="Zveřejnit počet účastníků",
        help_text="Pokud je zaškrtnuto, u akce se zobrazí kapacita i aktuální "
        "obsazenost.",
        default=True,
    )
    attendees = models.ManyToManyField(
        User, verbose_name="Účastníci", blank=True, through=EventAttendee
    )
    visible_to = models.ManyToManyField(
        User,
        verbose_name="Viditelné pro tyto uživatele",
        help_text="Využijte pro neveřejné akce. Pokud je akce neveřejná, bude "
        "se zobrazovat jen zde vybraným uživatelům. U veřejných akcí se "
        "nezohledňuje.",
        related_name="private_events",
        blank=True,
    )
    reward_stickers = models.ManyToManyField(
        Sticker,
        verbose_name="Nálepky pro účastníky",
        blank=True,
        help_text="Každý účastník získá zvolené nálepky. Uděleny budou v rámci "
        "série, která datumově následuje po akci.",
        related_name="event_uses",
    )

    objects = EventQuerySet.as_manager()

    class Meta:
        verbose_name = "Akce"
        verbose_name_plural = "Akce"
        ordering = ("-start_date",)
        permissions = (("export_event_attendees", "Export účastníků akce"),)

    def __str__(self):
        return str(self.title)

    def _build_url(self, name):
        return reverse(name, kwargs={"pk": self.pk, "slug": slugify(self.title)})

    def get_absolute_url(self):
        return self._build_url("core:event_detail")

    def get_enlist_url(self):
        return self._build_url("core:event_enlist")

    def get_export_url(self):
        return self._build_url("core:event_attendees_export")

    @property
    def is_accepting_enlistments(self):
        return self.enlistment_enabled and timezone.localdate() <= self.end_date

    def ordered_attendees(self):
        """Return EventAttendee rows explicitly ordered by signup_date."""
        return EventAttendee.objects.filter(event=self).order_by("signup_date")

    def confirmed_attendee_user_ids(self) -> list[int]:
        """Return user IDs holding confirmed seats (empty when capacity is unset or 0)."""
        if not self.capacity or self.capacity <= 0:
            return []
        return list(
            self.ordered_attendees().values_list("user_id", flat=True)[: self.capacity]
        )

    def free_places_for(self, attendee_count: int) -> int:
        if not self.capacity or self.capacity <= 0:
            return 0
        return max(0, self.capacity - attendee_count)

    def is_rank_substitute(self, rank: int) -> bool:
        """Return True if a 1-indexed signup rank exceeds event capacity."""
        if not self.capacity or self.capacity <= 0:
            return True
        return rank > self.capacity
