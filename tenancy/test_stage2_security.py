"""
Etapa 2 de estabilización: onboarding en base limpia, contraseñas, peticiones
anónimas sin tenant y biometría aislada por condominio.
"""

import importlib
from unittest.mock import patch

from django.apps import apps as django_apps
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.db import SessionStore
from django.db import connection
from django.test import RequestFactory, TestCase
from rest_framework.test import APIClient

from accounts.models import Person, Role, User
from condominiums.models import Condominium, Resident
from security.models import BiometricReference, FaceVerification
from tenancy.context import TenantContext
from tenancy.models import SubscriptionPlan, TenantMembership, TenantSubscription
from tenancy.resolvers import TenantResolver

PASSWORD = "Clave-Segura-2026!"
ONBOARDING_URL = "/api/v1/saas/onboarding/register/"


def onboarding_payload(suffix, **extra):
    payload = {
        "condominium_name": f"Condominio {suffix}",
        "admin_name": f"Administrador {suffix}",
        "admin_email": f"admin-{suffix}@example.test",
        "admin_password": PASSWORD,
        "payment_method": "TRIAL",
    }
    payload.update(extra)
    return payload


class SubscriptionPlanSeedTests(TestCase):
    """Punto 1: planes disponibles en una base recién migrada, sin duplicados."""

    def run_seed(self):
        migration = importlib.import_module("tenancy.migrations.0003_seed_subscription_plans")
        migration.seed_plans(django_apps, type("Editor", (), {"connection": connection})())

    def test_clean_database_has_default_plans(self):
        self.assertEqual(
            set(SubscriptionPlan.objects.values_list("code", flat=True)) >= {"esencial", "profesional", "corporativo"},
            True,
        )

    def test_seed_is_idempotent_and_preserves_existing_plans(self):
        SubscriptionPlan.objects.filter(code="profesional").update(price_bob=999)
        before = SubscriptionPlan.objects.count()
        self.run_seed()
        self.run_seed()
        self.assertEqual(SubscriptionPlan.objects.count(), before)
        self.assertEqual(SubscriptionPlan.objects.filter(code="profesional").count(), 1)
        self.assertEqual(SubscriptionPlan.objects.get(code="profesional").price_bob, 999)

    def test_seed_recreates_only_missing_plans(self):
        SubscriptionPlan.objects.filter(code="corporativo").delete()
        self.run_seed()
        self.assertEqual(SubscriptionPlan.objects.filter(code="corporativo").count(), 1)


