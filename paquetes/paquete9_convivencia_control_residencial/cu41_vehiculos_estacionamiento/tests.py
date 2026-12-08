"""Pruebas del CU41 — Gestionar vehículos y plazas de estacionamiento."""

from unittest.mock import patch

from django.db import IntegrityError, transaction
from django.test import TestCase

from rest_framework.test import APIClient

from accounts.models import Person, Role, User
from auditlog.models import AuditEvent
from condominiums.models import Condominium, Resident, ResidentUnit, Sector, Unit
from security.models import DemoVehicle
from tenancy.context import TenantContext
from tenancy.models import TenantMembership

from .models import ParkingSpot, SpotAssignment, SpotOccupancy

BASE = "/api/v1/paquete9/cu41/"
PASSWORD = "Clave-Segura-2026!"


class World:
    def __init__(self, slug):
        self.condo = Condominium.objects.create(name=f"Condominio {slug}", slug=slug)
        sector = Sector.objects.create(condominium=self.condo, code=f"S-{slug}", name="Torre")
        self.unit = Unit.objects.create(sector=sector, code=f"A-{slug}")
        self.unit2 = Unit.objects.create(sector=sector, code=f"B-{slug}")
        self.admin = self.user(f"admin-{slug}@example.test", "administrador")
        self.guard = self.user(f"guardia-{slug}@example.test", "seguridad")
        self.res_user = self.user(f"res-{slug}@example.test", "residente")
        self.resident = Resident.objects.create(condominium=self.condo, person=self.res_user.person)
        ResidentUnit.objects.create(resident=self.resident, unit=self.unit, relation_type="OWNER", is_primary=True)
        self.other_user = self.user(f"res2-{slug}@example.test", "residente")
        self.other_resident = Resident.objects.create(condominium=self.condo, person=self.other_user.person)
        ResidentUnit.objects.create(resident=self.other_resident, unit=self.unit2, relation_type="TENANT")
        self.board = self.user(f"directiva-{slug}@example.test", "directiva")

    def user(self, email, role_slug):
        role = Role.objects.get(slug=role_slug)
        person = Person.objects.create(first_name=email.split("@")[0], last_name="Prueba")
        user = User.objects.create_user(email=email, password=PASSWORD, person=person, role=role, is_approved=True)
        TenantMembership.objects.create(user=user, condominium=self.condo, role=role, is_default=True)
        return user


