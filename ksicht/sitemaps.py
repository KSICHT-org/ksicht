from django.contrib.sitemaps import Sitemap
from django.urls import reverse

from ksicht.core.models.events import Event

class StaticViewSitemap(Sitemap):
    def items(self):
        return [
            "core:home",
            "core:grades_hub",
            "core:event_listing",
            "core:people"
        ]
    
    def location(self, item):
        return reverse(item)

class EventSitemap(Sitemap):
    def items(self):
        return Event.objects.filter(is_public=True).order_by("-start_date")

    def lastmod(self, obj):
        return obj.end_date