from decimal import Decimal, InvalidOperation
import uuid

from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from ... import forms
from ...audit import log_action
from ...models.accounts import Participant
from ...models.audit import ActionLog
from ...models.events import Event, EventAttendee
from ...models.grades import Grade, GradeSeries, Task
from ...models.stickers import Sticker, StickerAssignment
from ...models.submissions import GradeApplication, TaskSolutionSubmission
from ...school_field import normalize_school_data
from ...stickers.services import grant_stickers_for_series
from ...utils import delete_storage_files_on_commit, validate_pdf_upload
from ...views.base import has_staff_perm

_can_score = lambda u: has_staff_perm(u, "core.scoring")
_can_manage_submissions = lambda u: has_staff_perm(
    u, "core.change_solution_submission_presence"
)


def _get_or_error(queryset, error_msg: str, **filters):
    try:
        obj = queryset.filter(**filters).first()
    except (ValidationError, ValueError, TypeError):
        raise ValueError(error_msg)
    if obj is None:
        raise ValueError(error_msg)
    return obj


def apply_account_form(actor, participant, form, *, batch_id=None):
    target_user = participant.user
    cd = form.cleaned_data
    school_data = normalize_school_data(cd)
    changes = {}
    user_fields = ("first_name", "last_name", "email")
    profile_fields = (
        "birth_date",
        "phone",
        "street",
        "zip_code",
        "city",
        "country",
        "school",
        "school_alt_name",
        "school_alt_street",
        "school_alt_zip_code",
        "school_alt_city",
        "school_year",
        "brochures_by_mail",
    )
    for field in user_fields:
        old_val = getattr(target_user, field)
        new_val = cd[field]
        if old_val != new_val:
            changes[field] = [old_val, new_val]
            setattr(target_user, field, new_val)
    for field in profile_fields:
        if field == "school":
            old_id = str(participant.school_id) if participant.school_id else None
            new_school = school_data["school"]
            new_id = str(new_school.pk) if new_school else None
            if old_id != new_id:
                changes["school"] = [old_id, new_id]
                participant.school = new_school
            continue
        old_val = getattr(participant, field)
        new_val = school_data[field] if field in school_data else cd[field]
        if (old_val or "") != (new_val or "") if isinstance(new_val, str) else old_val != new_val:
            changes[field] = [old_val, new_val]
            setattr(participant, field, new_val)
    if changes:
        target_user.save(update_fields=list(user_fields))
        participant.save(update_fields=list(profile_fields))
        log_action(
            actor,
            ActionLog.Action.UPDATE,
            "Participant",
            participant.get_full_name(),
            f"Upraven profil a účet účastníka {participant.get_full_name()}.",
            target_id=participant.pk,
            subject_participant=participant,
            batch_id=batch_id,
            changes=changes,
        )
    return bool(changes)


