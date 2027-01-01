from collections import defaultdict
import csv
from datetime import date
from urllib.parse import quote
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.http import Http404, HttpResponse
from django.utils import formats
from django.utils.decorators import method_decorator
from django.views.generic import DetailView, ListView
from django.views.generic.detail import BaseDetailView

from ksicht.forms import normalize_phone

from .decorators import is_participant
from .helpers import escape_csv_cell
from ..models.accounts import Participant
from ..models.audit import ActionLog
from ..models.events import Event, EventAttendee
from ..audit import log_action


def is_enlisted(user, event):
    return user.is_authenticated and user in event.attendees.all()


@method_decorator([login_required, is_participant], name="dispatch")
class MyEventsView(ListView):
    template_name = "core/my_events.html"

    def get_queryset(self):
        return Event.objects.filter(attendees=self.request.user).order_by("-start_date")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        today = date.today()
        all_events = list(context["object_list"])
        context["upcoming_events"] = [e for e in all_events if e.end_date >= today]
        context["past_events"] = [e for e in all_events if e.end_date < today]
        return context


class EventListView(ListView):
    template_name = "core/event_listing.html"

    def get_queryset(self):
        return Event.objects.visible_to(self.request.user).prefetch_related(
            "attendees"
        )

    def get_context_data(self, **kwargs):
        data = super().get_context_data(**kwargs)
        year_list = defaultdict(list)

        for e in data["object_list"]:
            enlisted = self.request.user in e.attendees.all()
            can_enlist = (
                e.is_accepting_enlistments
                and self.request.user.is_authenticated
                and not enlisted
            )
            year_list[e.start_date.year].append((e, enlisted, can_enlist))

        data["year_list"] = year_list.items()

        return data


class EventDetailView(DetailView):
    template_name = "core/event_detail.html"

    def get_queryset(self):
        return Event.objects.visible_to(self.request.user).prefetch_related(
            "attendees"
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["is_enlisted"] = is_enlisted(self.request.user, self.object)
        context["can_enlist"] = (
            self.object.is_accepting_enlistments
            and self.request.user.is_authenticated
            and not context["is_enlisted"]
        )
        context["attendee_count"] = len(self.object.attendees.all())
        context["free_places"] = max(
            0, self.object.capacity - context["attendee_count"]
        )
        return context


@method_decorator([login_required, is_participant], name="dispatch")
class EventEnlistView(DetailView):
    template_name = "core/event_enlist.html"

    def get_queryset(self):
        return (
            Event.objects.visible_to(self.request.user)
            .accepting_enlistments()
            .prefetch_related("attendees")
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        context["attendee_count"] = len(self.object.attendees.all())
        context["free_places"] = max(
            0, self.object.capacity - context["attendee_count"]
        )

        # Verify user has phone number and birth date set.
        context["phone_check_passed"] = not self.object.require_phone_number or bool(
            self.request.user.participant_profile.phone
        )
        context["birth_date_check_passed"] = not self.object.require_birth_date or bool(
            self.request.user.participant_profile.birth_date
        )
        context["can_enlist"] = (
            context["phone_check_passed"] and context["birth_date_check_passed"]
        )

        # Make sure user can still enlist.
        can_enlist = not is_enlisted(self.request.user, self.object)

        if not can_enlist:
            raise Http404()

        return context

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        context = self.get_context_data(object=self.object)

        if not context["can_enlist"]:
            raise Http404()

        try:
            EventAttendee.objects.create(
                user=self.request.user,
                event=self.object,
                user_birth_date=self.request.user.participant_profile.birth_date,
                user_phone=self.request.user.participant_profile.phone,
            )
        except IntegrityError:
            raise Http404()

        context["has_enlisted"] = True
        context["is_substitute"] = context["attendee_count"] >= self.object.capacity

        return self.render_to_response(context)


class EventAttendeesExportView(BaseDetailView):
    queryset = Event.objects.all()

    def render_to_response(self, context):
        event = context["object"]
        attendees = list(EventAttendee.objects.filter(event=event).select_related("user"))
        participants_by_user = {
            p.user_id: p
            for p in Participant.objects.filter(
                user_id__in=[a.user_id for a in attendees]
            ).select_related("school")
        }

        response = HttpResponse(content_type="text/csv; charset=utf-8")
        filename = quote(f"{event} - účastníci.csv")
        response["Content-Disposition"] = f"attachment; filename*=utf-8''{filename}"

        writer = csv.writer(response, quotechar='"')
        writer.writerow(
            [
                "Pořadí",
                "Datum přihlášky",
                "Email",
                "Jméno",
                "Příjmení",
                "Status",
                "Telefon",
                "Datum narození",
                "Škola",
                "Město",
            ]
        )

        for idx, attendee in enumerate(attendees):
            rank = idx + 1
            is_substitute = rank > event.capacity
            participant = participants_by_user.get(attendee.user_id)
            birth_date = (
                participant.birth_date if participant else None
            ) or attendee.user_birth_date
            row = [
                f"{rank}.",
                formats.date_format(attendee.signup_date, "SHORT_DATE_FORMAT"),
                attendee.user.email,
                attendee.user.first_name,
                attendee.user.last_name,
                "Náhradník" if is_substitute else "Účastník",
                normalize_phone(
                    (participant.phone if participant else None) or attendee.user_phone
                ),
                (
                    formats.date_format(birth_date, "SHORT_DATE_FORMAT")
                    if birth_date
                    else ""
                ),
            ]

            if participant:
                row += [participant.school_name, participant.city]

            writer.writerow([escape_csv_cell(v) for v in row])

            if rank == event.capacity:
                writer.writerow([])

        log_action(
            self.request.user,
            ActionLog.Action.EXPORT,
            "Event",
            str(event),
            f"Export účastníků akce {event} (CSV).",
            target_id=event.pk,
        )

        return response
