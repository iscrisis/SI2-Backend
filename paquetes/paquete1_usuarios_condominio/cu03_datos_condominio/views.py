from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import SAFE_METHODS, BasePermission, IsAuthenticated
from rest_framework.response import Response
from auditlog.services import record_audit_event
from condominiums.models import Condominium
from paquetes.paquete1_usuarios_condominio.cu03_datos_condominio.serializers import CondominiumSerializer
from tenancy.context import TenantContext


def active_tenant(request):
    """Condominio resuelto por `TenantMiddleware` para la petición actual."""
    return getattr(request, "tenant", None) or TenantContext.get_current_tenant()


class CanManageCondominiumData(BasePermission):
    """
    CU03 en arquitectura multitenant.

    * Lectura: cualquier usuario autenticado, pero solo sobre su condominio activo
      (el filtrado lo hace `get_queryset`).
    * Edición: permiso `manage_settings` y únicamente sobre el condominio activo.
    * Alta y eliminación de condominios: exclusivas del administrador de la
      plataforma; los tenants se aprovisionan desde `/saas/` y borrar uno
      eliminaría en cascada todos sus datos.
    """

    message = "No tienes permiso para modificar los datos de este condominio."

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if user.is_superuser or request.method in SAFE_METHODS:
            return True
        if view.action in ("create", "destroy"):
            return False
        return user.has_system_permission("manage_settings")


class CondominiumViewSet(viewsets.ModelViewSet):
    serializer_class = CondominiumSerializer
    permission_classes = [IsAuthenticated, CanManageCondominiumData]

    def get_queryset(self):
        user = self.request.user
        if user.is_superuser:
            return Condominium.objects.all().order_by("name")
        tenant = active_tenant(self.request)
        if not tenant:
            return Condominium.objects.none()
        # Solo el condominio activo: un administrador nunca ve ni edita otros tenants.
        return Condominium.objects.filter(pk=tenant.pk).order_by("name")

    def perform_update(self, serializer):
        updated = serializer.save()
        record_audit_event(
            action_code="condominium.config.updated",
            resource_type="Condominium",
            resource_id=updated.id,
            description=f"Datos del condominio actualizados: '{updated.name}'.",
            actor_user=self.request.user,
            after_data={"name": updated.name},
            request=self.request,
        )

    @action(detail=False, methods=["get", "put", "patch"], url_path="current")
    def current(self, request):
        condo = active_tenant(request)

        if request.method == "GET":
            if not condo:
                return Response(
                    {"detail": "No hay un condominio activo en la sesión."},
                    status=status.HTTP_404_NOT_FOUND,
                )
            return Response(self.get_serializer(condo).data)

        if not condo:
            # Configurar un condominio sin tenant activo equivale a crear un tenant:
            # solo el administrador de la plataforma puede hacerlo.
            if not request.user.is_superuser:
                raise PermissionDenied("No hay un condominio activo en la sesión.")
            serializer = self.get_serializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            new_condo = serializer.save()
            record_audit_event(
                action_code="condominium.config.created",
                resource_type="Condominium",
                resource_id=new_condo.id,
                description=f"Condominio configurado: '{new_condo.name}'.",
                actor_user=request.user,
                after_data={"name": new_condo.name},
                request=request,
            )
            return Response(serializer.data, status=status.HTTP_201_CREATED)

        partial = request.method == "PATCH"
        serializer = self.get_serializer(condo, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        updated_condo = serializer.save()
        record_audit_event(
            action_code="condominium.config.updated",
            resource_type="Condominium",
            resource_id=updated_condo.id,
            description=f"Datos del condominio actualizados: '{updated_condo.name}'.",
            actor_user=request.user,
            after_data={"name": updated_condo.name},
            request=request,
        )
        return Response(serializer.data)
