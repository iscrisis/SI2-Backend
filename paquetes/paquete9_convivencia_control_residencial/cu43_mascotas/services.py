"""CU43 — padrón, documentos, revisión, cambios y bajas de mascotas.

Estados de la mascota: PENDING → (OBSERVED ↔ PENDING) → APPROVED | REJECTED. La baja es
lógica (``is_active=False``) y no borra documentos ni historial. Solo se piden los
documentos que el condominio configuró como requisito (por especie o para todas).
Toda acción queda en la auditoría existente, que sirve de historial y de registro de
observaciones (autor y fecha). Los vínculos con CU42 o incidencias no generan
infracciones ni sanciones.
"""

import hashlib
import re
import uuid
from pathlib import PurePosixPath

from django.core.files.storage import default_storage
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from accounts.models import User
from auditlog.models import AuditEvent
from auditlog.services import record_audit_event
from condominiums.models import Resident, ResidentUnit, Unit
from incidents.models import Incident
from notifications.models import DeviceToken, Notification
from paquetes.paquete5_servicios_comunidad.cu28_comunicados_notificaciones.services import FcmNotificationService

from ..cu42_infracciones_descargos.models import InfractionCase
from ..cu42_infracciones_descargos.services import Conflict, _active_units, _delete_file, _name, _tenant_units, _user
from .models import Pet, PetDocument, PetLink, PetRequirement, Species
from .permissions import MANAGE_PERMISSION, PetScope

S = Pet.Status
D = PetDocument.Status
RESOURCE = "pet"
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_EXTRA_DOCUMENTS = 10
ALLOWED_EXTENSIONS = {"pdf", "png", "jpg", "jpeg", "webp"}
LIST_LIMIT = 500

ACTION_LABELS = {
    "CU43_REGISTERED": "Mascota registrada",
    "CU43_UPDATED": "Datos actualizados",
    "CU43_DOCUMENT_UPLOADED": "Documento cargado",
    "CU43_DOCUMENT_REPLACED": "Documento reemplazado",
    "CU43_DOCUMENT_APPROVED": "Documento aprobado",
    "CU43_DOCUMENT_OBSERVED": "Documento observado",
    "CU43_CORRECTION_REQUESTED": "Corrección solicitada",
    "CU43_APPROVED": "Mascota autorizada",
    "CU43_REJECTED": "Registro rechazado",
    "CU43_TRANSFERRED": "Cambio de unidad o responsable",
    "CU43_DEACTIVATED": "Baja registrada",
    "CU43_LINKED": "Vínculo con expediente o incidencia",
}
OBSERVATION_ACTIONS = ("CU43_DOCUMENT_OBSERVED", "CU43_CORRECTION_REQUESTED", "CU43_REJECTED", "CU43_APPROVED")
REQUIREMENT_RESOURCE = "pet_requirement"


# ---------------------------------------------------------------- utilidades

def _audit(request, pet, action, description, before=None, after=None):
    record_audit_event(action_code=action, resource_type=RESOURCE, resource_id=pet.pk,
                       description=description[:240], before_data=before, after_data=after, request=request)


def _snapshot(pet):
    return {"status": pet.status, "unit_id": pet.unit_id, "resident_id": pet.resident_id, "is_active": pet.is_active}


def _manager_ids(tenant):
    return list(User.objects.filter(
        tenant_memberships__condominium=tenant, tenant_memberships__is_active=True, is_active=True,
        is_approved=True, role__permissions__code=MANAGE_PERMISSION, role__permissions__is_active=True,
    ).distinct().values_list("pk", flat=True))


def _resident_user_ids(resident):
    return list(User.objects.filter(person_id=resident.person_id, is_active=True).values_list("pk", flat=True))


def _notify(user_ids, pet, kind, title, message, exclude=None):
    """Centro de notificaciones existente (CU28): aviso in-app y push si hay dispositivos."""
    user_ids = [uid for uid in set(user_ids) if uid and uid != exclude]
    if not user_ids:
        return
    now = timezone.now()
    Notification.objects.bulk_create([
        Notification(user_id=uid, notification_type=kind, title=title[:160], message=message[:250],
                     resource_type=RESOURCE, resource_id=str(pet.pk), sent_at=now)
        for uid in user_ids
    ])
    tokens = list(DeviceToken.objects.filter(user_id__in=user_ids, is_active=True).values_list("token", flat=True))
    FcmNotificationService.send_push_notification(tokens=tokens, title=title, body=message[:140],
                                                  data={"type": kind, "pet_id": pet.pk})