class OnboardingStage2Tests(TestCase):
    """Puntos 1, 2 y 3: alta de condominios en base limpia."""

    def register(self, payload):
        return APIClient().post(ONBOARDING_URL, payload, format="json")

    def test_first_and_second_condominium_without_document_or_phone(self):
        first = self.register(onboarding_payload("uno"))
        second = self.register(onboarding_payload("dos"))
        self.assertEqual(first.status_code, 201, first.data)
        self.assertEqual(second.status_code, 201, second.data)
        self.assertNotEqual(first.data["condominium"]["id"], second.data["condominium"]["id"])
        for email in ("admin-uno@example.test", "admin-dos@example.test"):
            user = User.objects.get(email=email)
            self.assertIsNone(user.person.document_number)
        self.assertFalse(Person.objects.filter(document_number="CI-PENDIENTE").exists())
        self.assertEqual(TenantSubscription.objects.get(condominium_id=second.data["condominium"]["id"]).plan.code, "profesional")

    def test_phone_is_not_used_as_identity_document(self):
        response = self.register(onboarding_payload("tel", admin_phone="+591 70000001"))
        self.assertEqual(response.status_code, 201, response.data)
        self.assertIsNone(User.objects.get(email="admin-tel@example.test").person.document_number)

    def test_duplicate_document_is_a_validation_error_not_a_conflict(self):
        self.assertEqual(self.register(onboarding_payload("a", admin_document="555")).status_code, 201)
        response = self.register(onboarding_payload("b", admin_document="555"))
        self.assertEqual(response.status_code, 400)
        self.assertIn("admin_document", response.data["error"]["fields"])
        self.assertFalse(User.objects.filter(email="admin-b@example.test").exists())

    def test_weak_passwords_are_rejected_without_side_effects(self):
        # Corta, solo numérica, común y parecida al nombre del administrador.
        for index, weak in enumerate(("12345678", "1234567890", "qwertyuiop", "Administrador debil3")):
            with self.subTest(password=weak):
                payload = onboarding_payload(f"debil{index}", admin_password=weak)
                response = self.register(payload)
                self.assertEqual(response.status_code, 400, response.data)
                self.assertIn("admin_password", response.data["error"]["fields"])
        self.assertFalse(User.objects.filter(email__startswith="admin-debil").exists())
        self.assertFalse(Condominium.objects.filter(name__startswith="Condominio debil").exists())

    def test_internal_user_creation_applies_password_validators(self):
        admin = User.objects.create_superuser(email="root@example.test", password=PASSWORD)
        client = APIClient()
        client.force_authenticate(admin)
        response = client.post(
            "/api/v1/roles/users/",
            {"email": "guardia@example.test", "first_name": "Ana", "last_name": "Guardia",
             "role_slug": "seguridad", "password": "1234567890"},
            format="json",
        )
        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("password", response.data["error"]["fields"])
        self.assertFalse(User.objects.filter(email="guardia@example.test").exists())

    def test_existing_account_with_legacy_weak_password_can_still_log_in(self):
        role = Role.objects.get(slug="residente")
        user = User.objects.create_user(email="legacy@example.test", password="x", role=role)
        user.set_password("12345678")  # cuenta creada antes de aplicar validadores
        user.save()
        response = APIClient().post(
            "/api/v1/auth/login/",
            {"email": "legacy@example.test", "password": "12345678", "client": "mobile"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)


class AnonymousRequestsHaveNoTenantTests(TestCase):
    """Punto 4: ninguna petición sin sesión recibe un condominio por defecto."""

    def setUp(self):
        TenantContext.clear()
        self.condo = Condominium.objects.create(name="Privado", slug="privado", email="privado@example.test",
                                                legal_name="Razón Social S.A.", rules_summary="Reglamento interno")

    def anonymous_request(self, **meta):
        request = RequestFactory().get("/api/v1/saas/plans/", **meta)
        request.user = AnonymousUser()
        request.session = SessionStore()
        return request

    def test_resolver_returns_no_tenant_without_session(self):
        self.assertEqual(TenantResolver.resolve(self.anonymous_request()), (None, None, False))

    def test_resolver_ignores_tenant_header_and_session_for_anonymous(self):
        request = self.anonymous_request(HTTP_X_TENANT_ID=str(self.condo.id))
        request.session["active_tenant_id"] = self.condo.id
        self.assertEqual(TenantResolver.resolve(request), (None, None, False))

    def test_tenant_header_does_not_open_protected_endpoints(self):
        response = APIClient().get("/api/v1/units/", HTTP_X_TENANT_ID=str(self.condo.id))
        self.assertEqual(response.status_code, 401)

    def test_public_endpoints_work_and_expose_only_public_fields(self):
        client = APIClient()
        self.assertEqual(client.get("/api/v1/saas/plans/").status_code, 200)
        self.assertEqual(client.get("/api/v1/saas/payment-config/").status_code, 200)
        response = client.get("/api/v1/saas/condominiums/public/")
        self.assertEqual(response.status_code, 200)
        row = next(item for item in response.data if item["id"] == self.condo.id)
        self.assertEqual(set(row), {"id", "name", "slug", "address", "phone"})

    def test_anonymous_registration_is_not_attributed_to_first_condominium(self):
        from auditlog.models import AuditEvent

        response = APIClient().post(
            "/api/v1/auth/register/",
            {"email": "nuevo@example.test", "first_name": "Nuevo", "last_name": "Vecino",
             "password": PASSWORD, "password_confirm": PASSWORD},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        event = AuditEvent.objects.get(action_code="auth.register")
        self.assertIsNone(event.condominium_id)


class FacialRecognitionIsolationTests(TestCase):
    """Punto 5: la biometría nunca toca residentes de otro condominio."""

    def setUp(self):
        TenantContext.clear()
        self.guard_role = Role.objects.get(slug="seguridad")
        self.condo_a = Condominium.objects.create(name="Facial A", slug="facial-a")
        self.condo_b = Condominium.objects.create(name="Facial B", slug="facial-b")
        self.guard_a = self.member("guardia-a@example.test", self.condo_a)
        self.guard_b = self.member("guardia-b@example.test", self.condo_b)
        self.resident_a, self.ref_a = self.enrolled_resident("Ana", self.condo_a)
        self.resident_b, self.ref_b = self.enrolled_resident("Beto", self.condo_b)
        FaceVerification.objects.create(condominium=self.condo_b, captured_image="", matched_resident=self.resident_b,
                                        model_name="m", model_version="1", result="MATCH")

    def member(self, email, condo):
        user = User.objects.create_user(email=email, password=PASSWORD, role=self.guard_role, is_approved=True)
        TenantMembership.objects.create(user=user, condominium=condo, role=self.guard_role, is_default=True)
        return user

    @staticmethod
    def enrolled_resident(name, condo):
        resident = Resident.objects.create(person=Person.objects.create(first_name=name, last_name="Facial"),
                                           condominium=condo)
        reference = BiometricReference.objects.create(resident=resident, embedding=b"\x00" * 8, embedding_dim=2,
                                                      model_name="m", model_version="1")
        return resident, reference

    def client_for(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def test_reference_list_and_history_only_show_own_condominium(self):
        client = self.client_for(self.guard_a)
        listed = client.get("/api/v1/security/cu17/biometrics/")
        ids = {row["id"] for row in listed.data.get("results", listed.data)}
        self.assertEqual(ids, {self.ref_a.id})
        self.assertEqual(client.get(f"/api/v1/security/cu17/biometrics/{self.ref_b.id}/").status_code, 404)
        history = client.get(f"/api/v1/security/cu17/biometrics/resident/{self.resident_b.id}/history/")
        self.assertEqual(history.data, [])

    def test_cannot_enroll_or_delete_foreign_resident(self):
        client = self.client_for(self.guard_a)
        response = client.post("/api/v1/security/cu17/biometrics/enroll/",
                               {"resident_id": self.resident_b.id, "reference_image": "data:image/png;base64,AA=="},
                               format="json")
        # 400 (el serializer no encuentra al residente dentro del tenant) o 404:
        # en ambos casos se rechaza sin revelar que el residente existe en otro condominio.
        self.assertIn(response.status_code, (400, 404))
        self.assertFalse(BiometricReference.objects.filter(resident=self.resident_b).exclude(pk=self.ref_b.pk).exists())
        self.assertEqual(client.delete(f"/api/v1/security/cu17/biometrics/{self.ref_b.id}/").status_code, 404)
        self.assertTrue(BiometricReference.objects.filter(pk=self.ref_b.pk, is_active=True).exists())

    def test_match_compares_only_against_own_condominium(self):
        captured = {}

        def fake_match(**kwargs):
            captured["refs"] = kwargs["active_references"]
            return {"matched_resident": None, "biometric_reference": None, "similarity_score": 0.1,
                    "threshold": 0.5, "result": "NO_MATCH", "model_name": "m", "model_version": "1"}

        with patch("paquetes.paquete2_seguridad_accesos.cu17_verificacion_facial.views.match_face_against_references",
                   side_effect=fake_match):
            response = self.client_for(self.guard_a).post(
                "/api/v1/security/cu17/face-verification/match/", {"captured_image": "data:image/png;base64,AA=="},
                format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual([ref.id for ref in captured["refs"]], [self.ref_a.id])
        self.assertEqual(FaceVerification.objects.get(pk=response.data["verification_id"]).condominium, self.condo_a)

    def test_match_against_foreign_target_resident_is_rejected(self):
        response = self.client_for(self.guard_a).post(
            "/api/v1/security/cu17/face-verification/match/",
            {"captured_image": "data:image/png;base64,AA==", "target_resident_id": self.resident_b.id},
            format="json")
        self.assertEqual(response.status_code, 404)

    def test_confirm_with_foreign_resident_or_reference_is_rejected(self):
        client = self.client_for(self.guard_a)
        base = {"captured_image": "data:image/png;base64,AA==", "result": "MATCH", "human_confirmed": True}
        resident = client.post("/api/v1/security/cu17/face-verification/confirm/",
                               {**base, "matched_resident_id": self.resident_b.id}, format="json")
        reference = client.post("/api/v1/security/cu17/face-verification/confirm/",
                                {**base, "biometric_reference_id": self.ref_b.id}, format="json")
        self.assertEqual(resident.status_code, 400)
        self.assertEqual(reference.status_code, 400)
        self.assertFalse(FaceVerification.objects.filter(condominium=self.condo_a).exists())

    def test_verification_history_is_scoped(self):
        listed = self.client_for(self.guard_a).get("/api/v1/security/cu17/face-verification/")
        self.assertEqual(listed.data.get("results", listed.data), [])
        listed_b = self.client_for(self.guard_b).get("/api/v1/security/cu17/face-verification/")
        self.assertEqual(len(listed_b.data.get("results", listed_b.data)), 1)

    def test_requests_without_tenant_context_are_rejected(self):
        superuser = User.objects.create_superuser(email="global@example.test", password=PASSWORD)
        client = self.client_for(superuser)
        self.assertEqual(client.get("/api/v1/security/cu17/biometrics/").status_code, 403)
        self.assertEqual(client.post("/api/v1/security/cu17/face-verification/match/",
                                     {"captured_image": "data:image/png;base64,AA=="}, format="json").status_code, 403)
        # Con condominio explícito, el administrador de plataforma opera solo en ese tenant.
        scoped = client.get("/api/v1/security/cu17/biometrics/", HTTP_X_TENANT_ID=str(self.condo_b.id))
        self.assertEqual({row["id"] for row in scoped.data.get("results", scoped.data)}, {self.ref_b.id})


class CookieOriginCsrfTests(TestCase):
    """Punto 8: la sesión por cookie rechaza peticiones con Origin ajeno."""

    def setUp(self):
        TenantContext.clear()
        role = Role.objects.get(slug="administrador")
        self.condo = Condominium.objects.create(name="Origen", slug="origen")
        self.admin = User.objects.create_user(email="origen@example.test", password=PASSWORD, role=role, is_approved=True)
        TenantMembership.objects.create(user=self.admin, condominium=self.condo, role=role, is_default=True)
        self.client = APIClient()
        login = self.client.post("/api/v1/auth/login/", {"email": self.admin.email, "password": PASSWORD,
                                                        "client": "web"}, format="json")
        self.assertEqual(login.status_code, 200)

    def patch(self, **meta):
        return self.client.patch("/api/v1/saas/my-condominium/", {"phone": "777"}, format="json", **meta)

    def test_foreign_origin_with_cookie_is_rejected(self):
        response = self.patch(HTTP_ORIGIN="https://sitio-malicioso.example")
        self.assertEqual(response.status_code, 403)
        self.condo.refresh_from_db()
        self.assertEqual(self.condo.phone, "")

    def test_null_origin_is_rejected(self):
        self.assertEqual(self.patch(HTTP_ORIGIN="null").status_code, 403)

    def test_allowed_frontend_origin_and_same_origin_work(self):
        from django.conf import settings as dj_settings

        self.assertEqual(self.patch(HTTP_ORIGIN=dj_settings.CORS_ALLOWED_ORIGINS[0]).status_code, 200)
        self.assertEqual(self.patch(HTTP_ORIGIN="http://testserver").status_code, 200)

    def test_safe_methods_and_bearer_clients_are_not_affected(self):
        self.assertEqual(self.client.get("/api/v1/auth/me/", HTTP_ORIGIN="https://otro.example").status_code, 200)
        mobile = APIClient()
        tokens = mobile.post("/api/v1/auth/login/", {"email": self.admin.email, "password": PASSWORD,
                                                     "client": "mobile"}, format="json").data["tokens"]
        mobile.credentials(HTTP_AUTHORIZATION="Bearer " + tokens["access"])
        response = mobile.patch("/api/v1/saas/my-condominium/", {"phone": "888"}, format="json",
                                HTTP_ORIGIN="https://otro.example")
        self.assertEqual(response.status_code, 200)


class ProductionAndNeonSettingsTests(TestCase):
    """Puntos 8 y 10: configuración de producción y Neon (procesos aislados, sin conexión)."""

    SECRET = "s" * 30 + "-produccion-segura-0123456789abcdef"
    NEON_POOLED = "postgresql://u:p@ep-demo-123-pooler.us-east-2.aws.neon.tech/taji?sslmode=require"
    NEON_DIRECT = "postgresql://u:p@ep-demo-123.us-east-2.aws.neon.tech/taji?sslmode=require"

    def run_settings(self, **environ):
        import json
        import os
        import subprocess
        import sys

        env = {**os.environ, "DJANGO_SETTINGS_MODULE": "config.settings_production",
               "DJANGO_SECRET_KEY": self.SECRET, "ALLOWED_HOSTS": "taji.example.com",
               "FRONTEND_URLS": "https://taji.example.com", "COOKIE_SECURE": "True",
               "SECURE_SSL_REDIRECT": "True", "COOKIE_SAMESITE": "Lax", "DATABASE_URL": self.NEON_POOLED,
               "DIRECT_DATABASE_URL": "", "DATABASE_URL_DIRECT": "", "PYTHONIOENCODING": "utf-8"}
        env.pop("TAJI_TEST_SETTINGS", None)
        env.update(environ)
        code = (
            "import json, django; django.setup(); from django.conf import settings as s;"
            "print(json.dumps({'aliases': sorted(s.DATABASES), 'cursors': s.DATABASES['default'].get('DISABLE_SERVER_SIDE_CURSORS'),"
            "'ssl': s.DATABASES['default']['OPTIONS'].get('sslmode'), 'secure': s.AUTH_COOKIE_SECURE,"
            "'session_secure': s.SESSION_COOKIE_SECURE, 'csrf_secure': s.CSRF_COOKIE_SECURE, 'redirect': s.SECURE_SSL_REDIRECT,"
            "'hsts': s.SECURE_HSTS_SECONDS, 'cors': s.CORS_ALLOWED_ORIGINS, 'regex': s.CORS_ALLOWED_ORIGIN_REGEXES,"
            "'csrf': s.CSRF_TRUSTED_ORIGINS, 'debug': s.DEBUG, 'direct_mirror': s.DATABASES.get('direct', {}).get('TEST', {}).get('MIRROR')}))"
        )
        result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True,
                                encoding="utf-8", cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        if result.returncode == 0:
            return json.loads(result.stdout.strip().splitlines()[-1]), ""
        return None, result.stderr

    def test_neon_pooled_app_with_direct_migrations(self):
        values, error = self.run_settings(DIRECT_DATABASE_URL=self.NEON_DIRECT)
        self.assertIsNotNone(values, error)
        self.assertEqual(values["aliases"], ["default", "direct"])
        self.assertTrue(values["cursors"])
        self.assertEqual(values["ssl"], "require")
        self.assertEqual(values["direct_mirror"], "default")
        self.assertFalse(values["debug"])

    def test_secure_cookies_https_and_strict_origins(self):
        values, error = self.run_settings()
        self.assertIsNotNone(values, error)
        self.assertTrue(values["secure"] and values["session_secure"] and values["csrf_secure"])
        self.assertTrue(values["redirect"])
        self.assertGreater(values["hsts"], 0)
        self.assertEqual(values["cors"], ["https://taji.example.com"])
        self.assertEqual(values["csrf"], ["https://taji.example.com"])
        self.assertEqual(values["regex"], [])

    def test_remote_database_without_ssl_is_rejected(self):
        _, error = self.run_settings(DATABASE_URL="postgresql://u:p@ep-demo.neon.tech/taji")
        self.assertIn("no exige SSL", error)

    def test_http_frontend_origin_is_rejected(self):
        _, error = self.run_settings(FRONTEND_URLS="https://taji.example.com,http://localhost:4200")
        self.assertIn("solo admite orígenes HTTPS", error)

    def test_samesite_none_is_rejected(self):
        _, error = self.run_settings(COOKIE_SAMESITE="None")
        self.assertIn("COOKIE_SAMESITE", error)

    def test_missing_frontend_urls_is_rejected(self):
        _, error = self.run_settings(FRONTEND_URLS="")
        self.assertIn("FRONTEND_URLS", error)

    def test_pooler_without_direct_connection_warns(self):
        from django.test import override_settings

        from config import checks

        with override_settings(DATABASES={"default": {"DISABLE_SERVER_SIDE_CURSORS": True}}):
            self.assertEqual([w.id for w in checks.migrations_use_direct_connection()], ["taji.W002"])
        with override_settings(DATABASES={"default": {"DISABLE_SERVER_SIDE_CURSORS": True}, "direct": {}}):
            self.assertEqual(checks.migrations_use_direct_connection(), [])


class CorsTenantHeaderTests(TestCase):
    """Angular envía X-Tenant-ID (dashboard CU30): el preflight CORS debe aceptarlo."""

    def test_preflight_allows_tenant_header_from_frontend(self):
        from django.conf import settings as dj_settings

        origin = dj_settings.CORS_ALLOWED_ORIGINS[0]
        response = APIClient().options(
            "/api/v1/paquete5/cu30/dashboard/",
            HTTP_ORIGIN=origin,
            HTTP_ACCESS_CONTROL_REQUEST_METHOD="GET",
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS="x-tenant-id",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["access-control-allow-origin"], origin)
        self.assertIn("x-tenant-id", response["access-control-allow-headers"].lower())

    def test_preflight_from_unknown_origin_gets_no_cors_grant(self):
        response = APIClient().options(
            "/api/v1/paquete5/cu30/dashboard/",
            HTTP_ORIGIN="https://malicioso.example",
            HTTP_ACCESS_CONTROL_REQUEST_METHOD="GET",
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS="x-tenant-id",
        )
        self.assertNotIn("access-control-allow-origin", response)