class Cu41Base(TestCase):
    def setUp(self):
        TenantContext.clear()
        self.a = World("cu41-a")
        self.b = World("cu41-b")

    def api(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def vehicle(self, user=None, plate="abc-123", unit=None, resident=None, expect=201, **extra):
        body = {"plate": plate, "resident_id": (resident or self.a.resident).pk, "unit_id": (unit or self.a.unit).pk,
                "vehicle_type": "CAR", "brand": "Toyota", "model": "Yaris", "color": "Gris", **extra}
        response = self.api(user or self.a.admin).post(BASE + "vehicles/", body, format="json")
        self.assertEqual(response.status_code, expect, getattr(response, "data", response))
        return response.data

    def spot(self, code="E-01", user=None):
        response = self.api(user or self.a.admin).post(BASE + "spots/", {"code": code, "location": "Sótano 1"},
                                                       format="json")
        self.assertEqual(response.status_code, 201, response.data)
        return response.data

    def assign(self, spot_id, unit=None, user=None):
        return self.api(user or self.a.admin).post(f"{BASE}spots/{spot_id}/assign/", {"unit_id": (unit or self.a.unit).pk},
                                                   format="json")


class VehicleTests(Cu41Base):
    def test_admin_registers_queries_edits_and_deactivates_vehicle(self):
        data = self.vehicle()
        self.assertEqual(data["plate"], "ABC123")
        self.assertEqual(data["unit"]["code"], self.a.unit.code)
        self.assertEqual(data["resident"]["id"], self.a.resident.pk)
        client = self.api(self.a.admin)
        listing = client.get(BASE + "vehicles/", {"search": "abc 123"}).data["results"]
        self.assertEqual([v["id"] for v in listing], [data["id"]])
        response = client.patch(f"{BASE}vehicles/{data['id']}/", {"color": "Rojo"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["color"], "Rojo")
        response = client.delete(f"{BASE}vehicles/{data['id']}/")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data["is_active"])
        self.assertEqual(client.get(BASE + "vehicles/").data["results"], [])
        self.assertEqual(len(client.get(BASE + "vehicles/", {"state": "inactive"}).data["results"]), 1)
        actions = set(AuditEvent.objects.filter(resource_type="parking_vehicle").values_list("action_code", flat=True))
        self.assertEqual(actions, {"CU41_VEHICLE_CREATED", "CU41_VEHICLE_UPDATED", "CU41_VEHICLE_DEACTIVATED"})

    def test_duplicate_plate_rejected_and_inactive_plate_reactivated(self):
        first = self.vehicle(plate="XYZ 9")
        self.vehicle(plate="xyz-9", expect=409)
        self.api(self.a.admin).delete(f"{BASE}vehicles/{first['id']}/")
        again = self.vehicle(plate="XYZ9", unit=self.a.unit2, resident=self.a.other_resident)
        self.assertEqual(again["id"], first["id"])
        self.assertTrue(again["is_active"])
        self.assertEqual(again["unit"]["id"], self.a.unit2.pk)
        # La misma placa en otro condominio es independiente.
        self.vehicle(user=self.b.admin, plate="XYZ9", unit=self.b.unit, resident=self.b.resident)

    def test_validates_membership_and_resident_unit_link(self):
        self.vehicle(unit=self.a.unit2, expect=400)  # residente sin vínculo con B
        self.vehicle(unit=self.b.unit, expect=400)  # unidad de otro condominio
        self.vehicle(resident=self.b.resident, expect=400)  # residente de otro condominio
        self.vehicle(plate="!!", expect=400)

    def test_resident_manages_only_vehicles_of_own_units(self):
        own = self.vehicle(user=self.a.res_user)
        self.vehicle(user=self.a.res_user, plate="OTRO1", unit=self.a.unit2, resident=self.a.other_resident, expect=403)
        foreign = self.vehicle(plate="VEC1", unit=self.a.unit2, resident=self.a.other_resident)
        client = self.api(self.a.res_user)
        self.assertEqual([v["id"] for v in client.get(BASE + "vehicles/").data["results"]], [own["id"]])
        self.assertEqual(client.get(f"{BASE}vehicles/{foreign['id']}/").status_code, 404)
        self.assertEqual(client.patch(f"{BASE}vehicles/{foreign['id']}/", {"color": "x"}, format="json").status_code, 404)
        self.assertEqual(client.patch(f"{BASE}vehicles/{own['id']}/", {"unit_id": self.a.unit2.pk},
                                      format="json").status_code, 400)
        self.assertEqual(client.delete(f"{BASE}vehicles/{own['id']}/").status_code, 200)

    def test_security_reads_vehicles_but_cannot_modify(self):
        data = self.vehicle()
        client = self.api(self.a.guard)
        self.assertEqual(len(client.get(BASE + "vehicles/").data["results"]), 1)
        self.vehicle(user=self.a.guard, plate="SEG1", expect=403)
        self.assertEqual(client.patch(f"{BASE}vehicles/{data['id']}/", {"color": "x"}, format="json").status_code, 403)
        self.assertEqual(client.delete(f"{BASE}vehicles/{data['id']}/").status_code, 403)

    def test_role_without_permissions_is_rejected(self):
        self.assertEqual(self.api(self.a.board).get(BASE + "summary/").status_code, 403)


class SpotTests(Cu41Base):
    def test_spot_code_unique_per_condominium(self):
        self.spot("e-01")
        response = self.api(self.a.admin).post(BASE + "spots/", {"code": "E-01"}, format="json")
        self.assertEqual(response.status_code, 409)
        self.spot("E-01", user=self.b.admin)

    def test_assign_conflict_unassign_and_reassign(self):
        spot = self.spot()
        response = self.assign(spot["id"])
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["state"], "ASSIGNED")
        conflict = self.assign(spot["id"], unit=self.a.unit2)
        self.assertEqual(conflict.status_code, 409)
        self.assertIn(self.a.unit.code, str(conflict.data))
        client = self.api(self.a.admin)
        self.assertEqual(client.post(f"{BASE}spots/{spot['id']}/unassign/").data["state"], "AVAILABLE")
        self.assertEqual(self.assign(spot["id"], unit=self.a.unit2).status_code, 200)
        detail = client.get(f"{BASE}spots/{spot['id']}/").data
        self.assertEqual(len(detail["assignment_history"]), 2)
        self.assertIsNotNone(detail["assignment_history"][1]["ended_at"])

    def test_assignment_rules(self):
        spot = self.spot()
        self.assertEqual(self.assign(spot["id"], unit=self.b.unit).status_code, 400)
        Unit.objects.filter(pk=self.a.unit2.pk).update(status=Unit.Status.INACTIVE)
        self.assertEqual(self.assign(spot["id"], unit=self.a.unit2).status_code, 400)
        self.assign(spot["id"])
        client = self.api(self.a.admin)
        self.assertEqual(client.patch(f"{BASE}spots/{spot['id']}/", {"is_active": False}, format="json").status_code, 409)

    def test_only_admin_modifies_spots_and_assignments(self):
        spot = self.spot()
        for user in (self.a.guard, self.a.res_user):
            client = self.api(user)
            self.assertEqual(client.post(BASE + "spots/", {"code": "X"}, format="json").status_code, 403)
            self.assertEqual(self.assign(spot["id"], user=user).status_code, 403)
            self.assertEqual(client.patch(f"{BASE}spots/{spot['id']}/", {"location": "x"}, format="json").status_code, 403)
        self.assign(spot["id"])
        self.assertEqual(self.api(self.a.guard).post(f"{BASE}spots/{spot['id']}/unassign/").status_code, 403)

    def test_resident_sees_only_spots_of_own_units(self):
        mine, other = self.spot("E-01"), self.spot("E-02")
        self.assign(mine["id"])
        self.assign(other["id"], unit=self.a.unit2)
        self.spot("E-03")
        codes = [s["code"] for s in self.api(self.a.res_user).get(BASE + "spots/").data["results"]]
        self.assertEqual(codes, ["E-01"])
        self.assertEqual(self.api(self.a.res_user).get(BASE + "history/").status_code, 403)

    def test_state_filters_and_summary(self):
        free, assigned, occupied, inactive = (self.spot(c) for c in ("E-01", "E-02", "E-03", "E-04"))
        self.assign(assigned["id"])
        self.assign(occupied["id"])
        car = self.vehicle()
        self.api(self.a.guard).post(f"{BASE}spots/{occupied['id']}/occupy/", {"vehicle_id": car["id"]}, format="json")
        self.api(self.a.admin).patch(f"{BASE}spots/{inactive['id']}/", {"is_active": False}, format="json")
        client = self.api(self.a.admin)
        for state, expected in (("AVAILABLE", "E-01"), ("ASSIGNED", "E-02"), ("OCCUPIED", "E-03"), ("INACTIVE", "E-04")):
            codes = [s["code"] for s in client.get(BASE + "spots/", {"state": state}).data["results"]]
            self.assertEqual(codes, [expected], state)
        self.assertEqual([s["code"] for s in client.get(BASE + "spots/", {"search": "abc123"}).data["results"]], ["E-03"])
        summary = client.get(BASE + "summary/").data
        self.assertEqual(summary["spots"], {"total": 4, "available": 1, "assigned_free": 1, "occupied": 1, "inactive": 1})
        self.assertEqual(summary["vehicles"], {"active": 1, "parked": 1})


