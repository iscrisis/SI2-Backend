"""Pruebas del CU42 — Gestionar infracciones y descargos."""

import shutil
import tempfile
from datetime import timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Person, Role, User
from auditlog.models import AuditEvent
from condominiums.models import Condominium, Resident, ResidentUnit, Sector, Unit
from notifications.models import Notification
from security.models import DemoVehicle
from tenancy.context import TenantContext
from tenancy.models import TenantMembership

from .models import CaseEvidence, InfractionCase

BASE = "/api/v1/paquete9/cu42/"
PASSWORD = "Clave-Segura-2026!"
MEDIA = tempfile.mkdtemp(prefix="cu42-tests-")


def pdf(name="evidencia.pdf", content=b"%PDF-1.4 prueba"):
    return SimpleUploadedFile(name, content, content_type="application/pdf")


class World:
    def __init__(self, slug):
        self.condo = Condominium.objects.create(name=f"Condominio {slug}", slug=slug, rules_summary="Art. 12: ruidos molestos.")
        sector = Sector.objects.create(condominium=self.condo, code=f"S-{slug}", name="Torre")
        self.unit = Unit.objects.create(sector=sector, code=f"A-{slug}")
        self.unit2 = Unit.objects.create(sector=sector, code=f"B-{slug}")
        self.admin = self.user(f"admin-{slug}@example.test", "administrador")
        self.guard = self.user(f"guardia-{slug}@example.test", "seguridad")
        self.guard2 = self.user(f"guardia2-{slug}@example.test", "seguridad")
        self.res_user = self.user(f"res-{slug}@example.test", "residente")
        self.resident = Resident.objects.create(condominium=self.condo, person=self.res_user.person)
        ResidentUnit.objects.create(resident=self.resident, unit=self.unit, relation_type="OWNER")
        self.other_user = self.user(f"res2-{slug}@example.test", "residente")
        self.other_resident = Resident.objects.create(condominium=self.condo, person=self.other_user.person)
        ResidentUnit.objects.create(resident=self.other_resident, unit=self.unit2, relation_type="TENANT")
        self.board = self.user(f"dir-{slug}@example.test", "directiva")
        self.vehicle = DemoVehicle.objects.create(condominium=self.condo, plate=f"V{slug[-1].upper()}100", unit=self.unit,
                                                  resident=self.resident)

    def user(self, email, role_slug):
        role = Role.objects.get(slug=role_slug)
        person = Person.objects.create(first_name=email.split("@")[0], last_name="Prueba")
        user = User.objects.create_user(email=email, password=PASSWORD, person=person, role=role, is_approved=True)
        TenantMembership.objects.create(user=user, condominium=self.condo, role=role, is_default=True)
        return user


