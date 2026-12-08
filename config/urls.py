from pathlib import Path
from django.contrib import admin
from django.http import FileResponse, Http404, JsonResponse
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView


def health_check(_request):
    return JsonResponse({"status": "ok", "service": "taji-api"})


def download_mobile_apk(_request):
    apk_path = Path(__file__).resolve().parent.parent / "downloads" / "taji-1.0.apk"
    if not apk_path.exists():
        raise Http404("El archivo APK no está disponible para descarga.")
    return FileResponse(open(apk_path, "rb"), as_attachment=True, filename="taji-v1.0.apk")


def api_not_found(_request, _path):
    return JsonResponse(
        {
            "error": {
                "code": "not_found",
                "message": "No se encontró el recurso solicitado.",
            }
        },
        status=404,
    )


urlpatterns = [
    path("api/v1/operations/", include("operations.urls")),
    path("api/v1/security/cu32/", include("paquetes.paquete3_incidencias_ia.cu32_webcam.urls_legacy")),
    path("api/v1/paquete3/cu32/", include("paquetes.paquete3_incidencias_ia.cu32_webcam.urls")),
    path("api/v1/assets/scan/", include("paquetes.paquete4_activos_mantenimiento.cu24_identificar_activo_qr.urls")),
    path("api/v1/assets/", include("paquetes.paquete4_activos_mantenimiento.cu23_gestionar_activos.urls")),
    path("api/v1/maintenance/", include("paquetes.paquete4_activos_mantenimiento.cu25_mantenimiento_ordenes.urls")),
    path("api/v1/", include("paquetes.paquete5_servicios_comunidad.cu29_asambleas_acuerdos.urls")),
    path("admin/", admin.site.urls),
    path("health/", health_check, name="health-root"),
    path("api/v1/health/", health_check, name="health"),
    path("api/v1/download/apk/", download_mobile_apk, name="download-apk"),
    path("downloads/taji.apk", download_mobile_apk, name="download-apk-direct"),
    path("api/v1/paquete1/", include("paquetes.paquete1_usuarios_condominio.urls")),
    path(
        "api/v1/maintenance/",
        include("paquetes.paquete4_activos_mantenimiento.cu25_mantenimiento_ordenes.urls"),
    ),
    path("api/v1/paquete2/", include("paquetes.paquete2_seguridad_accesos.urls")),
    path("api/v1/paquete3/", include("paquetes.paquete3_incidencias_ia.urls")),
    path("api/v1/paquete5/", include("paquetes.paquete5_servicios_comunidad.urls")),
    path("api/v1/paquete6/", include("paquetes.paquete6_reportes_analitica.urls")),
    path("api/v1/paquete8/", include("paquetes.paquete8_seguridad_inteligente.urls")),
    path("api/v1/paquete9/", include("paquetes.paquete9_convivencia_control_residencial.urls")),
    path("api/v1/notifications/", include("paquetes.paquete5_servicios_comunidad.cu28_comunicados_notificaciones.urls_notifications")),
    path("api/v1/cu31/", include("paquetes.paquete6_reportes_analitica.cu31_reportes.urls")),
    path("api/v1/paquete5/cu27/", include("paquetes.paquete5_servicios_comunidad.cu27_reservas_areas.urls")),
    path("api/v1/security/", include("paquetes.paquete2_seguridad_accesos.urls")),
    path("api/v1/auth/", include("accounts.urls")),
    path("api/v1/roles/", include("paquetes.paquete1_usuarios_condominio.cu02_roles_permisos.urls")),
    path("api/v1/saas/", include("tenancy.urls")),
    path("api/v1/reports/", include("reports.urls")),
    path("api/v1/community/", include("community.urls")),
    path("api/v1/audit/", include("auditlog.urls")),
    path("api/v1/", include("condominiums.urls")),
    path("api/v1/", include("paquetes.paquete2_seguridad_accesos.cu08_visitantes.urls")),
    path("api/v1/", include("paquetes.paquete2_seguridad_accesos.cu10_validar_qr.urls")),
    path("api/v1/", include("paquetes.paquete2_seguridad_accesos.cu09_qr_visita.urls")),
    path("api/v1/", include("paquetes.paquete3_incidencias_ia.urls")),
    path("api/v1/openapi/", SpectacularAPIView.as_view(), name="openapi-schema"),
    path(
        "api/v1/docs/",
        SpectacularSwaggerView.as_view(url_name="openapi-schema"),
        name="swagger-ui",
    ),
    # Alias conservados para no romper enlaces creados durante el MVP.
    path("api/schema/", SpectacularAPIView.as_view(), name="legacy-schema"),
    path(
        "api/docs/",
        SpectacularSwaggerView.as_view(url_name="legacy-schema"),
        name="legacy-swagger-ui",
    ),
    path("api/<path:_path>", api_not_found, name="api-not-found"),
]