class OccupancyTests(Cu41Base):
    def setUp(self):
        super().setUp()
        self.spot_data = self.spot()
        self.assign(self.spot_data["id"])
        self.car = self.vehicle()
        self.guard = self.api(self.a.guard)
        self.url = f"{BASE}spots/{self.spot_data['id']}/"

    def test_security_checks_authorization_occupies_and_releases_keeping_assignment(self):
        auth = self.guard.get(BASE + "authorizations/", {"plate": "abc 123"}).data
        self.assertTrue(auth["authorized"])
        self.assertEqual([s["code"] for s in auth["spots"]], ["E-01"])
        response = self.guard.post(self.url + "occupy/", {"plate": "ABC-123"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["state"], "OCCUPIED")
        self.assertEqual(response.data["occupancy"]["vehicle"]["plate"], "ABC123")
        response = self.guard.post(self.url + "release/")
        self.assertEqual(response.status_code, 200)
        # La plaza libre conserva su asignación permanente.
        self.assertEqual(response.data["state"], "ASSIGNED")
        self.assertEqual(response.data["assignment"]["unit"]["code"], self.a.unit.code)
        history = self.api(self.a.admin).get(self.url).data["occupancy_history"]
        self.assertEqual(len(history), 1)
        self.assertIsNotNone(history[0]["released_at"])
        actions = [e["action"] for e in self.guard.get(BASE + "history/").data["results"]]
        self.assertEqual(actions[:2], ["CU41_SPOT_RELEASED", "CU41_SPOT_OCCUPIED"])

    def test_unauthorized_or_inconsistent_occupancy_rejected(self):
        intruder = self.vehicle(plate="NOPE1", unit=self.a.unit2, resident=self.a.other_resident)
        self.assertEqual(self.guard.post(self.url + "occupy/", {"vehicle_id": intruder["id"]}, format="json").status_code, 409)
        self.assertFalse(self.guard.get(BASE + "authorizations/", {"plate": "NOPE1"}).data["authorized"])
        self.assertFalse(self.guard.get(BASE + "authorizations/", {"plate": "ZZZ999"}).data["authorized"])
        self.assertEqual(self.guard.post(self.url + "occupy/", {"plate": "ZZZ999"}, format="json").status_code, 400)
        self.assertEqual(self.guard.post(self.url + "release/").status_code, 409)
        self.guard.post(self.url + "occupy/", {"vehicle_id": self.car["id"]}, format="json")
        second_car = self.vehicle(plate="DOS2")
        self.assertEqual(self.guard.post(self.url + "occupy/", {"vehicle_id": second_car["id"]}, format="json").status_code, 409)
        other_spot = self.spot("E-02")
        self.assign(other_spot["id"])
        response = self.guard.post(f"{BASE}spots/{other_spot['id']}/occupy/", {"vehicle_id": self.car["id"]}, format="json")
        self.assertEqual(response.status_code, 409)
        self.assertIn("E-01", str(response.data))
        unassigned = self.spot("E-03")
        self.assertEqual(self.guard.post(f"{BASE}spots/{unassigned['id']}/occupy/", {"vehicle_id": self.car["id"]},
                                         format="json").status_code, 409)

    def test_occupied_spot_and_parked_vehicle_are_protected(self):
        self.guard.post(self.url + "occupy/", {"vehicle_id": self.car["id"]}, format="json")
        admin = self.api(self.a.admin)
        self.assertEqual(admin.post(self.url + "unassign/").status_code, 409)
        self.assertEqual(admin.delete(f"{BASE}vehicles/{self.car['id']}/").status_code, 409)
        self.assertEqual(admin.patch(f"{BASE}vehicles/{self.car['id']}/", {"plate": "NEW1"}, format="json").status_code, 409)
        self.assertEqual(admin.patch(f"{BASE}vehicles/{self.car['id']}/", {"color": "Azul"}, format="json").status_code, 200)

    def test_resident_cannot_register_occupancy(self):
        client = self.api(self.a.res_user)
        self.assertEqual(client.post(self.url + "occupy/", {"vehicle_id": self.car["id"]}, format="json").status_code, 403)
        self.assertEqual(client.get(BASE + "authorizations/", {"plate": "ABC123"}).status_code, 403)

    def test_inactive_vehicle_cannot_occupy(self):
        DemoVehicle.objects.filter(pk=self.car["id"]).update(is_active=False)
        self.assertEqual(self.guard.post(self.url + "occupy/", {"vehicle_id": self.car["id"]}, format="json").status_code, 409)


class ConcurrencyAndIsolationTests(Cu41Base):
    def test_database_rejects_second_active_assignment_and_occupancy(self):
        spot = ParkingSpot.objects.create(condominium=self.a.condo, code="C-1")
        assignment = SpotAssignment.objects.create(condominium=self.a.condo, spot=spot, unit=self.a.unit)
        with self.assertRaises(IntegrityError), transaction.atomic():
            SpotAssignment.objects.create(condominium=self.a.condo, spot=spot, unit=self.a.unit2)
        car = DemoVehicle.objects.create(condominium=self.a.condo, plate="CC1", unit=self.a.unit, resident=self.a.resident)
        SpotOccupancy.objects.create(condominium=self.a.condo, spot=spot, vehicle=car, assignment=assignment)
        with self.assertRaises(IntegrityError), transaction.atomic():
            SpotOccupancy.objects.create(condominium=self.a.condo, spot=spot, vehicle=car, assignment=assignment)

    def test_simultaneous_assignment_loses_with_409(self):
        """Simula la carrera: la validación previa no ve la asignación de la otra transacción."""
        spot = self.spot()
        SpotAssignment.objects.create(condominium=self.a.condo, spot_id=spot["id"], unit=self.a.unit2)
        empty = SpotAssignment.objects.none()
        with patch("paquetes.paquete9_convivencia_control_residencial.cu41_vehiculos_estacionamiento.services."
                   "SpotAssignment.objects.filter", return_value=empty):
            response = self.assign(spot["id"])
        self.assertEqual(response.status_code, 409)
        self.assertEqual(SpotAssignment.objects.filter(spot_id=spot["id"], ended_at__isnull=True).count(), 1)

    def test_simultaneous_occupancy_loses_with_409(self):
        spot = self.spot()
        self.assign(spot["id"])
        car, other = self.vehicle(), self.vehicle(plate="OTRO2")
        assignment = SpotAssignment.objects.get(spot_id=spot["id"], ended_at__isnull=True)
        SpotOccupancy.objects.create(condominium=self.a.condo, spot_id=spot["id"], vehicle_id=other["id"],
                                     assignment=assignment)
        real_filter = SpotOccupancy.objects.filter

        def blind_filter(*args, **kwargs):
            queryset = real_filter(*args, **kwargs)
            return queryset.none() if "released_at__isnull" in kwargs else queryset

        with patch("paquetes.paquete9_convivencia_control_residencial.cu41_vehiculos_estacionamiento.services."
                   "SpotOccupancy.objects.filter", side_effect=blind_filter):
            response = self.api(self.a.guard).post(f"{BASE}spots/{spot['id']}/occupy/", {"vehicle_id": car["id"]},
                                                   format="json")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(SpotOccupancy.objects.filter(spot_id=spot["id"], released_at__isnull=True).count(), 1)

    def test_tenant_isolation(self):
        spot = self.spot()
        car = self.vehicle()
        client = self.api(self.b.admin)
        self.assertEqual(client.get(BASE + "spots/").data["results"], [])
        self.assertEqual(client.get(BASE + "vehicles/").data["results"], [])
        self.assertEqual(client.get(f"{BASE}spots/{spot['id']}/").status_code, 404)
        self.assertEqual(client.get(f"{BASE}vehicles/{car['id']}/").status_code, 404)
        self.assertEqual(self.assign(spot["id"], unit=self.b.unit, user=self.b.admin).status_code, 404)
        self.assertEqual(client.post(f"{BASE}spots/{spot['id']}/occupy/", {"vehicle_id": car["id"]}, format="json").status_code, 404)
        self.assertFalse(self.api(self.b.guard).get(BASE + "authorizations/", {"plate": "ABC123"}).data["authorized"])
        self.assertEqual(self.api(self.a.admin).get(BASE + "summary/", HTTP_X_TENANT_ID=str(self.b.condo.pk)).status_code, 403)
        self.assertEqual(client.get(BASE + "history/").data["results"], [])

    def test_cu32_plate_lookup_ignores_deactivated_vehicles(self):
        car = self.vehicle()
        self.assertTrue(DemoVehicle.objects.filter(condominium=self.a.condo, plate="ABC123", is_active=True).exists())
        self.api(self.a.admin).delete(f"{BASE}vehicles/{car['id']}/")
        self.assertFalse(DemoVehicle.objects.filter(condominium=self.a.condo, plate="ABC123", is_active=True).exists())
