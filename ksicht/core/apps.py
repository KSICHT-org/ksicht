from django.apps import AppConfig


class Core(AppConfig):
    name = "ksicht.core"
    verbose_name = "KSICHT"

    def ready(self):
        from .audit import connect_admin_log_signal, connect_hijack_signals

        connect_admin_log_signal()
        connect_hijack_signals()
