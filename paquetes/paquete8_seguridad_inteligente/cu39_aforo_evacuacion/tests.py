"""Pruebas del CU39 — Control de aforo y evacuación."""

from datetime import timedelta

from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from auditlog.models import AuditEvent
from security.models import AccessEvent
from tenancy.context import TenantContext

from ..cu40_investigacion_eventos.tests import PASSWORD, TenantWorld
from .models import EvacuationDrill, EvacuationRollCallEntry, OccupancySetting

BASE = "/api/v1/paquete8/cu39/"
ENTRY, EXIT, DENIED = AccessEvent.Type.ENTRY, AccessEvent.Type.EXIT, AccessEvent.Type.DENIED


class Cu39TestCase(TestCase):
    def setUp(self):
        TenantContext.clear()
        self.now = timezone.now()
        self.a = TenantWorld("Condominio A", "cu39-a")
        self.b = TenantWorld("Condominio B", "cu39-b")

    def client_for(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def ago(self, **delta):
        return self.now - timedelta(**delta)

    def occupancy(self, user=None):
        response = self.client_for(user or self.a.admin).get(BASE + "occupancy/")
        self.assertEqual(response.status_code, 200, getattr(response, "data", response))
        return response.data

    def start(self, user=None, world=None, notes=""):
        response = self.client_for(user or (world or self.a).admin).post(BASE + "drills/", {"notes": notes}, format="json")
        return response


class OccupancyEstimationTests(Cu39TestCase):
    def test_each_person_counted_once_and_exits_remove_them(self):
        visit = self.a.visit(starts=self.ago(hours=6), hours=10)
        resident = self.a.resident.person
        self.a.access(self.ago(hours=5), person=resident, unit=self.a.unit)
        self.a.access(self.ago(hours=3), person=resident, unit=self.a.unit)     # entrada repetida
        self.a.access(self.ago(hours=4), authorization=visit)                    # visitante (persona por la autorización)
        self.a.access(self.ago(hours=2), event_type=EXIT, authorization=visit)    # ...que ya salió
        self.a.access(self.ago(hours=1), document="cd 999")                       # visitante solo con documento
        data = self.occupancy()
        self.assertTrue(data["estimated"])
        self.assertEqual(data["occupancy"], 2)
        names = {row["display_name"] for row in data["present"]}
        self.assertIn(resident.full_name, names)
        resident_row = next(row for row in data["present"] if row["person"] and row["person"]["id"] == resident.pk)
        self.assertEqual(resident_row["kind"], "RESIDENT")
        self.assertEqual(data["by_kind"], {"RESIDENT": 1, "VISITOR": 1})

    def test_incomplete_records_are_reported_not_counted(self):
        self.a.access(self.ago(hours=40), person=self.a.resident.person, unit=self.a.unit)  # entrada vieja sin salida
        self.a.access(self.ago(hours=1), unit=self.a.unit)                                   # sin identidad
        self.a.access(self.ago(hours=1), result=AccessEvent.Result.MANUAL_REVIEW, document="x1")  # entrada sin aprobar
        self.a.access(self.ago(hours=1), event_type=DENIED, result=AccessEvent.Result.REJECTED, document="x2")
        data = self.occupancy()
        self.assertEqual(data["occupancy"], 0)
        self.assertEqual(data["incomplete"]["stale_entries"], 1)
        self.assertEqual(data["incomplete"]["unidentified"], 1)
        self.assertEqual(data["incomplete"]["not_approved"], 1)
        self.assertIn("incompletas", data["method"]["description"])

    def test_expired_visit_is_flagged(self):
        visit = self.a.visit(starts=self.ago(hours=8), hours=2)
        self.a.access(self.ago(hours=7), authorization=visit)
        row = self.occupancy()["present"][0]
        self.assertIn("visit_expired", row["flags"])

    def test_capacity_levels(self):
        self.assertEqual(self.occupancy()["level"], "unconfigured")
        for minutes, document in enumerate(("d1", "d2", "d3", "d4")):
            self.a.access(self.ago(minutes=minutes + 1), document=document)
        cases = [(10, "normal", 40.0), (5, "warning", 80.0), (4, "full", 100.0), (3, "exceeded", 133.3)]
        for capacity, level, percentage in cases:
            with self.subTest(capacity=capacity):
                OccupancySetting.objects.update_or_create(condominium=self.a.condo, defaults={"max_occupancy": capacity})
                data = self.occupancy()
                self.assertEqual((data["level"], data["percentage"], data["capacity"]), (level, percentage, capacity))

    def test_configure_capacity_requires_admin_and_is_audited(self):
        guard = self.client_for(self.a.guard_user)
        self.assertEqual(guard.put(BASE + "occupancy/capacity/", {"max_occupancy": 50}, format="json").status_code, 403)
        admin = self.client_for(self.a.admin)
        self.assertEqual(admin.put(BASE + "occupancy/capacity/", {"max_occupancy": 0}, format="json").status_code, 400)
        response = admin.put(BASE + "occupancy/capacity/", {"max_occupancy": 50}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["capacity"], 50)
        event = AuditEvent.objects.get(action_code="security.occupancy.capacity_updated")
        self.assertEqual((event.condominium_id, event.after_data), (self.a.condo.pk, {"max_occupancy": 50}))
        admin.put(BASE + "occupancy/capacity/", {"max_occupancy": 80}, format="json")
        self.assertEqual(OccupancySetting.objects.get(condominium=self.a.condo).max_occupancy, 80)
        self.assertEqual(OccupancySetting.objects.count(), 1)


class EvacuationDrillTests(Cu39TestCase):
    def seed_present(self):
        self.a.access(self.ago(hours=2), person=self.a.resident.person, unit=self.a.unit)
        self.a.access(self.ago(hours=1), document="vis 01")

    def test_start_creates_fixed_list_and_blocks_a_second_drill(self):
        self.seed_present()
        OccupancySetting.objects.create(condominium=self.a.condo, max_occupancy=30)
        response = self.start(notes="Simulacro trimestral")
        self.assertEqual(response.status_code, 201, response.data)
        drill = response.data
        self.assertEqual((drill["status"], drill["counts"]), ("ACTIVE", {"total": 2, "confirmed": 0, "pending": 2}))
        self.assertEqual(drill["capacity_at_start"], 30)
        self.assertEqual(drill["started_by"]["id"], self.a.admin.pk)
        # Un ingreso posterior no altera la lista fija del simulacro.
        self.a.access(self.ago(minutes=1), document="nuevo 77")
        detail = self.client_for(self.a.admin).get(f"{BASE}drills/{drill['id']}/").data
        self.assertEqual(detail["counts"]["total"], 2)
        self.assertEqual(self.occupancy()["active_drill"]["id"], drill["id"])
        second = self.start()
        self.assertEqual(second.status_code, 409)
        self.assertEqual(EvacuationDrill.objects.filter(condominium=self.a.condo).count(), 1)
        self.assertTrue(AuditEvent.objects.filter(action_code="security.evacuation.started", condominium=self.a.condo).exists())

    def test_database_guarantees_one_active_drill(self):
        EvacuationDrill.objects.create(condominium=self.a.condo, started_by=self.a.admin)
        with self.assertRaises(IntegrityError), transaction.atomic():
            EvacuationDrill.objects.create(condominium=self.a.condo, started_by=self.a.admin)

    def test_confirmations_are_recorded_once(self):
        self.seed_present()
        drill = self.start(user=self.a.guard_user).data
        entry = drill["entries"][0]
        client = self.client_for(self.a.guard_user)
        url = f"{BASE}drills/{drill['id']}/entries/{entry['id']}/confirm/"
        response = client.post(url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["confirmed"])
        self.assertEqual(response.data["confirmed_by"]["id"], self.a.guard_user.pk)
        self.assertEqual(client.post(url).status_code, 409)
        stored = EvacuationRollCallEntry.objects.get(pk=entry["id"])
        self.assertEqual(stored.confirmed_by, self.a.guard_user)
        self.assertEqual(AuditEvent.objects.filter(action_code="security.evacuation.confirmed").count(), 1)
        self.assertEqual(client.post(f"{BASE}drills/{drill['id']}/entries/999999/confirm/").status_code, 404)

    def test_finish_keeps_results_and_blocks_changes(self):
        self.seed_present()
        drill = self.start().data
        client = self.client_for(self.a.admin)
        first, second = drill["entries"]
        client.post(f"{BASE}drills/{drill['id']}/entries/{first['id']}/confirm/")
        finished = client.post(f"{BASE}drills/{drill['id']}/finish/")
        self.assertEqual(finished.status_code, 200)
        self.assertEqual(finished.data["status"], "FINISHED")
        self.assertEqual(finished.data["counts"], {"total": 2, "confirmed": 1, "pending": 1})
        self.assertEqual(finished.data["finished_by"]["id"], self.a.admin.pk)
        self.assertEqual(client.post(f"{BASE}drills/{drill['id']}/entries/{second['id']}/confirm/").status_code, 409)
        self.assertEqual(client.post(f"{BASE}drills/{drill['id']}/finish/").status_code, 409)
        self.assertIsNone(EvacuationRollCallEntry.objects.get(pk=second["id"]).confirmed_at)
        self.assertIsNone(self.occupancy()["active_drill"])
        self.assertEqual(self.start().status_code, 201)  # tras finalizar se puede iniciar otro
        history = client.get(BASE + "drills/").data["results"]
        self.assertEqual([row["status"] for row in history], ["ACTIVE", "FINISHED"])
        self.assertEqual(history[1]["counts"], {"total": 2, "confirmed": 1, "pending": 1})
        self.assertTrue(AuditEvent.objects.filter(action_code="security.evacuation.finished").exists())

    def test_roll_call_search_and_filters(self):
        self.seed_present()
        drill = self.start().data
        client = self.client_for(self.a.admin)
        resident_entry = next(e for e in drill["entries"] if e["kind"] == "RESIDENT")
        client.post(f"{BASE}drills/{drill['id']}/entries/{resident_entry['id']}/confirm/")
        url = f"{BASE}drills/{drill['id']}/"
        confirmed = client.get(url, {"status": "confirmed"}).data
        self.assertEqual([e["id"] for e in confirmed["entries"]], [resident_entry["id"]])
        self.assertEqual(confirmed["counts"], {"total": 2, "confirmed": 1, "pending": 1})
        self.assertEqual(len(client.get(url, {"status": "pending"}).data["entries"]), 1)
        self.assertEqual(len(client.get(url, {"kind": "VISITOR"}).data["entries"]), 1)
        name = resident_entry["display_name"][:6]
        self.assertEqual([e["id"] for e in client.get(url, {"search": name}).data["entries"]], [resident_entry["id"]])
        self.assertEqual(client.get(url, {"status": "otro"}).status_code, 400)

    def test_empty_condominium_drill_is_allowed(self):
        response = self.start()
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["counts"], {"total": 0, "confirmed": 0, "pending": 0})


