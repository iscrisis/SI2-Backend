#!/bin/sh
# Arranque del servicio web: Gunicorn y, opcionalmente, los workers de IA en el mismo contenedor
# (comparten el volumen de archivos, que en Railway solo se monta en un servicio).
set -eu

if [ "${TAJI_RUN_INCIDENT_AI_WORKER:-false}" = "true" ]; then
    echo "Iniciando worker de análisis IA de incidencias (CU22)..."
    python manage.py run_incident_ai_worker &
fi
if [ "${TAJI_RUN_VISION_WORKER:-false}" = "true" ]; then
    echo "Iniciando worker de visión de webcam (CU32)..."
    python manage.py run_visual_vision &
fi

# [::] acepta IPv4 e IPv6: la red privada de Railway usa IPv6.
exec gunicorn config.wsgi:application \
    --bind "[::]:${PORT:-8000}" \
    --workers "${WEB_CONCURRENCY:-2}" \
    --threads "${GUNICORN_THREADS:-4}" \
    --timeout "${GUNICORN_TIMEOUT:-120}" \
    --graceful-timeout 30 \
    --keep-alive 5 \
    --max-requests 1000 --max-requests-jitter 100 \
    --access-logfile - --error-logfile -