@override_settings(MEDIA_ROOT=MEDIA)
class Cu42Base(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        TenantContext.clear()
        self.a = World("cu42-a")
        self.b = World("cu42-b")

    def api(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def report(self, user=None, files=None, expect=201, **extra):
        body = {"occurred_at": (timezone.now() - timedelta(hours=2)).isoformat(), "reason": "Ruidos molestos",
                "description": "Música a alto volumen después de las 23:00.", "unit_id": self.a.unit.pk,
                "resident_id": self.a.resident.pk, **extra}
        if files is not None:
            body["files"] = files
        response = self.api(user or self.a.guard).post(BASE + "cases/", body, format="multipart")
        self.assertEqual(response.status_code, expect, getattr(response, "data", response))
        return response.data

    def post(self, user, case, action, body=None, fmt="json"):
        return self.api(user).post(f"{BASE}cases/{case['id']}/{action}/", body or {}, format=fmt)

    def to_notified(self, deadline=None):
        case = self.report(files=[pdf()])
        self.assertEqual(self.post(self.a.admin, case, "verify", {"rule_reference": "Art. 12 · Ruidos"}).status_code, 200)
        body = {"defense_deadline": deadline.isoformat()} if deadline else {}
        response = self.post(self.a.admin, case, "notify", body)
        self.assertEqual(response.status_code, 200, response.data)
        return response.data


class ReportTests(Cu42Base):
    def test_security_reports_with_evidence_and_vehicle(self):
        case = self.report(files=[pdf(), pdf("foto.jpg", b"\xff\xd8jpeg")], vehicle_id=self.a.vehicle.pk)
        self.assertEqual(case["status"], "REPORTED")
        self.assertEqual(case["vehicle"]["plate"], self.a.vehicle.plate)
        self.assertEqual(len(case["evidences"]), 2)
        self.assertEqual(len(case["evidences"][0]["sha256"]), 64)
        self.assertEqual(case["timeline"][0]["action"], "CU42_REPORTED")
        self.assertIn("add_evidence", case["allowed_actions"])
        self.assertNotIn("verify", case["allowed_actions"])
        download = self.api(self.a.guard).get(f"{BASE}cases/{case['id']}/evidence/{case['evidences'][0]['id']}/download/")
        self.assertEqual(download.status_code, 200)
        self.assertEqual(b"".join(download.streaming_content), b"%PDF-1.4 prueba")

    def test_validates_relations_dates_and_files(self):
        self.report(unit_id=self.b.unit.pk, expect=400)
        self.report(resident_id=self.a.other_resident.pk, expect=400)  # no vinculado a la unidad
        self.report(vehicle_id=self.b.vehicle.pk, expect=400)
        self.report(occurred_at=(timezone.now() + timedelta(days=1)).isoformat(), expect=400)
        self.report(files=[SimpleUploadedFile("virus.exe", b"MZ")], expect=400)
        self.assertEqual(InfractionCase.objects.count(), 0)
        self.assertEqual(CaseEvidence.objects.count(), 0)

    def test_resident_and_board_cannot_report(self):
        self.report(user=self.a.res_user, expect=403)
        self.assertEqual(self.api(self.a.board).get(BASE + "cases/").status_code, 403)

    def test_list_search_filters_and_visibility(self):
        mine = self.report(reason="Ruidos molestos")
        other = self.report(user=self.a.guard2, reason="Mascota sin correa")
        guard = self.api(self.a.guard)
        self.assertEqual([c["id"] for c in guard.get(BASE + "cases/").data["results"]], [mine["id"]])
        admin = self.api(self.a.admin)
        data = admin.get(BASE + "cases/", {"search": "mascota"}).data
        self.assertEqual([c["id"] for c in data["results"]], [other["id"]])
        self.assertEqual(data["counts"]["REPORTED"], 2)
        self.assertEqual(len(admin.get(BASE + "cases/", {"status": "VERIFIED"}).data["results"]), 0)
        self.assertEqual(len(admin.get(BASE + "cases/", {"search": f"INF-{mine['id']:05d}"}).data["results"]), 1)
        # El residente no ve reportes aún no notificados.
        self.assertEqual(self.api(self.a.res_user).get(BASE + "cases/").data["results"], [])
        self.assertEqual(self.api(self.a.res_user).get(f"{BASE}cases/{mine['id']}/").status_code, 404)


class ReviewTests(Cu42Base):
    def test_request_info_then_complete_and_verify(self):
        case = self.report()
        response = self.post(self.a.admin, case, "request-info", {"message": "Adjunta fotografías del hecho."})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(Notification.objects.filter(user=self.a.guard, notification_type="INFRACTION_INFO_REQUEST").exists())
        self.assertEqual(self.post(self.a.admin, case, "verify", {"rule_reference": "Art. 12"}).status_code, 409)
        response = self.post(self.a.guard, case, "evidence", {"files": [pdf()]}, fmt="multipart")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["info_request"], "")
        response = self.post(self.a.admin, case, "verify", {"rule_reference": "Art. 12 · Ruidos", "notes": "Corroborado"})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["status"], "VERIFIED")
        self.assertEqual(response.data["rule_reference"], "Art. 12 · Ruidos")

    def test_verification_requires_resident_and_evidence_confirmation(self):
        case = self.report(resident_id="")
        self.assertEqual(self.post(self.a.admin, case, "verify", {"rule_reference": "Art. 12"}).status_code, 400)
        response = self.post(self.a.admin, case, "verify", {"rule_reference": "Art. 12", "resident_id": self.a.resident.pk})
        self.assertEqual(response.status_code, 400)
        self.assertIn("without_evidence", response.data["error"]["fields"])
        response = self.post(self.a.admin, case, "verify", {"rule_reference": "Art. 12", "resident_id": self.a.resident.pk,
                                                            "without_evidence": True})
        self.assertEqual(response.status_code, 200)

    def test_security_cannot_review_notify_or_resolve(self):
        case = self.report(files=[pdf()])
        for action, body in (("request-info", {"message": "Completa los datos."}), ("verify", {"rule_reference": "Art. 1"}),
                             ("archive", {"reason": "Sin fundamento suficiente."})):
            self.assertEqual(self.post(self.a.guard, case, action, body).status_code, 403, action)
        self.assertEqual(self.api(self.a.guard).patch(f"{BASE}cases/{case['id']}/", {"reason": "Ruido nocturno"},
                                                      format="json").status_code, 200)
        self.assertEqual(self.api(self.a.guard2).get(f"{BASE}cases/{case['id']}/").status_code, 404)

    def test_notify_reuses_notification_center_and_requires_verification(self):
        case = self.report(files=[pdf()])
        self.assertEqual(self.post(self.a.admin, case, "notify").status_code, 409)
        self.post(self.a.admin, case, "verify", {"rule_reference": "Art. 12"})
        past = (timezone.now() - timedelta(hours=1)).isoformat()
        self.assertEqual(self.post(self.a.admin, case, "notify", {"defense_deadline": past}).status_code, 400)
        response = self.post(self.a.admin, case, "notify", {"defense_deadline": (timezone.now() + timedelta(days=5)).isoformat()})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["status"], "NOTIFIED")
        notice = Notification.objects.get(user=self.a.res_user, notification_type="INFRACTION_NOTICE")
        self.assertEqual(notice.resource_type, "infraction_case")
        self.assertEqual(notice.resource_id, str(case["id"]))
        self.assertIn("Art. 12", notice.message)
        # No se puede editar ni adjuntar evidencia del reporte tras notificar.
        self.assertEqual(self.api(self.a.admin).patch(f"{BASE}cases/{case['id']}/", {"reason": "x" * 5}, format="json").status_code, 403)


