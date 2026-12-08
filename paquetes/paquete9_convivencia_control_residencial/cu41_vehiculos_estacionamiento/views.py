from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from . import services
from .permissions import CanUseParking
from .serializers import (
    AssignSerializer,
    AuthorizationQuerySerializer,
    HistoryFilterSerializer,
    OccupySerializer,
    SpotFilterSerializer,
    SpotSerializer,
    VehicleFilterSerializer,
    VehicleSerializer,
)

TAG = "PK09 · CU41 Vehículos y plazas de estacionamiento"


def _valid(serializer_class, data, partial=False):
    serializer = serializer_class(data=data, partial=partial)
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


class Cu41View(APIView):
    permission_classes = [IsAuthenticated, CanUseParking]

    @property
    def scope(self):
        return self.request.parking_scope


class OptionsView(Cu41View):
    @extend_schema(tags=[TAG], summary="Unidades, residentes, tipos y permisos del usuario", responses={200: dict})
    def get(self, request):
        return Response(services.options(self.scope))


class SummaryView(Cu41View):
    @extend_schema(tags=[TAG], summary="Panel general de plazas y vehículos", responses={200: dict})
    def get(self, request):
        return Response(services.summary(self.scope))


class VehicleListView(Cu41View):
    @extend_schema(tags=[TAG], summary="Listar vehículos", parameters=[VehicleFilterSerializer], responses={200: dict})
    def get(self, request):
        return Response({"results": services.list_vehicles(self.scope, **_valid(VehicleFilterSerializer, request.query_params))})

    @extend_schema(tags=[TAG], summary="Registrar vehículo", request=VehicleSerializer, responses={201: dict})
    def post(self, request):
        data = _valid(VehicleSerializer, request.data)
        return Response(services.create_vehicle(self.scope, data, request), status=status.HTTP_201_CREATED)


class VehicleDetailView(Cu41View):
    @extend_schema(tags=[TAG], summary="Consultar vehículo", responses={200: dict})
    def get(self, request, pk):
        return Response(services.get_vehicle(self.scope, pk))

    @extend_schema(tags=[TAG], summary="Editar vehículo", request=VehicleSerializer, responses={200: dict})
    def patch(self, request, pk):
        data = _valid(VehicleSerializer, request.data, partial=True)
        return Response(services.update_vehicle(self.scope, pk, data, request))

    @extend_schema(tags=[TAG], summary="Dar de baja vehículo", responses={200: dict})
    def delete(self, request, pk):
        return Response(services.deactivate_vehicle(self.scope, pk, request))


class SpotListView(Cu41View):
    @extend_schema(tags=[TAG], summary="Listar plazas con estado", parameters=[SpotFilterSerializer], responses={200: dict})
    def get(self, request):
        return Response({"results": services.list_spots(self.scope, **_valid(SpotFilterSerializer, request.query_params))})

    @extend_schema(tags=[TAG], summary="Registrar plaza", request=SpotSerializer, responses={201: dict})
    def post(self, request):
        data = _valid(SpotSerializer, request.data)
        return Response(services.create_spot(self.scope, data, request), status=status.HTTP_201_CREATED)


class SpotDetailView(Cu41View):
    @extend_schema(tags=[TAG], summary="Consultar plaza e historial", responses={200: dict})
    def get(self, request, pk):
        return Response(services.get_spot(self.scope, pk))

    @extend_schema(tags=[TAG], summary="Editar o activar/desactivar plaza", request=SpotSerializer, responses={200: dict})
    def patch(self, request, pk):
        data = _valid(SpotSerializer, request.data, partial=True)
        return Response(services.update_spot(self.scope, pk, data, request))


class AssignView(Cu41View):
    @extend_schema(tags=[TAG], summary="Asignar plaza a unidad", request=AssignSerializer, responses={200: dict})
    def post(self, request, pk):
        data = _valid(AssignSerializer, request.data)
        return Response(services.assign_spot(self.scope, pk, data["unit_id"], data["notes"], request))


class UnassignView(Cu41View):
    @extend_schema(tags=[TAG], summary="Desasignar plaza", request=None, responses={200: dict})
    def post(self, request, pk):
        return Response(services.unassign_spot(self.scope, pk, request))


class OccupyView(Cu41View):
    @extend_schema(tags=[TAG], summary="Registrar ocupación por vehículo autorizado", request=OccupySerializer,
                   responses={200: dict})
    def post(self, request, pk):
        data = _valid(OccupySerializer, request.data)
        return Response(services.occupy_spot(self.scope, pk, vehicle_id=data.get("vehicle_id"),
                                             plate=data.get("plate", ""), request=request))


class ReleaseView(Cu41View):
    @extend_schema(tags=[TAG], summary="Registrar salida y liberar plaza", request=None, responses={200: dict})
    def post(self, request, pk):
        return Response(services.release_spot(self.scope, pk, request))


class AuthorizationView(Cu41View):
    @extend_schema(tags=[TAG], summary="Verificar autorización de una placa", parameters=[AuthorizationQuerySerializer],
                   responses={200: dict})
    def get(self, request):
        return Response(services.check_authorization(self.scope, _valid(AuthorizationQuerySerializer, request.query_params)["plate"]))


class HistoryView(Cu41View):
    @extend_schema(tags=[TAG], summary="Trazabilidad de operaciones", parameters=[HistoryFilterSerializer],
                   responses={200: dict})
    def get(self, request):
        return Response({"results": services.history(self.scope, **_valid(HistoryFilterSerializer, request.query_params))})
