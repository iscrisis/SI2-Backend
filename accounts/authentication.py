import re

from django.conf import settings
from django.core.exceptions import DisallowedHost
from rest_framework import exceptions
from rest_framework_simplejwt.authentication import JWTAuthentication

UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def origin_is_trusted(request) -> bool:
    """
    Protección CSRF para la sesión por cookie.

    Los navegadores envían `Origin` en toda petición POST/PUT/PATCH/DELETE hecha
    con `fetch`/XHR o desde un formulario de otro sitio. Si la cookie de acceso
    llega con un `Origin` que no es la propia API ni un frontend autorizado,
    la petición se rechaza. Sin cabecera `Origin` (clientes que no son
    navegador) se confía en SameSite=Lax, que ya impide enviar la cookie en
    peticiones POST entre sitios.
    """
    origin = (request.META.get("HTTP_ORIGIN") or "").strip()
    if not origin:
        return True
    # `Origin: null` (iframes con sandbox, archivos locales) nunca es de confianza.
    if origin in getattr(settings, "CORS_ALLOWED_ORIGINS", []):
        return True
    if any(re.match(pattern, origin) for pattern in getattr(settings, "CORS_ALLOWED_ORIGIN_REGEXES", [])):
        return True
    try:
        own_origin = f"{request.scheme}://{request.get_host()}"
    except DisallowedHost:
        return False
    return origin == own_origin


class CookieJWTAuthentication(JWTAuthentication):
    """Acepta Bearer para móvil y cookies HttpOnly para la aplicación web."""

    def authenticate(self, request):
        header = self.get_header(request)
        raw_token = self.get_raw_token(header) if header else None
        from_cookie = False
        if raw_token is None:
            raw_token = request.COOKIES.get(settings.AUTH_COOKIE_ACCESS)
            from_cookie = raw_token is not None
        if raw_token is None:
            return None
        if from_cookie and request.method in UNSAFE_METHODS and not origin_is_trusted(request):
            raise exceptions.PermissionDenied("Origen de la petición no autorizado.")
        validated_token = self.get_validated_token(raw_token)
        return self.get_user(validated_token), validated_token
