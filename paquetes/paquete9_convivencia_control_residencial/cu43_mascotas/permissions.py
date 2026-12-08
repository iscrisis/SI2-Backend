"""CU43 — permisos con los códigos RBAC existentes (sin códigos nuevos).

- Administración (``manage_residents``): padrón completo, requisitos, revisión,
  cambios de unidad/responsable, bajas y vínculos con CU42/incidencias.
- Seguridad (``validate_visits``/``register_entry_exit``/``capture_security_evidence``):
  solo lectura operativa (identificación de mascotas activas, sin documentos).
- Residente: registra y gestiona únicamente las mascotas de las que es responsable.
"""

from dataclasses import dataclass, field

from rest_framework.permissions import BasePermission

from condominiums.models import Resident
from tenancy.context import TenantContext

from ..cu42_infracciones_descargos.services import _active_units

MANAGE_PERMISSION = "manage_residents"
SECURITY_PERMISSIONS = ("validate_visits", "register_entry_exit", "capture_security_evidence")


def active_tenant(request):
    return getattr(request, "tenant", None) or TenantContext.get_current_tenant()


@dataclass
class PetScope:
    tenant: object
    user: object
    manage: bool = False
    security: bool = False
    resident: Resident | None = None
    unit_ids: set = field(default_factory=set)

    @property
    def staff(self):
        return self.manage or self.security

    @property
    def allowed(self):
        return self.staff or self.resident is not None


def build_scope(user, tenant):
    perm = user.has_system_permission
    manage = user.is_superuser or perm(MANAGE_PERMISSION)
    scope = PetScope(tenant=tenant, user=user, manage=manage,
                     security=not manage and any(perm(code) for code in SECURITY_PERMISSIONS))
    if getattr(user, "person_id", None):
        scope.resident = (Resident.objects.all_tenants()
                          .filter(condominium=tenant, person_id=user.person_id, status=Resident.Status.ACTIVE).first())
        if scope.resident:
            scope.unit_ids = _active_units(scope.resident)
    return scope


class CanUsePets(BasePermission):
    message = "No tienes permiso para consultar el padrón de mascotas en este condominio."

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        tenant = active_tenant(request)
        if tenant is None:
            self.message = "Selecciona un condominio activo para gestionar mascotas."
            return False
        request.pet_scope = build_scope(user, tenant)
        return request.pet_scope.allowed
