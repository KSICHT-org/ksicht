from django.conf import settings
from django_minify_html.middleware import MinifyHtmlMiddleware


class ConditionalMinifyHtmlMiddleware(MinifyHtmlMiddleware):
    """Minify HTML only when settings.HTML_MINIFY is enabled and outside admin."""

    def should_minify(self, request, response):
        if not getattr(settings, "HTML_MINIFY", False):
            return False
        if request.path.startswith("/admin/"):
            return False
        return super().should_minify(request, response)
