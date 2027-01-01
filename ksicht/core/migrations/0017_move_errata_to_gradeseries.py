# Generated manually for moving errata from Grade to GradeSeries

from django.db import migrations, models


def copy_grade_errata_to_first_series(apps, schema_editor):
    Grade = apps.get_model("core", "Grade")
    GradeSeries = apps.get_model("core", "GradeSeries")
    for grade in Grade.objects.exclude(errata=""):
        first_series = (
            GradeSeries.objects.filter(grade=grade).order_by("series").first()
        )
        if first_series:
            first_series.errata = grade.errata
            first_series.save(update_fields=["errata"])


def copy_series_errata_back_to_grade(apps, schema_editor):
    Grade = apps.get_model("core", "Grade")
    GradeSeries = apps.get_model("core", "GradeSeries")
    for grade in Grade.objects.all():
        parts = [
            s.errata.strip()
            for s in GradeSeries.objects.filter(grade=grade)
            .exclude(errata="")
            .order_by("series")
        ]
        if parts:
            grade.errata = "\n\n".join(parts)
            grade.save(update_fields=["errata"])


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0016_announcement_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="gradeseries",
            name="errata",
            field=models.TextField(blank=True, default="", verbose_name="Errata"),
        ),
        migrations.RunPython(
            copy_grade_errata_to_first_series,
            reverse_code=copy_series_errata_back_to_grade,
        ),
        migrations.RemoveField(
            model_name="grade",
            name="errata",
        ),
    ]
