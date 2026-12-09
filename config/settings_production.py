"""Configuración de producción (Gunicorn detrás de Nginx/proxy HTTPS; PostgreSQL local o Neon)."""
from django.core.exceptions import ImproperlyConfigured
from .settings import *  # noqa: F403

DEBUG = False
if not env.str("DJANGO_SECRET_KEY", default="") and Path("/etc/taji/backend.env").exists():
    environ.Env.read_env("/etc/taji/backend.env")
SECRET_KEY = env("DJANGO_SECRET_KEY", default="")
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=["127.0.0.1", "localhost"])
# Railway: dominio público, dominio privado (lo usa el proxy de la Web) y el host
# con el que Railway consulta el healthcheck. Se agregan solo si Railway los define.
if env.str("RAILWAY_ENVIRONMENT", default=""):
    for _host in (env.str("RAILWAY_PUBLIC_DOMAIN", default=""), env.str("RAILWAY_PRIVATE_DOMAIN", default=""),
                  "healthcheck.railway.app"):
        if _host and _host not in ALLOWED_HOSTS:
            ALLOWED_HOSTS.append(_host)
if not SECRET_KEY or len(SECRET_KEY) < 50 or SECRET_KEY.startswith("django-insecure-"):
    raise ImproperlyConfigured("Configure a random DJANGO_SECRET_KEY of at least 50 characters.")
if not ALLOWED_HOSTS or "*" in ALLOWED_HOSTS:
    raise ImproperlyConfigured("Production requires explicit ALLOWED_HOSTS.")
# Siempre PostgreSQL explícito: en producción no existe la excepción de pruebas.
# `postgres_database_config` ya activa CONN_HEALTH_CHECKS: el despliegue reinicia
# PostgreSQL (o Neon suspende el cómputo) y los workers de Gunicorn conservan
# conexiones muertas; con la comprobación Django abre otra de forma transparente.
DATABASES = add_direct_database({"default": postgres_database_config()})  # noqa: F405
DATABASES["default"]["CONN_HEALTH_CHECKS"] = True
for _alias, _database in DATABASES.items():
    _host = (_database.get("HOST") or "").strip()
    _sslmode = (_database.get("OPTIONS") or {}).get("sslmode", "")
    if _host not in LOCAL_DB_HOSTS and _sslmode not in ("require", "verify-ca", "verify-full"):  # noqa: F405
        raise ImproperlyConfigured(
            f"La base '{_alias}' ({_host}) es remota y no exige SSL. Agrega ?sslmode=require a la URL."
        )

# --- HTTPS y cookies: seguros por defecto ---
IS_SECURE = env.bool("COOKIE_SECURE", default=True)
AUTH_COOKIE_SECURE = SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = IS_SECURE
SECURE_SSL_REDIRECT = env.bool("SECURE_SSL_REDIRECT", default=True)
# El healthcheck del orquestador entra por HTTP interno, sin X-Forwarded-Proto.
SECURE_REDIRECT_EXEMPT = [r"^health/$", r"^api/v1/health/$"]
if IS_SECURE:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_HSTS_SECONDS = env.int("SECURE_HSTS_SECONDS", default=31536000)
    SECURE_HSTS_INCLUDE_SUBDOMAINS = False
    SECURE_HSTS_PRELOAD = False
CSRF_COOKIE_HTTPONLY = True

# La sesión web viaja en cookies HttpOnly. La protección CSRF se apoya en
# SameSite=Lax/Strict (el navegador no envía la cookie en peticiones POST de
# otro sitio) y en la verificación de `Origin` de `CookieJWTAuthentication`.
# SameSite=None enviaría la cookie desde cualquier sitio: no se admite.
AUTH_COOKIE_SAMESITE = env("COOKIE_SAMESITE", default="Lax")
if AUTH_COOKIE_SAMESITE not in ("Lax", "Strict"):
    raise ImproperlyConfigured(
        "COOKIE_SAMESITE debe ser 'Lax' o 'Strict' en producción. Sirve la Web y la API "
        "bajo el mismo sitio (p. ej. https://taji.example.com y https://taji.example.com/api/)."
    )
SESSION_COOKIE_SAMESITE = CSRF_COOKIE_SAMESITE = AUTH_COOKIE_SAMESITE

# --- CORS / CSRF: solo orígenes HTTPS explícitos ---
def _origin(url):
    parsed = urlparse(url.strip())  # noqa: F405
    return f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else url.strip()


FRONTEND_URLS = env.list("FRONTEND_URLS", default=[])
CORS_ALLOWED_ORIGINS = [_origin(url) for url in FRONTEND_URLS if url.strip()]
if not CORS_ALLOWED_ORIGINS:
    raise ImproperlyConfigured("Producción requiere FRONTEND_URLS con el origen HTTPS de la Web.")
_insecure_origins = [origin for origin in CORS_ALLOWED_ORIGINS if not origin.startswith("https://")]
if _insecure_origins:
    raise ImproperlyConfigured(
        f"FRONTEND_URLS solo admite orígenes HTTPS en producción: {', '.join(_insecure_origins)}"
    )
CORS_ALLOWED_ORIGIN_REGEXES = []
# En Railway la Web reenvía /api/ al backend conservando su Host: ese dominio debe aceptarse.
if env.str("RAILWAY_ENVIRONMENT", default=""):
    for _origin_url in CORS_ALLOWED_ORIGINS:
        _web_host = urlparse(_origin_url).hostname  # noqa: F405
        if _web_host and _web_host not in ALLOWED_HOSTS:
            ALLOWED_HOSTS.append(_web_host)
CSRF_TRUSTED_ORIGINS = CORS_ALLOWED_ORIGINS
# This installer controls one hostname, not its descendant domains or the browser
# preload list. Keep all other deployment checks enabled and fatal in vps.sh.
SILENCED_SYSTEM_CHECKS = ["security.W005", "security.W021"]
STATIC_ROOT = env("STATIC_ROOT", default=str(BASE_DIR / "staticfiles"))
# Sin Nginx propio (contenedor), WhiteNoise sirve /static/ (admin) desde Gunicorn.
MIDDLEWARE.insert(MIDDLEWARE.index("django.middleware.security.SecurityMiddleware") + 1,  # noqa: F405
                  "whitenoise.middleware.WhiteNoiseMiddleware")
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}
MEDIA_ROOT = env("MEDIA_ROOT", default="/var/lib/taji/media")
MEDIA_URL = "/media/"
# Shared between Gunicorn workers: Django's login throttle otherwise uses per-worker memory.
CACHES = {"default": {
    "BACKEND": "django.core.cache.backends.filebased.FileBasedCache",
    "LOCATION": env("CACHE_DIR", default="/var/cache/taji"),
}}
# Where `deploy/backup_database.py` writes the dumps. Read from the same env file
# as the database so a manual backup, the systemd timer and the pre-migration
# backup in `vps.sh` always land in the same place.
BACKUP_DIR = env("BACKUP_DIR", default="/var/backups/taji")
