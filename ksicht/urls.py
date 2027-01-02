"""ksicht URL Configuration

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/2.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.contrib.sitemaps.views import sitemap
from django.urls import include, path, re_path
from django.views.generic import RedirectView, TemplateView
from django_registration.backends.activation import views as reg_views

from . import forms, views
from .sitemaps import EventSitemap, StaticViewSitemap

sitemaps = {
    "static": StaticViewSitemap,
    "events": EventSitemap,
}

urlpatterns = (
    [
        path("", include("ksicht.core.urls", "core")),
        path("admin/", admin.site.urls),
        path("hijack/", include("hijack.urls")),
        path("markdownx/", include("markdownx.urls")),
        path(
            "sitemap.xml",
            sitemap,
            {"sitemaps": sitemaps},
            name="django.contrib.sitemaps.views.sitemap",
        ),
        path(
            "robots.txt",
            TemplateView.as_view(template_name="robots.txt", content_type="text/plain"),
            name="robots_txt",
        ),
        path(
            "ucet/prihlaseni/",
            views.KsichtLoginView.as_view(
                template_name="account/login.html",
                form_class=forms.KsichtAuthenticationForm,
            ),
            name="login",
        ),
        path(
            "ucet/profil/",
            views.UserProfileEditView.as_view(),
            name="edit_profile",
        ),
        path("ucet/odhlaseni/", auth_views.LogoutView.as_view(), name="logout"),
        path(
            "ucet/zmena-hesla/",
            views.KsichtPasswordChangeView.as_view(),
            name="password_change",
        ),
        path(
            "ucet/zmena-hesla/hotovo/",
            auth_views.PasswordChangeDoneView.as_view(),
            name="password_change_done",
        ),
        path(
            "ucet/sprava",
            RedirectView.as_view(url="/ucet/sprava/", permanent=True),
        ),
        path(
            "ucet/sprava/",
            views.AccountManagementView.as_view(),
            name="account_management",
        ),
        path(
            "ucet/sprava/relace/ukoncit/",
            views.AccountSessionRevokeView.as_view(),
            name="account_session_revoke",
        ),
        path(
            "ucet/zapomenute-heslo/",
            auth_views.PasswordResetView.as_view(
                template_name="account/password_reset_form.html",
                form_class=forms.KsichtPasswordResetForm,
            ),
            name="password_reset",
        ),
        path(
            "ucet/zapomenute-heslo/hotovo/",
            auth_views.PasswordResetDoneView.as_view(
                template_name="account/password_reset_done.html"
            ),
            name="password_reset_done",
        ),
        path(
            "ucet/zapomenute-heslo/overeni/<uidb64>/<token>/",
            auth_views.PasswordResetConfirmView.as_view(
                template_name="account/password_reset_confirm.html",
                form_class=forms.KsichtSetPasswordForm,
            ),
            name="password_reset_confirm",
        ),
        path(
            "ucet/zapomenute-heslo/dokonceno/",
            auth_views.PasswordResetCompleteView.as_view(
                template_name="account/password_reset_complete.html"
            ),
            name="password_reset_complete",
        ),
        path(
            "ucet/aktivace/dokonceno/",
            TemplateView.as_view(
                template_name="django_registration/activation_complete.html"
            ),
            name="django_registration_activation_complete",
        ),
        # The activation key can make use of any character from the
        # URL-safe base64 alphabet, plus the colon as a separator.
        re_path(
            r"^ucet/aktivace/",
            views.KsichtActivationView.as_view(),
            name="django_registration_activate",
        ),
        path(
            "ucet/registrace/",
            reg_views.RegistrationView.as_view(form_class=forms.KsichtRegistrationForm),
            name="django_registration_register",
        ),
        path(
            "ucet/registrace/dokonceno/",
            TemplateView.as_view(
                template_name="django_registration/registration_complete.html"
            ),
            name="django_registration_complete",
        ),
        path(
            "ucet/registrace-uzavrena/",
            TemplateView.as_view(
                template_name="django_registration/registration_closed.html"
            ),
            name="django_registration_disallowed",
        ),
        path(
            "ucty/registrace/",
            RedirectView.as_view(url="/ucet/registrace/", permanent=True),
            name="registration_legacy_redirect",
        ),
    ]
    + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
    + [
        path("<path:url>", views.permission_protected_flatpage),
    ]
)


if settings.DEBUG_TOOLBAR:
    import debug_toolbar

    urlpatterns = [
        path("__debug__/", include(debug_toolbar.urls)),
    ] + urlpatterns


handler500 = "ksicht.views.custom_server_error"
