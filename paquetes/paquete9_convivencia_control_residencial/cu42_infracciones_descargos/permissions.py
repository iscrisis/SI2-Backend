"""CU42 — permisos con los códigos RBAC existentes (sin códigos nuevos).

- Seguridad (``capture_security_evidence``/``register_entry_exit``/``validate_visits``):
  registra hechos y evidencias de sus propios reportes; nunca resuelve.
- Administración (``manage_residents``): revisa, verifica, solicita información,
  notifica y pasa a revisión.
- Autoridad habilitada (``manage_settings``): resuelve o archiva.
- Residente: consulta los expedientes que le notificaron y presenta descargos.
"""

from dataclasses import dataclass

from rest_framework.permissions import BasePermission

from condominiums.models import Resident
from tenancy.context import TenantContext

REPORT_PERMISSIONS = ("capture_security_evidence", "register_entry_exit", "validate_visits")
MANAGE_PERMISSION = "manage_residents"
RESOLVE_PERMISSION = "manage_settings"


def active_tenant(request):
    return getattr(request, "tenant", None) or TenantContext.get_current_tenant()


@dataclass
class CaseScope:
    tenant: object
    user: object
    report: bool = False
    manage: bool = False
    resolve: bool = False
    resident: Resident | None = None

    @property
    def staff(self):
        return self.report or self.manage or self.resolve

    @property
    def allowed(self):
        return self.staff or self.resident is not None


def build_scope(user, tenant):
    perm = user.has_system_permission
    manage = user.is_superuser or perm(MANAGE_PERMISSION)
    resolve = user.is_superuser or perm(RESOLVE_PERMISSION)
    scope = CaseScope(tenant=tenant, user=user, manage=manage, resolve=resolve,
                      report=manage or any(perm(code) for code in REPORT_PERMISSIONS))
    if getattr(user, "person_id", None):
        scope.resident = (Resident.objects.all_tenants()
                          .filter(condominium=tenant, person_id=user.person_id, status=Resident.Status.ACTIVE).first())
    return scope


class CanUseInfractions(BasePermission):
    message = "No tienes permiso para consultar expedientes de infracciones en este condominio."

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        tenant = active_tenant(request)
        if tenant is None:
            self.message = "Selecciona un condominio activo para gestionar infracciones."
            return False
        request.case_scope = build_scope(user, tenant)
        return request.case_scope.allowed
