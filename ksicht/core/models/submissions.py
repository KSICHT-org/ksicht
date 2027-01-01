import logging
import tempfile

from django.core.files.base import File
from django.db import models

from ksicht.pdf import prepare_submission_for_export

from ..constants import SCHOOL_YEAR_CHOICES
from .accounts import Participant, User
from .grades import Grade, Task

logger = logging.getLogger(__name__)


class GradeApplication(models.Model):
    GRADE_CHOICES = SCHOOL_YEAR_CHOICES

    grade = models.ForeignKey(
        Grade, on_delete=models.CASCADE, related_name="applications"
    )
    participant = models.ForeignKey(Participant, on_delete=models.PROTECT)
    participant_current_grade = models.CharField(
        verbose_name="Ročník", max_length=10, null=True, choices=GRADE_CHOICES
    )
    created_at = models.DateTimeField(verbose_name="Datum vytvoření", auto_now_add=True)

    class Meta:
        verbose_name = "Přihláška do ročníku"
        verbose_name_plural = "Přihlášky do ročníku"
        constraints = [
            models.UniqueConstraint(
                fields=["grade", "participant"],
                name="unique_application_per_grade_participant",
            ),
        ]

    def __str__(self):
        return f"Přihláška <{self.participant.user}> do ročníku <{self.grade}> z {self.created_at}"


class TaskSolutionSubmission(models.Model):
    application = models.ForeignKey(
        GradeApplication,
        verbose_name="Přihláška",
        null=False,
        blank=False,
        on_delete=models.CASCADE,
        related_name="solution_submissions",
    )
    task = models.ForeignKey(
        Task,
        verbose_name="Úloha",
        null=False,
        blank=False,
        on_delete=models.PROTECT,
        related_name="solution_submissions",
    )
    # If file is NULL, it means that the solution has been submitted by post
    file = models.FileField(
        verbose_name="Soubor s řešením",
        upload_to="rocniky/reseni/",
        null=True,
        blank=True,
    )
    file_for_export_normal = models.FileField(
        verbose_name="Soubor s řešením připravený pro export (bez duplexu)",
        upload_to="rocniky/reseni-pro-export/",
        null=True,
        blank=True,
    )
    file_for_export_duplex = models.FileField(
        verbose_name="Soubor s řešením připravený pro export (s duplexem)",
        upload_to="rocniky/reseni-pro-export/",
        null=True,
        blank=True,
    )
    score = models.DecimalField(
        verbose_name="Skóre", max_digits=5, decimal_places=2, null=True, blank=True
    )
    submitted_at = models.DateTimeField(verbose_name="Datum nahrání", auto_now_add=True)

    class Meta:
        verbose_name = "Odevzdané řešení"
        verbose_name_plural = "Odevzdaná řešení"
        unique_together = ("application", "task")
        permissions = (
            ("change_solution_submission_presence", "Úprava stavu odevzdání řešení"),
            ("scoring", "Bodování"),
        )

    def __str__(self):
        try:
            task_str = str(self.task)
        except Exception:
            task_str = f"(chybějící úloha {self.task_id})"
        try:
            participant_name = self.application.participant.get_full_name()
        except Exception:
            participant_name = f"přihláška {self.application_id}"
        return f"Řešení <{task_str}> – {participant_name}"

    def delete(self, *args, **kwargs):
        if self.file:
            self.file.close()
            self.file.delete(save=False)
        if self.file_for_export_normal:
            self.file_for_export_normal.close()
            self.file_for_export_normal.delete(save=False)
        if self.file_for_export_duplex:
            self.file_for_export_duplex.close()
            self.file_for_export_duplex.delete(save=False)
        super().delete(*args, **kwargs)

    def can_delete(self, user: User) -> bool:
        """Tell whether given user can delete this submission at this time."""
        solution_change_allowed = self.task.series.accepts_solution_submissions
        is_solution_author = self.application.participant.user == user

        return is_solution_author and solution_change_allowed

    def prepare_for_export(self):
        """Prepare normalized single export-ready PDF variant."""
        logger.info(
            "Prepare uploaded file from application %r and task %r for export",
            self.application.id,
            self.task.nr,
        )

        if self.file:
            file_normal = prepare_submission_for_export(
                in_file=self.file,
                label=f"Řešitel: {self.application.participant.get_full_name()}       Úloha č. {self.task.nr}",
            )

            try:
                with tempfile.TemporaryFile() as tf:
                    file_normal.write(tf)
                    self.file_for_export_normal.save(
                        f"submission_{self.application.pk}_{self.task.nr}_normal.pdf",
                        File(tf),
                    )
            finally:
                file_normal.close()
                self.file.close()

            logger.debug("Export version prepared OK")
        else:
            logger.warning("Export version prepare failed - no valid file available")
