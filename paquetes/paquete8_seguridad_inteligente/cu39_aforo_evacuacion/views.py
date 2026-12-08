from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from ..cu40_investigacion_eventos.permissions import active_tenant
from . import services
from .permissions import CanConfigureCapacity, CanOperateEvacuation
from .serializers import CapacitySerializer, RollCallFilterSerializer, StartDrillSerializer

TAG = "PK08 · CU39 Control de aforo y evacuación"


class Cu39View(APIView):
    permission_classes = [IsAuthenticated, CanOperateEvacuation]


class OccupancyView(Cu39View):
    @extend_schema(tags=[TAG], summary="Ocupación estimada, aforo y alerta", responses={200: dict})
    def get(self, request):
        return Response(services.occupancy(active_tenant(request)))


class CapacityView(APIView):
    permission_classes = [IsAuthenticated, CanConfigureCapacity]

    @extend_schema(tags=[TAG], summary="Configurar el aforo máximo", request=CapacitySerializer, responses={200: dict})
    def put(self, request):
        serializer = CapacitySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        tenant = active_tenant(request)
        services.set_capacity(tenant, request.user, serializer.validated_data["max_occupancy"], request=request)
        return Response(services.occupancy(tenant))


class DrillListView(Cu39View):
    @extend_schema(tags=[TAG], summary="Historial de simulacros", responses={200: dict})
    def get(self, request):
        return Response({"results": services.history(active_tenant(request))})

    @extend_schema(tags=[TAG], summary="Iniciar un simulacro de evacuación", request=StartDrillSerializer,
                   responses={201: dict})
    def post(self, request):
        serializer = StartDrillSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        tenant = active_tenant(request)
        drill = services.start_drill(tenant, request.user, serializer.validated_data["notes"], request=request)
        return Response(services.drill_detail(tenant, drill.pk), status=status.HTTP_201_CREATED)


class DrillDetailView(Cu39View):
    @extend_schema(tags=[TAG], summary="Detalle y pase de lista de un simulacro", parameters=[RollCallFilterSerializer],
                   responses={200: dict})
    def get(self, request, drill_id):
        filters = RollCallFilterSerializer(data=request.query_params)
        filters.is_valid(raise_exception=True)
        data = filters.validated_data
        return Response(services.drill_detail(active_tenant(request), drill_id, data["search"].strip(),
                                              data["status"], data["kind"]))


class ConfirmEntryView(Cu39View):
    @extend_schema(tags=[TAG], summary="Confirmar la evacuación de una persona", request=None, responses={200: dict})
    def post(self, request, drill_id, entry_id):
        entry = services.confirm_entry(active_tenant(request), request.user, drill_id, entry_id, request=request)
        return Response(services.entry_payload(entry))


class FinishDrillView(Cu39View):
    @extend_schema(tags=[TAG], summary="Finalizar el simulacro", request=None, responses={200: dict})
    def post(self, request, drill_id):
        tenant = active_tenant(request)
        services.finish_drill(tenant, request.user, drill_id, request=request)
        return Response(services.drill_detail(tenant, drill_id))
