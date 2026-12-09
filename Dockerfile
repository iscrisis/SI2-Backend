# syntax=docker/dockerfile:1.7
# Imagen de producción del backend TAJI (Django + Gunicorn) para Railway u otro host Docker.

# ---------- Etapa 1: dependencias (con compiladores para insightface) ----------
FROM python:3.12-slim-bookworm AS deps

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential g++ libgl1 libglib2.0-0 libxcb1 libgomp1 \
 && rm -rf /var/lib/apt/lists/*

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt .
RUN pip install --upgrade pip wheel \
 && pip install -r requirements.txt

# Descarga el modelo facial buffalo_s (CU17/CU38) durante el build para que la
# primera verificación no tenga que bajarlo. Si la descarga falla, se hará al usarlo.
RUN mkdir -p /opt/ai_models \
 && (python -c "from insightface.app import FaceAnalysis; FaceAnalysis(name='buffalo_s', root='/opt/ai_models', providers=['CPUExecutionProvider'])" \
     || echo "AVISO: no se pudo descargar buffalo_s en el build; se descargará en el primer uso.") \
 && rm -f /opt/ai_models/models/*.zip

# ---------- Etapa 2: imagen final ----------
FROM python:3.12-slim-bookworm AS runtime

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DJANGO_SETTINGS_MODULE=config.settings_production \
    MEDIA_ROOT=/data/media \
    CACHE_DIR=/tmp/taji-cache \
    STATIC_ROOT=/app/staticfiles \
    OPENBLAS_NUM_THREADS=1 \
    OMP_NUM_THREADS=1 \
    PORT=8000

# libgl/libglib/libxcb: OpenCV · libgomp: onnxruntime · ffmpeg: CU32 (webcam) · curl: healthcheck
RUN apt-get update \
 && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libxcb1 libgomp1 ffmpeg curl \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --system app && useradd --system --gid app --home-dir /app --shell /usr/sbin/nologin app

WORKDIR /app
COPY --from=deps /opt/venv /opt/venv
COPY --from=deps --chown=app:app /opt/ai_models /app/ai_models
COPY --chown=app:app . .

# Archivos estáticos (admin de Django). No necesita base de datos: solo una URL válida.
RUN DJANGO_SETTINGS_MODULE=config.settings \
    DATABASE_URL=postgresql://build:build@localhost:5432/build \
    DJANGO_SECRET_KEY=build-only-not-used-at-runtime \
    python manage.py collectstatic --noinput \
 && chmod +x docker/*.sh \
 && mkdir -p /data/media /tmp/taji-cache \
 && chown -R app:app /data /tmp/taji-cache /app/staticfiles

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD curl -fsS "http://127.0.0.1:${PORT}/api/v1/health/" || exit 1

ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["/app/docker/start.sh"]
