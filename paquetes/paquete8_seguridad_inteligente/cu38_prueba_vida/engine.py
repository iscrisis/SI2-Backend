"""CU38: adaptador mínimo sobre el motor facial del CU17.

Solo usa InsightFace real (`get_insightface_app` del CU17). A diferencia de
`extract_face_embedding`, nunca recurre al respaldo Haar/16x16: si el modelo
no está disponible se lanza `ModelUnavailable` y la verificación no se aprueba.
"""

import hashlib

import cv2
import numpy as np

from paquetes.paquete2_seguridad_accesos.cu17_verificacion_facial.facial_engine import (
    decode_image_b64,
    get_insightface_app,
)

MIN_DET_SCORE = 0.5


class ModelUnavailable(Exception):
    pass


class InvalidFrame(Exception):
    pass


def model_available():
    return get_insightface_app() is not None


def decode(frame_b64):
    image = decode_image_b64(frame_b64)
    if image is None or image.size == 0:
        raise InvalidFrame
    return image


def fingerprint(image):
    """Huella exacta y miniatura en gris para detectar capturas repetidas."""
    digest = hashlib.sha256(np.ascontiguousarray(image).tobytes()).hexdigest()
    thumb = cv2.resize(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), (32, 32), interpolation=cv2.INTER_AREA)
    return digest, thumb.astype(np.float32)


def turn_ratio(kps):
    """
    Desplazamiento horizontal de la nariz respecto del centro de los ojos,
    normalizado por la distancia entre ojos. Imagen sin espejar (como la entrega
    la cámara): valores positivos = la persona giró hacia SU izquierda.
    """
    left_eye, right_eye, nose = np.asarray(kps[0]), np.asarray(kps[1]), np.asarray(kps[2])
    eye_distance = float(np.linalg.norm(right_eye - left_eye))
    if eye_distance < 1e-3:
        return 0.0
    return float((nose[0] - (left_eye[0] + right_eye[0]) / 2) / eye_distance)


def detect_faces(image):
    """Rostros con su embedding normalizado (512-D) y relación de giro."""
    app = get_insightface_app()
    if app is None:
        raise ModelUnavailable
    faces = []
    for face in app.get(image):
        if float(getattr(face, "det_score", 0.0)) < MIN_DET_SCORE or getattr(face, "kps", None) is None:
            continue
        embedding = np.asarray(face.embedding, dtype=np.float32)
        norm = float(np.linalg.norm(embedding))
        faces.append({
            "embedding": embedding / norm if norm else embedding,
            "ratio": turn_ratio(face.kps),
            "det_score": float(face.det_score),
        })
    return faces


def cosine(a, b):
    a, b = np.asarray(a, dtype=np.float32), np.asarray(b, dtype=np.float32)
    denominator = float(np.linalg.norm(a) * np.linalg.norm(b))
    return float(np.dot(a, b) / denominator) if denominator else 0.0
