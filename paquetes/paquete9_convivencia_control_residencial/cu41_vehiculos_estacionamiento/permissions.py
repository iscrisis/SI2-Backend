"""CU41 — permisos con los códigos RBAC existentes (sin códigos nuevos).

- Administración (``manage_units``): plazas, asignaciones y todos los vehículos.
- Administración de residentes (``manage_residents``): todos los vehículos.
- Seguridad (``validate_visits`` / ``register_entry_exit``): consulta autorizaciones
  y registra ocupación y liberación; no modifica asignaciones ni vehículos.
- Residente con unidades activas: solo vehículos de sus unidades autorizadas.
"""

from dataclasses import dataclass, field
from datetime import date

from django.db.models import Q
from rest_framework.permissions import BasePermission

from condominiums.models import Resident, ResidentUnit
from tenancy.context import TenantContext

SECURITY_PERMISSIONS = ("validate_visits", "register_entry_exit")


def active_tenant(request):
    return getattr(request, "tenant", None) or TenantContext.get_current_tenant()


@dataclass
class ParkingScope:
    tenant: object
    user: object
    manage_parking: bool = False
    manage_vehicles: bool = False
    security: bool = False
    resident: Resident | None = None
    unit_ids: set = field(default_factory=set)

    @property
    def sees_all(self):
        return self.manage_parking or self.manage_vehicles or self.security

    @property
    def can_operate(self):
        return self.manage_parking or self.security

    @property
    def allowed(self):
        return self.sees_all or bool(self.unit_ids)


def active_unit_ids(resident):
    today = date.today()
    return set(
        ResidentUnit.objects.all_tenants()
        .filter(resident=resident, unit__sector__condominium_id=resident.condominium_id, start_date__lte=today)
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=today))
        .values_list("unit_id", flat=True)
    )


def build_scope(user, tenant):
    perm = user.has_system_permission
    scope = ParkingScope(
        tenant=tenant,
        user=user,
        manage_parking=user.is_superuser or perm("manage_units"),
        manage_vehicles=user.is_superuser or perm("manage_units") or perm("manage_residents"),
        security=any(perm(code) for code in SECURITY_PERMISSIONS),
    )
    if getattr(user, "person_id", None):
        scope.resident = (
            Resident.objects.all_tenants()
            .filter(condominium=tenant, person_id=user.person_id, status=Resident.Status.ACTIVE)
            .first()
        )
        if scope.resident:
            scope.unit_ids = active_unit_ids(scope.resident)
    return scope


class CanUseParking(BasePermission):
    message = "No tienes permiso para consultar vehículos y estacionamientos de este condominio."

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        tenant = active_tenant(request)
        if tenant is None:
            self.message = "Selecciona un condominio activo para gestionar vehículos y estacionamientos."
            return False
        request.parking_scope = build_scope(user, tenant)
        return request.parking_scope.allowed
