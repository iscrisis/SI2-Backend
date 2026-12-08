"""CU39: únicamente lo que no existe en el sistema.

* `OccupancySetting`: aforo máximo configurado por condominio.
* `EvacuationDrill`: simulacro (inicio, responsable, cierre).
* `EvacuationRollCallEntry`: lista fija generada al iniciar el simulacro y su
  confirmación individual. Guarda una copia del nombre y la unidad para que el
  historial no cambie si después se editan los datos de la persona.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone


class OccupancySetting(models.Model):
    condominium = models.OneToOneField(
        "condominiums.Condominium", on_delete=models.CASCADE, related_name="occupancy_setting"
    )
    max_occupancy = models.PositiveIntegerField()
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "cu39_occupancy_setting"
        constraints = [models.CheckConstraint(condition=Q(max_occupancy__gt=0), name="cu39_max_occupancy_positive")]


class EvacuationDrill(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "En curso"
        FINISHED = "FINISHED", "Finalizado"

    condominium = models.ForeignKey("condominiums.Condominium", on_delete=models.CASCADE,
                                    related_name="evacuation_drills")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    notes = models.CharField(max_length=300, blank=True)
    started_at = models.DateTimeField(default=timezone.now)
    started_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    finished_at = models.DateTimeField(null=True, blank=True)
    finished_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
                                    related_name="+")
    # Contexto del aforo al iniciar (el aforo puede cambiar después).
    capacity_at_start = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        db_table = "cu39_evacuation_drill"
        ordering = ("-started_at", "-pk")
        constraints = [
            # Un solo simulacro en curso por condominio, garantizado por la base.
            models.UniqueConstraint(fields=("condominium",), condition=Q(status="ACTIVE"),
                                    name="cu39_one_active_drill"),
            models.CheckConstraint(
                condition=Q(status="ACTIVE", finished_at__isnull=True) | Q(status="FINISHED", finished_at__isnull=False),
                name="cu39_drill_finish_consistent",
            ),
        ]


class EvacuationRollCallEntry(models.Model):
    class Kind(models.TextChoices):
        RESIDENT = "RESIDENT", "Residente"
        STAFF = "STAFF", "Personal"
        VISITOR = "VISITOR", "Visitante"
        OTHER = "OTHER", "Persona registrada"

    drill = models.ForeignKey(EvacuationDrill, on_delete=models.CASCADE, related_name="entries")
    # Identidad estable con la que se deduplicó (persona, autorización o documento).
    identity_key = models.CharField(max_length=120)
    person = models.ForeignKey("accounts.Person", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    display_name = models.CharField(max_length=220)
    kind = models.CharField(max_length=10, choices=Kind.choices)
    unit_code = models.CharField(max_length=40, blank=True)
    entered_at = models.DateTimeField()
    source_access_event = models.ForeignKey("security.AccessEvent", on_delete=models.SET_NULL, null=True, blank=True,
                                            related_name="+")
    confirmed_at = models.DateTimeField(null=True, blank=True)
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
                                     related_name="+")

    class Meta:
        db_table = "cu39_roll_call_entry"
        ordering = ("display_name", "pk")
        constraints = [
            models.UniqueConstraint(fields=("drill", "identity_key"), name="cu39_unique_person_per_drill"),
            models.CheckConstraint(
                condition=Q(confirmed_at__isnull=True, confirmed_by__isnull=True)
                | Q(confirmed_at__isnull=False, confirmed_by__isnull=False),
                name="cu39_confirmation_consistent",
            ),
        ]
