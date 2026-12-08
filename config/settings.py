import os
from datetime import timedelta
from pathlib import Path

import environ


BASE_DIR = Path(__file__).resolve().parent.parent
env = environ.Env(DEBUG=(bool, True), COOKIE_SECURE=(bool, False))
if Path("/etc/taji/backend.env").exists():
    environ.Env.read_env("/etc/taji/backend.env")
if (BASE_DIR / ".env").exists():
    environ.Env.read_env(BASE_DIR / ".env")

SECRET_KEY = env("DJANGO_SECRET_KEY", default="django-insecure-local-only-change-this-before-production")
DEBUG = env.bool("DEBUG", default=True)
_DEV_HOSTS = ["localhost", "127.0.0.1", "0.0.0.0", "*"]
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=_DEV_HOSTS if DEBUG else [])

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "corsheaders",
    "rest_framework",
    "rest_framework_simplejwt.token_blacklist",
    "drf_spectacular",
    "config.apps.TajiConfig",
    "accounts.apps.AccountsConfig",
    "condominiums.apps.CondominiumsConfig",
    "auditlog.apps.AuditlogConfig",
    "security.apps.SecurityConfig",
    "incidents.apps.IncidentsConfig",
    "operations",
    "maintenance.apps.MaintenanceConfig",
    "community.apps.CommunityConfig",
    "notifications.apps.NotificationsConfig",
    "tenancy.apps.TenancyConfig",
    "reports",
    "paquetes.paquete1_usuarios_condominio.cu02_roles_permisos.apps.Cu02RolesPermisosConfig",
    "paquetes.paquete5_servicios_comunidad.cu28_comunicados_notificaciones.apps.Cu28ComunicadosNotificacionesConfig",
    "paquetes.paquete6_reportes_analitica.cu31_reportes.apps.Cu31ReportesConfig",
    "paquetes.paquete8_seguridad_inteligente.cu38_prueba_vida.apps.Cu38PruebaVidaConfig",
    "paquetes.paquete8_seguridad_inteligente.cu39_aforo_evacuacion.apps.Cu39AforoEvacuacionConfig",
    "paquetes.paquete9_convivencia_control_residencial.cu41_vehiculos_estacionamiento.apps.Cu41VehiculosEstacionamientoConfig",
    "paquetes.paquete9_convivencia_control_residencial.cu42_infracciones_descargos.apps.Cu42InfraccionesDescargosConfig",
    "paquetes.paquete9_convivencia_control_residencial.cu43_mascotas.apps.Cu43MascotasConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "tenancy.middleware.TenantMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]
WSGI_APPLICATION = "config.wsgi.application"

from django.core.exceptions import ImproperlyConfigured

POSTGRES_ENGINE = "django.db.backends.postgresql"


LOCAL_DB_HOSTS = {"", "localhost", "127.0.0.1", "::1"}


def is_pooled_host(host):
    """Endpoint con PgBouncer (Neon: `ep-xxx-pooler.region.aws.neon.tech`)."""
    return env.bool("DB_POOLER", default="-pooler." in (host or ""))


def postgres_database_config(conn_max_age_default=60, url_var="DATABASE_URL"):
    """
    Configuración explícita de PostgreSQL a partir de `DATABASE_URL`.

    TAJI solo funciona sobre PostgreSQL (triggers de auditoría, `EXCLUDE` de
    reservas, `select_for_update(skip_locked)`). Antes, si el puerto no
    respondía en 50 ms se cambiaba en silencio a `db.sqlite3`: con una base
    remota (Neon) la aplicación arrancaba sobre SQLite y los datos se perdían.
    Ahora una configuración ausente o distinta de PostgreSQL detiene el
    arranque con un mensaje claro, y una base caída falla al conectar (ver
    `config.checks`) en lugar de ser sustituida.
    """
    raw_url = env.str(url_var, default="").strip()
    if not raw_url:
        raise ImproperlyConfigured(
            f"{url_var} no está definida. TAJI requiere PostgreSQL: define "
            f"{url_var}=postgresql://usuario:clave@host:5432/base en .env "
            "(para Neon agrega ?sslmode=require)."
        )
    config = env.db_url_config(raw_url)
    if config.get("ENGINE") != POSTGRES_ENGINE:
        raise ImproperlyConfigured(
            f"{url_var} usa el motor '{config.get('ENGINE')}'. TAJI solo admite "
            "PostgreSQL (esquema postgresql://)."
        )
    if is_pooled_host(config.get("HOST")):
        # PgBouncer en modo transacción (pooler de Neon) no conserva cursores
        # del lado servidor entre transacciones; `.iterator()` fallaría.
        config["DISABLE_SERVER_SIDE_CURSORS"] = True
    config["CONN_MAX_AGE"] = env.int("DB_CONN_MAX_AGE", default=conn_max_age_default)
    # Reabre de forma transparente conexiones que el servidor cerró (reinicios,
    # suspensión por inactividad en Neon) en vez de responder 503.
    config["CONN_HEALTH_CHECKS"] = True
    options = config.setdefault("OPTIONS", {})
    # Falla rápido y con error explícito si el servidor no responde.
    options.setdefault("connect_timeout", env.int("DB_CONNECT_TIMEOUT", default=10))
    return config