class SecurityIsolationTests(Cu39TestCase):
    def test_permissions(self):
        self.assertEqual(APIClient().get(BASE + "occupancy/").status_code, 401)
        resident = self.client_for(self.a.resident_user)
        self.assertEqual(resident.get(BASE + "occupancy/").status_code, 403)
        self.assertEqual(resident.post(BASE + "drills/", {}, format="json").status_code, 403)
        self.assertEqual(self.client_for(self.a.guard_user).get(BASE + "occupancy/").status_code, 200)
        superuser = User.objects.create_superuser(email="root-cu39@example.test", password=PASSWORD)
        self.assertEqual(self.client_for(superuser).get(BASE + "occupancy/").status_code, 403)
        scoped = self.client_for(superuser).get(BASE + "occupancy/", HTTP_X_TENANT_ID=str(self.a.condo.pk))
        self.assertEqual(scoped.status_code, 200)

    def test_isolation_between_two_condominiums(self):
        self.b.access(self.ago(hours=1), person=self.b.resident.person, unit=self.b.unit)
        OccupancySetting.objects.create(condominium=self.b.condo, max_occupancy=1)
        drill_b = self.start(world=self.b).data
        self.assertEqual(drill_b["counts"]["total"], 1)

        data = self.occupancy()
        self.assertEqual((data["occupancy"], data["capacity"], data["active_drill"]), (0, None, None))
        client = self.client_for(self.a.admin)
        entry_b = drill_b["entries"][0]
        self.assertEqual(client.get(f"{BASE}drills/{drill_b['id']}/").status_code, 404)
        self.assertEqual(client.post(f"{BASE}drills/{drill_b['id']}/entries/{entry_b['id']}/confirm/").status_code, 404)
        self.assertEqual(client.post(f"{BASE}drills/{drill_b['id']}/finish/").status_code, 404)
        self.assertEqual(client.get(BASE + "drills/").data["results"], [])
        self.assertEqual(client.get(BASE + "occupancy/", HTTP_X_TENANT_ID=str(self.b.condo.pk)).status_code, 403)
        self.assertIsNone(EvacuationRollCallEntry.objects.get(pk=entry_b["id"]).confirmed_at)
        self.assertEqual(EvacuationDrill.objects.get(pk=drill_b["id"]).status, "ACTIVE")

    def test_access_records_are_never_modified(self):
        event = self.a.access(self.ago(hours=1), person=self.a.resident.person, unit=self.a.unit)
        before = list(AccessEvent.objects.values().order_by("pk"))
        drill = self.start().data
        client = self.client_for(self.a.admin)
        client.post(f"{BASE}drills/{drill['id']}/entries/{drill['entries'][0]['id']}/confirm/")
        client.post(f"{BASE}drills/{drill['id']}/finish/")
        self.assertEqual(list(AccessEvent.objects.values().order_by("pk")), before)
        self.assertEqual(EvacuationRollCallEntry.objects.get(drill_id=drill["id"]).source_access_event_id, event.pk)
