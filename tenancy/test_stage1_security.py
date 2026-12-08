"""
Etapa 1 de estabilización: aislamiento entre dos condominios y seguridad SaaS.

Cada prueba crea dos tenants independientes (A y B), cada uno con su
administrador, y verifica que ninguna operación de A alcance datos de B.
"""

import os
from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured
from django.db.utils import OperationalError
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import Person, Role, User
from auditlog.models import AuditEvent
from condominiums.models import Condominium
from tenancy.context import TenantContext
from tenancy.models import SaaSPayment, SubscriptionPlan, TenantMembership, TenantSubscription

PASSWORD = "Clave-Segura-2026!"


class TwoTenantsMixin:
    """Dos condominios con su administrador y un residente en A."""

    def setUp(self):
        TenantContext.clear()
        self.admin_role = Role.objects.get(slug="administrador")
        self.resident_role = Role.objects.get(slug="residente")
        self.condo_a = Condominium.objects.create(name="Condominio A", slug="condo-a")
        self.condo_b = Condominium.objects.create(name="Condominio B", slug="condo-b")
        self.admin_a = self.make_user("admin-a@example.test", self.admin_role, self.condo_a)
        self.admin_b = self.make_user("admin-b@example.test", self.admin_role, self.condo_b)
        self.resident_a = self.make_user("residente-a@example.test", self.resident_role, self.condo_a)
        self.superuser = User.objects.create_superuser(
            email="plataforma@example.test", password=PASSWORD, role=self.admin_role,
        )

    @staticmethod
    def make_user(email, role, condo):
        person = Person.objects.create(first_name=email.split("@")[0], last_name="Prueba")
        user = User.objects.create_user(email=email, password=PASSWORD, person=person, role=role, is_approved=True)
        TenantMembership.objects.create(user=user, condominium=condo, role=role, is_default=True)
        return user

    @staticmethod
    def client_for(user):
        client = APIClient()
        client.force_authenticate(user=user)
        return client