# `config.settings_test` activa esta bandera antes de importar este módulo y
# reemplaza inmediatamente DATABASES por SQLite en memoria. Fuera de las pruebas
# no existe ningún camino hacia SQLite.
if os.environ.get("TAJI_TEST_SETTINGS") == "1" and not env.str("DATABASE_URL", default="").strip():
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
else:
    DATABASES = {"default": postgres_database_config()}


def add_direct_database(databases):
    """
    Conexión directa opcional para migraciones (Neon recomienda no migrar a
    través del pooler). Apunta a la misma base que `default`:

        python manage.py migrate --database direct

    En pruebas es un espejo de `default`, así que no crea una segunda base.
    """
    # Se aceptan ambos nombres: DIRECT_DATABASE_URL (el que escribe vps.sh) y
    # DATABASE_URL_DIRECT (el usado en el .env local con Neon).
    url_var = next(
        (name for name in ("DIRECT_DATABASE_URL", "DATABASE_URL_DIRECT") if env.str(name, default="").strip()),
        None,
    )
    if url_var:
        direct = postgres_database_config(conn_max_age_default=0, url_var=url_var)
        direct["TEST"] = {"MIRROR": "default"}
        databases["direct"] = direct
    return databases


if "sqlite3" not in DATABASES["default"]["ENGINE"]:
    add_direct_database(DATABASES)

AUTH_USER_MODEL = "accounts.User"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 10},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "es-bo"
TIME_ZONE = "America/La_Paz"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

from urllib.parse import urlparse

def _clean_cors_origin(url_str):
    parsed = urlparse(url_str.strip())
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return url_str.strip()

FRONTEND_URLS = env.list(
    "FRONTEND_URLS",
    default=["http://localhost:4200", "http://127.0.0.1:4200"],
)
CORS_ALLOWED_ORIGINS = [_clean_cors_origin(url) for url in FRONTEND_URLS if url]
CORS_ALLOW_CREDENTIALS = True
# El dashboard y los reportes de CU30 envían el condominio activo en
# `X-Tenant-ID` (que TenantResolver valida contra la membresía). Sin declararla,
# el navegador bloqueaba el preflight CORS y el dashboard nunca cargaba.
from corsheaders.defaults import default_headers as _cors_default_headers

CORS_ALLOW_HEADERS = (*_cors_default_headers, "x-tenant-id", "x-condominium-id")
CORS_ALLOWED_ORIGIN_REGEXES = (
    [r"^http://(?:localhost|127\.0\.0\.1|(?:\d{1,3}\.){3}\d{1,3}):4200$"]
    if DEBUG
    else []
)
CSRF_TRUSTED_ORIGINS = CORS_ALLOWED_ORIGINS

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["accounts.authentication.CookieJWTAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": [
        "rest_framework.parsers.JSONParser",
        "rest_framework.parsers.FormParser",
        "rest_framework.parsers.MultiPartParser",
    ],
    "DEFAULT_PAGINATION_CLASS": "config.api.TajiPageNumberPagination",
    "PAGE_SIZE": 20,
    "EXCEPTION_HANDLER": "config.api.taji_exception_handler",
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_THROTTLE_CLASSES": ["rest_framework.throttling.ScopedRateThrottle"],
    "DEFAULT_THROTTLE_RATES": {
        "login": "10/min",
        "register": "5/hour",
        # Recuperar contraseña y activarla van en scopes separados. Compartían
        # `password_reset` (5/hora), así que pedir la recuperación consumía la
        # cuota de las activaciones de los demás, y detrás del proxy Nginx esa
        # cuota era por IP compartida: con el WiFi del condominio, el sexto
        # residente recibía 429 al activar su cuenta.
        "password_reset_request": "10/hour",
        "password_reset": "20/hour",
        "token_refresh": "30/min",
    },
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=15),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=30),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "UPDATE_LAST_LOGIN": True,
    "SIGNING_KEY": env("JWT_SIGNING_KEY", default=SECRET_KEY),
    "AUTH_HEADER_TYPES": ("Bearer",),
}

AUTH_COOKIE_ACCESS = "taji_access"
AUTH_COOKIE_REFRESH = "taji_refresh"
AUTH_COOKIE_SECURE = env.bool("COOKIE_SECURE", default=not DEBUG)
AUTH_COOKIE_SAMESITE = env("COOKIE_SAMESITE", default="Lax")
AUTH_COOKIE_DOMAIN = env("COOKIE_DOMAIN", default=None)

