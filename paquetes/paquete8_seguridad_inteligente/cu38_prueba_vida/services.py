"""CU38: ciclo de vida del desafío y verificación en el backend.

Orden de validación de `verify` (el primer fallo decide el motivo):
1. Desafío del condominio y del operador, pendiente (un solo uso) y con su nonce.
2. Vigencia (`CHALLENGE_TTL_SECONDS`).
3. Modelo InsightFace disponible (sin respaldo Haar).
4. Cantidad de capturas y capturas repetidas.
5. Exactamente un rostro por captura.
6. Mismo rostro durante toda la secuencia.
7. Movimientos de cabeza en el orden pedido (calculado aquí, no en Angular).
8. Identidad contra la referencia biométrica del residente (bandas del CU17).
"""

import random
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import APIException, NotFound, ValidationError

from auditlog.services import record_audit_event
from condominiums.models import Resident, Staff
from paquetes.paquete2_seguridad_accesos.cu17_verificacion_facial.facial_engine import (
    DEFAULT_THRESHOLD,
    MODEL_NAME,
    MODEL_VERSION,
    unpack_embedding,
)
from security.models import BiometricReference, FaceVerification

from . import engine
from .models import LivenessChallenge

CHALLENGE_TTL_SECONDS = 90
MIN_FRAMES, MAX_FRAMES = 6, 15
MAX_FRAME_CHARS = 700_000          # ~500 KB por captura codificada
NEAR_DUPLICATE_DIFF = 0.6          # diferencia media (0-255) entre miniaturas consecutivas
CENTER_MAX, TURN_MIN = 0.12, 0.22  # |relación de giro| para "frente" y para "giro"
CONSECUTIVE_SAME_FACE = 0.35       # similitud mínima entre capturas consecutivas
REFERENCE_SAME_FACE = 0.30         # similitud mínima con la captura frontal
REVIEW_MARGIN = 0.10               # banda de revisión del CU17: [umbral-0.10, umbral)

DIRECTION_LABELS = {"CENTER": "mirar al frente", "LEFT": "girar hacia tu izquierda", "RIGHT": "girar hacia tu derecha"}
REASONS = {
    "expired": "El desafío venció. Inicia uno nuevo.",
    "invalid_nonce": "El desafío no corresponde a esta verificación.",
    "model_unavailable": "El modelo InsightFace no está disponible; la verificación no puede realizarse.",
    "insufficient_frames": "No se recibieron suficientes capturas para analizar el desafío.",
    "invalid_image": "Una de las capturas no es una imagen válida.",
    "duplicate_frames": "Se detectaron capturas idénticas o repetidas; la secuencia no muestra movimiento real.",
    "no_face": "No se detectó un rostro en una o más capturas.",
    "multiple_faces": "Se detectó más de un rostro en una o más capturas.",
    "identity_changed": "El rostro cambió durante la secuencia.",
    "wrong_order": "Los giros se realizaron en un orden distinto al solicitado.",
    "missing_movement": "No se detectaron todos los movimientos solicitados.",
}


