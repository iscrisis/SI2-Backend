from django.urls import include, path

urlpatterns = [
    path("cu41/", include("paquetes.paquete9_convivencia_control_residencial.cu41_vehiculos_estacionamiento.urls")),
    path("cu42/", include("paquetes.paquete9_convivencia_control_residencial.cu42_infracciones_descargos.urls")),
    path("cu43/", include("paquetes.paquete9_convivencia_control_residencial.cu43_mascotas.urls")),
]
