from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from auditlog.services import record_audit_event

from . import services
from .permissions import CanInvestigateSecurityEvents, active_tenant
from .serializers import InvestigationQuerySerializer

TAG = "PK08 · CU40 Investigación de eventos de seguridad"


class Cu40BaseView(APIView):
    permission_classes = [IsAuthenticated, CanInvestigateSecurityEvents]


class InvestigationOptionsView(Cu40BaseView):
    """Personas, unidades, fuentes y valores por defecto del condominio activo."""

    @extend_schema(tags=[TAG], summary="Opciones de filtro para la investigación", responses={200: dict})
    def get(self, request):
        return Response(services.options(active_tenant(request), request.user))


class InvestigationView(Cu40BaseView):
    """
    Ejecuta una investigación: cronología unificada, hallazgos y resumen.

    Es POST porque registra la consulta en la auditoría (CU16), pero no
    modifica ningún registro de las fuentes.
    """

    @extend_schema(tags=[TAG], summary="Investigar eventos de seguridad", request=InvestigationQuerySerializer,
                   responses={200: dict})
    def post(self, request):
        serializer = InvestigationQuerySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        tenant = active_tenant(request)
        result = services.investigate(tenant, request.user, serializer.validated_data)
        record_audit_event(
            action_code="security.investigation.run",
            resource_type="SecurityInvestigation",
            description=(f"Investigación CU40 del {result['filters']['date_from']} al {result['filters']['date_to']}: "
                         f"{result['summary']['total_events']} evento(s), {len(result['findings'])} hallazgo(s)."),
            actor_user=request.user,
            after_data={
                "filters": result["filters"],
                "total_events": result["summary"]["total_events"],
                "findings": [finding["rule"] for finding in result["findings"]],
            },
            request=request,
        )
        return Response(result)


class InvestigationEventDetailView(Cu40BaseView):
    """Detalle de solo lectura del registro original (regla 3: no se modifica)."""

    @extend_schema(
        tags=[TAG], summary="Detalle de un evento de la investigación", responses={200: dict},
        parameters=[OpenApiParameter("source", str, OpenApiParameter.PATH), OpenApiParameter("pk", str, OpenApiParameter.PATH)],
    )
    def get(self, request, source, pk):
        return Response(services.event_detail(active_tenant(request), request.user, source, pk))
