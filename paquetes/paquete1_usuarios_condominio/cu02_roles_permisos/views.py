"""Vistas para CU02: Gestionar usuarios, roles y permisos."""

from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import generics, permissions, status
from rest_framework.exceptions import NotFound
from rest_framework.response import Response

from accounts.api_serializers import ErrorResponseSerializer
from accounts.models import Role, SystemPermission, User
from accounts.serializers import UserSerializer
from auditlog.services import record_audit_event

from .permissions import CanEditGlobalRoleTemplates, CanManageRoles
from .serializers import (
    InternalUserCreateSerializer,
    PendingResidentSerializer,
    ResidentReviewSerializer,
    RoleDetailSerializer,
    RolePermissionsUpdateSerializer,
    SystemPermissionSerializer,
)


class RoleListView(generics.ListAPIView):
    """Lista todos los roles activos del sistema. Solo Administrador. (CU02)"""

    permission_classes = [permissions.IsAuthenticated, CanManageRoles]
    serializer_class = RoleDetailSerializer
    queryset = Role.objects.filter(is_active=True).prefetch_related("permissions").order_by("name")
    pagination_class = None

    @extend_schema(
        tags=["Roles y Permisos"],
        summary="Listar roles del sistema",
        responses={
            200: RoleDetailSerializer(many=True),
            401: OpenApiResponse(ErrorResponseSerializer, description="No autenticado."),
            403: OpenApiResponse(ErrorResponseSerializer, description="Sin permisos de administrador."),
        },
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)


class AllPermissionsView(generics.GenericAPIView):
    """Lista todos los permisos activos del sistema. Solo Administrador. (CU02)"""

    permission_classes = [permissions.IsAuthenticated, CanManageRoles]

    @extend_schema(
        tags=["Roles y Permisos"],
        summary="Listar permisos disponibles",
        responses={
            200: SystemPermissionSerializer(many=True),
            401: OpenApiResponse(ErrorResponseSerializer, description="No autenticado."),
            403: OpenApiResponse(ErrorResponseSerializer, description="Sin permisos de administrador."),
        },
    )
    def get(self, request):
        qs = SystemPermission.objects.filter(is_active=True).order_by("module", "code")
        return Response(SystemPermissionSerializer(qs, many=True).data)


class RolePermissionsView(generics.GenericAPIView):
    """Consulta (Administrador) o actualiza (solo plataforma) los permisos de un rol. (CU02)"""

    permission_classes = [permissions.IsAuthenticated, CanManageRoles, CanEditGlobalRoleTemplates]

    def _get_role(self, slug: str) -> Role:
        try:
            return Role.objects.prefetch_related("permissions").get(slug=slug, is_active=True)
        except Role.DoesNotExist:
            raise NotFound(f"No existe un rol activo con slug '{slug}'.")

    @extend_schema(
        tags=["Roles y Permisos"],
        summary="Consultar permisos de un rol",
        responses={
            200: RoleDetailSerializer,
            401: OpenApiResponse(ErrorResponseSerializer, description="No autenticado."),
            403: OpenApiResponse(ErrorResponseSerializer, description="Sin permisos de administrador."),
            404: OpenApiResponse(ErrorResponseSerializer, description="Rol no encontrado."),
        },
    )
    def get(self, request, slug: str):
        role = self._get_role(slug)
        return Response(RoleDetailSerializer(role).data)

    @extend_schema(
        tags=["Roles y Permisos"],
        summary="Actualizar permisos de un rol",
        request=RolePermissionsUpdateSerializer,
        responses={
            200: RoleDetailSerializer,
            400: OpenApiResponse(ErrorResponseSerializer, description="Configuración inválida o regla crítica violada."),
            401: OpenApiResponse(ErrorResponseSerializer, description="No autenticado."),
            403: OpenApiResponse(ErrorResponseSerializer, description="Sin permisos de administrador."),
            404: OpenApiResponse(ErrorResponseSerializer, description="Rol no encontrado."),
        },
    )
    def patch(self, request, slug: str):
        role = self._get_role(slug)
        serializer = RolePermissionsUpdateSerializer(
            data=request.data, context={"role": role, "request": request}
        )
        serializer.is_valid(raise_exception=True)
        updated_role = serializer.save()
        updated_role.refresh_from_db()
        record_audit_event(
            action_code="roles.permissions.updated",
            resource_type="Role",
            resource_id=updated_role.id,
            description=f"Actualización de permisos del rol '{updated_role.name}'.",
            actor_user=request.user,
            after_data={"permissions": serializer.validated_data.get("permissions")},
            request=request,
        )
        return Response(RoleDetailSerializer(updated_role).data)


