"""Comprobación explícita de disponibilidad de PostgreSQL.

Se registra con la etiqueta `database`, por lo que Django la ejecuta en
`migrate` y en `manage.py check --database default`. Si el servidor no
responde, el comando se detiene con un mensaje claro en vez de continuar o de
recurrir a otra base de datos.
"""

from django.conf import settings
from django.core.checks import Error, Tags, Warning, register
from django.db import connections
from django.db.utils import OperationalError


@register(Tags.database)
def postgresql_available(app_configs=None, databases=None, **kwargs):
    errors = []
    for alias in databases or ():
        connection = connections[alias]
        if connection.vendor != "postgresql":
            continue
        try:
            connection.ensure_connection()
        except OperationalError as exc:
            settings_dict = connection.settings_dict
            errors.append(
                Error(
                    "No se pudo conectar con PostgreSQL "
                    f"({settings_dict.get('HOST') or 'localhost'}:{settings_dict.get('PORT') or 5432}, "
                    f"base '{settings_dict.get('NAME')}').",
                    hint=(
                        "Verifica DATABASE_URL, que el servidor esté en ejecución y accesible, y "
                        f"las credenciales/SSL. Detalle: {str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__}"
                    ),
                    id="taji.E001",
                )
            )
    return errors


@register(Tags.database)
def migrations_use_direct_connection(app_configs=None, databases=None, **kwargs):
    """Neon: las migraciones deben ir por la conexión directa, no por el pooler."""
    default = settings.DATABASES.get("default", {})
    if not default.get("DISABLE_SERVER_SIDE_CURSORS") or "direct" in settings.DATABASES:
        return []
    return [
        Warning(
            "DATABASE_URL apunta a un pooler (PgBouncer) y no hay conexión directa para migraciones.",
            hint="Define DIRECT_DATABASE_URL o DATABASE_URL_DIRECT (endpoint sin '-pooler') y ejecuta "
            "'python manage.py migrate --database direct'.",
            id="taji.W002",
        )
    ]
