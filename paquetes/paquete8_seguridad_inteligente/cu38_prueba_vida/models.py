"""CU38: única persistencia nueva. No guarda imágenes, solo métricas del análisis."""

import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q


class LivenessChallenge(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING", "Pendiente"
        PASSED = "PASSED", "Prueba de vida superada"
        FAILED = "FAILED", "Prueba de vida no superada"
        UNAVAILABLE = "UNAVAILABLE", "Verificación no disponible"

    condominium = models.ForeignKey("condominiums.Condominium", on_delete=models.CASCADE,
                                    related_name="liveness_challenges")
    operator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    resident = models.ForeignKey("condominiums.Resident", on_delete=models.PROTECT, related_name="liveness_challenges")
    # Secuencia de posiciones exigidas, p. ej. ["CENTER", "LEFT", "RIGHT"].
    sequence = models.JSONField()
    # Se entrega al iniciar y debe volver al verificar: un desafío solo se usa una vez.
    nonce = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    completed_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    reason = models.CharField(max_length=40, blank=True)
    reason_message = models.CharField(max_length=300, blank=True)
    frame_count = models.PositiveSmallIntegerField(default=0)
    metrics = models.JSONField(default=dict, blank=True)
    # Resultado de identidad registrado en el flujo facial existente (CU17).
    face_verification = models.OneToOneField("security.FaceVerification", on_delete=models.SET_NULL, null=True,
                                             blank=True, related_name="liveness_challenge")

    class Meta:
        db_table = "cu38_liveness_challenge"
        ordering = ("-created_at", "-pk")
        constraints = [
            models.CheckConstraint(
                condition=Q(status="PENDING", completed_at__isnull=True) | (~Q(status="PENDING") & Q(completed_at__isnull=False)),
                name="cu38_completion_consistent",
            ),
        ]
