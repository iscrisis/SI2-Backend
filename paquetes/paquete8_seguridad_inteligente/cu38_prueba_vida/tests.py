"""Pruebas del CU38 — Prueba de vida activa básica."""

import base64
import io
from datetime import timedelta
from unittest import skipUnless
from unittest.mock import patch

import numpy as np
from django.test import TestCase
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient

from accounts.models import User
from auditlog.models import AuditEvent
from paquetes.paquete2_seguridad_accesos.cu17_verificacion_facial.facial_engine import (
    get_insightface_app,
    pack_embedding,
)
from security.models import BiometricReference, FaceVerification
from tenancy.context import TenantContext

from ..cu40_investigacion_eventos.tests import PASSWORD, TenantWorld
from . import engine
from .models import LivenessChallenge

BASE = "/api/v1/paquete8/cu38/"
ENGINE = "paquetes.paquete8_seguridad_inteligente.cu38_prueba_vida.engine"
RATIOS = {"CENTER": 0.0, "LEFT": 0.4, "RIGHT": -0.4}
RNG = np.random.default_rng(38)


def unit_vector(seed):
    vector = np.random.default_rng(seed).normal(size=512).astype(np.float32)
    return vector / np.linalg.norm(vector)


PERSON, OTHER = unit_vector(1), unit_vector(2)


def frame(seed):
    pixels = np.random.default_rng(seed).integers(0, 255, size=(64, 64, 3), dtype=np.uint8)
    buffer = io.BytesIO()
    Image.fromarray(pixels).save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()


def face(direction, embedding=PERSON):
    noise = RNG.normal(scale=0.01, size=512).astype(np.float32)
    vector = embedding + noise
    return [{"embedding": vector / np.linalg.norm(vector), "ratio": RATIOS[direction], "det_score": 0.9}]


def frames_for(count):
    return [frame(seed) for seed in range(100, 100 + count)]