class Conflict(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = "El desafío ya fue utilizado."
    default_code = "conflict"


class ServiceUnavailable(APIException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_detail = REASONS["model_unavailable"]
    default_code = "service_unavailable"


def tenant_residents(tenant):
    return Resident.objects.all_tenants().filter(condominium=tenant).select_related("person")


def active_reference(resident):
    return BiometricReference.objects.filter(resident=resident, is_active=True).first()


def options(tenant):
    residents = tenant_residents(tenant).filter(
        status=Resident.Status.ACTIVE, biometric_references__is_active=True
    ).distinct().order_by("person__last_name", "person__first_name")
    return {
        "residents": [{"id": r.pk, "name": r.person.full_name} for r in residents[:500]],
        "engine": {"available": engine.model_available(), "model": MODEL_NAME, "version": MODEL_VERSION},
        "ttl_seconds": CHALLENGE_TTL_SECONDS,
        "min_frames": MIN_FRAMES,
        "max_frames": MAX_FRAMES,
        "notice": ("Prueba de vida activa básica: dificulta el uso de una fotografía fija, pero no ha sido evaluada "
                   "contra videos, máscaras ni deepfakes."),
    }


def _new_sequence():
    first, second = random.SystemRandom().sample(["LEFT", "RIGHT"], 2)
    return ["CENTER", first, second]


def challenge_payload(challenge, *, include_nonce=False):
    verification = challenge.face_verification
    data = {
        "id": challenge.pk,
        "resident": {"id": challenge.resident_id, "name": challenge.resident.person.full_name},
        "operator": {"id": challenge.operator_id, "name": challenge.operator.full_name or challenge.operator.email},
        "sequence": challenge.sequence,
        "instructions": [DIRECTION_LABELS[step] for step in challenge.sequence],
        "created_at": challenge.created_at,
        "expires_at": challenge.expires_at,
        "completed_at": challenge.completed_at,
        "status": challenge.status,
        "status_label": challenge.get_status_display(),
        "reason": challenge.reason,
        "reason_message": challenge.reason_message,
        "frame_count": challenge.frame_count,
        "metrics": challenge.metrics,
        "identity": None,
    }
    if include_nonce:
        data["nonce"] = str(challenge.nonce)
    if verification is not None:
        data["identity"] = {
            "verification_id": verification.pk,
            "result": verification.result,
            "result_label": verification.get_result_display(),
            "similarity": float(verification.similarity_score) if verification.similarity_score is not None else None,
            "threshold": float(verification.threshold) if verification.threshold is not None else None,
            "human_confirmed": verification.human_confirmed,
            "requires_operator": verification.result in (FaceVerification.Result.MATCH, FaceVerification.Result.REVIEW)
            and verification.human_confirmed is None,
        }
    return data


def _scope(tenant):
    return LivenessChallenge.objects.filter(condominium=tenant).select_related(
        "resident__person", "operator__person", "face_verification"
    )


def start(tenant, user, resident_id, request=None):
    resident = tenant_residents(tenant).filter(pk=resident_id).first()
    if resident is None:
        raise NotFound("El residente no pertenece al condominio activo.")
    if active_reference(resident) is None:
        raise ValidationError({"resident_id": ["El residente no tiene una referencia biométrica activa (enrólalo en CU17)."]})
    now = timezone.now()
    challenge = LivenessChallenge.objects.create(
        condominium=tenant, operator=user, resident=resident, sequence=_new_sequence(),
        expires_at=now + timedelta(seconds=CHALLENGE_TTL_SECONDS),
    )
    available = engine.model_available()
    if not available:
        _close(challenge, LivenessChallenge.Status.UNAVAILABLE, "model_unavailable", {})
    record_audit_event(
        action_code="security.liveness.started", resource_type="LivenessChallenge", resource_id=challenge.pk,
        description=f"Desafío de prueba de vida para {resident.person.full_name}: {' → '.join(challenge.sequence)}.",
        actor_user=user, after_data={"sequence": challenge.sequence, "model_available": available}, request=request,
    )
    if not available:
        raise ServiceUnavailable()
    return challenge


def _close(challenge, status_value, reason="", metrics=None, frame_count=None):
    challenge.status = status_value
    challenge.reason = reason
    challenge.reason_message = REASONS.get(reason, "")
    challenge.completed_at = timezone.now()
    if metrics is not None:
        challenge.metrics = metrics
    if frame_count is not None:
        challenge.frame_count = frame_count
    challenge.save(update_fields=["status", "reason", "reason_message", "completed_at", "metrics", "frame_count"])


class LivenessFailure(Exception):
    def __init__(self, reason, metrics=None):
        super().__init__(reason)
        self.reason = reason
        self.metrics = metrics or {}


def _check_duplicates(prints):
    digests = [digest for digest, _ in prints]
    if len(set(digests)) != len(digests):
        raise LivenessFailure("duplicate_frames", {"duplicate": "exact"})
    for (_, previous), (_, current) in zip(prints, prints[1:]):
        if float(abs(current - previous).mean()) < NEAR_DUPLICATE_DIFF:
            raise LivenessFailure("duplicate_frames", {"duplicate": "near"})


def _classify(ratio):
    if abs(ratio) <= CENTER_MAX:
        return "CENTER"
    if ratio >= TURN_MIN:
        return "LEFT"
    if ratio <= -TURN_MIN:
        return "RIGHT"
    return "TRANSITION"


def _first_index(directions, target, start=0):
    for index in range(start, len(directions)):
        if directions[index] == target:
            return index
    return None


def check_sequence(directions, sequence):
    """Comprueba que las posiciones pedidas aparezcan en ese orden dentro de las capturas."""
    position = 0
    for step in sequence:
        found = _first_index(directions, step, position)
        if found is None:
            # ¿Se hizo el giro pero antes de tiempo? -> orden incorrecto.
            if step != "CENTER" and step in directions[:position]:
                raise LivenessFailure("wrong_order")
            raise LivenessFailure("missing_movement")
        position = found + 1


def analyze(frames, sequence):
    """Prueba de vida sobre capturas en orden. Devuelve (métricas, embedding frontal)."""
    if not isinstance(frames, list) or not (MIN_FRAMES <= len(frames) <= MAX_FRAMES):
        raise LivenessFailure("insufficient_frames", {"received": len(frames) if isinstance(frames, list) else 0})
    images = []
    for frame in frames:
        if not isinstance(frame, str) or len(frame) > MAX_FRAME_CHARS:
            raise LivenessFailure("invalid_image")
        try:
            images.append(engine.decode(frame))
        except engine.InvalidFrame as exc:
            raise LivenessFailure("invalid_image") from exc
    _check_duplicates([engine.fingerprint(image) for image in images])

    analyses = [engine.detect_faces(image) for image in images]  # ModelUnavailable se propaga
    counts = [len(faces) for faces in analyses]
    if any(count == 0 for count in counts):
        raise LivenessFailure("no_face", {"faces_per_frame": counts})
    if any(count > 1 for count in counts):
        raise LivenessFailure("multiple_faces", {"faces_per_frame": counts})

    faces = [found[0] for found in analyses]
    ratios = [round(face["ratio"], 3) for face in faces]
    directions = [_classify(face["ratio"]) for face in faces]
    metrics = {"turn_ratios": ratios, "directions": directions}

    center_indexes = [i for i, direction in enumerate(directions) if direction == "CENTER"]
    reference_index = min(center_indexes, key=lambda i: abs(ratios[i])) if center_indexes else 0
    reference = faces[reference_index]["embedding"]
    consecutive = [round(engine.cosine(a["embedding"], b["embedding"]), 3) for a, b in zip(faces, faces[1:])]
    to_reference = [round(engine.cosine(face["embedding"], reference), 3) for face in faces]
    metrics.update({"consecutive_similarity": consecutive, "reference_similarity": to_reference})
    if min(consecutive) < CONSECUTIVE_SAME_FACE or min(to_reference) < REFERENCE_SAME_FACE:
        raise LivenessFailure("identity_changed", metrics)

    try:
        check_sequence(directions, sequence)
    except LivenessFailure as failure:
        failure.metrics = metrics
        raise
    return metrics, reference


def _identity(challenge, frontal_embedding, operator):
    reference = active_reference(challenge.resident)
    similarity = engine.cosine(frontal_embedding, unpack_embedding(bytes(reference.embedding))) if reference else 0.0
    if reference and similarity >= DEFAULT_THRESHOLD:
        result = FaceVerification.Result.MATCH
    elif reference and similarity >= DEFAULT_THRESHOLD - REVIEW_MARGIN:
        result = FaceVerification.Result.REVIEW
    else:
        result = FaceVerification.Result.NO_MATCH
    guard = Staff.objects.all_tenants().filter(person__user=operator, condominium=challenge.condominium).first()
    return FaceVerification.objects.create(
        condominium=challenge.condominium,
        captured_image="",  # no se almacenan imágenes biométricas adicionales
        matched_resident=challenge.resident if result != FaceVerification.Result.NO_MATCH else None,
        biometric_reference=reference,
        guard_staff=guard,
        similarity_score=round(similarity, 5),
        threshold=DEFAULT_THRESHOLD,
        model_name=MODEL_NAME,
        model_version=MODEL_VERSION,
        result=result,
        human_confirmed=None,
        confirmed_by_user=operator,
    ), similarity


def verify(tenant, user, challenge_id, nonce, frames, request=None):
    with transaction.atomic():
        challenge = _scope(tenant).select_for_update(of=("self",)).filter(pk=challenge_id).first()
        if challenge is None or challenge.operator_id != user.pk:
            raise NotFound("El desafío no existe para este operador en el condominio activo.")
        if challenge.status != LivenessChallenge.Status.PENDING:
            raise Conflict("El desafío ya fue utilizado. Inicia uno nuevo.")
        if str(challenge.nonce) != str(nonce):
            raise ValidationError({"nonce": [REASONS["invalid_nonce"]]})
        frame_count = len(frames) if isinstance(frames, list) else 0

        if timezone.now() > challenge.expires_at:
            _close(challenge, LivenessChallenge.Status.FAILED, "expired", {}, frame_count)
        else:
            try:
                metrics, frontal = analyze(frames, challenge.sequence)
            except engine.ModelUnavailable:
                _close(challenge, LivenessChallenge.Status.UNAVAILABLE, "model_unavailable", {}, frame_count)
            except LivenessFailure as failure:
                _close(challenge, LivenessChallenge.Status.FAILED, failure.reason, failure.metrics, frame_count)
            else:
                verification, similarity = _identity(challenge, frontal, user)
                metrics["identity_similarity"] = round(similarity, 3)
                challenge.face_verification = verification
                challenge.save(update_fields=["face_verification"])
                _close(challenge, LivenessChallenge.Status.PASSED, "", metrics, frame_count)

        record_audit_event(
            action_code="security.liveness.verified", resource_type="LivenessChallenge", resource_id=challenge.pk,
            description=(f"Prueba de vida de {challenge.resident.person.full_name}: {challenge.get_status_display()}"
                         + (f" ({challenge.reason_message})" if challenge.reason else "")
                         + (f"; identidad {challenge.face_verification.get_result_display()}" if challenge.face_verification_id else "")),
            actor_user=user,
            after_data={"status": challenge.status, "reason": challenge.reason,
                        "identity": challenge.face_verification.result if challenge.face_verification_id else None},
            request=request,
        )
    challenge.refresh_from_db()
    if challenge.status == LivenessChallenge.Status.UNAVAILABLE:
        raise ServiceUnavailable()
    return challenge


def review(tenant, user, challenge_id, human_confirmed, request=None):
    """Intervención del operador sobre el resultado de identidad (como en CU17)."""
    with transaction.atomic():
        challenge = _scope(tenant).filter(pk=challenge_id).first()
        if challenge is None:
            raise NotFound("El desafío no existe en el condominio activo.")
        verification = (FaceVerification.objects.select_for_update().filter(pk=challenge.face_verification_id).first()
                        if challenge.face_verification_id else None)
        if verification is None or verification.result == FaceVerification.Result.NO_MATCH:
            raise ValidationError({"human_confirmed": ["Este intento no tiene una coincidencia de identidad que confirmar."]})
        if verification.human_confirmed is not None:
            raise Conflict("El operador ya registró su decisión para este intento.")
        verification.human_confirmed = bool(human_confirmed)
        verification.confirmed_by_user = user
        verification.save(update_fields=["human_confirmed", "confirmed_by_user"])
        record_audit_event(
            action_code="security.liveness.reviewed", resource_type="FaceVerification", resource_id=verification.pk,
            description=(f"Operador {'confirmó' if human_confirmed else 'rechazó'} la identidad de "
                         f"{challenge.resident.person.full_name} tras la prueba de vida."),
            actor_user=user, after_data={"human_confirmed": bool(human_confirmed)}, request=request,
        )
    return _scope(tenant).get(pk=challenge_id)


def history(tenant, user, sees_all):
    queryset = _scope(tenant)
    if not sees_all:
        queryset = queryset.filter(operator=user)
    return [challenge_payload(challenge) for challenge in queryset[:50]]