def _require(condition, message):
    if not condition:
        raise PermissionDenied(message)


def _queryset(scope):
    queryset = Pet.objects.filter(condominium=scope.tenant)
    if scope.manage:
        return queryset
    if scope.security:
        return queryset.filter(is_active=True)
    return queryset.filter(resident=scope.resident)


def _get(scope, pet_id, lock=False):
    queryset = _queryset(scope)
    if lock:
        queryset = queryset.select_for_update()
    pet = queryset.filter(pk=pet_id).first()
    if pet is None:
        raise NotFound("La mascota no existe o no te corresponde.")
    return pet


def _is_owner(scope, pet):
    return bool(scope.resident and pet.resident_id == scope.resident.pk)


def _requirements(tenant, species):
    return [r for r in PetRequirement.objects.filter(condominium=tenant, is_active=True) if r.applies_to(species)]


def _missing(pet):
    """Requisitos aplicables sin documento vigente aprobado (y los que ni siquiera se cargaron)."""
    current = {d.requirement_id: d for d in pet.documents.filter(is_current=True, requirement__isnull=False)}
    missing, unapproved = [], []
    for req in _requirements(pet.condominium, pet.species):
        doc = current.get(req.pk)
        if doc is None:
            missing.append(req.name)
        elif doc.status != D.APPROVED:
            unapproved.append(req.name)
    return missing, unapproved


def allowed_actions(scope, pet):
    owner = _is_owner(scope, pet)
    active = pet.is_active
    actions = {
        "edit": active and pet.status != S.REJECTED and (scope.manage or owner),
        "upload_document": active and pet.status != S.REJECTED and (scope.manage or owner),
        "review": active and scope.manage and pet.status in (S.PENDING, S.OBSERVED, S.APPROVED),
        "request_correction": active and scope.manage and pet.status in (S.PENDING, S.APPROVED),
        "approve": active and scope.manage and pet.status in (S.PENDING, S.OBSERVED),
        "reject": active and scope.manage and pet.status in (S.PENDING, S.OBSERVED),
        "transfer": active and pet.status != S.REJECTED and (scope.manage or owner),
        "deactivate": active and (scope.manage or owner),
        "link": scope.manage,
    }
    return [name for name, ok in actions.items() if ok]


# ---------------------------------------------------------------- representación

def _document(d, scope):
    return {"id": d.pk, "requirement_id": d.requirement_id,
            "type": d.requirement.name if d.requirement_id else "Documento adicional",
            "name": d.original_name, "size": d.size, "sha256": d.sha256, "status": d.status,
            "status_label": d.get_status_display(), "is_current": d.is_current, "review_note": d.review_note,
            "reviewed_by": _user(d.reviewed_by), "reviewed_at": d.reviewed_at,
            "uploaded_by": _user(d.uploaded_by), "uploaded_at": d.uploaded_at}


def pet_summary(pet):
    return {
        "id": pet.pk,
        "code": f"MAS-{pet.pk:05d}",
        "name": pet.name,
        "species": pet.species,
        "species_label": pet.get_species_display(),
        "breed": pet.breed,
        "features": pet.features,
        "status": pet.status,
        "status_label": pet.get_status_display(),
        "is_active": pet.is_active,
        "unit": {"id": pet.unit_id, "code": pet.unit.code},
        "resident": {"id": pet.resident_id, "name": _name(pet.resident.person)},
        "deactivated_at": pet.deactivated_at,
        "created_at": pet.created_at,
        "updated_at": pet.updated_at,
    }


def _history(scope, pet):
    events = (AuditEvent.objects.filter(resource_type=RESOURCE, resource_id=str(pet.pk), condominium=scope.tenant,
                                        action_code__in=ACTION_LABELS)
              .select_related("actor_user__person").order_by("occurred_at", "pk"))
    return [
        {"id": e.pk, "action": e.action_code, "action_label": ACTION_LABELS[e.action_code], "description": e.description,
         "actor": _user(e.actor_user), "occurred_at": e.occurred_at,
         "from_status": (e.before_data or {}).get("status"), "to_status": (e.after_data or {}).get("status")}
        for e in events
    ]


