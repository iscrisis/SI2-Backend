from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from ..cu40_investigacion_eventos.permissions import active_tenant
from . import services
from .permissions import CanRunLivenessChecks, sees_all_attempts
from .serializers import ReviewSerializer, StartChallengeSerializer, VerifyChallengeSerializer

TAG = "PK08 · CU38 Prueba de vida activa básica"


class Cu38View(APIView):
    permission_classes = [IsAuthenticated, CanRunLivenessChecks]


class LivenessOptionsView(Cu38View):
    @extend_schema(tags=[TAG], summary="Residentes verificables y estado del modelo", responses={200: dict})
    def get(self, request):
        return Response(services.options(active_tenant(request)))


class ChallengeListView(Cu38View):
    @extend_schema(tags=[TAG], summary="Historial de intentos", responses={200: dict})
    def get(self, request):
        return Response({"results": services.history(active_tenant(request), request.user, sees_all_attempts(request.user))})

    @extend_schema(tags=[TAG], summary="Iniciar un desafío de prueba de vida", request=StartChallengeSerializer,
                   responses={201: dict})
    def post(self, request):
        serializer = StartChallengeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        challenge = services.start(active_tenant(request), request.user, serializer.validated_data["resident_id"],
                                   request=request)
        return Response(services.challenge_payload(challenge, include_nonce=True), status=status.HTTP_201_CREATED)


class VerifyChallengeView(Cu38View):
    @extend_schema(tags=[TAG], summary="Verificar el desafío con la secuencia de capturas",
                   request=VerifyChallengeSerializer, responses={200: dict})
    def post(self, request, challenge_id):
        serializer = VerifyChallengeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        challenge = services.verify(active_tenant(request), request.user, challenge_id,
                                    serializer.validated_data["nonce"], serializer.validated_data["frames"],
                                    request=request)
        return Response(services.challenge_payload(challenge))


class ReviewChallengeView(Cu38View):
    @extend_schema(tags=[TAG], summary="Decisión del operador sobre la identidad", request=ReviewSerializer,
                   responses={200: dict})
    def post(self, request, challenge_id):
        serializer = ReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        challenge = services.review(active_tenant(request), request.user, challenge_id,
                                    serializer.validated_data["human_confirmed"], request=request)
        return Response(services.challenge_payload(challenge))
