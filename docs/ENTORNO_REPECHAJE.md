# Configuración independiente de Backend — Repechaje

Este documento resume la separación e inicialización independiente del repositorio `SI2-Backend` manteniendo intacto su historial Git local.

## 1. Base de datos PostgreSQL aislada (Docker)
- **Archivo:** [docker-compose.yml](../docker-compose.yml)
- **Imagen:** `postgres:18-alpine`
- **Contenedor:** `taji-repechaje-postgres`
- **Volumen independiente:** `taji_repechaje_pgdata` (montado en `/var/lib/postgresql`)
- **Base de datos y usuario:** `taji_repechaje` / `taji_repechaje` en `127.0.0.1:5432`
- No se modificaron ni conectaron contenedores o volúmenes de proyectos previos.

Para levantar o detener PostgreSQL localmente:
```powershell
docker compose up -d
```

## 2. Variables de entorno y servicios externos
- Se generó un archivo `.env` propio (ignorado por Git) con claves nuevas para `DJANGO_SECRET_KEY`, `JWT_SIGNING_KEY` y `POSTGRES_PASSWORD`.
- **API local:** `http://localhost:8000/api/v1` (y `ALLOWED_HOSTS` habilitado para `localhost`, `127.0.0.1`, `0.0.0.0`, `10.0.2.2` y la IP LAN actual).
- **Integraciones externas deshabilitadas / sandbox:**
  - `NVIDIA_ENABLED=False`, `NVIDIA_AUTO_ANALYZE=False`, `NVIDIA_VISION_ENABLED=False`, `NVIDIA_DEV_WORKER=False`
  - `TAJI_VISION_ENABLED=False`, `TAJI_VISION_DEV_WORKER=False`, `TAJI_VISION_COSMOS_MODE=off`
  - `STRIPE_SECRET_KEY`, `STRIPE_PUBLISHABLE_KEY`, `STRIPE_WEBHOOK_SECRET` vacíos (modo sandbox).
  - `EMAIL_BACKEND=django.core.mail.backends.console.EmailBackend` (salida solo por consola).

## 3. Limpieza de referencias activas del proyecto original
Se mantuvieron los commits históricos y la documentación histórica de sprints, limpiando las referencias activas:
- Se eliminó el remoto Git `origin` (`iscrisis/SI2-Backend.git`) conservando la rama `main` y todos los commits.
- Se eliminó [.cloned_info](../.cloned_info) (referencia a `Gerstep360/Taji-Backend.git`).
- [config/settings_production.py](../config/settings_production.py): se retiró la IP `167.86.106.105` de `ALLOWED_HOSTS` por defecto.
- [deploy/vps.sh](../deploy/vps.sh): se reemplazó el repositorio fijo `Gerstep360/Taji-Backend.git` por resolución dinámica (`REPO` -> remoto `origin` -> ruta local del checkout).
- [deploy/README.md](../deploy/README.md): se reemplazaron las referencias de clonación a `Gerstep360/Taji-Backend.git` por marcadores genéricos.
- [.github/workflows/backend-checks.yml](../.github/workflows/backend-checks.yml): se retiró la rama `Gerstep` del disparador de CI dejando `main`.

## 4. Inicialización y pruebas verificadas
- Entorno virtual `.venv` creado con Python 3.13.5 y dependencias instaladas desde [requirements.txt](../requirements.txt).
- `manage.py check` y `manage.py makemigrations --check --dry-run`: sin errores ni migraciones pendientes.
- `manage.py migrate`: todas las migraciones aplicadas sobre `taji_repechaje`.
- `manage.py seed_rbac`, `manage.py seed_test_users` y `tenancy/seed_plans.py` ejecutados; usuarios de desarrollo vinculados a `[1] Condominio Taji` (`slug: taji`).
- Suite Django (`manage.py test accounts tenancy condominiums --noinput`): **141 pruebas OK**.
- Verificación HTTP en vivo contra `http://localhost:8000/api/v1`:
  - `GET /health/` -> `200`
  - Autenticación Web (cookies HttpOnly) y Móvil (Bearer JWT) con `/auth/login/` y `/auth/me/` -> `200`
  - Creación de condominio (`POST /saas/onboarding/register/`) y creación de sector (`POST /sectors/`) -> `201`
  - Acceso a módulos (`/condominiums/`, `/sectors/`, `/units/`, `/residents/`, `/staff/`, `/roles/`, `/saas/my-tenants/`, `/saas/platform/tenants/`, `/visit-authorizations/`, `/audit/`, `/incidents/`, `/assets/`, `/assets/types/`, `/maintenance/orders/`, `/community/areas/`, `/community/announcements/`, `/notifications/`, `/reports/catalog/`, `/operations/warranties/`, `/openapi/`) -> `200`.
