"""Pruebas del CU43 — Gestionar mascotas."""

import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import Person, Role, User
from auditlog.models import AuditEvent
from condominiums.models import Condominium, Resident, ResidentUnit, Sector, Unit
from incidents.models import Incident
from notifications.models import Notification
from tenancy.context import TenantContext
from tenancy.models import TenantMembership

from ..cu42_infracciones_descargos.models import InfractionCase
from .models import Pet, PetDocument, PetLink, PetRequirement

BASE = "/api/v1/paquete9/cu43/"
PASSWORD = "Clave-Segura-2026!"
MEDIA = tempfile.mkdtemp(prefix="cu43-tests-")


def pdf(name="carnet.pdf", content=b"%PDF-1.4 carnet"):
    return SimpleUploadedFile(name, content, content_type="application/pdf")


class World:
    def __init__(self, slug):
        self.condo = Condominium.objects.create(name=f"Condominio {slug}", slug=slug)
        sector = Sector.objects.create(condominium=self.condo, code=f"S-{slug}", name="Torre")
        self.unit = Unit.objects.create(sector=sector, code=f"A-{slug}")
        self.unit2 = Unit.objects.create(sector=sector, code=f"B-{slug}")
        self.unit3 = Unit.objects.create(sector=sector, code=f"C-{slug}")
        self.admin = self.user(f"admin-{slug}@example.test", "administrador")
        self.guard = self.user(f"guardia-{slug}@example.test", "seguridad")
        self.res_user = self.user(f"res-{slug}@example.test", "residente")
        self.resident = Resident.objects.create(condominium=self.condo, person=self.res_user.person)
        ResidentUnit.objects.create(resident=self.resident, unit=self.unit, relation_type="OWNER")
        ResidentUnit.objects.create(resident=self.resident, unit=self.unit3, relation_type="OWNER")
        self.other_user = self.user(f"res2-{slug}@example.test", "residente")
        self.other_resident = Resident.objects.create(condominium=self.condo, person=self.other_user.person)
        ResidentUnit.objects.create(resident=self.other_resident, unit=self.unit2, relation_type="TENANT")
        self.vaccine = PetRequirement.objects.create(condominium=self.condo, name="Carnet de vacunas", species="DOG")

    def user(self, email, role_slug):
        role = Role.objects.get(slug=role_slug)
        person = Person.objects.create(first_name=email.split("@")[0], last_name="Prueba")
        user = User.objects.create_user(email=email, password=PASSWORD, person=person, role=role, is_approved=True)
        TenantMembership.objects.create(user=user, condominium=self.condo, role=role, is_default=True)
        return user


