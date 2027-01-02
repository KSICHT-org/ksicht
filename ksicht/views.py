from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout, views as auth_views
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.contrib.flatpages.models import FlatPage
from django.contrib.flatpages.views import render_flatpage
from django.contrib.sites.shortcuts import get_current_site
from django.core.exceptions import PermissionDenied
from django.core.mail import send_mail
from django.http import (
    Http404,
    HttpResponseForbidden,
    HttpResponsePermanentRedirect,
    HttpResponseRedirect,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_protect
from django.views.generic import FormView, UpdateView
import pydash as py_
import sentry_sdk
from django_registration.backends.activation.views import ActivationView

from . import forms
from .core.audit import log_action
from .core.models.accounts import UserSession
from .core.models.audit import ActionLog
from .core.school_field import OTHER_SCHOOL_VALUE
from .core.sessions import revoke_all_user_sessions, revoke_user_session


FAILED_LOGIN_SESSION_KEY = "failed_login_count"
FAILED_LOGIN_FEEDBACK_THRESHOLD = 3


class KsichtLoginView(auth_views.LoginView):
    def form_valid(self, form):
        self.request.session.pop(FAILED_LOGIN_SESSION_KEY, None)
        return super().form_valid(form)

    def form_invalid(self, form):
        count = int(self.request.session.get(FAILED_LOGIN_SESSION_KEY, 0)) + 1
        self.request.session[FAILED_LOGIN_SESSION_KEY] = count
        return super().form_invalid(form)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        count = int(self.request.session.get(FAILED_LOGIN_SESSION_KEY, 0))
        context["failed_login_count"] = count
        context["show_login_feedback"] = count >= FAILED_LOGIN_FEEDBACK_THRESHOLD
        return context


def custom_server_error(request, *args, **kwargs):
    return render(
        request,
        "500.html",
        {
            "sentry_event_id": sentry_sdk.last_event_id(),
            "sentry_dsn": getattr(settings, "SENTRY_DSN", None) or "",
        },
        status=500,
    )


class UserProfileEditView(UpdateView):
    form_class = forms.KsichtEditProfileForm
    template_name = "registration/user_change_form.html"
    success_url = reverse_lazy("edit_profile")

    @method_decorator(csrf_protect)
    @method_decorator(login_required)
    def dispatch(self, request, *args, **kwargs):
        return super().dispatch(request, *args, **kwargs)

    def get_object(self, queryset=None):
        return self.request.user

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()

        if hasattr(self, "object") and self.object.is_participant():
            profile = self.object.participant_profile
            initial = py_.pick(profile, self.form_class.PROFILE_FIELDS)
            initial["school"] = (
                profile.school
                if profile.school_id
                else (OTHER_SCHOOL_VALUE if profile.school_alt_name else "")
            )
            kwargs.update({"initial": initial})
        return kwargs

    def form_valid(self, form):
        messages.success(self.request, "Tvůj profil byl uložen.")
        return super().form_valid(form)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        context["no_birth_date"] = (
            not hasattr(self.object, "participant_profile")
            or self.object.participant_profile.birth_date is None
        )
        return context


class KsichtPasswordChangeView(auth_views.PasswordChangeView):
    form_class = forms.KsichtChangePasswordForm
    template_name = "registration/password_change_form.html"
    success_url = reverse_lazy("password_change")

    def form_valid(self, form):
        messages.success(self.request, "Tvoje heslo bylo změněno.")
        return super().form_valid(form)


class AccountManagementView(FormView):
    form_class = forms.AccountDeactivateForm
    template_name = "registration/account_management.html"

    @method_decorator(csrf_protect)
    @method_decorator(login_required)
    def dispatch(self, request, *args, **kwargs):
        return super().dispatch(request, *args, **kwargs)

    def _blocked_reason(self, user):
        if getattr(user, "is_hijacked", False):
            return "Účet nelze deaktivovat v režimu zobrazení jako jiný uživatel."
        if user.is_superuser:
            return "Superuživatelský účet nelze deaktivovat samostatně."
        return ""

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "user": self.request.user}

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        is_hijacked = bool(getattr(user, "is_hijacked", False))
        current_key = "" if is_hijacked else (self.request.session.session_key or "")
        sessions = list(
            UserSession.objects.select_related("session")
            .filter(user=user, session__expire_date__gt=timezone.now())
            .order_by("-last_seen_at")
        )
        for s in sessions:
            s.is_current = bool(current_key and s.session_id == current_key)
        context["active_sessions"] = sessions
        context["is_hijacked"] = is_hijacked
        context["blocked_reason"] = self._blocked_reason(user)
        return context

    def post(self, request, *args, **kwargs):
        reason = self._blocked_reason(request.user)
        if reason:
            return HttpResponseForbidden(reason)
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        user = self.request.user
        email = user.email
        user.is_active = False
        user.save(update_fields=["is_active"])
        participant = user.participant_profile if user.is_participant() else None
        log_action(
            user,
            ActionLog.Action.ACCOUNT_DEACTIVATE,
            "User",
            str(user),
            f"Uživatel si sám deaktivoval účet: {email}.",
            target_id=user.pk,
            subject_participant=participant,
            changes={"is_active": [True, False]},
        )
        revoke_all_user_sessions(user)
        logout(self.request)
        if email:
            send_mail(
                "Deaktivace účtu v KSICHTu",
                (
                    "Ahoj,\n\n"
                    "tvůj účet v KSICHTu byl deaktivován a již se do něj nelze přihlásit. "
                    "Tvé dosavadní odevzdané úlohy a výsledky zůstávají v archivu.\n\n"
                    "Deaktivace je trvalá. Pokud chceš účet znovu aktivovat, napiš nám "
                    "prosím na e-mail ksicht@natur.cuni.cz.\n\n"
                    "Tým KSICHT"
                ),
                settings.DEFAULT_FROM_EMAIL or "ksicht@natur.cuni.cz",
                [email],
                fail_silently=True,
            )
        messages.success(
            self.request,
            "Tvůj účet byl deaktivován. Pro případnou reaktivaci napiš na ksicht@natur.cuni.cz.",
        )
        return redirect("core:home")


