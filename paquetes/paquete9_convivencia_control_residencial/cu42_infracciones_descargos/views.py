from pathlib import PurePosixPath

from django.core.files.storage import default_storage
from django.http import FileResponse
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from . import services
from .permissions import CanUseInfractions
from .serializers import (
    ArchiveSerializer, CaseCreateSerializer, CaseFilterSerializer, DefenseSerializer, MessageSerializer,
    NotifySerializer, ResolveSerializer, VerifySerializer,
)

TAG = "PK09 · CU42 Infracciones y descargos"


def _valid(serializer_class, data, partial=False):
    serializer = serializer_class(data=data, partial=partial)
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


def _plain(data):
    """QueryDict multipart → dict simple (sin los archivos)."""
    return {key: data.get(key) for key in data.keys() if key != "files" and data.get(key) not in ("", "null")}


class Cu42View(APIView):
    permission_classes = [IsAuthenticated, CanUseInfractions]
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    @property
    def scope(self):
        return self.request.case_scope


class OptionsView(Cu42View):
    @extend_schema(tags=[TAG], summary="Catálogos y permisos del usuario", responses={200: dict})
    def get(self, request):
        return Response(services.options(self.scope))


class CaseListView(Cu42View):
    @extend_schema(tags=[TAG], summary="Bandeja de expedientes", parameters=[CaseFilterSerializer], responses={200: dict})
    def get(self, request):
        return Response(services.list_cases(self.scope, **_valid(CaseFilterSerializer, request.query_params)))

    @extend_schema(tags=[TAG], summary="Registrar posible infracción (multipart con files[])", responses={201: dict})
    def post(self, request):
        data = _valid(CaseCreateSerializer, _plain(request.data))
        case = services.create_case(self.scope, data, request.FILES.getlist("files"), request)
        return Response(case, status=status.HTTP_201_CREATED)


class CaseDetailView(Cu42View):
    @extend_schema(tags=[TAG], summary="Expediente con evidencias, descargos y cronología", responses={200: dict})
    def get(self, request, pk):
        return Response(services.get_case(self.scope, pk))

    @extend_schema(tags=[TAG], summary="Completar información del reporte", request=CaseCreateSerializer, responses={200: dict})
    def patch(self, request, pk):
        return Response(services.update_case(self.scope, pk, _valid(CaseCreateSerializer, request.data, partial=True), request))


class EvidenceView(Cu42View):
    @extend_schema(tags=[TAG], summary="Adjuntar evidencias (multipart files[])", responses={200: dict})
    def post(self, request, pk):
        return Response(services.add_evidence(self.scope, pk, request.FILES.getlist("files"), request))


class EvidenceDownloadView(Cu42View):
    @extend_schema(tags=[TAG], summary="Descargar evidencia", responses={200: bytes})
    def get(self, request, pk, evidence_id):
        evidence = services.evidence_file(self.scope, pk, evidence_id)
        response = FileResponse(default_storage.open(evidence.file_path, "rb"), as_attachment=True,
                                filename=evidence.original_name or PurePosixPath(evidence.file_path).name)
        response["Cache-Control"] = "no-store"
        return response


class RequestInfoView(Cu42View):
    @extend_schema(tags=[TAG], summary="Solicitar completar información o evidencias", request=MessageSerializer, responses={200: dict})
    def post(self, request, pk):
        return Response(services.request_info(self.scope, pk, _valid(MessageSerializer, request.data)["message"], request))


class VerifyView(Cu42View):
    @extend_schema(tags=[TAG], summary="Verificar el reporte contra el reglamento", request=VerifySerializer, responses={200: dict})
    def post(self, request, pk):
        return Response(services.verify(self.scope, pk, _valid(VerifySerializer, request.data), request))


class NotifyView(Cu42View):
    @extend_schema(tags=[TAG], summary="Notificar al residente", request=NotifySerializer, responses={200: dict})
    def post(self, request, pk):
        return Response(services.notify(self.scope, pk, _valid(NotifySerializer, request.data), request))


class DefenseView(Cu42View):
    @extend_schema(tags=[TAG], summary="Presentar descargo (multipart statement + files[])", responses={200: dict})
    def post(self, request, pk):
        statement = _valid(DefenseSerializer, _plain(request.data))["statement"]
        return Response(services.submit_defense(self.scope, pk, statement, request.FILES.getlist("files"), request))


class StartReviewView(Cu42View):
    @extend_schema(tags=[TAG], summary="Pasar a revisión al vencer el plazo", request=None, responses={200: dict})
    def post(self, request, pk):
        return Response(services.start_review(self.scope, pk, request))


class ResolveView(Cu42View):
    @extend_schema(tags=[TAG], summary="Resolver con decisión fundamentada", request=ResolveSerializer, responses={200: dict})
    def post(self, request, pk):
        return Response(services.resolve(self.scope, pk, _valid(ResolveSerializer, request.data), request))


class ArchiveView(Cu42View):
    @extend_schema(tags=[TAG], summary="Archivar expediente", request=ArchiveSerializer, responses={200: dict})
    def post(self, request, pk):
        return Response(services.archive(self.scope, pk, _valid(ArchiveSerializer, request.data)["reason"], request))
