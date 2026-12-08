from rest_framework.permissions import BasePermission

from ..cu40_investigacion_eventos.permissions import active_tenant

# Personal de seguridad/portería y administración del condominio.
LIVENESS_PERMISSIONS = ("manage_settings", "validate_visits", "register_entry_exit")


def sees_all_attempts(user):
    """La administración consulta todos los intentos; el resto, solo los suyos."""
    return bool(user.is_superuser or user.has_system_permission("manage_settings"))


class CanRunLivenessChecks(BasePermission):
    message = "No tienes permiso para realizar verificaciones de prueba de vida en este condominio."

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if active_tenant(request) is None:
            self.message = "Selecciona un condominio activo para realizar la verificación."
            return False
        return user.is_superuser or any(user.has_system_permission(code) for code in LIVENESS_PERMISSIONS)
