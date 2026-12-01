from django.conf import settings
from django.db import models
import uuid


class Department(models.TextChoices):
    MANGROVE = "MANGROVE", "Mangrove (Bleue)"
    REFORESTATION = "REFORESTATION", "Reboisement (Green)"


class SessionStatus(models.TextChoices):
    PENDING = "PENDING", "En attente"
    PROCESSING = "PROCESSING", "En traitement"
    IN_REVIEW = "IN_REVIEW", "À valider"
    VALIDATED = "VALIDATED", "Validé"
    REJECTED = "REJECTED", "Rejeté"
    INTEGRATED = "INTEGRATED", "Intégré"
    FAILED = "FAILED", "Échec"


class ImportSession(models.Model):
    file_name = models.CharField(max_length=255)
    source_file = models.FileField(upload_to="imports/%Y/%m/", blank=True)
    google_source = models.ForeignKey(
        "imports_app.GoogleSource",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="portal_sessions",
    )
    data_type = models.ForeignKey(
        "imports_app.DataType",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="portal_sessions",
    )
    source_reference = models.CharField(max_length=500, unique=True, null=True, blank=True)
    import_job = models.ForeignKey(
        "imports_app.ImportJob",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="portal_sessions",
    )
    department = models.CharField(max_length=20, choices=Department.choices)
    status = models.CharField(max_length=20, choices=SessionStatus.choices, default=SessionStatus.PENDING)
    excluded_from_erp = models.BooleanField(default=False)
    total_rows = models.PositiveIntegerField(default=0)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def validated_rows(self):
        return self.rows.filter(status=ImportRow.RowStatus.VALIDATED).count()

    @property
    def error_rows(self):
        return self.rows.filter(status=ImportRow.RowStatus.REJECTED).count()

    @property
    def review_rows(self):
        return self.rows.filter(status=ImportRow.RowStatus.IN_REVIEW).count()


class ImportRow(models.Model):
    class RowStatus(models.TextChoices):
        PENDING = "PENDING", "En attente"
        VALIDATED = "VALIDATED", "Validée"
        IN_REVIEW = "IN_REVIEW", "À vérifier"
        REJECTED = "REJECTED", "Rejetée"
        INTEGRATED = "INTEGRATED", "Intégrée"

    session = models.ForeignKey(ImportSession, related_name="rows", on_delete=models.CASCADE)
    row_number = models.PositiveIntegerField()
    raw_data = models.JSONField(default=dict)
    normalized_data = models.JSONField(default=dict)
    status = models.CharField(max_length=20, choices=RowStatus.choices, default=RowStatus.PENDING)
    validation_message = models.CharField(max_length=500, blank=True)
    imported_row = models.ForeignKey(
        "imports_app.ImportedRow",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="portal_rows",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["row_number"]
        constraints = [
            models.UniqueConstraint(fields=["session", "row_number"], name="unique_session_row")
        ]


class IntegrationLog(models.Model):
    class LogStatus(models.TextChoices):
        OK = "OK", "Réussie"
        ERROR = "ERROR", "Erreur"

    session = models.ForeignKey(ImportSession, related_name="integration_logs", on_delete=models.CASCADE)
    row = models.ForeignKey(ImportRow, related_name="integration_logs", on_delete=models.SET_NULL, null=True)
    department = models.CharField(max_length=20, choices=Department.choices)
    target_table = models.CharField(max_length=120, blank=True)
    status = models.CharField(max_length=10, choices=LogStatus.choices)
    erp_id = models.CharField(max_length=120, blank=True)
    message = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class ProcessingExecution(models.Model):
    class ExecutionStatus(models.TextChoices):
        SUCCEEDED = "SUCCEEDED", "Réussie"
        PARTIAL = "PARTIAL", "Partielle"
        NEEDS_REVIEW = "NEEDS_REVIEW", "À vérifier"
        FAILED = "FAILED", "Échec"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    department = models.CharField(max_length=20, choices=Department.choices)
    status = models.CharField(max_length=20, choices=ExecutionStatus.choices)
    source_files = models.JSONField(default=list)
    summary = models.JSONField(default=dict)
    details = models.JSONField(default=list)
    warnings = models.JSONField(default=list)
    started_at = models.DateTimeField()
    completed_at = models.DateTimeField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="processing_executions",
    )

    class Meta:
        ordering = ["-started_at"]


class AIProviderConfiguration(models.Model):
    provider = models.CharField(max_length=32, unique=True, default="gemini")
    encrypted_api_key = models.TextField(blank=True, default="")
    model = models.CharField(max_length=255, blank=True, default="")
    base_url = models.CharField(max_length=1000, blank=True, default="")
    active = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "configuration_fournisseur_ia"


from .domain_models import (
    Control,
    DataType,
    ErpResponse,
    ErpSend,
    FieldMapping,
    GoogleAccount,
    GoogleSource,
    ImportedRow,
    ImportJob,
    NormalizedData,
    PortalUser,
    Processing,
    SourceTab,
    Synchronization,
    Validation,
    ValidationRule,
)