# ── Usuarios internos ────────────────────────────────────────────────────────

class InternalUserCreateView(generics.GenericAPIView):
    """Crea un usuario interno con rol asignado. Solo Administrador. (CU02)"""

    permission_classes = [permissions.IsAuthenticated, CanManageRoles]
    serializer_class = InternalUserCreateSerializer

    @extend_schema(
        tags=["Roles y Permisos"],
        summary="Crear usuario interno",
        request=InternalUserCreateSerializer,
        responses={
            201: UserSerializer,
            400: OpenApiResponse(ErrorResponseSerializer, description="Datos inválidos."),
            401: OpenApiResponse(ErrorResponseSerializer, description="No autenticado."),
            403: OpenApiResponse(ErrorResponseSerializer, description="Sin permisos de administrador."),
        },
    )
    def post(self, request):
        serializer = self.get_serializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        user = serializer.create(serializer.validated_data)
        record_audit_event(
            action_code="users.internal.created",
            resource_type="User",
            resource_id=user.id,
            description=f"Creación de usuario interno '{user.email}' con rol '{user.role.name if user.role else 'Sin rol'}'.",
            actor_user=request.user,
            after_data={"email": user.email, "role": user.role.slug if user.role else None},
            request=request,
        )
        return Response(UserSerializer(user).data, status=status.HTTP_201_CREATED)


# ── Residentes pendientes ────────────────────────────────────────────────────

class PendingResidentsView(generics.ListAPIView):
    """Lista Residentes cuya solicitud está pendiente de aprobación. Solo Administrador. (CU02)"""

    permission_classes = [permissions.IsAuthenticated, CanManageRoles]
    serializer_class = PendingResidentSerializer
    pagination_class = None

    def get_queryset(self):
        from tenancy.context import TenantContext
        tenant = getattr(self.request, "tenant", None) or TenantContext.get_current_tenant()
        qs = (
            User.objects
            .filter(role__slug="residente", is_approved=False, is_active=True)
            .select_related("person", "role")
            .order_by("date_joined")
        )
        if tenant and not TenantContext.is_global():
            qs = qs.filter(tenant_memberships__condominium=tenant)
        return qs

    @extend_schema(
        tags=["Roles y Permisos"],
        summary="Listar Residentes pendientes de aprobación",
        responses={
            200: PendingResidentSerializer(many=True),
            401: OpenApiResponse(ErrorResponseSerializer, description="No autenticado."),
            403: OpenApiResponse(ErrorResponseSerializer, description="Sin permisos de administrador."),
        },
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)


class ResidentReviewView(generics.GenericAPIView):
    """Aprueba o rechaza la solicitud de un Residente pendiente. Solo Administrador. (CU02)"""

    permission_classes = [permissions.IsAuthenticated, CanManageRoles]
    serializer_class = ResidentReviewSerializer

    def _get_pending_user(self, pk: int) -> User:
        from tenancy.context import TenantContext
        tenant = getattr(self.request, "tenant", None) or TenantContext.get_current_tenant()
        qs = User.objects.select_related("role").filter(
            pk=pk, role__slug="residente", is_approved=False,
        )
        if tenant and not TenantContext.is_global():
            qs = qs.filter(tenant_memberships__condominium=tenant)
        user = qs.first()
        if not user:
            raise NotFound(f"No existe un Residente pendiente con id '{pk}' en este condominio.")
        return user

    @extend_schema(
        tags=["Roles y Permisos"],
        summary="Aprobar o rechazar Residente",
        request=ResidentReviewSerializer,
        responses={
            200: PendingResidentSerializer,
            400: OpenApiResponse(ErrorResponseSerializer, description="Acción inválida."),
            401: OpenApiResponse(ErrorResponseSerializer, description="No autenticado."),
            403: OpenApiResponse(ErrorResponseSerializer, description="Sin permisos de administrador."),
            404: OpenApiResponse(ErrorResponseSerializer, description="Residente pendiente no encontrado."),
        },
    )
    def patch(self, request, pk: int):
        user = self._get_pending_user(pk)
        serializer = self.get_serializer(data=request.data, context={"user": user, "request": request})
        serializer.is_valid(raise_exception=True)
        updated = serializer.save()
        status_label = "aprobada" if updated.is_approved else "rechazada"
        record_audit_event(
            action_code="residents.approval.reviewed",
            resource_type="User",
            resource_id=updated.id,
            description=f"Solicitud del residente '{updated.email}' fue {status_label}.",
            actor_user=request.user,
            after_data={"is_approved": updated.is_approved},
            request=request,
        )
        return Response(PendingResidentSerializer(updated).data)
