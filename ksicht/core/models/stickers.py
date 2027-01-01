from django.db import models

from .accounts import Participant


class StickerManager(models.Manager):
    def get_by_natural_key(self, nr):
        return self.get(nr=nr)


class Sticker(models.Model):
    class AssignmentLimit(models.TextChoices):
        UNLIMITED = "unlimited", "Neomezeně"
        ONCE_PER_GRADE = "once_per_grade", "Jednou za ročník"
        ONCE_IN_LIFETIME = "once_in_lifetime", "Jednou za život"

    title = models.CharField(
        verbose_name="Název", max_length=255, null=False, blank=False
    )
    description = models.TextField(verbose_name="Popis", null=True, blank=True)
    nr = models.PositiveSmallIntegerField(
        verbose_name="Číslo", null=False, db_index=True, unique=True
    )
    handpicked = models.BooleanField(
        verbose_name="Přiřazována ručně", default=True, null=False, db_index=True
    )
    assignment_limit = models.CharField(
        verbose_name="Omezení přiřazení",
        max_length=20,
        choices=AssignmentLimit.choices,
        default=AssignmentLimit.UNLIMITED,
        db_index=True,
    )

    objects = StickerManager()

    class Meta:
        verbose_name = "Nálepka"
        verbose_name_plural = "Nálepky"
        ordering = ("nr", "title")

    def __str__(self):
        return f"{self.nr} - {self.title}"

    def natural_key(self):
        return (self.nr,)


class StickerAssignment(models.Model):
    participant = models.ForeignKey(
        Participant, on_delete=models.CASCADE, related_name="sticker_assignments"
    )
    sticker = models.ForeignKey(
        Sticker, on_delete=models.CASCADE, related_name="assignments"
    )

    awarded_in_series = models.ForeignKey(
        "GradeSeries", on_delete=models.CASCADE, null=True, blank=True
    )
    awarded_for_submission = models.ForeignKey(
        "TaskSolutionSubmission", on_delete=models.CASCADE, null=True, blank=True
    )
    awarded_for_event = models.ForeignKey(
        "Event", on_delete=models.CASCADE, null=True, blank=True
    )

    awarded_at = models.DateTimeField(auto_now_add=True)
    ignore_limit = models.BooleanField(
        default=False,
        help_text="If true, this assignment does not count against the assignment limit (used for historical stickers).",
    )
    assigned_after_publication = models.BooleanField(
        default=False,
        help_text="If true, this sticker was assigned after the series results were already published.",
    )

    class Meta:
        verbose_name = "Přiřazená nálepka"
        verbose_name_plural = "Přiřazené nálepky"
        constraints = [
            models.UniqueConstraint(
                fields=["participant", "sticker", "awarded_in_series"],
                name="unique_sticker_per_series",
                condition=models.Q(
                    awarded_in_series__isnull=False,
                    awarded_for_submission__isnull=True,
                ),
            ),
            models.UniqueConstraint(
                fields=["participant", "sticker", "awarded_for_submission"],
                name="unique_sticker_per_submission",
                condition=models.Q(awarded_for_submission__isnull=False),
            ),
            models.UniqueConstraint(
                fields=["participant", "sticker", "awarded_for_event"],
                name="unique_sticker_per_event",
                condition=models.Q(awarded_for_event__isnull=False),
            ),
        ]
        ordering = ("-awarded_at",)

    def __str__(self):
        return f"Nálepka {self.sticker} pro {self.participant}"
