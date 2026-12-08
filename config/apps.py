from django.apps import AppConfig


class TajiConfig(AppConfig):
    """Registra las comprobaciones de sistema propias del proyecto."""

    name = "config"
    label = "taji_config"
    verbose_name = "Configuración Taji"

    def ready(self):
        from . import checks  # noqa: F401