def _link(link):
    if link.infraction_case_id:
        case = link.infraction_case
        target = {"kind": "INFRACTION", "id": case.pk, "code": f"INF-{case.pk:05d}", "title": case.reason,
                  "status_label": case.get_status_display()}
    else:
        inc = link.incident
        target = {"kind": "INCIDENT", "id": inc.pk, "code": inc.public_code,
                  "title": inc.title or inc.description[:80], "status_label": inc.get_status_display()}
    return {"id": link.pk, **target, "note": link.note, "linked_by": _user(link.linked_by), "linked_at": link.linked_at}


def pet_detail(scope, pet):
    data = pet_summary(pet)
    history = _history(scope, pet)
    data.update({
        "review_note": pet.review_note,
        "reviewed_by": _user(pet.reviewed_by),
        "reviewed_at": pet.reviewed_at,
        "deactivation_reason": pet.deactivation_reason,
        "created_by": _user(pet.created_by),
        "allowed_actions": allowed_actions(scope, pet),
        "history": history,
        "observations": [h for h in history if h["action"] in OBSERVATION_ACTIONS],
        "documents": [], "requirements": [], "links": [],
    })
    if scope.manage or _is_owner(scope, pet):  # documentos privados: nunca para seguridad
        documents = pet.documents.select_related("requirement", "uploaded_by__person", "reviewed_by__person")
        data["documents"] = [_document(d, scope) for d in documents]
        current = {d.requirement_id: d for d in documents if d.is_current and d.requirement_id}
        data["requirements"] = [
            {"id": r.pk, "name": r.name, "description": r.description,
             "document_id": current[r.pk].pk if r.pk in current else None,
             "status": current[r.pk].status if r.pk in current else "MISSING"}
            for r in _requirements(pet.condominium, pet.species)
        ]
    if scope.staff:
        data["links"] = [_link(link) for link in
                         pet.links.select_related("infraction_case", "incident", "linked_by__person")]
    return data


# ---------------------------------------------------------------- consulta