@override_settings(MEDIA_ROOT=MEDIA)
class Cu43Base(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        TenantContext.clear()
        self.a = World("cu43-a")
        self.b = World("cu43-b")

    def api(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def register(self, user=None, expect=201, **extra):
        body = {"unit_id": self.a.unit.pk, "name": "Toby", "species": "DOG", "breed": "Beagle",
                "features": "Tricolor, collar rojo", **extra}
        response = self.api(user or self.a.res_user).post(BASE + "pets/", body, format="json")
        self.assertEqual(response.status_code, expect, getattr(response, "data", response))
        return response.data

    def upload(self, user, pet, requirement=None, file=None):
        body = {"file": file or pdf()}
        if requirement:
            body["requirement_id"] = requirement.pk
        return self.api(user).post(f"{BASE}pets/{pet['id']}/documents/", body, format="multipart")

    def post(self, user, pet, action, body=None):
        return self.api(user).post(f"{BASE}pets/{pet['id']}/{action}/", body or {}, format="json")

    def review(self, pet, doc_id, decision, note=""):
        return self.api(self.a.admin).post(f"{BASE}pets/{pet['id']}/documents/{doc_id}/review/",
                                           {"decision": decision, "note": note}, format="json")


class RegistrationTests(Cu43Base):
    def test_resident_registers_and_edits_own_pet(self):
        pet = self.register()
        self.assertEqual(pet["status"], "PENDING")
        self.assertEqual(pet["resident"]["id"], self.a.resident.pk)
        self.assertEqual(pet["code"], f"MAS-{pet['id']:05d}")
        self.assertEqual([r["status"] for r in pet["requirements"]], ["MISSING"])
        self.assertEqual(pet["history"][0]["action"], "CU43_REGISTERED")
        self.assertTrue(Notification.objects.filter(user=self.a.admin, notification_type="PET_REGISTERED").exists())
        response = self.api(self.a.res_user).patch(f"{BASE}pets/{pet['id']}/", {"features": "Mancha en el ojo"},
                                                   format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["features"], "Mancha en el ojo")
        self.assertEqual(response.data["history"][-1]["action"], "CU43_UPDATED")

    def test_validations_and_duplicates(self):
        self.register(unit_id=self.a.unit2.pk, expect=400)  # unidad ajena al residente
        self.register(unit_id=self.b.unit.pk, expect=400)   # otro condominio
        self.register(features="", expect=400)
        self.register()
        self.register(name="toby ", expect=409)              # duplicado evidente
        self.register(species="CAT", breed="")              # mismo nombre, distinta especie: permitido
        self.register(unit_id=self.a.unit3.pk)              # mismo nombre en otra unidad: permitido
        self.assertEqual(Pet.objects.count(), 3)
        # El administrador registra para un residente que debe estar vinculado a la unidad.
        self.register(user=self.a.admin, unit_id=self.a.unit2.pk, resident_id=self.a.resident.pk, expect=400)
        self.register(user=self.a.admin, unit_id=self.a.unit2.pk, resident_id=self.a.other_resident.pk, name="Luna")

    def test_registry_filters_by_unit_species_status_and_responsible(self):
        self.register()
        self.register(name="Michi", species="CAT", unit_id=self.a.unit3.pk, features="Gris atigrado")
        self.register(user=self.a.other_user, unit_id=self.a.unit2.pk, name="Rocky")
        admin = self.api(self.a.admin)
        self.assertEqual(len(admin.get(BASE + "pets/").data["results"]), 3)
        self.assertEqual([p["name"] for p in admin.get(BASE + "pets/", {"unit_id": self.a.unit3.pk}).data["results"]],
                         ["Michi"])
        self.assertEqual([p["name"] for p in admin.get(BASE + "pets/", {"species": "CAT"}).data["results"]], ["Michi"])
        by_owner = admin.get(BASE + "pets/", {"resident_id": self.a.other_resident.pk}).data["results"]
        self.assertEqual([p["name"] for p in by_owner], ["Rocky"])
        self.assertEqual(len(admin.get(BASE + "pets/", {"status": "PENDING"}).data["results"]), 3)
        self.assertEqual(len(admin.get(BASE + "pets/", {"search": "tricolor"}).data["results"]), 2)
        summary = admin.get(BASE + "summary/").data
        self.assertEqual(summary["by_status"]["PENDING"], 3)
        self.assertEqual(summary["active"], 3)


class ReviewTests(Cu43Base):
    def test_missing_required_document_blocks_approval(self):
        pet = self.register()
        response = self.post(self.a.admin, pet, "approve")
        self.assertEqual(response.status_code, 409)
        self.assertIn("Carnet de vacunas", str(response.data))
        # Un gato no tiene requisitos configurados: no se exige ningún certificado.
        cat = self.register(name="Michi", species="CAT", breed="")
        self.assertEqual(cat["requirements"], [])
        self.assertEqual(self.post(self.a.admin, cat, "approve").data["status"], "APPROVED")

    def test_upload_review_correction_and_approval(self):
        pet = self.register()
        response = self.upload(self.a.res_user, pet, self.a.vaccine)
        self.assertEqual(response.status_code, 200, response.data)
        doc = response.data["documents"][0]
        self.assertEqual((doc["type"], doc["status"], len(doc["sha256"])), ("Carnet de vacunas", "PENDING", 64))
        download = self.api(self.a.res_user).get(f"{BASE}pets/{pet['id']}/documents/{doc['id']}/download/")
        self.assertEqual(b"".join(download.streaming_content), b"%PDF-1.4 carnet")
        self.assertEqual(self.upload(self.a.res_user, pet, file=SimpleUploadedFile("x.exe", b"MZ")).status_code, 400)
        # Observación del documento con autor y fecha.
        self.assertEqual(self.review(pet, doc["id"], "OBSERVED").status_code, 400)  # nota obligatoria
        observed = self.review(pet, doc["id"], "OBSERVED", "Falta la vacuna antirrábica").data
        self.assertEqual(observed["status"], "OBSERVED")
        self.assertEqual(observed["observations"][-1]["actor"]["id"], self.a.admin.pk)
        self.assertIsNotNone(observed["observations"][-1]["occurred_at"])
        self.assertTrue(Notification.objects.filter(user=self.a.res_user, notification_type="PET_OBSERVED").exists())
        # El residente reemplaza el observado: el anterior queda como histórico no vigente.
        replaced = self.upload(self.a.res_user, pet, self.a.vaccine, pdf("carnet2.pdf", b"%PDF-1.4 v2")).data
        self.assertEqual(replaced["status"], "PENDING")
        self.assertEqual([d["is_current"] for d in replaced["documents"]], [True, False])
        self.assertEqual(PetDocument.objects.get(pk=doc["id"]).review_note, "Falta la vacuna antirrábica")
        new_doc = replaced["documents"][0]
        self.assertEqual(self.review(pet, new_doc["id"], "APPROVED").status_code, 200)
        approved = self.post(self.a.admin, pet, "approve", {"note": "Todo en regla"}).data
        self.assertEqual(approved["status"], "APPROVED")
        self.assertEqual(approved["reviewed_by"]["id"], self.a.admin.pk)
        self.assertEqual(self.upload(self.a.res_user, pet, self.a.vaccine).status_code, 409)  # ya aprobado
        actions = [h["action"] for h in approved["history"]]
        self.assertEqual(actions, ["CU43_REGISTERED", "CU43_DOCUMENT_UPLOADED", "CU43_DOCUMENT_OBSERVED",
                                   "CU43_DOCUMENT_REPLACED", "CU43_DOCUMENT_APPROVED", "CU43_APPROVED"])

    def test_request_correction_and_reject_require_note(self):
        pet = self.register()
        self.assertEqual(self.post(self.a.admin, pet, "request-correction").status_code, 400)
        self.assertEqual(self.post(self.a.admin, pet, "request-correction", {"note": "Foto borrosa"}).data["status"],
                         "OBSERVED")
        self.assertEqual(self.post(self.a.admin, pet, "reject", {"note": "Especie no permitida"}).data["status"],
                         "REJECTED")
        self.assertEqual(self.post(self.a.admin, pet, "approve").status_code, 409)
        self.assertEqual(self.api(self.a.res_user).patch(f"{BASE}pets/{pet['id']}/", {"name": "X"},
                                                         format="json").status_code, 403)


class ChangeTests(Cu43Base):
    def test_deactivation_keeps_history_and_documents(self):
        pet = self.register()
        self.upload(self.a.res_user, pet, self.a.vaccine)
        self.assertEqual(self.post(self.a.res_user, pet, "deactivate").status_code, 400)
        data = self.post(self.a.res_user, pet, "deactivate", {"reason": "Se mudó con un familiar"}).data
        self.assertFalse(data["is_active"])
        self.assertEqual(len(data["documents"]), 1)
        self.assertEqual(data["history"][-1]["action"], "CU43_DEACTIVATED")
        self.assertEqual(data["allowed_actions"], [])
        self.assertEqual(self.post(self.a.res_user, pet, "deactivate", {"reason": "otra"}).status_code, 403)
        admin = self.api(self.a.admin)
        self.assertEqual(admin.get(BASE + "pets/").data["results"], [])
        self.assertEqual(len(admin.get(BASE + "pets/", {"status": "INACTIVE"}).data["results"]), 1)
        self.assertEqual(Pet.objects.count(), 1)
        self.register()  # tras la baja se puede registrar otra con el mismo nombre

    def test_transfer_valid_and_invalid(self):
        pet = self.register()
        self.assertEqual(self.post(self.a.res_user, pet, "transfer", {"unit_id": self.a.unit2.pk}).status_code, 400)
        self.assertEqual(self.post(self.a.res_user, pet, "transfer",
                                   {"resident_id": self.a.other_resident.pk}).status_code, 403)
        moved = self.post(self.a.res_user, pet, "transfer", {"unit_id": self.a.unit3.pk}).data
        self.assertEqual(moved["unit"]["id"], self.a.unit3.pk)
        admin_tx = self.post(self.a.admin, pet, "transfer", {"unit_id": self.b.unit.pk})
        self.assertEqual(admin_tx.status_code, 400)  # unidad de otro condominio
        self.assertEqual(self.post(self.a.admin, pet, "transfer", {"resident_id": self.a.other_resident.pk}).status_code,
                         400)  # el nuevo responsable no vive en esa unidad
        data = self.post(self.a.admin, pet, "transfer", {"unit_id": self.a.unit2.pk,
                                                         "resident_id": self.a.other_resident.pk,
                                                         "reason": "Adopción"}).data
        self.assertEqual((data["unit"]["id"], data["resident"]["id"]), (self.a.unit2.pk, self.a.other_resident.pk))
        event = AuditEvent.objects.filter(resource_type="pet", action_code="CU43_TRANSFERRED").order_by("-pk").first()
        self.assertEqual(event.before_data["unit_id"], self.a.unit3.pk)
        # El responsable anterior ya no ve la mascota; el nuevo sí.
        self.assertEqual(self.api(self.a.res_user).get(f"{BASE}pets/{pet['id']}/").status_code, 404)
        self.assertEqual(self.api(self.a.other_user).get(f"{BASE}pets/{pet['id']}/").status_code, 200)


class AccessTests(Cu43Base):
    def test_residents_only_see_and_manage_their_own(self):
        pet = self.register()
        other = self.api(self.a.other_user)
        self.assertEqual(other.get(BASE + "pets/").data["results"], [])
        self.assertEqual(other.get(f"{BASE}pets/{pet['id']}/").status_code, 404)
        self.assertEqual(other.patch(f"{BASE}pets/{pet['id']}/", {"name": "X"}, format="json").status_code, 404)
        self.assertEqual(self.upload(self.a.other_user, pet, self.a.vaccine).status_code, 404)
        self.assertEqual(self.post(self.a.res_user, pet, "approve").status_code, 403)
        self.assertEqual(self.api(self.a.res_user).post(BASE + "requirements/", {"name": "X"}).status_code, 403)

    def test_tenant_isolation(self):
        pet = self.register()
        admin_b = self.api(self.b.admin)
        self.assertEqual(admin_b.get(BASE + "pets/").data["results"], [])
        self.assertEqual(admin_b.get(f"{BASE}pets/{pet['id']}/").status_code, 404)
        self.assertEqual(self.post(self.b.admin, pet, "approve").status_code, 404)
        # Cambiar al condominio B desde una sesión de A está prohibido.
        response = self.api(self.a.admin).get(BASE + "pets/", HTTP_X_TENANT_ID=str(self.b.condo.pk))
        self.assertEqual(response.status_code, 403)

    def test_security_is_read_only_without_documents(self):
        pet = self.register()
        self.upload(self.a.res_user, pet, self.a.vaccine)
        guard = self.api(self.a.guard)
        detail = guard.get(f"{BASE}pets/{pet['id']}/").data
        self.assertEqual((detail["name"], detail["documents"], detail["allowed_actions"]), ("Toby", [], []))
        doc = PetDocument.objects.get()
        self.assertEqual(guard.get(f"{BASE}pets/{pet['id']}/documents/{doc.pk}/download/").status_code, 404)
        self.assertEqual(guard.post(BASE + "pets/", {"unit_id": self.a.unit.pk, "name": "Z", "species": "CAT",
                                                     "features": "z"}, format="json").status_code, 403)
        self.assertEqual(self.post(self.a.guard, pet, "approve").status_code, 403)
        self.assertEqual(self.post(self.a.guard, pet, "deactivate", {"reason": "x"}).status_code, 403)
        self.assertEqual(guard.patch(f"{BASE}pets/{pet['id']}/", {"name": "X"}, format="json").status_code, 403)
        self.assertEqual(guard.get(BASE + "summary/").data["documents_pending"], 0)


class LinkTests(Cu43Base):
    def test_links_to_case_or_incident_without_creating_infractions(self):
        pet = self.register()
        case = InfractionCase.objects.create(condominium=self.a.condo, occurred_at="2026-12-01T10:00:00Z",
                                             reason="Mascota sin correa", description="En el jardín.",
                                             unit=self.a.unit, reported_by=self.a.guard)
        incident = Incident.objects.create(condominium=self.a.condo, reporter_user=self.a.res_user,
                                           title="Ladridos nocturnos", description="Ladridos constantes.")
        foreign = InfractionCase.objects.create(condominium=self.b.condo, occurred_at="2026-12-01T10:00:00Z",
                                                reason="Otro", description="x", unit=self.b.unit,
                                                reported_by=self.b.guard)
        options = self.api(self.a.admin).get(f"{BASE}pets/{pet['id']}/links/").data
        self.assertEqual([c["id"] for c in options["infraction_cases"]], [case.pk])
        cases_before = InfractionCase.objects.count()
        data = self.post(self.a.admin, pet, "links", {"infraction_case_id": case.pk, "note": "Mismo perro"}).data
        self.assertEqual(data["links"][0]["code"], f"INF-{case.pk:05d}")
        data = self.post(self.a.admin, pet, "links", {"incident_id": incident.pk}).data
        self.assertEqual(len(data["links"]), 2)
        self.assertEqual(self.post(self.a.admin, pet, "links", {"infraction_case_id": case.pk}).status_code, 409)
        self.assertEqual(self.post(self.a.admin, pet, "links", {"infraction_case_id": foreign.pk}).status_code, 400)
        self.assertEqual(self.post(self.a.admin, pet, "links", {}).status_code, 400)
        self.assertEqual(self.post(self.a.res_user, pet, "links", {"incident_id": incident.pk}).status_code, 403)
        self.assertEqual(InfractionCase.objects.count(), cases_before)
        self.assertEqual(PetLink.objects.count(), 2)
        self.assertEqual(Pet.objects.get().status, "PENDING")  # el vínculo no altera el registro
        # El residente no ve los vínculos internos.
        self.assertEqual(self.api(self.a.res_user).get(f"{BASE}pets/{pet['id']}/").data["links"], [])

    def test_requirements_configuration(self):
        admin = self.api(self.a.admin)
        created = admin.post(BASE + "requirements/", {"name": "Registro municipal", "species": ""}, format="json")
        self.assertEqual(created.status_code, 201, created.data)
        self.assertEqual(admin.post(BASE + "requirements/", {"name": "Registro municipal"}, format="json").status_code,
                         409)
        cat = self.register(name="Michi", species="CAT", breed="")
        self.assertEqual([r["name"] for r in cat["requirements"]], ["Registro municipal"])
        admin.patch(f"{BASE}requirements/{created.data['id']}/", {"is_active": False}, format="json")
        self.assertEqual(self.api(self.a.res_user).get(f"{BASE}pets/{cat['id']}/").data["requirements"], [])
        self.assertEqual(len(self.api(self.b.admin).get(BASE + "requirements/").data["results"]), 1)