class DefenseAndResolutionTests(Cu42Base):
    def test_resident_consults_and_submits_defense(self):
        case = self.to_notified(deadline=timezone.now() + timedelta(days=3))
        resident = self.api(self.a.res_user)
        listing = resident.get(BASE + "cases/").data["results"]
        self.assertEqual([c["id"] for c in listing], [case["id"]])
        detail = resident.get(f"{BASE}cases/{case['id']}/").data
        self.assertIn("defend", detail["allowed_actions"])
        self.assertEqual(detail["verification_notes"], "")
        self.assertTrue(all(e["action"] != "CU42_VERIFIED" for e in detail["timeline"]))
        response = self.post(self.a.res_user, case, "defenses",
                             {"statement": "La reunión terminó a las 22:30, adjunto constancia.", "files": [pdf("constancia.pdf")]},
                             fmt="multipart")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["status"], "IN_REVIEW")
        defense = response.data["defenses"][0]
        self.assertEqual(defense["author"]["id"], self.a.res_user.pk)
        self.assertIsNotNone(defense["submitted_at"])
        self.assertEqual([e["kind"] for e in response.data["evidences"]], ["REPORT", "DEFENSE"])
        self.assertTrue(Notification.objects.filter(user=self.a.admin, notification_type="INFRACTION_DEFENSE").exists())
        # Otro residente no ve ni presenta descargos en expedientes ajenos.
        self.assertEqual(self.api(self.a.other_user).get(f"{BASE}cases/{case['id']}/").status_code, 404)
        self.assertEqual(self.post(self.a.other_user, case, "defenses", {"statement": "No es mío, revisen bien."}).status_code, 404)

    def test_resolution_requires_authority_and_review_and_creates_no_fine(self):
        case = self.to_notified(deadline=timezone.now() + timedelta(days=3))
        body = {"outcome": "CONFIRMED", "resolution": "Se comprobó el ruido con el registro de portería y fotografías.",
                "measures": "Llamada de atención escrita."}
        self.assertEqual(self.post(self.a.admin, case, "resolve", body).status_code, 409)  # plazo abierto, sin descargo
        self.post(self.a.res_user, case, "defenses", {"statement": "Reconozco el hecho y pido disculpas."})
        self.assertEqual(self.post(self.a.guard, case, "resolve", body).status_code, 403)
        self.assertEqual(self.post(self.a.res_user, case, "resolve", body).status_code, 403)
        response = self.post(self.a.admin, case, "resolve", body)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["status"], "RESOLVED")
        self.assertEqual(response.data["outcome"], "CONFIRMED")
        self.assertEqual(response.data["decided_by"]["id"], self.a.admin.pk)
        self.assertTrue(Notification.objects.filter(user=self.a.res_user, notification_type="INFRACTION_RESOLVED").exists())
        self.assertFalse(any(k in response.data for k in ("amount", "fine", "multa")))

    def test_deadline_rules_and_review_without_defense(self):
        case = self.to_notified(deadline=timezone.now() + timedelta(days=1))
        self.assertEqual(self.post(self.a.admin, case, "start-review").status_code, 409)
        InfractionCase.objects.filter(pk=case["id"]).update(defense_deadline=timezone.now() - timedelta(minutes=1))
        late = self.post(self.a.res_user, case, "defenses", {"statement": "Presento tarde mi descargo."})
        self.assertEqual(late.status_code, 409)
        response = self.post(self.a.admin, case, "start-review")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["status"], "IN_REVIEW")
        resolve = self.post(self.a.admin, case, "resolve", {"outcome": "NOT_CONFIRMED",
                                                            "resolution": "La evidencia no permite identificar la unidad."})
        self.assertEqual(resolve.status_code, 200)

    def test_archive_and_finalized_cases_are_immutable(self):
        case = self.report(files=[pdf()])
        response = self.post(self.a.admin, case, "archive", {"reason": "Reporte duplicado del expediente anterior."})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["status"], "ARCHIVED")
        self.assertEqual(response.data["allowed_actions"], [])
        for action, body in (("verify", {"rule_reference": "Art. 12"}), ("archive", {"reason": "Otra vez archivado."}),
                             ("resolve", {"outcome": "CONFIRMED", "resolution": "x" * 25})):
            self.assertEqual(self.post(self.a.admin, case, action, body).status_code, 409, action)
        self.assertIn(self.post(self.a.admin, case, "evidence", {"files": [pdf()]}, fmt="multipart").status_code, (403, 409))
        self.assertEqual(self.api(self.a.admin).patch(f"{BASE}cases/{case['id']}/", {"reason": "Cambio"}, format="json").status_code, 403)

    def test_history_integrity_and_database_consistency(self):
        case = self.to_notified()
        self.post(self.a.res_user, case, "defenses", {"statement": "Descargo con explicación suficiente."})
        self.post(self.a.admin, case, "resolve", {"outcome": "NOT_CONFIRMED", "resolution": "El descargo justifica el hecho."})
        timeline = self.api(self.a.admin).get(f"{BASE}cases/{case['id']}/").data["timeline"]
        self.assertEqual([e["action"] for e in timeline], ["CU42_REPORTED", "CU42_EVIDENCE_ADDED", "CU42_VERIFIED",
                                                            "CU42_NOTIFIED", "CU42_DEFENSE_SUBMITTED", "CU42_RESOLVED"]
                         if any(e["action"] == "CU42_EVIDENCE_ADDED" for e in timeline) else
                         ["CU42_REPORTED", "CU42_VERIFIED", "CU42_NOTIFIED", "CU42_DEFENSE_SUBMITTED", "CU42_RESOLVED"])
        self.assertTrue(all(e["actor"] for e in timeline))
        self.assertEqual(timeline[-1]["from_status"], "IN_REVIEW")
        self.assertEqual(timeline[-1]["to_status"], "RESOLVED")
        event = AuditEvent.objects.filter(resource_type="infraction_case", resource_id=str(case["id"])).first()
        with self.assertRaises(Exception):
            event.description = "alterado"
            event.save()
        with self.assertRaises(IntegrityError), transaction.atomic():
            InfractionCase.objects.filter(pk=case["id"]).update(decided_at=None)

    def test_tenant_isolation(self):
        case = self.report(files=[pdf()])
        evidence = case["evidences"][0]["id"]
        other = self.api(self.b.admin)
        self.assertEqual(other.get(BASE + "cases/").data["results"], [])
        self.assertEqual(other.get(f"{BASE}cases/{case['id']}/").status_code, 404)
        self.assertEqual(other.get(f"{BASE}cases/{case['id']}/evidence/{evidence}/download/").status_code, 404)
        self.assertEqual(self.post(self.b.admin, case, "verify", {"rule_reference": "Art. 12"}).status_code, 404)
        self.assertEqual(self.post(self.b.admin, case, "archive", {"reason": "Intento desde otro condominio."}).status_code, 404)
        self.assertEqual(self.api(self.a.admin).get(BASE + "cases/", HTTP_X_TENANT_ID=str(self.b.condo.pk)).status_code, 403)
