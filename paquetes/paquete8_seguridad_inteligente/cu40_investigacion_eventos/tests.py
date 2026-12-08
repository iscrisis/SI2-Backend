"""Pruebas del CU40 — Investigación inteligente de eventos de seguridad."""

import uuid
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Person, Role, User
from auditlog.models import AuditEvent
from condominiums.models import Condominium, Resident, Sector, Staff, Unit
from incidents.models import Incident, IncidentCategory, PriorityLevel
from security.models import (
    AccessEvent,
    FaceVerification,
    SecurityShift,
    ShiftLogEntry,
    VisitAuthorization,
    VisitQrScan,
    VisualObservation,
    VisualSession,
)
from tenancy.context import TenantContext
from tenancy.models import TenantMembership

URL = "/api/v1/paquete8/cu40/investigations/"
OPTIONS_URL = URL + "options/"
PASSWORD = "Clave-Segura-2026!"


class TenantWorld:
    """Un condominio completo: admin, guardia, residente, visitante y unidad."""

    def __init__(self, name, slug):
        self.condo = Condominium.objects.create(name=name, slug=slug)
        self.sector = Sector.objects.create(condominium=self.condo, code=f"S-{slug}", name=f"Torre {slug}")
        self.unit = Unit.objects.create(sector=self.sector, code=f"U1-{slug}")
        self.other_unit = Unit.objects.create(sector=self.sector, code=f"U2-{slug}")
        self.admin = self.user(f"admin-{slug}@example.test", "administrador")
        self.guard_user = self.user(f"guardia-{slug}@example.test", "seguridad")
        self.guard = Staff.objects.create(condominium=self.condo, person=self.guard_user.person,
                                          employee_code=f"G-{slug}", staff_type=Staff.Type.SECURITY)
        self.resident_user = self.user(f"residente-{slug}@example.test", "residente")
        self.resident = Resident.objects.create(condominium=self.condo, person=self.resident_user.person)
        self.visitor = Person.objects.create(first_name="Visitante", last_name=slug, document_number=f"V-{slug}")

    def user(self, email, role_slug):
        role = Role.objects.get(slug=role_slug)
        person = Person.objects.create(first_name=email.split("@")[0], last_name="Prueba")
        user = User.objects.create_user(email=email, password=PASSWORD, person=person, role=role, is_approved=True)
        TenantMembership.objects.create(user=user, condominium=self.condo, role=role, is_default=True)
        return user

    def visit(self, *, starts=None, hours=4, unit=None):
        starts = starts or timezone.now() - timedelta(hours=1)
        return VisitAuthorization.objects.all_tenants().create(
            visitor_person=self.visitor, authorized_by_resident=self.resident, unit=unit or self.unit,
            valid_from=starts, valid_until=starts + timedelta(hours=hours), qr_expires_at=starts + timedelta(hours=hours),
            status=VisitAuthorization.Status.AUTHORIZED, created_at=starts,
        )

    def access(self, when, *, event_type=AccessEvent.Type.ENTRY, result=AccessEvent.Result.APPROVED,
               authorization=None, person=None, unit=None, document=""):
        return AccessEvent.objects.create(
            authorization=authorization, person=person, unit=unit if unit is not None else (authorization.unit if authorization else None),
            visitor_document_number=document, visitor_name="Visitante" if (authorization or document) else "",
            guard_staff=self.guard, event_type=event_type, validation_method=AccessEvent.Method.QR,
            validation_result=result, occurred_at=when,
        )

    def qr(self, when, *, result=VisitQrScan.Result.REJECTED, authorization=None, token="tok-1"):
        return VisitQrScan.objects.create(
            authorization=authorization, guard_staff=self.guard, scanned_by_user=self.guard_user, result=result,
            reason="EXPIRED" if result != VisitQrScan.Result.VALID else "OK", scanned_token_hash=token, occurred_at=when,
        )

    def incident(self, when, *, unit=None, code="INC"):
        incident = Incident.objects.create(
            condominium=self.condo, unit=unit or self.unit, title="Puerta forzada",
            public_code=f"{code}-{self.condo.slug}-{uuid.uuid4().hex[:6]}",
            category=IncidentCategory.objects.first(), priority=PriorityLevel.objects.first(),
            reporter_resident=self.resident,
        )
        Incident.objects.filter(pk=incident.pk).update(created_at=when)
        incident.refresh_from_db()
        return incident

    def face(self, when, *, result=FaceVerification.Result.NO_MATCH, resident=None):
        return FaceVerification.objects.create(
            condominium=self.condo, matched_resident=resident, guard_staff=self.guard, model_name="m",
            model_version="1", result=result, verified_at=when,
        )

    def shift_log(self, when):
        start = when - timedelta(hours=1)
        shift = SecurityShift.objects.create(condominium=self.condo, guard_staff=self.guard, scheduled_start=start,
                                             scheduled_end=start + timedelta(hours=8))
        return ShiftLogEntry.objects.create(shift=shift, entry_type=ShiftLogEntry.Type.ALERT,
                                            severity=ShiftLogEntry.Severity.HIGH, title="Ruido en portón",
                                            description="Se revisó el perímetro.", occurred_at=when)

    def camera(self, when):
        session = VisualSession.objects.create(condominium=self.condo, owner=self.admin, sector=self.sector,
                                               expires_at=when + timedelta(hours=1))
        return VisualObservation.objects.create(session=session, window=uuid.uuid4(), status="succeeded", mode="image",
                                                observed_from=when, observed_until=when + timedelta(seconds=30),
                                                description="Persona junto al portón")


