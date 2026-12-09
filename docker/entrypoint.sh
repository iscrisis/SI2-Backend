#!/bin/sh
# Prepara el volumen de archivos subidos y ejecuta el comando como usuario sin privilegios.
# Railway monta los volúmenes como root; por eso se ajustan permisos antes de bajar privilegios.
set -eu

if [ "$(id -u)" = "0" ]; then
    mkdir -p "${MEDIA_ROOT:-/data/media}" "${CACHE_DIR:-/tmp/taji-cache}"
    chown -R app:app "${MEDIA_ROOT:-/data/media}" "${CACHE_DIR:-/tmp/taji-cache}" 2>/dev/null || true
    # setpriv no cambia HOME: con HOME=/root, libpq intenta leer /root/.postgresql
    # (certificados SSL) y la conexión a Neon falla por permisos.
    export HOME=/app
    exec setpriv --reuid=app --regid=app --init-groups "$@"
fi
exec "$@"
