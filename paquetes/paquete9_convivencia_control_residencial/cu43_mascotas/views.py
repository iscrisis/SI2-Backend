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
from .permissions import CanUsePets
from .serializers import (
    DeactivateSerializer, DocumentReviewSerializer, DocumentUploadSerializer, LinkSerializer, NoteSerializer,
    PetFilterSerializer, PetSerializer, PetUpdateSerializer, RequirementSerializer, TransferSerializer,
)

TAG = "PK09 · CU43 Mascotas"


def _valid(serializer_class, data, partial=False):
    serializer = serializer_class(data=data, partial=partial)
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


class Cu43View(APIView):
    permission_classes = [IsAuthenticated, CanUsePets]

    @property
    def scope(self):
        return self.request.pet_scope


class OptionsView(Cu43View):
    @extend_schema(tags=[TAG], summary="Catálogos, requisitos y permisos del usuario", responses={200: dict})
    def get(self, request):
        return Response(services.options(self.scope))


class SummaryView(Cu43View):
    @extend_schema(tags=[TAG], summary="Indicadores por estado", responses={200: dict})
    def get(self, request):
        return Response(services.summary(self.scope))


class PetListView(Cu43View):
    @extend_schema(tags=[TAG], summary="Padrón de mascotas", parameters=[PetFilterSerializer], responses={200: dict})
    def get(self, request):
        return Response(services.list_pets(self.scope, **_valid(PetFilterSerializer, request.query_params)))

    @extend_schema(tags=[TAG], summary="Registrar mascota", request=PetSerializer, responses={201: dict})
    def post(self, request):
        pet = services.create_pet(self.scope, _valid(PetSerializer, request.data), request)
        return Response(pet, status=status.HTTP_201_CREATED)


class PetDetailView(Cu43View):
    @extend_schema(tags=[TAG], summary="Ficha con documentos, observaciones, vínculos e historial", responses={200: dict})
    def get(self, request, pk):
        return Response(services.get_pet(self.scope, pk))

    @extend_schema(tags=[TAG], summary="Editar datos de la mascota", request=PetUpdateSerializer, responses={200: dict})
    def patch(self, request, pk):
        return Response(services.update_pet(self.scope, pk, _valid(PetUpdateSerializer, request.data), request))


class DocumentView(Cu43View):
    parser_classes = [MultiPartParser, FormParser]

    @extend_schema(tags=[TAG], summary="Cargar o reemplazar documento (multipart file + requirement_id)",
                   responses={200: dict})
    def post(self, request, pk):
        data = {k: request.data.get(k) for k in ("requirement_id",) if request.data.get(k) not in (None, "", "null")}
        requirement_id = _valid(DocumentUploadSerializer, data).get("requirement_id")
        return Response(services.upload_document(self.scope, pk, request.FILES.get("file"), requirement_id, request))


class DocumentDownloadView(Cu43View):
    @extend_schema(tags=[TAG], summary="Descargar documento (privado)", responses={200: bytes})
    def get(self, request, pk, document_id):
        document = services.document_file(self.scope, pk, document_id)
        response = FileResponse(default_storage.open(document.file_path, "rb"), as_attachment=True,
                                filename=document.original_name or PurePosixPath(document.file_path).name)
        response["Cache-Control"] = "no-store"
        return response


class DocumentReviewView(Cu43View):
    @extend_schema(tags=[TAG], summary="Aprobar u observar un documento", request=DocumentReviewSerializer,
                   responses={200: dict})
    def post(self, request, pk, document_id):
        data = _valid(DocumentReviewSerializer, request.data)
        return Response(services.review_document(self.scope, pk, document_id, data["decision"], data["note"], request))


class RequestCorrectionView(Cu43View):
    @extend_schema(tags=[TAG], summary="Solicitar corrección", request=NoteSerializer, responses={200: dict})
    def post(self, request, pk):
        return Response(services.request_correction(self.scope, pk, _valid(NoteSerializer, request.data)["note"], request))


class ApproveView(Cu43View):
    @extend_schema(tags=[TAG], summary="Autorizar mascota", request=NoteSerializer, responses={200: dict})
    def post(self, request, pk):
        return Response(services.approve(self.scope, pk, _valid(NoteSerializer, request.data)["note"], request))


class RejectView(Cu43View):
    @extend_schema(tags=[TAG], summary="Rechazar registro", request=NoteSerializer, responses={200: dict})
    def post(self, request, pk):
        return Response(services.reject(self.scope, pk, _valid(NoteSerializer, request.data)["note"], request))


class TransferView(Cu43View):
    @extend_schema(tags=[TAG], summary="Cambiar unidad o responsable", request=TransferSerializer, responses={200: dict})
    def post(self, request, pk):
        return Response(services.transfer(self.scope, pk, _valid(TransferSerializer, request.data), request))


class DeactivateView(Cu43View):
    @extend_schema(tags=[TAG], summary="Baja lógica", request=DeactivateSerializer, responses={200: dict})
    def post(self, request, pk):
        return Response(services.deactivate(self.scope, pk, _valid(DeactivateSerializer, request.data)["reason"], request))


class LinkView(Cu43View):
    @extend_schema(tags=[TAG], summary="Expedientes e incidencias vinculables", responses={200: dict})
    def get(self, request, pk):
        return Response(services.link_options(self.scope, pk))

    @extend_schema(tags=[TAG], summary="Vincular con expediente CU42 o incidencia", request=LinkSerializer,
                   responses={200: dict})
    def post(self, request, pk):
        return Response(services.add_link(self.scope, pk, _valid(LinkSerializer, request.data), request))


class RequirementListView(Cu43View):
    @extend_schema(tags=[TAG], summary="Requisitos documentales del condominio", responses={200: dict})
    def get(self, request):
        return Response(services.list_requirements(self.scope))

    @extend_schema(tags=[TAG], summary="Crear requisito", request=RequirementSerializer, responses={201: dict})
    def post(self, request):
        data = services.save_requirement(self.scope, _valid(RequirementSerializer, request.data), request=request)
        return Response(data, status=status.HTTP_201_CREATED)


class RequirementDetailView(Cu43View):
    @extend_schema(tags=[TAG], summary="Editar o desactivar requisito", request=RequirementSerializer,
                   responses={200: dict})
    def patch(self, request, pk):
        data = _valid(RequirementSerializer, request.data, partial=True)
        return Response(services.save_requirement(self.scope, data, pk, request))