class CondominiumDataIsolationTests(TwoTenantsMixin, TestCase):
    """C1: CU03 solo expone y modifica el condominio activo."""

    def test_admin_lists_only_own_condominium(self):
        response = self.client_for(self.admin_a).get("/api/v1/condominiums/")
        self.assertEqual(response.status_code, 200)
        rows = response.data.get("results", response.data)
        self.assertEqual([row["id"] for row in rows], [self.condo_a.id])

    def test_admin_cannot_read_or_modify_other_condominium(self):
        client = self.client_for(self.admin_a)
        self.assertEqual(client.get(f"/api/v1/condominiums/{self.condo_b.id}/").status_code, 404)
        response = client.patch(f"/api/v1/condominiums/{self.condo_b.id}/", {"name": "Hackeado"}, format="json")
        self.assertEqual(response.status_code, 404)
        self.condo_b.refresh_from_db()
        self.assertEqual(self.condo_b.name, "Condominio B")

    def test_current_returns_active_tenant_not_first_condominium(self):
        response_a = self.client_for(self.admin_a).get("/api/v1/condominiums/current/")
        response_b = self.client_for(self.admin_b).get("/api/v1/condominiums/current/")
        self.assertEqual(response_a.data["id"], self.condo_a.id)
        self.assertEqual(response_b.data["id"], self.condo_b.id)

    def test_admin_updates_own_condominium(self):
        client = self.client_for(self.admin_a)
        response = client.patch("/api/v1/condominiums/current/", {"phone": "+591 70000000"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.condo_a.refresh_from_db()
        self.assertEqual(self.condo_a.phone, "+591 70000000")
        self.condo_b.refresh_from_db()
        self.assertEqual(self.condo_b.phone, "")

    def test_resident_without_manage_settings_cannot_modify(self):
        client = self.client_for(self.resident_a)
        self.assertEqual(client.get("/api/v1/condominiums/current/").status_code, 200)
        response = client.patch("/api/v1/condominiums/current/", {"name": "Cambio"}, format="json")
        self.assertEqual(response.status_code, 403)
        self.condo_a.refresh_from_db()
        self.assertEqual(self.condo_a.name, "Condominio A")

    def test_tenant_admin_cannot_create_or_delete_condominiums(self):
        client = self.client_for(self.admin_a)
        self.assertEqual(client.post("/api/v1/condominiums/", {"name": "Nuevo"}, format="json").status_code, 403)
        self.assertEqual(client.delete(f"/api/v1/condominiums/{self.condo_a.id}/").status_code, 403)
        self.assertTrue(Condominium.objects.filter(pk=self.condo_a.pk).exists())

    def test_platform_admin_keeps_global_view(self):
        response = self.client_for(self.superuser).get("/api/v1/condominiums/")
        ids = {row["id"] for row in response.data.get("results", response.data)}
        self.assertTrue({self.condo_a.id, self.condo_b.id} <= ids)


class AuditLogIsolationTests(TwoTenantsMixin, TestCase):
    """C2: la bitácora de un condominio no muestra eventos de otro."""

    def setUp(self):
        super().setUp()
        AuditEvent.objects.create(condominium=self.condo_a, action_code="test.a", resource_type="X")
        AuditEvent.objects.create(condominium=self.condo_b, action_code="test.b", resource_type="X")
        AuditEvent.objects.create(action_code="test.global", resource_type="X")

    def codes(self, user, url="/api/v1/audit/"):
        response = self.client_for(user).get(url)
        self.assertEqual(response.status_code, 200)
        return {row["action_code"] for row in response.data["results"]}

    def test_each_admin_sees_only_own_tenant_events(self):
        self.assertEqual(self.codes(self.admin_a), {"test.a"})
        self.assertEqual(self.codes(self.admin_b), {"test.b"})

    def test_cu16_package_route_is_scoped_too(self):
        self.assertEqual(self.codes(self.admin_a, "/api/v1/audit/?category=test"), {"test.a"})

    def test_platform_admin_in_global_mode_sees_everything(self):
        self.assertTrue({"test.a", "test.b", "test.global"} <= self.codes(self.superuser))

    def test_anonymous_login_event_is_attributed_to_the_users_condominium(self):
        """El login es anónimo: no debe atribuirse al primer condominio de la base."""
        response = APIClient().post(
            "/api/v1/auth/login/",
            {"email": self.admin_b.email, "password": PASSWORD, "client": "mobile"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        event = AuditEvent.objects.filter(action_code="auth.login.success", actor_user=self.admin_b).get()
        self.assertEqual(event.condominium_id, self.condo_b.id)
        self.assertNotIn("auth.login.success", self.codes(self.admin_a))
        self.assertIn("auth.login.success", self.codes(self.admin_b))


    def test_provisioning_event_belongs_to_new_condominium_not_session_tenant(self):
        """Dar de alta un condominio desde una sesión de A no deja el evento en la bitácora de A."""
        SubscriptionPlan.objects.get_or_create(code="profesional", defaults={"name": "Profesional", "price_bob": 350})
        response = self.client_for(self.admin_a).post(
            "/api/v1/saas/onboarding/register/",
            {
                "condominium_name": "Condominio C", "admin_name": "Admin C", "admin_document": "C-001",
                "admin_email": "admin-c@example.test", "admin_password": PASSWORD, "payment_method": "TRIAL",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        event = AuditEvent.objects.get(action_code="saas.tenant.provisioned")
        self.assertEqual(event.condominium_id, response.data["condominium"]["id"])
        self.assertNotIn("saas.tenant.provisioned", self.codes(self.admin_a))


class SubscriptionAuthorizationTests(TwoTenantsMixin, TestCase):
    """C3: nadie activa ni paga suscripciones de un condominio que no administra."""

    def setUp(self):
        super().setUp()
        self.plan = SubscriptionPlan.objects.create(code="pro", name="Pro", price_bob=350, max_units=120)

    def assert_b_untouched(self):
        self.assertFalse(SaaSPayment.objects.filter(condominium=self.condo_b).exists())
        self.assertFalse(TenantSubscription.objects.filter(condominium=self.condo_b).exists())

    def test_anonymous_cannot_confirm_sandbox_payment(self):
        response = APIClient().post(
            "/api/v1/saas/checkout/confirm-sandbox/", {"condominium_id": self.condo_b.id}, format="json"
        )
        self.assertEqual(response.status_code, 401)
        self.assert_b_untouched()

    def test_anonymous_cannot_create_intent_for_existing_condominium(self):
        response = APIClient().post(
            "/api/v1/saas/checkout/create-intent/",
            {"plan_id": self.plan.id, "condominium_id": self.condo_b.id},
            format="json",
        )
        self.assertEqual(response.status_code, 401)
        self.assert_b_untouched()

    def test_anonymous_price_preview_writes_nothing(self):
        response = APIClient().post("/api/v1/saas/checkout/create-intent/", {"plan_id": self.plan.id}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data["payment_id"])
        self.assertFalse(SaaSPayment.objects.exists())

    def test_admin_cannot_confirm_or_create_intent_for_other_condominium(self):
        client = self.client_for(self.admin_a)
        confirm = client.post(
            "/api/v1/saas/checkout/confirm-sandbox/", {"condominium_id": self.condo_b.id}, format="json"
        )
        intent = client.post(
            "/api/v1/saas/checkout/create-intent/",
            {"plan_id": self.plan.id, "condominium_id": self.condo_b.id},
            format="json",
        )
        self.assertEqual(confirm.status_code, 403)
        self.assertEqual(intent.status_code, 403)
        self.assert_b_untouched()

    def test_admin_cannot_confirm_payment_belonging_to_other_condominium(self):
        intent = self.client_for(self.admin_b).post(
            "/api/v1/saas/checkout/create-intent/", {"plan_id": self.plan.id}, format="json"
        )
        self.assertEqual(intent.status_code, 200)
        response = self.client_for(self.admin_a).post(
            "/api/v1/saas/checkout/confirm-sandbox/", {"payment_id": intent.data["payment_id"]}, format="json"
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(SaaSPayment.objects.get(pk=intent.data["payment_id"]).status, "PENDIENTE")
        self.assertFalse(TenantSubscription.objects.filter(condominium=self.condo_b).exists())

    def test_resident_cannot_activate_own_condominium_plan(self):
        response = self.client_for(self.resident_a).post(
            "/api/v1/saas/checkout/confirm-sandbox/", {"plan_id": self.plan.id}, format="json"
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(TenantSubscription.objects.filter(condominium=self.condo_a).exists())

    def test_admin_sandbox_checkout_for_own_condominium_activates_plan(self):
        client = self.client_for(self.admin_a)
        intent = client.post("/api/v1/saas/checkout/create-intent/", {"plan_id": self.plan.id}, format="json")
        self.assertEqual(intent.status_code, 200)
        self.assertEqual(TenantSubscription.objects.filter(condominium=self.condo_a).count(), 0)
        confirm = client.post(
            "/api/v1/saas/checkout/confirm-sandbox/", {"payment_id": intent.data["payment_id"]}, format="json"
        )
        self.assertEqual(confirm.status_code, 200, confirm.data)
        self.assertEqual(confirm.data["status"], "APROBADO")
        self.assertEqual(TenantSubscription.objects.get(condominium=self.condo_a).status, "ACTIVE")
        self.assert_b_untouched()

    def test_non_sandbox_payment_cannot_be_confirmed_as_sandbox(self):
        payment = SaaSPayment.objects.create(
            condominium=self.condo_a, plan=self.plan, amount=350, status="PENDIENTE",
            payment_intent_id="pi_real_123", idempotency_key="real-intent",
        )
        response = self.client_for(self.admin_a).post(
            "/api/v1/saas/checkout/confirm-sandbox/", {"payment_id": payment.id}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        payment.refresh_from_db()
        self.assertEqual(payment.status, "PENDIENTE")

    @override_settings(STRIPE_SECRET_KEY="sk_test_configurada")
    def test_sandbox_confirmation_is_disabled_with_real_stripe_key(self):
        response = self.client_for(self.admin_a).post(
            "/api/v1/saas/checkout/confirm-sandbox/", {"plan_id": self.plan.id}, format="json"
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(TenantSubscription.objects.filter(condominium=self.condo_a).exists())


class PostgresOnlyConfigurationTests(TestCase):
    """C5: PostgreSQL explícito, sin cambio silencioso a SQLite."""

    def config(self, **environ):
        from config.settings import postgres_database_config

        with patch.dict(os.environ, environ, clear=False):
            if "DATABASE_URL" not in environ:
                os.environ.pop("DATABASE_URL", None)
            return postgres_database_config()

    def test_missing_database_url_raises_clear_error(self):
        saved = os.environ.get("DATABASE_URL")
        try:
            with self.assertRaisesMessage(ImproperlyConfigured, "DATABASE_URL no está definida"):
                self.config()
        finally:
            if saved is not None:
                os.environ["DATABASE_URL"] = saved

    def test_non_postgres_url_is_rejected(self):
        with self.assertRaisesMessage(ImproperlyConfigured, "solo admite PostgreSQL"):
            self.config(DATABASE_URL="sqlite:///db.sqlite3")

    def test_postgres_url_keeps_ssl_and_sets_timeouts(self):
        config = self.config(
            DATABASE_URL="postgresql://u:p@ep-demo.neon.tech:5432/taji?sslmode=require",
            DB_CONNECT_TIMEOUT="7",
        )
        self.assertEqual(config["ENGINE"], "django.db.backends.postgresql")
        self.assertEqual(config["HOST"], "ep-demo.neon.tech")
        self.assertEqual(config["OPTIONS"]["sslmode"], "require")
        self.assertEqual(config["OPTIONS"]["connect_timeout"], 7)
        self.assertTrue(config["CONN_HEALTH_CHECKS"])

    def test_settings_module_has_no_sqlite_fallback(self):
        from pathlib import Path

        source = (Path(__file__).resolve().parents[1] / "config" / "settings.py").read_text(encoding="utf-8")
        self.assertNotIn("_is_postgres_listening", source)
        self.assertNotIn('BASE_DIR / "db.sqlite3"', source)

    def test_unreachable_postgres_reports_explicit_check_error(self):
        from config import checks

        class DownConnection:
            vendor = "postgresql"
            settings_dict = {"HOST": "db.invalid", "PORT": 5432, "NAME": "taji"}

            def ensure_connection(self):
                raise OperationalError("connection refused")

        with patch.object(checks, "connections", {"default": DownConnection()}):
            errors = checks.postgresql_available(databases=["default"])
        self.assertEqual([error.id for error in errors], ["taji.E001"])
        self.assertIn("db.invalid:5432", errors[0].msg)
