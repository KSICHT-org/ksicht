from datetime import date, datetime
from decimal import Decimal
from typing import Optional
import uuid

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.urls import reverse


class GradeManager(models.Manager):
    def get_current(self, current=None):
        current_date = current or date.today()
        return self.filter(
            start_date__lte=current_date, end_date__gte=current_date
        ).first()

    def archive(self, current=None):
        current_date = current or date.today()
        return self.filter(end_date__lt=current_date)


def default_grade_school_year():
    current_year = date.today()
    return f"{current_year.year}/{current_year.year + 1}"


def default_grade_start():
    return date(date.today().year, 8, 1)


def default_grade_end():
    return date(date.today().year + 1, 7, 31)


class Grade(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    school_year = models.CharField(
        verbose_name="Školní rok",
        max_length=50,
        null=False,
        db_index=True,
        unique=True,
        default=default_grade_school_year,
    )
    start_date = models.DateField(
        verbose_name="Začíná",
        null=False,
        blank=False,
        db_index=True,
        default=default_grade_start,
    )
    end_date = models.DateField(
        verbose_name="Končí",
        null=False,
        blank=False,
        db_index=True,
        default=default_grade_end,
    )

    objects = GradeManager()

    class Meta:
        verbose_name = "Ročník"
        verbose_name_plural = "Ročníky"
        ordering = ("-end_date",)

    @property
    def is_in_progress(self):
        return self.start_date <= date.today() <= self.end_date

    @property
    def has_task_files(self):
        return any(bool(s.task_file) for s in self.series.all())

    @property
    def has_published_results(self):
        return any(bool(s.results_published) for s in self.series.all())

    def __str__(self):
        return str(self.school_year)

    def full_clean(self, exclude=None, validate_unique=True, **kwargs):
        """Validate the grade.

        Make sure 'valid_through' does not overlap."""
        super().full_clean(exclude, validate_unique)

        if self.start_date is not None and self.end_date is not None:
            g = (
                Grade.objects.filter(
                    models.Q(
                        start_date__lte=self.start_date,
                        end_date__gte=self.start_date,
                    )
                    | models.Q(
                        start_date__lte=self.end_date,
                        end_date__gte=self.end_date,
                    )
                    | models.Q(
                        start_date__gte=self.start_date,
                        end_date__lte=self.end_date,
                    )
                )
                .exclude(pk=self.pk)
                .first()
            )

            if g:
                raise ValidationError(
                    f"Datum konání se překrývá s ročníkem '{g}'."
                )

    def prefetch_series(self):
        if not hasattr(self, "_prefetched_series"):
            self._prefetched_series = self.series.all().prefetch_related(
                "tasks", "attachments"
            )
        return self._prefetched_series

    def get_ranking_applications(self, exclude_submissionless: bool = True):
        """Return the ordered participants shared by this grade's series rankings."""
        applications = self.applications.select_related("participant__user").order_by(
            "created_at"
        )
        if exclude_submissionless:
            applications = applications.exclude(solution_submissions=None)
        return applications

    def get_current_series(self):
        """Return first series that can still accept solution submissions from participants."""
        accepting = [s for s in self.prefetch_series() if s.accepts_solution_submissions]
        return min(accepting, key=lambda s: s.submission_deadline, default=None)


class GradeSeries(models.Model):
    SERIES_CHOICES = (
        ("1", "1."),
        ("2", "2."),
        ("3", "3."),
        ("4", "4."),
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    grade = models.ForeignKey(
        Grade, verbose_name="Ročník", on_delete=models.CASCADE, related_name="series"
    )
    series = models.CharField(
        verbose_name="Série",
        max_length=1,
        choices=SERIES_CHOICES,
        null=False,
        db_index=True,
    )
    expected_publish_date = models.DateField(
        verbose_name="Předpokládané datum zvěřejnění zadání", null=True, blank=True
    )
    submission_deadline = models.DateTimeField(
        verbose_name="Deadline pro odeslání řešení", null=False
    )
    task_file = models.FileField(
        verbose_name="Brožura", upload_to="rocniky/zadani/", null=True, blank=True
    )
    errata = models.TextField(verbose_name="Errata", null=False, blank=True, default="")
    results_published = models.BooleanField(
        verbose_name="Zveřejnit výsledky",
        null=False,
        blank=False,
        default=False,
        db_index=True,
    )

    class Meta:
        unique_together = ("grade", "series")
        verbose_name = "Série"
        verbose_name_plural = "Série"
        ordering = ("grade", "series")
        permissions = (
            ("series_task_envelopes_printout", "Export obálek pro školy se zadáním"),
            ("series_solution_envelopes_printout", "Export obálek s řešením"),
        )

    def __str__(self):
        return f"{self.get_series_display()} série"

    def get_absolute_url(self):
        return reverse(
            "core:series_detail", kwargs={"pk": self.pk, "grade_id": self.grade_id}
        )

    @property
    def is_expected_publish_date_passed(self):
        if self.expected_publish_date:
            return self.expected_publish_date <= date.today()

        # fallback for older series where expected_publish_date is not set
        return bool(self.task_file)

    @property
    def is_submission_deadline_passed(self):
        if not self.submission_deadline:
            return False
        return self.submission_deadline <= datetime.now(self.submission_deadline.tzinfo)

    @property
    def is_evaluating(self):
        return self.is_submission_deadline_passed and not self.results_published

    @property
    def is_active(self):
        return self.accepts_solution_submissions

    @property
    def is_upcoming(self):
        return not self.is_active and not self.is_submission_deadline_passed

    @property
    def accepts_solution_submissions(self):
        return (
            bool(self.task_file)
            and self.is_expected_publish_date_passed
            and not self.is_submission_deadline_passed
        )

    def get_rankings(
        self,
        exclude_submissionless: bool = True,
        _applications_cache: Optional[
            list["GradeApplication"] | models.QuerySet["GradeApplication"]
        ] = None,
        _tasks_cache: Optional[list["Task"]] = None,
        _submissions_cache: Optional[list["TaskSolutionSubmission"]] = None,
        _max_score: Optional[Decimal] = None,
    ):
        """Calculate results for series.

        Adds detailed task listing for individual series tasks and a grand total with total score so far
        (this series and the previous ones).

        :param exclude_submissionless: Whether to exclude applications without any submission
        :param _applications_cache: Optional cache of applications to use instead of fetching them from DB,
            please note that `exclude_submissionless` is ignored when this is provided.
        :param _tasks_cache: Optional cache of tasks to use instead of fetching them from DB.
        :param _submissions_cache: Optional cache of submissions to use instead of fetching them from DB.
        :param _max_score: Optional pre-calculated max score for this series (including previous ones) (performance optimization).
        :return: Dictionary with `max_score` and `listing` keys where `listing` is a list of tuples
            with application, task scores and total score.
        """
        from .submissions import TaskSolutionSubmission

        if _applications_cache is None:
            applications = self.grade.get_ranking_applications(exclude_submissionless)
        else:
            applications = _applications_cache

        tasks = self.tasks.all() if _tasks_cache is None else _tasks_cache

        if _submissions_cache is None:
            submissions = TaskSolutionSubmission.objects.filter(
                application__grade=self.grade, task__series__series__lte=self.series
            )
        else:
            submissions = [
                s
                for s in _submissions_cache
                if int(s.task.series.series) <= int(self.series)
            ]

        scoring_dict = {
            a: {"by_tasks": {t: None for t in tasks}, "total": Decimal("0")}
            for a in applications
        }

        applications_by_pk = {a.pk: a for a in applications}
        tasks_by_pk = {t.pk: t for t in tasks}

        for s in submissions:
            a = applications_by_pk.get(s.application_id)
            if a is None:
                continue
            t = tasks_by_pk.get(s.task_id)

            if t:
                scoring_dict[a]["by_tasks"][t] = s.score

            scoring_dict[a]["total"] += s.score or Decimal("0")

        scoring = sorted(
            [
                (application, scores["by_tasks"], scores["total"])
                for (application, scores) in scoring_dict.items()
            ],
            key=lambda r: r[2],
            reverse=True,
        )

        # Standard competition ranking (1, 1, 3) for tied total scores.
        sorted_scoring = []
        prev_total = None
        rank = 0
        for index, (app, task_scores, total) in enumerate(scoring, start=1):
            if total != prev_total:
                rank = index
                prev_total = total
            sorted_scoring.append((app, rank, task_scores, total))

        if _max_score is None:
            _max_score = Task.objects.filter(
                series__grade=self.grade, series__series__lte=self.series
            ).aggregate(models.Sum("points"))["points__sum"]

        return {
            "max_score": _max_score,
            "listing": sorted_scoring,
        }

    def tasks_with_submission_count(self):
        return (
            self.tasks.all()
            .annotate(submission_count=models.Count("solution_submissions"))
            .order_by("nr")
        )


class GradeSeriesAttachment(models.Model):
    title = models.CharField(verbose_name="Název", max_length=255, null=False)
    file = models.FileField(
        verbose_name="Soubor", upload_to="rocniky/prilohy/", null=False, blank=False
    )
    series = models.ForeignKey(
        GradeSeries,
        verbose_name="Série",
        on_delete=models.CASCADE,
        related_name="attachments",
    )

    class Meta:
        verbose_name = "Příloha série"
        verbose_name_plural = "Přílohy sérií"
        ordering = ("series", "title")

    def __str__(self):
        return str(self.title)


class Task(models.Model):
    NR_CHOICES = (
        ("1", "1."),
        ("2", "2."),
        ("3", "3."),
        ("4", "4."),
        ("5", "5."),
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    series = models.ForeignKey(
        GradeSeries,
        verbose_name="Série",
        on_delete=models.PROTECT,
        related_name="tasks",
    )
    nr = models.CharField(
        verbose_name="Číslo úlohy",
        max_length=1,
        choices=NR_CHOICES,
        null=False,
        db_index=True,
    )
    title = models.CharField(verbose_name="Název", max_length=150, null=False)
    points = models.PositiveIntegerField(
        verbose_name="Max. počet bodů",
        null=False,
        blank=False,
        validators=(MinValueValidator(1),),
    )

    class Meta:
        verbose_name = "Úloha"
        verbose_name_plural = "Úlohy"
        ordering = ("series", "nr")
        permissions = (("solution_export", "Export odevzdaných úloh"),)
        constraints = [
            models.UniqueConstraint(
                fields=["series", "nr"], name="unique_task_nr_per_series"
            ),
        ]

    def __str__(self):
        return str(self.title)
