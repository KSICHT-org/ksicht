from urllib.parse import quote

from django.conf import settings
from django.http import HttpResponse
from django.views.generic import View
from django.views.generic.detail import BaseDetailView

from ksicht import pdf
from ..models.accounts import Participant
from ..models.audit import ActionLog
from ..models.grades import Grade, GradeSeries
from ..models.schools import School
from ..audit import log_action


__all__ = (
    "SeriesTaskEnvelopesPrintout",
    "ActiveParticipantsEnvelopesPrintout",
    "AllParticipantsEnvelopesPrintout",
    "AllParticipantsWithBrochurePreferenceEnvelopesPrintout",
)


class SeriesTaskEnvelopesPrintout(View):
    def get(self, request, *args, **kwargs):
        response = HttpResponse(content_type="application/pdf")
        filename = quote("obalky_pro_skoly")
        response["Content-Disposition"] = f"attachment; filename*=UTF-8''{filename}.pdf"

        def _build_lines(school):
            if school.street:
                return {
                    "lines": (
                        "K rukám učitelů chemie",
                        school.envelope_display,
                        school.street,
                        f"{school.zip_code} {school.city}",
                    ),
                    "note": None,
                }
            return {
                "lines": (
                    "K rukám učitelů chemie",
                    school.envelope_display,
                    school.city,
                    school.zip_code,
                ),
                "note": None,
            }

        schools = School.objects.filter(receive_envelopes=True, is_listed=True).order_by(
            "country", "city", "full_name"
        )
        lines = [_build_lines(s) for s in schools]

        pdf.envelopes(lines, settings.KSICHT_CONTACT_ADDRESS_LINES, response)

        log_action(
            request.user,
            ActionLog.Action.EXPORT,
            "GradeSeries",
            "Obálky pro školy",
            f"Export obálek pro školy ({len(lines)} škol).",
            target_id=kwargs.get("pk", ""),
        )

        return response


class ParticipantEnvelopesPrintout:
    def render_to_response(self, context):
        participants = (
            self.get_participants(context)
            .select_related("user")
            .order_by("user__last_name", "user__first_name", "user__email")
            .distinct()
        )
        title = self.get_title(context)
        response = HttpResponse(content_type="application/pdf")
        response["Content-Disposition"] = (
            f"attachment; filename*=UTF-8''{quote(title)}.pdf"
        )

        lines = [
            {
                "lines": (
                    p.get_full_name(),
                    p.street,
                    f"{p.zip_code} {p.city}",
                    p.get_country_display(),
                ),
                "note": self.get_recipient_note(p),
            }
            for p in participants
        ]

        pdf.envelopes(lines, settings.KSICHT_CONTACT_ADDRESS_LINES, response)

        obj = context.get("object")
        log_action(
            self.request.user,
            ActionLog.Action.EXPORT,
            type(obj).__name__ if obj else "Envelopes",
            title,
            f"Export obálek: {title} ({len(lines)} řešitelů).",
            target_id=obj.pk if obj else "",
        )

        return response

    def get_participants(self, context):
        raise NotImplementedError()

    def get_title(self, context):
        raise NotImplementedError()

    def get_recipient_note(self, participant: Participant):
        return None


class ActiveParticipantsEnvelopesPrintout(BaseDetailView, ParticipantEnvelopesPrintout):
    queryset = GradeSeries.objects.all()

    def get_object(self, queryset=None):
        grade_id = self.kwargs.get("grade_id")
        qs = GradeSeries.objects.filter(grade_id=grade_id) if grade_id else GradeSeries.objects.all()
        return super().get_object(queryset=qs)

    def get_participants(self, context):
        return Participant.objects.active_in_series(context["object"])

    def get_title(self, context):
        return str(context["object"]) + " - obálky pro řešitele"

    def get_recipient_note(self, participant: Participant):
        if participant.brochures_by_mail:
            return "Brožura"
        return None


class AllParticipantsEnvelopesPrintout(BaseDetailView, ParticipantEnvelopesPrintout):
    queryset = Grade.objects.all()

    def get_participants(self, context):
        return Participant.objects.filter(applications=context["object"])

    def get_title(self, context):
        return "Ročník " + str(context["object"]) + " - obálky pro přihlášené"


class AllParticipantsWithBrochurePreferenceEnvelopesPrintout(
    AllParticipantsEnvelopesPrintout
):
    def get_participants(self, context):
        return super().get_participants(context).filter(brochures_by_mail=True)

    def get_title(self, context):
        return "Ročník " + str(context["object"]) + " - obálky pro přihlášené - výběr"