class AccountSessionRevokeView(View):
    @method_decorator(csrf_protect)
    @method_decorator(login_required)
    def post(self, request):
        user = request.user
        is_hijacked = bool(getattr(user, "is_hijacked", False))
        current_key = request.session.session_key or ""

        if request.POST.get("scope") == "all":
            revoked_count = revoke_all_user_sessions(user)
            if is_hijacked:
                participant = user.participant_profile if user.is_participant() else None
                log_action(
                    user,
                    ActionLog.Action.DELETE,
                    "UserSession",
                    str(user),
                    f"Odhlášeny všechny aktivní relace uživatele ({revoked_count}).",
                    target_id=user.pk,
                    subject_participant=participant,
                    changes={"revoked_sessions": revoked_count},
                )
                messages.success(request, "Všechny relace zastupovaného uživatele byly odhlášeny.")
                return redirect("account_management")
            logout(request)
            messages.success(request, "Všechny aktivní relace byly odhlášeny.")
            return redirect("core:home")

        session_key = (request.POST.get("session_key") or "").strip()
        if revoke_user_session(user, session_key):
            if is_hijacked:
                participant = user.participant_profile if user.is_participant() else None
                log_action(
                    user,
                    ActionLog.Action.DELETE,
                    "UserSession",
                    str(user),
                    "Odhlášena aktivní relace uživatele.",
                    subject_participant=participant,
                )
            elif session_key == current_key:
                logout(request)
                messages.success(request, "Relace byla odhlášena.")
                return redirect("core:home")
            messages.success(request, "Relace byla odhlášena.")
        return redirect("account_management")


class KsichtActivationView(ActivationView):
    def form_invalid(self, form):
        super().form_invalid(form)

        extra_context = {
            "is_form_invalid": True,
            "form_error": form.errors.get("activation_key"),
        }

        context_data = self.get_context_data()
        context_data.update(extra_context)
        return self.render_to_response(context_data)


def permission_protected_flatpage(request, url):
    """
    Exactly the same as normal FlatPage view which just verifies the access.
    """
    if not url.startswith("/"):
        url = "/" + url

    site_id = get_current_site(request).id

    if url in ("/navody", "/navody/"):
        guides = (
            FlatPage.objects.filter(url__startswith="/navody/", sites=site_id)
            .exclude(url__in=("/navody", "/navody/"))
            .prefetch_related("metadata__allowed_groups")
            .order_by("url")
        )
        accessible = [
            p
            for p in guides
            if not hasattr(p, "metadata") or p.metadata.is_accessible_for(request.user)
        ]
        if accessible:
            return HttpResponseRedirect(accessible[0].url)
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        raise PermissionDenied

    try:
        f = get_object_or_404(FlatPage, url=url, sites=site_id)

        if hasattr(f, "metadata") and not f.metadata.is_accessible_for(request.user):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            raise PermissionDenied
    except Http404:
        if not url.endswith("/") and settings.APPEND_SLASH:
            url += "/"
            f = get_object_or_404(FlatPage, url=url, sites=site_id)
            return HttpResponsePermanentRedirect(f"{request.path}/")

        raise

    return render_flatpage(request, f)
