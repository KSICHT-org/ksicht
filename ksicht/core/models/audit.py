import uuid

from django.db import models

from .accounts import Participant, User


class ActionLog(models.Model):
    class Action(models.TextChoices):
        CREATE = "create", "Vytvoření"
        UPDATE = "update", "Úprava"
        DELETE = "delete", "Smazání"
        UPLOAD = "upload", "Nahrání souboru"
        RECALCULATE = "recalculate", "Přepočet nálepek"
        REVEAL = "reveal", "Zobrazení údajů"
        VIEW_FILE = "view_file", "Zobrazení souboru"
        EXPORT = "export", "Export"
        PASSWORD_RESET = "password_reset", "Reset hesla"
        ACCOUNT_ACTIVATE = "account_activate", "Aktivace účtu"
        ACCOUNT_DEACTIVATE = "account_deactivate", "Deaktivace účtu"
        HIJACK_START = "hijack_start", "Přepnutí na uživatele"
        HIJACK_END = "hijack_end", "Ukončení přepnutí"
        ADMIN_ADD = "admin_add", "Admin: přidání"
        ADMIN_CHANGE = "admin_change", "Admin: úprava"
        ADMIN_DELETE = "admin_delete", "Admin: smazání"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(
        verbose_name="Čas", auto_now_add=True
    )
    actor = models.ForeignKey(
        User,
        verbose_name="Uživatel",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="action_logs",
    )
    actor_label = models.CharField(verbose_name="Uživatel (snapshot)", max_length=255)
    hijacked_as = models.ForeignKey(
        User,
        verbose_name="V zastoupení za",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="hijacked_action_logs",
    )
    hijacked_as_label = models.CharField(
        verbose_name="V zastoupení za (snapshot)",
        max_length=255,
        blank=True,
        default="",
        db_index=True,
    )
    action = models.CharField(
        verbose_name="Akce",
        max_length=32,
        choices=Action.choices,
        db_index=True,
    )
    batch_id = models.UUIDField(
        verbose_name="Skupina (batch)", null=True, blank=True
    )
    target_type = models.CharField(
        verbose_name="Typ záznamu", max_length=100, db_index=True
    )
    target_id = models.CharField(verbose_name="ID záznamu", max_length=100, blank=True)
    target_label = models.CharField(verbose_name="Cíl", max_length=255)
    subject_participant = models.ForeignKey(
        Participant,
        verbose_name="Dotčený účastník",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audit_logs",
    )
    summary = models.CharField(verbose_name="Shrnutí", max_length=500)
    changes = models.JSONField(verbose_name="Změny", default=dict, blank=True)

    class Meta:
        verbose_name = "Záznam změn"
        verbose_name_plural = "Záznam změn"
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["-created_at"]),
            models.Index(fields=["subject_participant", "-created_at"]),
            models.Index(fields=["batch_id"]),
        ]

    def __str__(self):
        return f"[{self.get_action_display()}] {self.actor_label}: {self.summary}"
