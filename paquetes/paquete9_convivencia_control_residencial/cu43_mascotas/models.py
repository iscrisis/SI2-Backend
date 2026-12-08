"""CU43 — padrón de mascotas, requisitos documentales del condominio y documentos.

- ``PetRequirement``: documentos que el reglamento del condominio exige (por especie o
  para todas). Sin requisitos configurados el sistema no pide ningún documento.
- ``Pet``: mascota vinculada a una unidad y a su residente responsable. La baja es
  lógica (``is_active``) y conserva historial y documentos.
- ``PetDocument``: versiones de documentos; reemplazar uno marca el anterior como no
  vigente sin borrarlo.
- ``PetLink``: relación con un expediente de CU42 o una incidencia existente; no
  genera infracciones ni sanciones.
La cronología se toma del registro de auditoría existente.
"""

from django.db import models
from django.db.models import Q
from django.utils import timezone


class Species(models.TextChoices):
    DOG = "DOG", "Perro"
    CAT = "CAT", "Gato"
    BIRD = "BIRD", "Ave"
    OTHER = "OTHER", "Otra"


class PetRequirement(models.Model):
    condominium = models.ForeignKey("condominiums.Condominium", on_delete=models.CASCADE, related_name="pet_requirements")
    name = models.CharField(max_length=120)
    description = models.CharField(max_length=300, blank=True)
    species = models.CharField(max_length=10, choices=Species.choices, blank=True)  # vacío = todas las especies
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "cu43_pet_requirement"
        ordering = ("name",)
        constraints = [
            models.UniqueConstraint(fields=("condominium", "name", "species"), name="cu43_unique_requirement"),
        ]

    def applies_to(self, species):
        return self.is_active and self.species in ("", species)


class Pet(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING", "Pendiente de revisión"
        OBSERVED = "OBSERVED", "Con observaciones"
        APPROVED = "APPROVED", "Autorizada"
        REJECTED = "REJECTED", "Rechazada"

    condominium = models.ForeignKey("condominiums.Condominium", on_delete=models.CASCADE, related_name="pets")
    unit = models.ForeignKey("condominiums.Unit", on_delete=models.PROTECT, related_name="pets")
    resident = models.ForeignKey("condominiums.Resident", on_delete=models.PROTECT, related_name="pets")
    name = models.CharField(max_length=80)
    species = models.CharField(max_length=10, choices=Species.choices)
    breed = models.CharField(max_length=80, blank=True)
    features = models.CharField(max_length=300)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    review_note = models.CharField(max_length=500, blank=True)
    reviewed_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    deactivated_at = models.DateTimeField(null=True, blank=True)
    deactivation_reason = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "cu43_pet"
        ordering = ("name",)
        indexes = [models.Index(fields=("condominium", "status"), name="cu43_pet_tenant_status")]
        constraints = [
            models.CheckConstraint(name="cu43_deactivation_consistent",
                                   condition=Q(is_active=True, deactivated_at__isnull=True)
                                   | Q(is_active=False, deactivated_at__isnull=False)),
        ]


class PetDocument(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING", "Pendiente"
        APPROVED = "APPROVED", "Aprobado"
        OBSERVED = "OBSERVED", "Observado"

    pet = models.ForeignKey(Pet, on_delete=models.PROTECT, related_name="documents")
    requirement = models.ForeignKey(PetRequirement, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    file_path = models.CharField(max_length=500)
    original_name = models.CharField(max_length=160)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    is_current = models.BooleanField(default=True)
    review_note = models.CharField(max_length=500, blank=True)
    reviewed_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    uploaded_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT, related_name="+")
    uploaded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "cu43_pet_document"
        ordering = ("-uploaded_at",)
        constraints = [
            models.UniqueConstraint(fields=("pet", "requirement"), condition=Q(is_current=True, requirement__isnull=False),
                                    name="cu43_one_current_document"),
        ]


class PetLink(models.Model):
    pet = models.ForeignKey(Pet, on_delete=models.PROTECT, related_name="links")
    infraction_case = models.ForeignKey("cu42_infracciones_descargos.InfractionCase", on_delete=models.PROTECT,
                                        null=True, blank=True, related_name="+")
    incident = models.ForeignKey("incidents.Incident", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    note = models.CharField(max_length=200, blank=True)
    linked_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT, related_name="+")
    linked_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "cu43_pet_link"
        ordering = ("-linked_at",)
        constraints = [
            models.CheckConstraint(name="cu43_link_exactly_one",
                                   condition=Q(infraction_case__isnull=False, incident__isnull=True)
                                   | Q(infraction_case__isnull=True, incident__isnull=False)),
            models.UniqueConstraint(fields=("pet", "infraction_case"), name="cu43_unique_case_link"),
            models.UniqueConstraint(fields=("pet", "incident"), name="cu43_unique_incident_link"),
        ]
