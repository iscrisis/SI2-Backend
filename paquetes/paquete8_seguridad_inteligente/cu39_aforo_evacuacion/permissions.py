from rest_framework.permissions import BasePermission

from ..cu40_investigacion_eventos.permissions import active_tenant

# Administración y personal de seguridad/portería: consultan el aforo y operan simulacros.
OPERATION_PERMISSIONS = ("manage_settings", "manage_visits", "validate_visits", "register_entry_exit")


class _TenantPermission(BasePermission):
    codes: tuple = ()

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if active_tenant(request) is None:
            self.message = "Selecciona un condominio activo para gestionar el aforo y la evacuación."
            return False
        return user.is_superuser or any(user.has_system_permission(code) for code in self.codes)


class CanOperateEvacuation(_TenantPermission):
    message = "No tienes permiso para gestionar el aforo y la evacuación de este condominio."
    codes = OPERATION_PERMISSIONS


class CanConfigureCapacity(_TenantPermission):
    message = "Solo la administración del condominio puede configurar el aforo máximo."
    codes = ("manage_settings",)