def options(scope: PetScope):
    payload = {
        "permissions": {"manage": scope.manage, "security": scope.security,
                        "resident": scope.resident is not None and not scope.staff},
        "species": [{"value": v, "label": label} for v, label in Species.choices],
        "statuses": [{"value": v, "label": label} for v, label in S.choices],
        "requirements": [_requirement(r) for r in
                         PetRequirement.objects.filter(condominium=scope.tenant, is_active=True)],
        "units": [], "residents": [],
        "limits": {"max_file_mb": MAX_FILE_BYTES // (1024 * 1024), "extensions": sorted(ALLOWED_EXTENSIONS)},
    }
    if scope.manage:
        units = _tenant_units(scope.tenant).filter(status=Unit.Status.ACTIVE).order_by("code")
        payload["units"] = [{"id": u.pk, "code": u.code} for u in units]
        links = {}
        today = timezone.localdate()
        for link in (ResidentUnit.objects.all_tenants()
                     .filter(unit__sector__condominium=scope.tenant, resident__status=Resident.Status.ACTIVE,
                             start_date__lte=today)
                     .filter(Q(end_date__isnull=True) | Q(end_date__gte=today))):
            links.setdefault(link.resident_id, []).append(link.unit_id)
        residents = (Resident.objects.all_tenants().filter(pk__in=links).select_related("person")
                     .order_by("person__last_name", "person__first_name"))
        payload["residents"] = [{"id": r.pk, "name": _name(r.person), "unit_ids": links[r.pk]} for r in residents]
    elif scope.resident:
        units = _tenant_units(scope.tenant).filter(pk__in=scope.unit_ids).order_by("code")
        payload["units"] = [{"id": u.pk, "code": u.code} for u in units]
        payload["residents"] = [{"id": scope.resident.pk, "name": _name(scope.resident.person),
                                 "unit_ids": sorted(scope.unit_ids)}]
    return payload


def summary(scope):
    queryset = _queryset(scope)
    active = queryset.filter(is_active=True)
    counts = dict(active.values_list("status").annotate(total=Count("pk")).order_by())
    data = {"by_status": {value: counts.get(value, 0) for value, _ in S.choices},
            "active": active.count(), "inactive": queryset.filter(is_active=False).count(),
            "documents_pending": 0}
    if not scope.security:
        data["documents_pending"] = PetDocument.objects.filter(
            pet__in=active, is_current=True, status=D.PENDING).count()
    return data


def list_pets(scope, *, status="", species="", unit_id=None, resident_id=None, search="", include_inactive=False):
    queryset = _queryset(scope).select_related("unit", "resident__person")
    if status == "INACTIVE":
        queryset = queryset.filter(is_active=False)
    else:
        if not include_inactive:
            queryset = queryset.filter(is_active=True)
        if status:
            queryset = queryset.filter(status=status)
    if species:
        queryset = queryset.filter(species=species)
    if unit_id:
        queryset = queryset.filter(unit_id=unit_id)
    if resident_id:
        queryset = queryset.filter(resident_id=resident_id)
    if search:
        term = search.strip()
        filters = (Q(name__icontains=term) | Q(breed__icontains=term) | Q(features__icontains=term)
                   | Q(unit__code__icontains=term) | Q(resident__person__first_name__icontains=term)
                   | Q(resident__person__last_name__icontains=term))
        digits = re.sub(r"\D", "", term)
        if digits and term.upper().startswith("MAS"):
            filters |= Q(pk=int(digits))
        queryset = queryset.filter(filters)
    return {"results": [pet_summary(p) for p in queryset.order_by("name", "pk")[:LIST_LIMIT]]}


def get_pet(scope, pet_id):
    return pet_detail(scope, _get(scope, pet_id))


# ---------------------------------------------------------------- registro y edición

def _validate_holder(scope, unit_id, resident_id):
    """La unidad debe ser del condominio y el responsable un residente activo vinculado a ella."""
    unit = _tenant_units(scope.tenant).filter(pk=unit_id, status=Unit.Status.ACTIVE).first()
    if unit is None:
        raise ValidationError({"unit_id": "La unidad no pertenece a este condominio o no está activa."})
    if not scope.manage:
        resident_id = scope.resident.pk
        if unit.pk not in scope.unit_ids:
            raise ValidationError({"unit_id": "Solo puedes registrar mascotas en tus unidades activas."})
    resident = Resident.objects.all_tenants().filter(pk=resident_id, condominium=scope.tenant,
                                                     status=Resident.Status.ACTIVE).select_related("person").first()
    if resident is None:
        raise ValidationError({"resident_id": "El responsable debe ser un residente activo de este condominio."})
    if unit.pk not in _active_units(resident):
        raise ValidationError({"resident_id": "El responsable no está vinculado actualmente a esa unidad."})
    return unit, resident


def _check_duplicate(scope, unit, name, species, breed, exclude=None):
    """Bloquea duplicados evidentes: misma unidad, nombre, especie y raza en un registro activo."""
    queryset = Pet.objects.filter(condominium=scope.tenant, unit=unit, is_active=True, name__iexact=name.strip(),
                                  species=species, breed__iexact=(breed or "").strip()).exclude(status=S.REJECTED)
    if exclude:
        queryset = queryset.exclude(pk=exclude)
    if queryset.exists():
        raise Conflict(f"Ya existe una mascota activa llamada «{name}» con la misma especie y raza en esta unidad.")


def _clean_text(data, key):
    return (data.get(key) or "").strip()


def create_pet(scope, data, request=None):
    _require(scope.manage or scope.resident is not None, "No puedes registrar mascotas.")
    with transaction.atomic():
        unit, resident = _validate_holder(scope, data["unit_id"], data.get("resident_id"))
        Unit.objects.all_tenants().select_for_update().filter(pk=unit.pk).first()  # serializa altas por unidad
        _check_duplicate(scope, unit, data["name"], data["species"], data.get("breed"))
        pet = Pet.objects.create(condominium=scope.tenant, unit=unit, resident=resident, name=_clean_text(data, "name"),
                                 species=data["species"], breed=_clean_text(data, "breed"),
                                 features=_clean_text(data, "features"), created_by=scope.user)
    _audit(request, pet, "CU43_REGISTERED", f"Registro de {pet.name} ({pet.get_species_display()}) en {unit.code}.",
           after=_snapshot(pet))
    _notify(_manager_ids(scope.tenant), pet, "PET_REGISTERED", f"Nueva mascota por revisar: {pet.name}",
            f"{_name(resident.person)} registró a {pet.name} en la unidad {unit.code}.", exclude=scope.user.pk)
    return pet_detail(scope, pet)


def update_pet(scope, pet_id, data, request=None):
    with transaction.atomic():
        pet = _get(scope, pet_id, lock=True)
        _require("edit" in allowed_actions(scope, pet), "No puedes editar esta mascota en su estado actual.")
        before = {f: getattr(pet, f) for f in ("name", "species", "breed", "features")}
        for field in ("name", "breed", "features"):
            if field in data:
                setattr(pet, field, _clean_text(data, field))
        if "species" in data:
            pet.species = data["species"]
        if not pet.name or not pet.features:
            raise ValidationError({"name": "El nombre y los rasgos identificativos son obligatorios."})
        _check_duplicate(scope, pet.unit, pet.name, pet.species, pet.breed, exclude=pet.pk)
        changed = [f for f, value in before.items() if getattr(pet, f) != value]
        if not changed:
            return pet_detail(scope, pet)
        pet.save()
    _audit(request, pet, "CU43_UPDATED", "Se actualizaron: " + ", ".join(changed) + ".",
           before={k: before[k] for k in changed} | {"status": pet.status},
           after={k: getattr(pet, k) for k in changed} | {"status": pet.status})
    return pet_detail(scope, pet)


# ---------------------------------------------------------------- documentos

def _validate_upload(upload):
    raw = PurePosixPath(str(upload.name).replace("\\", "/")).name
    name = (re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("._") or "documento")[:120]
    extension = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if extension not in ALLOWED_EXTENSIONS:
        raise ValidationError({"file": f"Formato no permitido ({raw}). Usa PDF o imagen (PNG, JPG, WEBP)."})
    if upload.size > MAX_FILE_BYTES:
        raise ValidationError({"file": f"{raw} supera el máximo de 10 MB."})
    if upload.size == 0:
        raise ValidationError({"file": f"{raw} está vacío."})
    return name


def _prefix(tenant_id, pet_id):
    return f"pets/{tenant_id}/{pet_id}/"


def upload_document(scope, pet_id, upload, requirement_id=None, request=None):
    if upload is None:
        raise ValidationError({"file": "Adjunta el documento."})
    name = _validate_upload(upload)
    path = None
    try:
        with transaction.atomic():
            pet = _get(scope, pet_id, lock=True)
            _require("upload_document" in allowed_actions(scope, pet),
                     "No puedes cargar documentos para esta mascota en su estado actual.")
            requirement = None
            previous = None
            if requirement_id:
                requirement = PetRequirement.objects.filter(pk=requirement_id, condominium=scope.tenant).first()
                if requirement is None or not requirement.applies_to(pet.species):
                    raise ValidationError({"requirement_id": "Ese requisito no aplica a esta mascota."})
                previous = pet.documents.select_for_update().filter(requirement=requirement, is_current=True).first()
                if previous and previous.status == D.APPROVED:
                    raise Conflict("Ese documento ya fue aprobado; no necesita reemplazo.")
            elif pet.documents.filter(requirement__isnull=True, is_current=True).count() >= MAX_EXTRA_DOCUMENTS:
                raise ValidationError({"file": f"Se admiten como máximo {MAX_EXTRA_DOCUMENTS} documentos adicionales."})
            digest = hashlib.sha256()
            upload.seek(0)
            for chunk in upload.chunks():
                digest.update(chunk)
            upload.seek(0)
            path = default_storage.save(f"{_prefix(scope.tenant.pk, pet.pk)}{uuid.uuid4().hex[:12]}-{name}", upload)
            if previous:
                previous.is_current = False
                previous.save(update_fields=["is_current"])
            document = PetDocument.objects.create(
                pet=pet, requirement=requirement, file_path=path, original_name=PurePosixPath(str(upload.name)).name[:160],
                size=upload.size, sha256=digest.hexdigest(), uploaded_by=scope.user)
            before_status = pet.status
            resubmitted = pet.status == S.OBSERVED and not pet.documents.filter(is_current=True, status=D.OBSERVED).exists()
            if resubmitted:
                pet.status = S.PENDING
                pet.save(update_fields=["status", "updated_at"])
    except Exception:
        _delete_file(path)
        raise
    label = requirement.name if requirement else "documento adicional"
    action = "CU43_DOCUMENT_REPLACED" if previous else "CU43_DOCUMENT_UPLOADED"
    _audit(request, pet, action, f"{label}: {document.original_name}.", before={"status": before_status},
           after={"status": pet.status, "document_id": document.pk})
    if not scope.manage:
        _notify(_manager_ids(scope.tenant), pet, "PET_DOCUMENT", f"Documento de {pet.name} por revisar",
                f"Se cargó {label} para {pet.name} ({pet.unit.code}).", exclude=scope.user.pk)
    return pet_detail(scope, pet)


def document_file(scope, pet_id, document_id):
    pet = _get(scope, pet_id)
    if not (scope.manage or _is_owner(scope, pet)):
        raise NotFound("El documento no existe.")
    document = pet.documents.filter(pk=document_id).first()
    prefix = _prefix(scope.tenant.pk, pet.pk)
    if (document is None or not document.file_path.startswith(prefix)
            or ".." in PurePosixPath(document.file_path).parts):
        raise NotFound("El documento no existe.")
    if not default_storage.exists(document.file_path):
        raise NotFound("El archivo del documento no está disponible.")
    return document


def review_document(scope, pet_id, document_id, decision, note="", request=None):
    with transaction.atomic():
        pet = _get(scope, pet_id, lock=True)
        _require("review" in allowed_actions(scope, pet), "Solo la administración revisa documentos de mascotas activas.")
        document = pet.documents.select_for_update().filter(pk=document_id, is_current=True).first()
        if document is None:
            raise NotFound("El documento no existe o fue reemplazado.")
        if decision == D.OBSERVED and not note.strip():
            raise ValidationError({"note": "Indica qué debe corregir el residente."})
        document.status = decision
        document.review_note = note.strip()
        document.reviewed_by = scope.user
        document.reviewed_at = timezone.now()
        document.save(update_fields=["status", "review_note", "reviewed_by", "reviewed_at"])
        before_status = pet.status
        if decision == D.OBSERVED and pet.status in (S.PENDING, S.APPROVED):
            pet.status = S.OBSERVED
            pet.save(update_fields=["status", "updated_at"])
    label = document.requirement.name if document.requirement_id else document.original_name
    if decision == D.OBSERVED:
        _audit(request, pet, "CU43_DOCUMENT_OBSERVED", f"{label}: {note.strip()}", before={"status": before_status},
               after={"status": pet.status, "document_id": document.pk})
        _notify(_resident_user_ids(pet.resident), pet, "PET_OBSERVED", f"Documento observado: {pet.name}",
                f"{label}: {note.strip()}")
    else:
        _audit(request, pet, "CU43_DOCUMENT_APPROVED", f"{label} aprobado.", before={"status": before_status},
               after={"status": pet.status, "document_id": document.pk})
    return pet_detail(scope, pet)


# ---------------------------------------------------------------- revisión administrativa

def _decide(scope, pet_id, action, request, note=""):
    targets = {"request_correction": S.OBSERVED, "approve": S.APPROVED, "reject": S.REJECTED}
    with transaction.atomic():
        pet = _get(scope, pet_id, lock=True)
        if not scope.manage:
            raise PermissionDenied("Solo la administración revisa el registro de mascotas.")
        if action not in allowed_actions(scope, pet):
            raise Conflict(f"La mascota está «{pet.get_status_display()}» y no admite esta acción.")
        if action in ("request_correction", "reject") and not note.strip():
            raise ValidationError({"note": "Escribe el motivo para el residente."})
        if action == "approve":
            missing, unapproved = _missing(pet)
            if missing or unapproved:
                parts = []
                if missing:
                    parts.append("faltan: " + ", ".join(missing))
                if unapproved:
                    parts.append("sin aprobar: " + ", ".join(unapproved))
                raise Conflict("No se puede autorizar; documentos obligatorios " + "; ".join(parts) + ".")
        before = _snapshot(pet)
        pet.status = targets[action]
        pet.review_note = note.strip()
        pet.reviewed_by = scope.user
        pet.reviewed_at = timezone.now()
        pet.save(update_fields=["status", "review_note", "reviewed_by", "reviewed_at", "updated_at"])
    codes = {"request_correction": "CU43_CORRECTION_REQUESTED", "approve": "CU43_APPROVED", "reject": "CU43_REJECTED"}
    text = note.strip() or "Registro autorizado."
    _audit(request, pet, codes[action], text, before=before, after=_snapshot(pet))
    titles = {"request_correction": f"Corrección solicitada: {pet.name}", "approve": f"{pet.name} fue autorizada",
              "reject": f"Registro de {pet.name} rechazado"}
    _notify(_resident_user_ids(pet.resident), pet, "PET_REVIEW", titles[action], text)
    return pet_detail(scope, pet)


def request_correction(scope, pet_id, note, request=None):
    return _decide(scope, pet_id, "request_correction", request, note)


def approve(scope, pet_id, note="", request=None):
    return _decide(scope, pet_id, "approve", request, note)


def reject(scope, pet_id, note, request=None):
    return _decide(scope, pet_id, "reject", request, note)


# ---------------------------------------------------------------- cambios y bajas

def transfer(scope, pet_id, data, request=None):
    with transaction.atomic():
        pet = _get(scope, pet_id, lock=True)
        _require("transfer" in allowed_actions(scope, pet), "No puedes cambiar la unidad o el responsable de esta mascota.")
        unit_id = data.get("unit_id") or pet.unit_id
        resident_id = data.get("resident_id") or pet.resident_id
        if not scope.manage and resident_id != pet.resident_id:
            raise PermissionDenied("Solo la administración puede cambiar el responsable.")
        if unit_id == pet.unit_id and resident_id == pet.resident_id:
            raise ValidationError({"unit_id": "Indica una unidad o un responsable distinto al actual."})
        unit, resident = _validate_holder(scope, unit_id, resident_id)
        _check_duplicate(scope, unit, pet.name, pet.species, pet.breed, exclude=pet.pk)
        before = _snapshot(pet) | {"unit": pet.unit.code, "resident": _name(pet.resident.person)}
        pet.unit, pet.resident = unit, resident
        pet.save(update_fields=["unit", "resident", "updated_at"])
    reason = (data.get("reason") or "").strip()
    _audit(request, pet, "CU43_TRANSFERRED",
           f"De {before['unit']} / {before['resident']} a {unit.code} / {_name(resident.person)}."
           + (f" Motivo: {reason}" if reason else ""),
           before=before, after=_snapshot(pet) | {"unit": unit.code, "resident": _name(resident.person)})
    _notify(_resident_user_ids(resident), pet, "PET_TRANSFER", f"{pet.name} quedó a tu cargo" if resident.pk != before["resident_id"]
            else f"{pet.name} cambió de unidad", f"Unidad {unit.code}.", exclude=scope.user.pk)
    return pet_detail(scope, pet)


def deactivate(scope, pet_id, reason, request=None):
    with transaction.atomic():
        pet = _get(scope, pet_id, lock=True)
        _require("deactivate" in allowed_actions(scope, pet), "Esta mascota ya fue dada de baja o no te corresponde.")
        if not reason.strip():
            raise ValidationError({"reason": "Indica el motivo de la baja."})
        before = _snapshot(pet)
        pet.is_active = False
        pet.deactivated_at = timezone.now()
        pet.deactivation_reason = reason.strip()
        pet.save(update_fields=["is_active", "deactivated_at", "deactivation_reason", "updated_at"])
    _audit(request, pet, "CU43_DEACTIVATED", f"Baja: {reason.strip()}", before=before, after=_snapshot(pet))
    if not scope.manage:
        _notify(_manager_ids(scope.tenant), pet, "PET_DEACTIVATED", f"Baja de mascota: {pet.name}",
                f"{pet.unit.code}: {reason.strip()}", exclude=scope.user.pk)
    return pet_detail(scope, pet)


# ---------------------------------------------------------------- vínculos (sin sanciones automáticas)

def link_options(scope, pet_id):
    pet = _get(scope, pet_id)
    _require(scope.manage, "Solo la administración vincula expedientes.")
    cases = (InfractionCase.objects.filter(condominium=scope.tenant, unit=pet.unit).order_by("-created_at")[:50])
    incidents = (Incident.objects.filter(condominium=scope.tenant).filter(Q(unit=pet.unit) | Q(unit__isnull=True))
                 .order_by("-created_at")[:50])
    return {"infraction_cases": [{"id": c.pk, "code": f"INF-{c.pk:05d}", "title": c.reason,
                                  "status_label": c.get_status_display()} for c in cases],
            "incidents": [{"id": i.pk, "code": i.public_code, "title": i.title or i.description[:80],
                           "status_label": i.get_status_display()} for i in incidents]}


def add_link(scope, pet_id, data, request=None):
    _require(scope.manage, "Solo la administración vincula expedientes.")
    case_id, incident_id = data.get("infraction_case_id"), data.get("incident_id")
    if bool(case_id) == bool(incident_id):
        raise ValidationError({"infraction_case_id": "Elige un expediente de infracción o una incidencia (solo uno)."})
    try:
        with transaction.atomic():
            pet = _get(scope, pet_id, lock=True)
            case = incident = None
            if case_id:
                case = InfractionCase.objects.filter(pk=case_id, condominium=scope.tenant).first()
                if case is None:
                    raise ValidationError({"infraction_case_id": "El expediente no existe en este condominio."})
            else:
                incident = Incident.objects.filter(pk=incident_id, condominium=scope.tenant).first()
                if incident is None:
                    raise ValidationError({"incident_id": "La incidencia no existe en este condominio."})
            link = PetLink.objects.create(pet=pet, infraction_case=case, incident=incident,
                                          note=(data.get("note") or "").strip()[:200], linked_by=scope.user)
    except IntegrityError:
        raise Conflict("Ese vínculo ya existe.") from None
    target = f"INF-{case.pk:05d}" if case else incident.public_code
    _audit(request, pet, "CU43_LINKED", f"Vinculada con {target}." + (f" {link.note}" if link.note else ""),
           after={"status": pet.status, "link_id": link.pk})
    return pet_detail(scope, pet)


# ---------------------------------------------------------------- requisitos del condominio

def _requirement(r):
    return {"id": r.pk, "name": r.name, "description": r.description, "species": r.species,
            "species_label": r.get_species_display() if r.species else "Todas", "is_active": r.is_active}


def list_requirements(scope):
    return {"results": [_requirement(r) for r in PetRequirement.objects.filter(condominium=scope.tenant)]}


def save_requirement(scope, data, requirement_id=None, request=None):
    _require(scope.manage, "Solo la administración configura los requisitos.")
    try:
        with transaction.atomic():
            if requirement_id:
                requirement = PetRequirement.objects.select_for_update().filter(
                    pk=requirement_id, condominium=scope.tenant).first()
                if requirement is None:
                    raise NotFound("El requisito no existe.")
            else:
                requirement = PetRequirement(condominium=scope.tenant)
            before = _requirement(requirement) if requirement.pk else None
            for field in ("name", "description", "species", "is_active"):
                if field in data:
                    value = data[field]
                    setattr(requirement, field, value.strip() if isinstance(value, str) else value)
            if not requirement.name:
                raise ValidationError({"name": "Indica el nombre del documento."})
            requirement.save()
    except IntegrityError:
        raise Conflict("Ya existe un requisito con ese nombre para esa especie.") from None
    record_audit_event(action_code="CU43_REQUIREMENT_SAVED", resource_type=REQUIREMENT_RESOURCE,
                       resource_id=requirement.pk, description=f"Requisito de mascotas: {requirement.name}"[:240],
                       before_data=before, after_data=_requirement(requirement), request=request)
    return _requirement(requirement)
