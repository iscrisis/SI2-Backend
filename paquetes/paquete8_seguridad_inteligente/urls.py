from django.urls import include, path

urlpatterns = [
    path("cu38/", include("paquetes.paquete8_seguridad_inteligente.cu38_prueba_vida.urls")),
    path("cu39/", include("paquetes.paquete8_seguridad_inteligente.cu39_aforo_evacuacion.urls")),
    path("cu40/", include("paquetes.paquete8_seguridad_inteligente.cu40_investigacion_eventos.urls")),
]