def apply_participant_batch_operations(
    actor, participant: Participant, payload: list, files
) -> uuid.UUID:
    """Apply staged participant profile edits atomically.

    Raises PermissionDenied, ValueError, ValidationError, or IntegrityError
    on invalid input or missing permissions.
    """
    valid_years = dict(Participant.GRADE_CHOICES)
    batch_id = uuid.uuid4()
    series_to_recalc = {}
    files_to_delete = []

    with transaction.atomic():
        for op in payload:
            if not isinstance(op, dict):
                raise ValueError("Neplatná položka požadavku.")
            kind = op.get("type")

            if kind == "grade_year":
                application = _get_or_error(
                    GradeApplication.objects.select_related("grade"),
                    "Přihláška do ročníku nebyla nalezena.",
                    pk=op.get("application_id"),
                    participant=participant,
                )
                new_year = str(op.get("school_year") or "").strip()
                if new_year not in valid_years:
                    raise ValueError("Neplatný ročník studia.")
                changes = {}
                if application.participant_current_grade != new_year:
                    changes["participant_current_grade"] = [
                        application.participant_current_grade,
                        new_year,
                    ]
                    application.participant_current_grade = new_year
                    application.save(update_fields=["participant_current_grade"])
                if application.grade.is_in_progress and participant.school_year != new_year:
                    changes["school_year"] = [participant.school_year, new_year]
                    participant.school_year = new_year
                    participant.save(update_fields=["school_year"])
                if changes:
                    note = " (včetně profilu)" if "school_year" in changes else " (pouze přihláška do ročníku)"
                    log_action(
                        actor,
                        ActionLog.Action.UPDATE,
                        "GradeApplication",
                        f"{application.grade} – {participant.get_full_name()}",
                        f"Změněn ročník studia na {valid_years[new_year]}{note}.",
                        target_id=application.pk,
                        subject_participant=participant,
                        batch_id=batch_id,
                        changes=changes,
                    )

            elif kind == "grade_application_add":
                grade = _get_or_error(Grade.objects, "Ročník nebyl nalezen.", pk=op.get("grade_id"))
                school_year = str(op.get("school_year") or participant.school_year or "").strip()
                if school_year not in valid_years:
                    raise ValueError("Neplatný ročník studia.")
                app, created = GradeApplication.objects.get_or_create(
                    participant=participant,
                    grade=grade,
                    defaults={"participant_current_grade": school_year},
                )
                if not created:
                    raise ValueError(f"Účastník již je v ročníku {grade} přihlášen.")
                log_action(
                    actor,
                    ActionLog.Action.CREATE,
                    "GradeApplication",
                    f"{grade} – {participant.get_full_name()}",
                    f"Přidána přihláška do ročníku {grade} účastníkovi {participant.get_full_name()} ({valid_years[school_year]}).",
                    target_id=app.pk,
                    subject_participant=participant,
                    batch_id=batch_id,
                    changes={
                        "grade_id": [None, str(grade.pk)],
                        "participant_current_grade": [None, school_year],
                    },
                )

            elif kind == "grade_application_remove":
                application = _get_or_error(
                    GradeApplication.objects.select_for_update().select_related("grade"),
                    "Přihláška do ročníku nebyla nalezena.",
                    pk=op.get("application_id"),
                    participant=participant,
                )
                if application.solution_submissions.exists():
                    raise ValueError(
                        f"Přihlášku do ročníku {application.grade} nelze odebrat, protože obsahuje odevzdaná řešení."
                    )
                app_id = application.pk
                grade_id = application.grade_id
                grade_label = str(application.grade)
                old_year = application.participant_current_grade
                application.delete()
                log_action(
                    actor,
                    ActionLog.Action.DELETE,
                    "GradeApplication",
                    f"{grade_label} – {participant.get_full_name()}",
                    f"Odebrána přihláška do ročníku {grade_label} účastníkovi {participant.get_full_name()}.",
                    target_id=app_id,
                    subject_participant=participant,
                    batch_id=batch_id,
                    changes={
                        "grade_id": [str(grade_id), None],
                        "participant_current_grade": [old_year, None],
                    },
                )

            elif kind == "score":
                if not _can_score(actor):
                    raise PermissionDenied("Chybí oprávnění k bodování.")
                task = _get_or_error(
                    Task.objects.select_related("series__grade"),
                    "Úloha nebyla nalezena.",
                    pk=op.get("task_id"),
                )
                application = _get_or_error(
                    GradeApplication.objects,
                    "Účastník nemá přihlášku do tohoto ročníku.",
                    participant=participant,
                    grade=task.series.grade,
                )
                raw_score = str(op.get("score") if op.get("score") is not None else "").strip().replace(",", ".")
                if raw_score == "":
                    new_score = None
                else:
                    try:
                        new_score = Decimal(raw_score)
                    except InvalidOperation:
                        raise ValueError(f"Neplatná hodnota bodů u úlohy „{task}“.")
                    if new_score < 0 or new_score > task.points:
                        raise ValueError(f"Skóre u úlohy „{task}“ musí být mezi 0 a {task.points} body.")
                sub, created = TaskSolutionSubmission.objects.get_or_create(
                    application=application,
                    task=task,
                    defaults={"score": new_score},
                )
                old_score = None if created else sub.score
                if not created and old_score == new_score:
                    continue
                if not created:
                    sub.score = new_score
                    sub.save(update_fields=["score"])
                log_action(
                    actor,
                    ActionLog.Action.CREATE if created else ActionLog.Action.UPDATE,
                    "TaskSolutionSubmission",
                    f"{task.series.grade} – {task.series} – {task} – {participant.get_full_name()}",
                    f"Upraveno skóre úlohy {task} pro {participant.get_full_name()} ({old_score} → {new_score}).",
                    target_id=sub.pk,
                    subject_participant=participant,
                    batch_id=batch_id,
                    changes={"score": [old_score, new_score]},
                )
                if not task.series.results_published:
                    series_to_recalc[task.series.pk] = task.series

            elif kind == "sticker_add":
                if not _can_score(actor):
                    raise PermissionDenied("Chybí oprávnění ke správě nálepek.")
                sticker = _get_or_error(Sticker.objects, "Nálepka nebyla nalezena.", pk=op.get("sticker_id"))
                sub_id = op.get("submission_id")
                task_id = op.get("task_id")
                series_id = op.get("series_id")
                if sub_id or task_id:
                    if sub_id:
                        sub = _get_or_error(
                            TaskSolutionSubmission.objects.select_related("task__series"),
                            "Řešení nebylo nalezeno.",
                            pk=sub_id,
                            application__participant=participant,
                        )
                    else:
                        task = _get_or_error(
                            Task.objects.select_related("series__grade"),
                            "Úloha nebyla nalezena.",
                            pk=task_id,
                        )
                        application = _get_or_error(
                            GradeApplication.objects,
                            "Účastník nemá přihlášku do tohoto ročníku.",
                            participant=participant,
                            grade=task.series.grade,
                        )
                        sub, _ = TaskSolutionSubmission.objects.get_or_create(
                            application=application, task=task
                        )
                    assignment, created = StickerAssignment.objects.get_or_create(
                        participant=participant,
                        sticker=sticker,
                        awarded_for_submission=sub,
                        defaults={
                            "awarded_in_series": None,
                            "assigned_after_publication": sub.task.series.results_published,
                        },
                    )
                elif series_id:
                    series = _get_or_error(
                        GradeSeries.objects.select_related("grade"),
                        "Série nebyla nalezena.",
                        pk=series_id,
                    )
                    if not GradeApplication.objects.filter(
                        participant=participant, grade_id=series.grade_id
                    ).exists():
                        raise ValueError("Účastník není přihlášen do ročníku této série.")
                    assignment, created = StickerAssignment.objects.get_or_create(
                        participant=participant,
                        sticker=sticker,
                        awarded_in_series=series,
                        awarded_for_submission=None,
                        defaults={"assigned_after_publication": series.results_published},
                    )
                else:
                    raise ValueError("Chybí cílová série nebo řešení pro nálepku.")
                if created:
                    log_action(
                        actor,
                        ActionLog.Action.CREATE,
                        "StickerAssignment",
                        f"{sticker} – {participant.get_full_name()}",
                        f"Přidána nálepka {sticker} účastníkovi {participant.get_full_name()}.",
                        target_id=assignment.pk,
                        subject_participant=participant,
                        batch_id=batch_id,
                    )

            elif kind == "sticker_remove":
                if not _can_score(actor):
                    raise PermissionDenied("Chybí oprávnění ke správě nálepek.")
                assignment = StickerAssignment.objects.select_related("sticker").filter(
                    pk=op.get("assignment_id"), participant=participant
                ).first()
                if assignment:
                    label = str(assignment.sticker)
                    aid = assignment.pk
                    assignment.delete()
                    log_action(
                        actor,
                        ActionLog.Action.DELETE,
                        "StickerAssignment",
                        f"{label} – {participant.get_full_name()}",
                        f"Odebrána nálepka {label} účastníkovi {participant.get_full_name()}.",
                        target_id=aid,
                        subject_participant=participant,
                        batch_id=batch_id,
                    )

            elif kind in ("mark_paper", "unmark_paper", "delete_submission", "upload_pdf"):
                if not _can_manage_submissions(actor):
                    raise PermissionDenied("Chybí oprávnění k úpravě odevzdání.")
                task = _get_or_error(
                    Task.objects.select_related("series__grade"),
                    "Úloha nebyla nalezena.",
                    pk=op.get("task_id"),
                )
                application = _get_or_error(
                    GradeApplication.objects,
                    "Účastník nemá přihlášku do tohoto ročníku.",
                    participant=participant,
                    grade=task.series.grade,
                )
                if kind == "mark_paper":
                    sub, created = TaskSolutionSubmission.objects.get_or_create(
                        application=application, task=task
                    )
                    if created:
                        log_action(
                            actor,
                            ActionLog.Action.CREATE,
                            "TaskSolutionSubmission",
                            f"{task} – {participant.get_full_name()}",
                            f"Přidáno papírové řešení úlohy {task} pro {participant.get_full_name()}.",
                            target_id=sub.pk,
                            subject_participant=participant,
                            batch_id=batch_id,
                            changes={"submitted": [False, True]},
                        )
                elif kind == "unmark_paper":
                    sub = TaskSolutionSubmission.objects.filter(
                        application=application, task=task
                    ).first()
                    if sub:
                        if sub.file:
                            raise ValueError(f"Digitální PDF řešení úlohy „{task}“ nelze zrušit jako papírové.")
                        sub_id = sub.pk
                        score_val = sub.score
                        sub.delete()
                        log_action(
                            actor,
                            ActionLog.Action.DELETE,
                            "TaskSolutionSubmission",
                            f"{task.series.grade} – {task.series} – {task} – {participant.get_full_name()}",
                            f"Zrušeno papírové odevzdání úlohy {task} pro {participant.get_full_name()}.",
                            target_id=sub_id,
                            subject_participant=participant,
                            batch_id=batch_id,
                            changes={"submitted": [True, False], "score": [score_val, None]},
                        )
                elif kind == "delete_submission":
                    sub = TaskSolutionSubmission.objects.filter(
                        application=application, task=task
                    ).first()
                    if sub:
                        old_path = sub.file.name if sub.file else None
                        for field_name in ("file_for_export_normal", "file_for_export_duplex"):
                            f = getattr(sub, field_name)
                            if f:
                                files_to_delete.append((f.storage, f.name))
                                f.close()
                        if sub.file:
                            sub.file.close()
                        changes = {
                            "submitted": [True, False],
                            "score": [sub.score, None],
                        }
                        if old_path:
                            changes["file"] = [old_path, None]
                        sub_id = sub.pk
                        # QuerySet delete leaves original uploaded PDF on disk for audit log links.
                        TaskSolutionSubmission.objects.filter(pk=sub_id).delete()
                        log_action(
                            actor,
                            ActionLog.Action.DELETE,
                            "TaskSolutionSubmission",
                            f"{task.series.grade} – {task.series} – {task} – {participant.get_full_name()}",
                            f"Odebráno odevzdané řešení úlohy {task} pro {participant.get_full_name()}.",
                            target_id=sub_id,
                            subject_participant=participant,
                            batch_id=batch_id,
                            changes=changes,
                        )
                else:
                    uploaded = files.get(op.get("file_key") or f"file_{task.pk}")
                    if not uploaded:
                        raise ValueError(f"Chybí PDF soubor pro úlohu „{task}“.")
                    validate_pdf_upload(uploaded)
                    sub, created = TaskSolutionSubmission.objects.get_or_create(
                        application=application,
                        task=task,
                        defaults={"file": uploaded},
                    )
                    old_name = None if created else (sub.file.name if sub.file else None)
                    if not created:
                        for field_name in ("file_for_export_normal", "file_for_export_duplex"):
                            f = getattr(sub, field_name)
                            if f:
                                files_to_delete.append((f.storage, f.name))
                                f.close()
                                setattr(sub, field_name, None)
                        if sub.file:
                            sub.file.close()
                        sub.file = uploaded
                    sub.prepare_for_export()
                    sub.save()
                    log_action(
                        actor,
                        ActionLog.Action.UPLOAD,
                        "TaskSolutionSubmission",
                        f"{task.series.grade} – {task.series} – {task} – {participant.get_full_name()}",
                        f"Dodatečné nahrání PDF pro úlohu {task} ({participant.get_full_name()}).",
                        target_id=sub.pk,
                        subject_participant=participant,
                        batch_id=batch_id,
                        changes={"file": [old_name, sub.file.name]},
                    )

            elif kind == "event_add":
                event = _get_or_error(Event.objects, "Akce nebyla nalezena.", pk=op.get("event_id"))
                attendee, created = EventAttendee.objects.get_or_create(
                    user=participant.user,
                    event=event,
                    defaults={
                        "user_birth_date": participant.birth_date,
                        "user_phone": participant.phone,
                    },
                )
                if created:
                    log_action(
                        actor,
                        ActionLog.Action.CREATE,
                        "EventAttendee",
                        f"{event} – {participant.get_full_name()}",
                        f"Přidán na akci {event}: {participant.get_full_name()}.",
                        target_id=attendee.pk,
                        subject_participant=participant,
                        batch_id=batch_id,
                    )

            elif kind == "event_remove":
                event = _get_or_error(Event.objects, "Akce nebyla nalezena.", pk=op.get("event_id"))
                deleted, _ = EventAttendee.objects.filter(
                    user=participant.user, event=event
                ).delete()
                if deleted:
                    log_action(
                        actor,
                        ActionLog.Action.DELETE,
                        "EventAttendee",
                        f"{event} – {participant.get_full_name()}",
                        f"Odebrán z akce {event}: {participant.get_full_name()}.",
                        target_id=event.pk,
                        subject_participant=participant,
                        batch_id=batch_id,
                    )

            elif kind == "update_profile":
                if not actor.is_superuser:
                    raise PermissionDenied("Chybí oprávnění ke správě účtu.")
                data = op.get("data")
                if not isinstance(data, dict):
                    raise ValueError("Neplatná data profilu.")
                account_form = forms.OrganizerParticipantAccountForm(
                    data, user_instance=participant.user
                )
                if not account_form.is_valid():
                    err_text = "; ".join(
                        f"{field}: {', '.join(errs)}"
                        for field, errs in account_form.errors.items()
                    )
                    raise ValueError(f"Neplatné údaje profilu: {err_text}")
                apply_account_form(actor, participant, account_form, batch_id=batch_id)

            elif kind == "update_permissions":
                if not actor.is_superuser:
                    raise PermissionDenied("Chybí oprávnění ke správě oprávnění.")
                data = op.get("data")
                if not isinstance(data, dict):
                    raise ValueError("Neplatná data oprávnění.")
                raw_groups = data.get("groups") or []
                raw_perms = data.get("permissions") or []
                if not isinstance(raw_groups, list) or not isinstance(raw_perms, list):
                    raise ValueError("Skupiny a oprávnění musí být seznam.")
                target_user = participant.user
                new_is_staff = bool(data.get("is_staff"))
                new_is_superuser = bool(data.get("is_superuser"))
                if target_user.pk == actor.pk and not new_is_superuser:
                    raise ValueError("Nelze odebrat oprávnění superuživatele sobě samému.")
                if target_user.pk == actor.pk and not new_is_staff:
                    raise ValueError("Nelze odebrat přístup organizátora sobě samému.")

                try:
                    group_ids = [int(x) for x in raw_groups]
                    perm_ids = [int(x) for x in raw_perms]
                except (TypeError, ValueError):
                    raise ValueError("Neplatné ID skupiny nebo oprávnění.")

                new_groups = list(Group.objects.filter(pk__in=group_ids).order_by("name"))
                new_perms = list(
                    Permission.objects.select_related("content_type")
                    .filter(pk__in=perm_ids)
                    .order_by("content_type__app_label", "codename")
                )
                old_group_names = sorted(target_user.groups.values_list("name", flat=True))
                new_group_names = [g.name for g in new_groups]
                old_perm_codes = sorted(
                    f"{ct}.{code}"
                    for ct, code in target_user.user_permissions.values_list(
                        "content_type__app_label", "codename"
                    )
                )
                new_perm_codes = sorted(
                    f"{p.content_type.app_label}.{p.codename}" for p in new_perms
                )
                changes = {}
                if target_user.is_staff != new_is_staff:
                    changes["is_staff"] = [target_user.is_staff, new_is_staff]
                    target_user.is_staff = new_is_staff
                if target_user.is_superuser != new_is_superuser:
                    changes["is_superuser"] = [target_user.is_superuser, new_is_superuser]
                    target_user.is_superuser = new_is_superuser
                if "is_staff" in changes or "is_superuser" in changes:
                    target_user.save(update_fields=["is_staff", "is_superuser"])
                if old_group_names != new_group_names:
                    changes["groups"] = [old_group_names, new_group_names]
                    target_user.groups.set(new_groups)
                if old_perm_codes != new_perm_codes:
                    changes["permissions"] = [old_perm_codes, new_perm_codes]
                    target_user.user_permissions.set(new_perms)
                if changes:
                    log_action(
                        actor,
                        ActionLog.Action.UPDATE,
                        "User",
                        str(target_user),
                        f"Upravena oprávnění a skupiny uživatele {participant.get_full_name()}.",
                        target_id=target_user.pk,
                        subject_participant=participant,
                        batch_id=batch_id,
                        changes=changes,
                    )

            else:
                raise ValueError(f"Neznámá operace: {kind}")

        for series in series_to_recalc.values():
            grant_stickers_for_series(series)
            log_action(
                actor,
                ActionLog.Action.RECALCULATE,
                "GradeSeries",
                f"{series.grade} – {series}",
                f"Přepočítány nálepky pro {series} po hromadném uložení ({participant.get_full_name()}).",
                target_id=series.pk,
                subject_participant=participant,
                batch_id=batch_id,
            )

        if files_to_delete:
            delete_storage_files_on_commit(files_to_delete)
    return batch_id


