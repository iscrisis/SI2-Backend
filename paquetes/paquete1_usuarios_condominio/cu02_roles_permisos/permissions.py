"""Permisos para CU02: Gestionar usuarios, roles y permisos."""

from rest_framework.permissions import SAFE_METHODS, BasePermission


class CanManageRoles(BasePermission):
    """Restringe la gestión de roles y permisos al rol Administrador. (CU02 - RN1)"""

    message = "No tienes permiso para gestionar roles y permisos del sistema."

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and user.has_system_permission("manage_roles"))


class CanEditGlobalRoleTemplates(BasePermission):
    """
    Los roles (`accounts.Role`) son plantillas globales compartidas por todos los
    condominios: `User.has_system_permission` consulta `user.role`, sin tenant.
    Si el administrador de un condominio cambiara los permisos de "residente",
    el cambio afectaría a los residentes de todos los demás condominios.

    Por eso la edición queda reservada al administrador de la plataforma
    (superusuario). La consulta de roles y permisos no cambia.
    """

    message = (
        "Los roles son compartidos por todos los condominios; solo el administrador "
        "de la plataforma puede modificar sus permisos."
    )

    def has_permission(self, request, view):
        if request.method in SAFE_METHODS:
            return True
        user = request.user
        return bool(user and user.is_authenticated and user.is_superuser)
