#!/bin/sh
# Pre-deploy: verifica la configuración y aplica migraciones antes de publicar la nueva versión.
# Con Neon se migra por la conexión directa (sin pooler) si está definida.
set -eu

python manage.py check --deploy --fail-level ERROR
if [ -n "${DIRECT_DATABASE_URL:-}${DATABASE_URL_DIRECT:-}" ]; then
    python manage.py migrate --noinput --database direct
else
    python manage.py migrate --noinput
fi