class Cu40TestCase(TestCase):
    def setUp(self):
        TenantContext.clear()
        self.now = timezone.now()
        self.a = TenantWorld("Condominio A", "cu40-a")
        self.b = TenantWorld("Condominio B", "cu40-b")

    def client_for(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def investigate(self, user=None, **filters):
        response = self.client_for(user or self.a.admin).post(URL, filters, format="json")
        self.assertEqual(response.status_code, 200, getattr(response, "data", response))
        return response.data

    @staticmethod
    def rules(data):
        return [finding["rule"] for finding in data["findings"]]


class TimelineAndFilterTests(Cu40TestCase):
    def test_timeline_merges_every_source_in_chronological_order_with_traceability(self):
        visit = self.a.visit(starts=self.now - timedelta(hours=6))
        records = [
            self.a.access(self.now - timedelta(hours=5), authorization=visit),
            self.a.qr(self.now - timedelta(hours=4), result=VisitQrScan.Result.VALID, authorization=visit),
            self.a.incident(self.now - timedelta(hours=3)),
            self.a.shift_log(self.now - timedelta(hours=2)),
            self.a.face(self.now - timedelta(minutes=90), result=FaceVerification.Result.MATCH, resident=self.a.resident),
            self.a.camera(self.now - timedelta(minutes=30)),
        ]
        AuditEvent.objects.create(condominium=self.a.condo, action_code="staff.updated", resource_type="Staff",
                                  occurred_at=self.now - timedelta(minutes=10))
        data = self.investigate()
        sources = {event["source"] for event in data["events"]}
        self.assertEqual(sources, {"access", "visit", "qr", "incident", "shift_log", "face", "camera", "audit"})
        times = [event["occurred_at"] for event in data["events"]]
        self.assertEqual(times, sorted(times))
        for event in data["events"]:
            self.assertEqual(set(event), {"id", "source", "source_label", "category", "occurred_at", "title",
                                          "description", "result", "result_label", "person", "unit", "reference"})
            self.assertTrue(event["reference"]["model"] and event["reference"]["id"])
        access = next(event for event in data["events"] if event["source"] == "access")
        self.assertEqual(access["reference"], {"model": "security.AccessEvent", "id": str(records[0].pk), "public_code": ""})
        self.assertEqual(data["summary"]["total_events"], len(data["events"]))
        self.assertEqual(sum(row["count"] for row in data["summary"]["by_source"]), len(data["events"]))

    def test_person_unit_and_combined_filters(self):
        visit = self.a.visit(starts=self.now - timedelta(hours=6))
        self.a.access(self.now - timedelta(hours=5), authorization=visit)
        self.a.access(self.now - timedelta(hours=4), person=self.a.resident.person, unit=self.a.other_unit)
        self.a.incident(self.now - timedelta(hours=3), unit=self.a.other_unit)
        self.a.shift_log(self.now - timedelta(hours=2))

        by_person = self.investigate(person=self.a.visitor.pk)
        self.assertTrue(by_person["events"])
        self.assertTrue(all(event["person"] and event["person"]["id"] == self.a.visitor.pk for event in by_person["events"]))
        self.assertTrue(any("Novedades de seguridad" in note for note in by_person["summary"]["notes"]))

        by_unit = self.investigate(unit=self.a.other_unit.pk)
        self.assertEqual({event["source"] for event in by_unit["events"]}, {"access", "incident"})
        self.assertTrue(all(event["unit"]["id"] == self.a.other_unit.pk for event in by_unit["events"]))

        combined = self.investigate(person=self.a.resident.person.pk, unit=self.a.other_unit.pk)
        self.assertTrue(combined["events"])
        self.assertTrue(all(event["unit"]["id"] == self.a.other_unit.pk for event in combined["events"]))
        self.assertTrue(all(event["person"]["id"] == self.a.resident.person.pk for event in combined["events"]))

    def test_date_range_excludes_events_outside_it(self):
        old = self.a.access(self.now - timedelta(days=20), person=self.a.resident.person, unit=self.a.unit)
        recent = self.a.access(self.now - timedelta(hours=1), person=self.a.resident.person, unit=self.a.unit)
        default = self.investigate()
        ids = {event["reference"]["id"] for event in default["events"]}
        self.assertIn(str(recent.pk), ids)
        self.assertNotIn(str(old.pk), ids)
        day = timezone.localtime(old.occurred_at).date().isoformat()
        explicit = self.investigate(date_from=day, date_to=day)
        self.assertEqual([event["reference"]["id"] for event in explicit["events"]], [str(old.pk)])

    def test_no_results_produces_no_conclusions(self):
        data = self.investigate()
        self.assertEqual(data["summary"]["total_events"], 0)
        self.assertEqual(data["findings"], [])
        self.assertFalse(data["summary"]["has_sufficient_evidence"])
        self.assertIn("No se encontraron eventos", data["summary"]["text"])

    def test_options_only_list_people_and_units_of_the_active_condominium(self):
        self.a.visit()
        data = self.client_for(self.a.admin).get(OPTIONS_URL).data
        units = {unit["code"] for unit in data["units"]}
        people = {person["id"] for person in data["people"]}
        self.assertEqual(units, {self.a.unit.code, self.a.other_unit.code})
        self.assertIn(self.a.visitor.pk, people)
        self.assertIn(self.a.resident.person.pk, people)
        self.assertNotIn(self.b.resident.person.pk, people)
        self.assertNotIn(self.b.visitor.pk, people)


class DetectionRuleTests(Cu40TestCase):
    def test_repeated_qr_rejections_for_the_same_code(self):
        for minutes in (25, 15, 5):
            self.a.qr(self.now - timedelta(minutes=minutes), token="same-code")
        data = self.investigate()
        finding = next(f for f in data["findings"] if f["rule"] == "repeated_denials")
        self.assertEqual(finding["event_count"], 3)
        self.assertEqual(finding["level"], "medium")
        self.assertEqual(len(finding["evidence"]), 3)
        event_ids = {event["id"] for event in data["events"]}
        self.assertTrue({item["event_id"] for item in finding["evidence"]} <= event_ids)
        self.assertTrue(finding["requires_human_review"])

    def test_repeated_access_denials_for_the_same_document(self):
        for minutes in (50, 40, 35, 30, 28):
            self.a.access(self.now - timedelta(minutes=minutes), event_type=AccessEvent.Type.DENIED,
                          result=AccessEvent.Result.REJECTED, document="ab 123")
        finding = next(f for f in self.investigate()["findings"] if f["rule"] == "repeated_denials")
        self.assertEqual(finding["event_count"], 5)
        self.assertEqual(finding["level"], "high")

    def test_denials_below_threshold_or_unrelated_do_not_trigger(self):
        self.a.qr(self.now - timedelta(minutes=10), token="code-1")
        self.a.qr(self.now - timedelta(minutes=5), token="code-1")
        self.a.qr(self.now - timedelta(minutes=4), token="code-2")   # identificador distinto
        self.a.qr(self.now - timedelta(hours=3), token="code-1")     # fuera de la ventana de 30 min
        self.assertNotIn("repeated_denials", self.rules(self.investigate()))

    def test_repeated_face_failures_at_the_same_checkpoint(self):
        for minutes in (40, 20, 5):
            self.a.face(self.now - timedelta(minutes=minutes))
        finding = next(f for f in self.investigate()["findings"] if f["rule"] == "repeated_face_failures")
        self.assertEqual(finding["event_count"], 3)

    def test_two_face_failures_are_not_enough(self):
        self.a.face(self.now - timedelta(minutes=20))
        self.a.face(self.now - timedelta(minutes=5))
        self.a.face(self.now - timedelta(minutes=4), result=FaceVerification.Result.MATCH, resident=self.a.resident)
        self.assertNotIn("repeated_face_failures", self.rules(self.investigate()))

    def test_visitor_entry_without_exit(self):
        visit = self.a.visit(starts=self.now - timedelta(hours=30), hours=6)  # vigencia terminada
        self.a.access(self.now - timedelta(hours=26), authorization=visit)
        finding = next(f for f in self.investigate()["findings"] if f["rule"] == "entry_without_exit")
        self.assertEqual(finding["level"], "high")
        self.assertIn("vigencia", finding["explanation"])

    def test_exit_outside_the_queried_range_cancels_the_finding(self):
        visit = self.a.visit(starts=self.now - timedelta(days=3), hours=60)
        entry = self.a.access(self.now - timedelta(days=3) + timedelta(minutes=5), authorization=visit)
        self.a.access(self.now - timedelta(hours=2), event_type=AccessEvent.Type.EXIT, authorization=visit)
        day = timezone.localtime(entry.occurred_at).date().isoformat()
        data = self.investigate(date_from=day, date_to=day)
        self.assertEqual(len(data["events"]), 2)  # entrada + visita; la salida está fuera del rango
        self.assertNotIn("entry_without_exit", self.rules(data))

    def test_recent_entries_and_residents_have_insufficient_information(self):
        visit = self.a.visit(starts=self.now - timedelta(hours=3))
        self.a.access(self.now - timedelta(hours=2), authorization=visit)                    # muy reciente
        self.a.access(self.now - timedelta(hours=30), person=self.a.resident.person, unit=self.a.unit)  # residente
        self.assertNotIn("entry_without_exit", self.rules(self.investigate()))

    def test_denial_and_incident_in_the_same_unit_are_correlated(self):
        visit = self.a.visit(starts=self.now - timedelta(hours=8))
        self.a.access(self.now - timedelta(hours=6), event_type=AccessEvent.Type.DENIED,
                      result=AccessEvent.Result.REJECTED, authorization=visit)
        self.a.incident(self.now - timedelta(hours=2))
        finding = next(f for f in self.investigate()["findings"] if f["rule"] == "correlated_unit_events")
        self.assertEqual(finding["event_count"], 2)
        self.assertIn(self.a.unit.code, finding["explanation"])

    def test_events_in_different_units_are_not_correlated(self):
        visit = self.a.visit(starts=self.now - timedelta(hours=8))
        self.a.access(self.now - timedelta(hours=6), event_type=AccessEvent.Type.DENIED,
                      result=AccessEvent.Result.REJECTED, authorization=visit)
        self.a.incident(self.now - timedelta(hours=2), unit=self.a.other_unit)
        self.assertNotIn("correlated_unit_events", self.rules(self.investigate()))

    def test_summary_highlights_findings(self):
        for minutes in (25, 15, 5):
            self.a.qr(self.now - timedelta(minutes=minutes), token="same-code")
        summary = self.investigate()["summary"]
        self.assertEqual(summary["findings_by_level"]["medium"], 1)
        self.assertIn("patrón(es) para revisión", summary["text"])
        self.assertIn("no constituyen prueba", summary["text"])
        self.assertEqual({row["result"]: row["count"] for row in summary["by_result"]}, {"denied": 3})


class SecurityAndIntegrityTests(Cu40TestCase):
    def test_authorization_rules(self):
        self.assertEqual(APIClient().post(URL, {}, format="json").status_code, 401)
        self.assertEqual(self.client_for(self.a.resident_user).post(URL, {}, format="json").status_code, 403)
        self.assertEqual(self.client_for(self.a.resident_user).get(OPTIONS_URL).status_code, 403)
        guard = self.investigate(self.a.guard_user)
        self.assertTrue(any("Auditoría" in note for note in guard["summary"]["notes"]))
        superuser = User.objects.create_superuser(email="root-cu40@example.test", password=PASSWORD)
        self.assertEqual(self.client_for(superuser).post(URL, {}, format="json").status_code, 403)
        scoped = self.client_for(superuser).post(URL, {}, format="json", HTTP_X_TENANT_ID=str(self.a.condo.pk))
        self.assertEqual(scoped.status_code, 200)

    def test_isolation_between_two_condominiums(self):
        visit_b = self.b.visit(starts=self.now - timedelta(hours=6))
        foreign = [
            self.b.access(self.now - timedelta(hours=5), authorization=visit_b),
            self.b.incident(self.now - timedelta(hours=4)),
            self.b.face(self.now - timedelta(hours=3)),
        ]
        for minutes in (25, 15, 5):
            self.b.qr(self.now - timedelta(minutes=minutes), token="b-code")
        self.b.shift_log(self.now - timedelta(hours=2))
        self.b.camera(self.now - timedelta(hours=1))
        AuditEvent.objects.create(condominium=self.b.condo, action_code="staff.updated", resource_type="Staff")

        data = self.investigate()
        self.assertEqual(data["events"], [])
        self.assertEqual(data["findings"], [])
        client = self.client_for(self.a.admin)
        for record, source in zip(foreign, ("access", "incident", "face")):
            self.assertEqual(client.get(f"{URL}events/{source}/{record.pk}/").status_code, 404)
        self.assertEqual(client.post(URL, {"unit": self.b.unit.pk}, format="json").status_code, 400)
        self.assertEqual(client.post(URL, {"person": self.b.visitor.pk}, format="json").status_code, 400)
        self.assertEqual(client.post(URL, {}, format="json", HTTP_X_TENANT_ID=str(self.b.condo.pk)).status_code, 403)

    def test_original_records_are_read_only(self):
        visit = self.a.visit(starts=self.now - timedelta(hours=6))
        access = self.a.access(self.now - timedelta(hours=5), authorization=visit)
        incident = self.a.incident(self.now - timedelta(hours=3))
        before = (AccessEvent.objects.values().get(pk=access.pk), Incident.objects.values().get(pk=incident.pk),
                  VisitAuthorization.objects.all_tenants().values().get(pk=visit.pk))
        client = self.client_for(self.a.admin)
        self.investigate()
        detail = client.get(f"{URL}events/access/{access.pk}/")
        self.assertEqual(detail.status_code, 200)
        self.assertTrue(detail.data["read_only"])
        self.assertEqual(detail.data["event"]["id"], f"access:{access.pk}")
        names = {field["name"] for field in detail.data["fields"]}
        self.assertIn("event_type", names)
        for method in ("put", "patch", "delete"):
            self.assertEqual(getattr(client, method)(f"{URL}events/access/{access.pk}/", {}, format="json").status_code, 405)
        after = (AccessEvent.objects.values().get(pk=access.pk), Incident.objects.values().get(pk=incident.pk),
                 VisitAuthorization.objects.all_tenants().values().get(pk=visit.pk))
        self.assertEqual(before, after)

    def test_sensitive_fields_are_not_exposed_in_detail(self):
        verification = self.a.face(self.now - timedelta(minutes=5))
        FaceVerification.objects.filter(pk=verification.pk).update(captured_image="data:image/png;base64,SECRETO")
        detail = self.client_for(self.a.admin).get(f"{URL}events/face/{verification.pk}/").data
        self.assertNotIn("captured_image", {field["name"] for field in detail["fields"]})
        self.assertNotIn("SECRETO", str(detail))

    def test_investigation_is_audited_and_not_reanalysed(self):
        self.investigate(person=self.a.resident.person.pk)
        event = AuditEvent.objects.get(action_code="security.investigation.run")
        self.assertEqual(event.condominium_id, self.a.condo.pk)
        self.assertEqual(event.actor_user, self.a.admin)
        second = self.investigate()
        self.assertFalse(any(e["title"].startswith("security.investigation") for e in second["events"]))

    def test_filter_validation_and_limits(self):
        client = self.client_for(self.a.admin)
        self.assertEqual(client.post(URL, {"date_from": "2026-05-10", "date_to": "2026-05-01"}, format="json").status_code, 400)
        self.assertEqual(client.post(URL, {"date_from": "2026-01-01", "date_to": "2026-06-30"}, format="json").status_code, 400)
        self.assertEqual(client.post(URL, {"desconocido": 1}, format="json").status_code, 400)
        self.assertEqual(client.post(URL, {"date_from": "ayer"}, format="json").status_code, 400)

    def test_large_sources_are_truncated_and_reported(self):
        for minutes in range(5):
            self.a.access(self.now - timedelta(minutes=minutes + 1), person=self.a.resident.person, unit=self.a.unit)
        with patch("paquetes.paquete8_seguridad_inteligente.cu40_investigacion_eventos.services.SOURCE_LIMIT", 3):
            data = self.investigate()
        access = next(row for row in data["summary"]["by_source"] if row["source"] == "access")
        self.assertEqual((access["count"], access["total"], access["truncated"]), (3, 5, True))
        self.assertTrue(any("más recientes" in note for note in data["summary"]["notes"]))

    def test_works_with_external_ai_disabled(self):
        with self.settings(NVIDIA={"ENABLED": False, "API_KEY": ""}):
            self.a.qr(self.now - timedelta(minutes=5), token="x")
            self.assertEqual(self.investigate()["summary"]["total_events"], 1)
