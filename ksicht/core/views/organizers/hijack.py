from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.auth.views import redirect_to_login
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponseForbidden
from django.shortcuts import render
from django.views import View

from ..base import has_staff_perm


__all__ = ("HijackPickerView",)

User = get_user_model()


class HijackPickerView(View):
    template_name = "core/manage/hijack_picker.html"
    paginate_by = 25

    def get(self, request):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if (
            not has_staff_perm(request.user, "core.can_hijack")
            or getattr(request.user, "is_hijacked", False)
        ):
            return HttpResponseForbidden()

        q = (request.GET.get("q") or "").strip()
        group_id = (request.GET.get("group") or "").strip()

        qs = (
            User.objects.prefetch_related("groups")
            .exclude(pk=request.user.pk)
            .order_by("last_name", "first_name", "email")
        )
        if not request.user.is_superuser:
            qs = qs.exclude(is_superuser=True).exclude(is_staff=True)
        if q:
            qs = qs.filter(
                Q(first_name__icontains=q)
                | Q(last_name__icontains=q)
                | Q(email__icontains=q)
                | Q(groups__name__icontains=q)
            ).distinct()
        if group_id.isdigit():
            qs = qs.filter(groups__pk=int(group_id)).distinct()

        paginator = Paginator(qs, self.paginate_by)
        page_obj = paginator.get_page(request.GET.get("page"))

        getvars = request.GET.copy()
        getvars.pop("page", None)
        encoded = getvars.urlencode()

        return render(
            request,
            self.template_name,
            {
                "page_obj": page_obj,
                "paginator": paginator,
                "is_paginated": page_obj.has_other_pages(),
                "groups": Group.objects.order_by("name"),
                "q": q,
                "selected_group": group_id,
                "getvars": f"&{encoded}" if encoded else "",
            },
        )