def apply_user_batch_operations(actor, target_user, payload: list) -> uuid.UUID:
    """Apply staged event and permission edits for a User without a Participant profile."""
    batch_id = uuid.uuid4()
    full_name = target_user.get_full_name()
    with transaction.atomic():
        for op in payload:
            if not isinstance(op, dict):
                raise ValueError("Neplatná položka požadavku.")
            kind = op.get("type")
            if kind == "event_add":
                event = _get_or_error(Event.objects, "Akce nebyla nalezena.", pk=op.get("event_id"))
                attendee, created = EventAttendee.objects.get_or_create(
                    user=target_user, event=event
                )
                if created:
                    log_action(
                        actor,
                        ActionLog.Action.CREATE,
                        "EventAttendee",
                        f"{event} – {full_name}",
                        f"Přidán na akci {event}: {full_name}.",
                        target_id=attendee.pk,
                        batch_id=batch_id,
                    )
            elif kind == "event_remove":
                event = _get_or_error(Event.objects, "Akce nebyla nalezena.", pk=op.get("event_id"))
                deleted, _ = EventAttendee.objects.filter(
                    user=target_user, event=event
                ).delete()
                if deleted:
                    log_action(
                        actor,
                        ActionLog.Action.DELETE,
                        "EventAttendee",
                        f"{event} – {full_name}",
                        f"Odebrán z akce {event}: {full_name}.",
                        target_id=event.pk,
                        batch_id=batch_id,
                    )
            elif kind == "update_permissions":
                if not actor.is_superuser:
                    raise PermissionDenied("Chybí oprávnění ke správě oprávnění.")
                data = op.get("data")
                if not isinstance(data, dict):
                    raise ValueError("Neplatná data oprávnění.")
                raw_groups = data.get("groups") or []
                raw_perms = data.get("permissions") or []
                if not isinstance(raw_groups, list) or not isinstance(raw_perms, list):
                    raise ValueError("Skupiny a oprávnění musí být seznam.")
                new_is_staff = bool(data.get("is_staff"))
                new_is_superuser = bool(data.get("is_superuser"))
                new_groups = list(Group.objects.filter(pk__in=raw_groups))
                new_perms = list(Permission.objects.filter(pk__in=raw_perms))
                changes = {}
                if target_user.is_staff != new_is_staff:
                    changes["is_staff"] = [target_user.is_staff, new_is_staff]
                    target_user.is_staff = new_is_staff
                if target_user.is_superuser != new_is_superuser:
                    changes["is_superuser"] = [target_user.is_superuser, new_is_superuser]
                    target_user.is_superuser = new_is_superuser
                if changes:
                    target_user.save(update_fields=["is_staff", "is_superuser"])
                old_group_names = sorted(target_user.groups.values_list("name", flat=True))
                new_group_names = sorted(g.name for g in new_groups)
                if old_group_names != new_group_names:
                    changes["groups"] = [old_group_names, new_group_names]
                    target_user.groups.set(new_groups)
                old_perm_codes = sorted(target_user.user_permissions.values_list("codename", flat=True))
                new_perm_codes = sorted(p.codename for p in new_perms)
                if old_perm_codes != new_perm_codes:
                    changes["permissions"] = [old_perm_codes, new_perm_codes]
                    target_user.user_permissions.set(new_perms)
                if changes:
                    log_action(
                        actor,
                        ActionLog.Action.UPDATE,
                        "User",
                        str(target_user),
                        f"Upravena oprávnění a skupiny uživatele {full_name}.",
                        target_id=target_user.pk,
                        batch_id=batch_id,
                        changes=changes,
                    )
            else:
                raise ValueError("Tento uživatel nemá profil řešitele.")
    return batch_id
