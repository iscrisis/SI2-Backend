"""CU41 — plazas, asignación permanente a unidades y ocupación temporal.

Los vehículos reutilizan ``security.DemoVehicle``. La asignación (plaza ↔ unidad)
y la ocupación (plaza ↔ vehículo) son registros separados: liberar una plaza no
termina su asignación. Los índices únicos parciales impiden, incluso con
operaciones simultáneas, dos asignaciones u ocupaciones activas de una plaza.
"""

from django.db import models
from django.db.models import F, Q
from django.utils import timezone


class ParkingSpot(models.Model):
    condominium = models.ForeignKey("condominiums.Condominium", on_delete=models.CASCADE, related_name="parking_spots")
    code = models.CharField(max_length=20)
    location = models.CharField(max_length=120, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "cu41_parking_spot"
        ordering = ("code",)
        constraints = [
            models.UniqueConstraint(fields=("condominium", "code"), name="cu41_unique_spot_code"),
        ]

    def __str__(self):
        return self.code


class SpotAssignment(models.Model):
    condominium = models.ForeignKey("condominiums.Condominium", on_delete=models.CASCADE, related_name="+")
    spot = models.ForeignKey(ParkingSpot, on_delete=models.PROTECT, related_name="assignments")
    unit = models.ForeignKey("condominiums.Unit", on_delete=models.PROTECT, related_name="parking_assignments")
    notes = models.CharField(max_length=200, blank=True)
    started_at = models.DateTimeField(default=timezone.now)
    ended_at = models.DateTimeField(null=True, blank=True)
    assigned_by = models.ForeignKey("accounts.User", on_delete=models.SET_NULL, null=True, related_name="+")
    ended_by = models.ForeignKey("accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        db_table = "cu41_spot_assignment"
        ordering = ("-started_at",)
        constraints = [
            models.UniqueConstraint(fields=("spot",), condition=Q(ended_at__isnull=True), name="cu41_one_active_assignment"),
            models.CheckConstraint(condition=Q(ended_at__isnull=True) | Q(ended_at__gte=F("started_at")),
                                   name="cu41_assignment_dates"),
        ]


class SpotOccupancy(models.Model):
    condominium = models.ForeignKey("condominiums.Condominium", on_delete=models.CASCADE, related_name="+")
    spot = models.ForeignKey(ParkingSpot, on_delete=models.PROTECT, related_name="occupancies")
    vehicle = models.ForeignKey("security.DemoVehicle", on_delete=models.PROTECT, related_name="parking_occupancies")
    assignment = models.ForeignKey(SpotAssignment, on_delete=models.PROTECT, related_name="occupancies")
    entered_at = models.DateTimeField(default=timezone.now)
    released_at = models.DateTimeField(null=True, blank=True)
    registered_by = models.ForeignKey("accounts.User", on_delete=models.SET_NULL, null=True, related_name="+")
    released_by = models.ForeignKey("accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        db_table = "cu41_spot_occupancy"
        ordering = ("-entered_at",)
        constraints = [
            models.UniqueConstraint(fields=("spot",), condition=Q(released_at__isnull=True), name="cu41_one_active_occupancy"),
            models.UniqueConstraint(fields=("vehicle",), condition=Q(released_at__isnull=True),
                                    name="cu41_vehicle_single_spot"),
            models.CheckConstraint(condition=Q(released_at__isnull=True) | Q(released_at__gte=F("entered_at")),
                                   name="cu41_occupancy_dates"),
        ]