class Cu38TestCase(TestCase):
    def setUp(self):
        TenantContext.clear()
        self.a = TenantWorld("Condominio A", "cu38-a")
        self.b = TenantWorld("Condominio B", "cu38-b")
        for world in (self.a, self.b):
            BiometricReference.objects.create(resident=world.resident, embedding=pack_embedding(PERSON.tolist()),
                                              embedding_dim=512, model_name="m", model_version="1")
        patcher = patch(f"{ENGINE}.model_available", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        # El respaldo Haar/16x16 del CU17 nunca debe usarse en el CU38.
        haar = patch("paquetes.paquete2_seguridad_accesos.cu17_verificacion_facial.facial_engine.extract_face_embedding",
                     side_effect=AssertionError("CU38 no debe usar el respaldo Haar/16x16"))
        haar.start()
        self.addCleanup(haar.stop)

    def client_for(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def start(self, user=None, resident=None):
        user = user or self.a.guard_user
        return self.client_for(user).post(BASE + "challenges/", {"resident_id": (resident or self.a.resident).pk},
                                          format="json")

    def verify(self, challenge, detections, frames=None, user=None):
        frames = frames or frames_for(len(detections))
        with patch(f"{ENGINE}.detect_faces", side_effect=list(detections)):
            return self.client_for(user or self.a.guard_user).post(
                f"{BASE}challenges/{challenge['id']}/verify/", {"nonce": challenge["nonce"], "frames": frames},
                format="json")

    @staticmethod
    def performing(sequence, embedding=PERSON, per_step=2):
        return [face(step, embedding) for step in sequence for _ in range(per_step)]


class LivenessRuleTests(Cu38TestCase):
    def test_correct_sequence_passes_and_identity_matches(self):
        challenge = self.start().data
        self.assertEqual(challenge["sequence"][0], "CENTER")
        self.assertEqual(sorted(challenge["sequence"][1:]), ["LEFT", "RIGHT"])
        response = self.verify(challenge, self.performing(challenge["sequence"]))
        self.assertEqual(response.status_code, 200, response.data)
        data = response.data
        self.assertEqual((data["status"], data["reason"]), ("PASSED", ""))
        self.assertEqual(data["identity"]["result"], "MATCH")
        self.assertTrue(data["identity"]["requires_operator"])
        self.assertEqual(data["frame_count"], 6)
        self.assertEqual(data["metrics"]["directions"][::2], challenge["sequence"])
        verification = FaceVerification.objects.get(pk=data["identity"]["verification_id"])
        self.assertEqual((verification.condominium, verification.matched_resident), (self.a.condo, self.a.resident))
        self.assertEqual(verification.captured_image, "")  # sin imágenes biométricas adicionales
        self.assertNotIn("nonce", data)

    def test_wrong_order_is_rejected(self):
        challenge = self.start().data
        reversed_sequence = ["CENTER", challenge["sequence"][2], challenge["sequence"][1]]
        data = self.verify(challenge, self.performing(reversed_sequence)).data
        self.assertEqual((data["status"], data["reason"]), ("FAILED", "wrong_order"))
        self.assertIsNone(data["identity"])

    def test_static_face_without_movement_is_rejected(self):
        challenge = self.start().data
        data = self.verify(challenge, self.performing(["CENTER"] * 3)).data
        self.assertEqual((data["status"], data["reason"]), ("FAILED", "missing_movement"))

    def test_no_face_and_multiple_faces(self):
        challenge = self.start().data
        detections = self.performing(challenge["sequence"])
        detections[3] = []
        self.assertEqual(self.verify(challenge, detections).data["reason"], "no_face")
        challenge = self.start().data
        detections = self.performing(challenge["sequence"])
        detections[2] = face("CENTER") + face("CENTER", OTHER)
        data = self.verify(challenge, detections).data
        self.assertEqual((data["status"], data["reason"]), ("FAILED", "multiple_faces"))
        self.assertEqual(data["metrics"]["faces_per_frame"][2], 2)

    def test_identical_or_repeated_frames_are_rejected(self):
        challenge = self.start().data
        frames = frames_for(6)
        frames[4] = frames[1]
        data = self.verify(challenge, self.performing(challenge["sequence"]), frames=frames).data
        self.assertEqual((data["status"], data["reason"]), ("FAILED", "duplicate_frames"))
        challenge = self.start().data
        same = [frame(7)] * 6
        self.assertEqual(self.verify(challenge, self.performing(challenge["sequence"]), frames=same).data["reason"],
                         "duplicate_frames")

    def test_person_change_during_sequence_is_rejected(self):
        challenge = self.start().data
        detections = self.performing(challenge["sequence"])
        detections[4] = face(challenge["sequence"][2], OTHER)
        detections[5] = face(challenge["sequence"][2], OTHER)
        data = self.verify(challenge, detections).data
        self.assertEqual((data["status"], data["reason"]), ("FAILED", "identity_changed"))

    def test_insufficient_frames(self):
        challenge = self.start().data
        data = self.verify(challenge, self.performing(["CENTER", "LEFT"], per_step=1), frames=frames_for(2)).data
        self.assertEqual((data["status"], data["reason"]), ("FAILED", "insufficient_frames"))

    def test_identity_no_match_and_review_band(self):
        challenge = self.start().data
        data = self.verify(challenge, self.performing(challenge["sequence"], embedding=OTHER)).data
        self.assertEqual((data["status"], data["identity"]["result"]), ("PASSED", "NO_MATCH"))
        self.assertFalse(data["identity"]["requires_operator"])
        self.assertIsNone(FaceVerification.objects.get(pk=data["identity"]["verification_id"]).matched_resident)

        # Vector con similitud ~0.40 respecto de la referencia: banda de revisión [0.35, 0.45).
        orthogonal = OTHER - np.dot(OTHER, PERSON) * PERSON
        orthogonal /= np.linalg.norm(orthogonal)
        review_vector = 0.40 * PERSON + np.sqrt(1 - 0.40 ** 2) * orthogonal
        challenge = self.start().data
        data = self.verify(challenge, self.performing(challenge["sequence"], embedding=review_vector)).data
        self.assertEqual(data["identity"]["result"], "REVIEW")
        self.assertTrue(data["identity"]["requires_operator"])


class ChallengeLifecycleTests(Cu38TestCase):
    def test_expired_challenge_is_rejected(self):
        challenge = self.start().data
        LivenessChallenge.objects.filter(pk=challenge["id"]).update(expires_at=timezone.now() - timedelta(seconds=1))
        data = self.verify(challenge, self.performing(challenge["sequence"])).data
        self.assertEqual((data["status"], data["reason"]), ("FAILED", "expired"))

    def test_challenge_cannot_be_reused(self):
        challenge = self.start().data
        self.assertEqual(self.verify(challenge, self.performing(challenge["sequence"])).status_code, 200)
        again = self.verify(challenge, self.performing(challenge["sequence"]))
        self.assertEqual(again.status_code, 409)
        self.assertEqual(FaceVerification.objects.filter(condominium=self.a.condo).count(), 1)

    def test_invalid_nonce_and_other_operator(self):
        challenge = self.start().data
        wrong = dict(challenge, nonce="00000000-0000-0000-0000-000000000000")
        self.assertEqual(self.verify(wrong, self.performing(challenge["sequence"])).status_code, 400)
        response = self.verify(challenge, self.performing(challenge["sequence"]), user=self.a.admin)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(LivenessChallenge.objects.get(pk=challenge["id"]).status, "PENDING")

    def test_model_unavailable_never_approves(self):
        with patch(f"{ENGINE}.model_available", return_value=False):
            response = self.start()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(LivenessChallenge.objects.get().status, "UNAVAILABLE")

        challenge = self.start().data
        with patch(f"{ENGINE}.detect_faces", side_effect=engine.ModelUnavailable):
            response = self.client_for(self.a.guard_user).post(
                f"{BASE}challenges/{challenge['id']}/verify/",
                {"nonce": challenge["nonce"], "frames": frames_for(6)}, format="json")
        self.assertEqual(response.status_code, 503)
        stored = LivenessChallenge.objects.get(pk=challenge["id"])
        self.assertEqual((stored.status, stored.reason, stored.face_verification), ("UNAVAILABLE", "model_unavailable", None))

    def test_operator_review(self):
        challenge = self.start().data
        data = self.verify(challenge, self.performing(challenge["sequence"])).data
        client = self.client_for(self.a.guard_user)
        url = f"{BASE}challenges/{challenge['id']}/review/"
        response = client.post(url, {"human_confirmed": True}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["identity"]["human_confirmed"])
        self.assertEqual(client.post(url, {"human_confirmed": False}, format="json").status_code, 409)
        self.assertTrue(FaceVerification.objects.get(pk=data["identity"]["verification_id"]).human_confirmed)

        challenge = self.start().data
        self.verify(challenge, self.performing(challenge["sequence"], embedding=OTHER))
        self.assertEqual(client.post(f"{BASE}challenges/{challenge['id']}/review/", {"human_confirmed": True},
                                     format="json").status_code, 400)

    def test_attempts_are_audited(self):
        challenge = self.start().data
        self.verify(challenge, self.performing(challenge["sequence"]))
        codes = set(AuditEvent.objects.filter(condominium=self.a.condo).values_list("action_code", flat=True))
        self.assertTrue({"security.liveness.started", "security.liveness.verified"} <= codes)


class PermissionIsolationTests(Cu38TestCase):
    def test_permissions(self):
        self.assertEqual(APIClient().get(BASE + "options/").status_code, 401)
        resident = self.client_for(self.a.resident_user)
        self.assertEqual(resident.get(BASE + "options/").status_code, 403)
        self.assertEqual(resident.post(BASE + "challenges/", {"resident_id": self.a.resident.pk}, format="json").status_code, 403)
        superuser = User.objects.create_superuser(email="root-cu38@example.test", password=PASSWORD)
        self.assertEqual(self.client_for(superuser).get(BASE + "options/").status_code, 403)
        options = self.client_for(self.a.guard_user).get(BASE + "options/").data
        self.assertEqual([r["id"] for r in options["residents"]], [self.a.resident.pk])
        self.assertIn("activa básica", options["notice"])

    def test_resident_without_reference_or_from_other_condominium(self):
        BiometricReference.objects.filter(resident=self.a.resident).update(is_active=False)
        self.assertEqual(self.start().status_code, 400)
        self.assertEqual(self.start(resident=self.b.resident).status_code, 404)

    def test_isolation_between_condominiums(self):
        challenge_b = self.start(user=self.b.guard_user, resident=self.b.resident).data
        response = self.verify(challenge_b, self.performing(challenge_b["sequence"]), user=self.a.guard_user)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client_for(self.a.guard_user).post(
            f"{BASE}challenges/{challenge_b['id']}/review/", {"human_confirmed": True}, format="json").status_code, 404)
        self.assertEqual(self.client_for(self.a.admin).get(BASE + "challenges/").data["results"], [])
        self.assertEqual(LivenessChallenge.objects.get(pk=challenge_b["id"]).status, "PENDING")

    def test_history_visibility_by_role(self):
        self.start()                       # intento del guardia
        self.start(user=self.a.admin)       # intento del admin
        guard = self.client_for(self.a.guard_user).get(BASE + "challenges/").data["results"]
        admin = self.client_for(self.a.admin).get(BASE + "challenges/").data["results"]
        self.assertEqual({row["operator"]["id"] for row in guard}, {self.a.guard_user.pk})
        self.assertEqual(len(admin), 2)
        self.assertNotIn("nonce", guard[0])


@skipUnless(get_insightface_app() is not None, "Requiere el modelo InsightFace buffalo_s instalado.")
class RealInsightFaceTests(TestCase):
    """Con el modelo real: imágenes sin rostro se rechazan y no hay respaldo Haar."""

    def test_real_model_detects_no_face_in_synthetic_frames(self):
        self.assertTrue(engine.model_available())
        image = engine.decode(frame(5))
        self.assertEqual(engine.detect_faces(image), [])

    def test_real_group_photo_is_rejected_as_multiple_faces(self):
        import glob
        import os

        import cv2
        import insightface

        sample = os.path.join(os.path.dirname(insightface.__file__), "data", "images", "t1.jpg")
        if not glob.glob(sample):
            self.skipTest("Imagen de muestra de InsightFace no disponible.")
        image = cv2.imread(sample)
        self.assertGreater(len(engine.detect_faces(image)), 1)
        ok, encoded = cv2.imencode(".jpg", image)
        data_url = "data:image/jpeg;base64," + base64.b64encode(encoded.tobytes()).decode()
        variants = [data_url] + [frame(seed) for seed in range(5)]  # 1 foto real + capturas sin rostro
        from .services import LivenessFailure, analyze

        with self.assertRaises(LivenessFailure) as failure:
            analyze(variants, ["CENTER", "LEFT", "RIGHT"])
        self.assertIn(failure.exception.reason, ("multiple_faces", "no_face"))

    def test_turn_ratio_sign_convention(self):
        eyes = [(40.0, 50.0), (60.0, 50.0)]
        self.assertAlmostEqual(engine.turn_ratio([*eyes, (50.0, 60.0)]), 0.0)
        self.assertGreater(engine.turn_ratio([*eyes, (58.0, 60.0)]), 0.22)   # nariz hacia la derecha de la imagen
        self.assertLess(engine.turn_ratio([*eyes, (42.0, 60.0)]), -0.22)
