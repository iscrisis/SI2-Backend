"""CU42 — expedientes de posibles infracciones, evidencias y descargos.

La cronología del expediente se obtiene del registro de auditoría existente
(append-only); aquí solo se guardan los datos propios del procedimiento. Las
evidencias y los descargos no se editan ni se eliminan.
"""

from django.db import models
from django.db.models import Q
from django.utils import timezone


class InfractionCase(models.Model):
    class Status(models.TextChoices):
        REPORTED = "REPORTED", "Reportada"
        VERIFIED = "VERIFIED", "Verificada"
        NOTIFIED = "NOTIFIED", "Notificada"
        IN_REVIEW = "IN_REVIEW", "En revisión"
        RESOLVED = "RESOLVED", "Resuelta"
        ARCHIVED = "ARCHIVED", "Archivada"

    class Outcome(models.TextChoices):
        CONFIRMED = "CONFIRMED", "Infracción comprobada"
        NOT_CONFIRMED = "NOT_CONFIRMED", "Infracción no comprobada"

    FINAL = (Status.RESOLVED, Status.ARCHIVED)

    condominium = models.ForeignKey("condominiums.Condominium", on_delete=models.CASCADE, related_name="infraction_cases")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.REPORTED)
    occurred_at = models.DateTimeField()
    reason = models.CharField(max_length=160)
    description = models.TextField()
    unit = models.ForeignKey("condominiums.Unit", on_delete=models.PROTECT, related_name="infraction_cases")
    resident = models.ForeignKey("condominiums.Resident", on_delete=models.PROTECT, null=True, blank=True,
                                 related_name="infraction_cases")
    vehicle = models.ForeignKey("security.DemoVehicle", on_delete=models.PROTECT, null=True, blank=True,
                                related_name="infraction_cases")
    reported_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT, related_name="reported_infractions")
    info_request = models.CharField(max_length=500, blank=True)
    rule_reference = models.CharField(max_length=200, blank=True)
    verification_notes = models.TextField(blank=True)
    defense_deadline = models.DateTimeField(null=True, blank=True)
    outcome = models.CharField(max_length=20, choices=Outcome.choices, blank=True)
    resolution = models.TextField(blank=True)
    measures = models.CharField(max_length=500, blank=True)
    decided_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "cu42_infraction_case"
        ordering = ("-created_at",)
        indexes = [models.Index(fields=("condominium", "status"), name="cu42_case_tenant_status")]
        constraints = [
            models.CheckConstraint(
                name="cu42_decision_consistent",
                condition=(Q(status__in=("RESOLVED", "ARCHIVED"), decided_at__isnull=False)
                           | (~Q(status__in=("RESOLVED", "ARCHIVED")) & Q(decided_at__isnull=True))),
            ),
            models.CheckConstraint(name="cu42_outcome_only_when_resolved",
                                   condition=Q(status="RESOLVED", outcome__in=("CONFIRMED", "NOT_CONFIRMED"))
                                   | (~Q(status="RESOLVED") & Q(outcome=""))),
        ]

    @property
    def is_final(self):
        return self.status in self.FINAL


class CaseDefense(models.Model):
    case = models.ForeignKey(InfractionCase, on_delete=models.PROTECT, related_name="defenses")
    resident = models.ForeignKey("condominiums.Resident", on_delete=models.PROTECT, related_name="+")
    author = models.ForeignKey("accounts.User", on_delete=models.PROTECT, related_name="+")
    statement = models.TextField()
    submitted_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "cu42_case_defense"
        ordering = ("submitted_at",)


class CaseEvidence(models.Model):
    class Kind(models.TextChoices):
        REPORT = "REPORT", "Evidencia del reporte"
        DEFENSE = "DEFENSE", "Documentación de descargo"

    case = models.ForeignKey(InfractionCase, on_delete=models.PROTECT, related_name="evidences")
    defense = models.ForeignKey(CaseDefense, on_delete=models.PROTECT, null=True, blank=True, related_name="evidences")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    file_path = models.CharField(max_length=500)
    original_name = models.CharField(max_length=160)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    uploaded_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT, related_name="+")
    uploaded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "cu42_case_evidence"
        ordering = ("uploaded_at",)
        constraints = [
            models.CheckConstraint(name="cu42_defense_evidence_linked",
                                   condition=Q(kind="REPORT", defense__isnull=True) | Q(kind="DEFENSE", defense__isnull=False)),
        ]
