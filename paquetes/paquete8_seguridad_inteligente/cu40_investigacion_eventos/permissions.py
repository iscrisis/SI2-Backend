from rest_framework.permissions import BasePermission

from tenancy.context import TenantContext

# Administración del condominio y personal de seguridad/portería.
INVESTIGATION_PERMISSIONS = ("manage_settings", "manage_visits", "validate_visits", "register_entry_exit")


def active_tenant(request):
    return getattr(request, "tenant", None) or TenantContext.get_current_tenant()


class CanInvestigateSecurityEvents(BasePermission):
    """
    CU40 — reglas 1 y 2: solo usuarios autorizados y siempre dentro del
    condominio activo. Sin tenant (incluido el superusuario en modo global) se
    rechaza: una investigación nunca mezcla condominios.
    """

    message = "No tienes permiso para investigar eventos de seguridad en este condominio."

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if active_tenant(request) is None:
            self.message = "Selecciona un condominio activo para realizar la investigación."
            return False
        if user.is_superuser:
            return True
        return any(user.has_system_permission(code) for code in INVESTIGATION_PERMISSIONS)