# --- RF-09 / T021: QR temporal de visita ---
# El contenido del QR es un token opaco: en base de datos solo se guarda su hash SHA-256.
VISIT_QR_TOKEN_BYTES = env.int("VISIT_QR_TOKEN_BYTES", default=24)
# Vigencia por defecto del QR y techo absoluto para no exceder valid_until.
VISIT_QR_TTL_MINUTES = env.int("VISIT_QR_TTL_MINUTES", default=240)
VISIT_QR_MAX_TTL_MINUTES = env.int("VISIT_QR_MAX_TTL_MINUTES", default=1440)
VISIT_QR_MIN_TTL_MINUTES = env.int("VISIT_QR_MIN_TTL_MINUTES", default=5)
# Corrección de errores del símbolo QR: "low" | "medium" | "quartile" | "high".
VISIT_QR_ECC = env("VISIT_QR_ECC", default="medium")
VISIT_QR_IMAGE_SCALE = env.int("VISIT_QR_IMAGE_SCALE", default=6)
# Bitácora de escaneos: tope de códigos QR desconocidos que se persisten por
# guardia dentro de la ventana. Superado el tope, el veredicto se sigue
# devolviendo pero el intento no crea una fila (evita que una cadena aleatoria
# llene la tabla). Los escaneos sobre QR reales nunca se omiten.
QR_SCAN_UNKNOWN_LOG_LIMIT = env.int("QR_SCAN_UNKNOWN_LOG_LIMIT", default=30)
QR_SCAN_UNKNOWN_LOG_WINDOW_MINUTES = env.int("QR_SCAN_UNKNOWN_LOG_WINDOW_MINUTES", default=60)

EMAIL_BACKEND = env("EMAIL_BACKEND", default="django.core.mail.backends.console.EmailBackend")
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="Taji <no-reply@taji.app>")
EMAIL_HOST = env("EMAIL_HOST", default="localhost")
EMAIL_PORT = env.int("EMAIL_PORT", default=25)
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=False)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
PASSWORD_RESET_URL = env("PASSWORD_RESET_URL", default="http://localhost:4200/restablecer-contrasena")

SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SECURE = AUTH_COOKIE_SECURE
CSRF_COOKIE_SECURE = AUTH_COOKIE_SECURE
X_FRAME_OPTIONS = "DENY"

SPECTACULAR_SETTINGS = {
    "TITLE": "Taji API",
    "DESCRIPTION": (
        "API REST de Taji para autenticación, RBAC y los módulos del condominio. "
        "La aplicación móvil usa Bearer JWT y la web cookies HttpOnly."
    ),
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "COMPONENT_SPLIT_REQUEST": True,
    "SCHEMA_PATH_PREFIX": r"/api/v1",
    "ENUM_NAME_OVERRIDES": {
        "ResidentStatusEnum": "condominiums.models.Resident.Status",
        "StaffStatusEnum": "condominiums.models.Staff.Status",
        "UnitStatusEnum": "condominiums.models.Unit.Status",
    },
    "TAGS": [
        {"name": "Autenticación", "description": "CU01: Registro y ciclo de sesión."},
        {"name": "Roles y Permisos", "description": "CU02: Gestión de roles, permisos RBAC y aprobación de residentes."},
        {"name": "Residentes", "description": "CU05: CRUD de residentes y copropietarios."},
        {"name": "Personal", "description": "CU07: CRUD y clasificación del personal del condominio."},
        {"name": "Seguridad - Visitas", "description": "CU08: Registro y autorización anticipada de visitantes."},
        {"name": "Seguridad - QR de visita", "description": "CU09: Generación y consulta del QR temporal de una visita."},
        {"name": "Seguridad - Validación QR", "description": "CU10: Validación del QR y autorización de ingreso del visitante."},
        {"name": "Sistema", "description": "Salud y metadatos del servicio."},
    ],
}

# --- SaaS Subscription & Stripe Payments Configuration ---
PAYMENT_PROVIDER = env("PAYMENT_PROVIDER", default="stripe")
STRIPE_SECRET_KEY = env("STRIPE_SECRET_KEY", default="")
STRIPE_PUBLISHABLE_KEY = env("STRIPE_PUBLISHABLE_KEY", default="")
STRIPE_WEBHOOK_SECRET = env("STRIPE_WEBHOOK_SECRET", default="")
STRIPE_CURRENCY = env("STRIPE_CURRENCY", default="bob").lower()



# --- Archivos subidos (CU18 / T033: evidencias de incidencias) ---
# En producción `settings_production` fija MEDIA_ROOT en /var/lib/taji/media.
MEDIA_ROOT = env("MEDIA_ROOT", default=str(BASE_DIR / "media"))
MEDIA_URL = "/media/"
# Límites de evidencias por incidencia: cantidad de archivos y tamaño por archivo.
INCIDENT_EVIDENCE_MAX_FILES = env.int("INCIDENT_EVIDENCE_MAX_FILES", default=5)
INCIDENT_EVIDENCE_MAX_BYTES = env.int("INCIDENT_EVIDENCE_MAX_BYTES", default=5 * 1024 * 1024)

from .nvidia import configuration as nvidia_configuration
NVIDIA = nvidia_configuration(BASE_DIR)
from .visual_vision import configuration as visual_vision_configuration
TAJI_VISION = visual_vision_configuration(BASE_DIR)
