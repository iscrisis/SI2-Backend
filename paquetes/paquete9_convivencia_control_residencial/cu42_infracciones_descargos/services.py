"""CU42 — procedimiento de infracciones y descargos.

Flujo: REPORTED → VERIFIED → NOTIFIED → IN_REVIEW → RESOLVED, con ARCHIVED
posible antes de la decisión. Un reporte nunca es una infracción comprobada: solo
la resolución fundamentada de una autoridad habilitada lo determina, y no se
genera ninguna multa ni obligación económica. Cada transición bloquea la fila
del expediente y queda en la auditoría, que es la cronología del expediente.
"""

import hashlib
import re
import uuid
from datetime import date
from pathlib import PurePosixPath

from django.core.files.storage import default_storage
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import APIException, NotFound, PermissionDenied, ValidationError

from accounts.models import User
from auditlog.models import AuditEvent
from auditlog.services import record_audit_event
from condominiums.models import Resident, ResidentUnit, Unit
from notifications.models import DeviceToken, Notification
from paquetes.paquete5_servicios_comunidad.cu28_comunicados_notificaciones.services import FcmNotificationService
from security.models import DemoVehicle

from .models import CaseDefense, CaseEvidence, InfractionCase
from .permissions import MANAGE_PERMISSION, CaseScope

S = InfractionCase.Status
RESOURCE = "infraction_case"
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_FILES_PER_CASE = 20
ALLOWED_EXTENSIONS = {"pdf", "png", "jpg", "jpeg", "webp", "mp4", "doc", "docx"}
LIST_LIMIT = 300
VISIBLE_TO_RESIDENT = (S.NOTIFIED, S.IN_REVIEW, S.RESOLVED, S.ARCHIVED)

ACTION_LABELS = {
    "CU42_REPORTED": "Infracción reportada",
    "CU42_UPDATED": "Información completada",
    "CU42_EVIDENCE_ADDED": "Evidencia adjuntada",
    "CU42_INFO_REQUESTED": "Información solicitada",
    "CU42_VERIFIED": "Reporte verificado",
    "CU42_NOTIFIED": "Residente notificado",
    "CU42_DEFENSE_SUBMITTED": "Descargo presentado",
    "CU42_REVIEW_STARTED": "Expediente en revisión",
    "CU42_RESOLVED": "Expediente resuelto",
    "CU42_ARCHIVED": "Expediente archivado",
}
# Acciones que el residente puede ver en la cronología (las internas previas a la notificación no).
RESIDENT_ACTIONS = ("CU42_NOTIFIED", "CU42_DEFENSE_SUBMITTED", "CU42_REVIEW_STARTED", "CU42_RESOLVED", "CU42_ARCHIVED")


class Conflict(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = "La acción no es válida en el estado actual del expediente."
    default_code = "conflict"


# ---------------------------------------------------------------- utilidades

def _name(person):
    return (getattr(person, "full_name", "") or str(person or "")).strip()


def _user(user):
    return {"id": user.pk, "name": user.full_name or user.email} if user else None


def _tenant_units(tenant):
    return Unit.objects.all_tenants().filter(sector__condominium=tenant)


def _active_units(resident):
    today = date.today()
    return set(ResidentUnit.objects.all_tenants().filter(resident=resident, start_date__lte=today)
               .filter(Q(end_date__isnull=True) | Q(end_date__gte=today)).values_list("unit_id", flat=True))


def _audit(request, case, action, description, before=None, after=None):
    record_audit_event(action_code=action, resource_type=RESOURCE, resource_id=case.pk,
                       description=description[:240], before_data=before, after_data=after, request=request)


def _resident_user_ids(resident):
    return list(User.objects.filter(person_id=resident.person_id, is_active=True).values_list("pk", flat=True))


def _notify(user_ids, case, kind, title, message):
    """Reutiliza el centro de notificaciones (CU28): aviso in-app y push si hay dispositivos."""
    user_ids = [uid for uid in set(user_ids) if uid]
    if not user_ids:
        return 0
    now = timezone.now()
    Notification.objects.bulk_create([
        Notification(user_id=uid, notification_type=kind, title=title[:160], message=message[:250],
                     resource_type=RESOURCE, resource_id=str(case.pk), sent_at=now)
        for uid in user_ids
    ])
    tokens = list(DeviceToken.objects.filter(user_id__in=user_ids, is_active=True).values_list("token", flat=True))
    FcmNotificationService.send_push_notification(tokens=tokens, title=title, body=message[:140],
                                                  data={"type": kind, "case_id": case.pk})
    return len(user_ids)


def _locked(scope, case_id):
    """Bloquea la fila; quien no puede ver el expediente recibe 404 (no se revela su existencia)."""
    case = _queryset(scope).select_for_update().filter(pk=case_id).first()
    if case is None:
        raise NotFound("El expediente no existe o no te corresponde.")
    return case


def _require(condition, message):
    if not condition:
        raise PermissionDenied(message)


def _require_status(case, allowed, message):
    if case.status not in allowed:
        raise Conflict(message)


# ---------------------------------------------------------------- visibilidad

def _queryset(scope):
    queryset = InfractionCase.objects.filter(condominium=scope.tenant)
    if scope.manage or scope.resolve:
        return queryset
    visible = Q(pk__in=[])
    if scope.report:
        visible |= Q(reported_by=scope.user)
    if scope.resident:
        visible |= Q(resident=scope.resident, status__in=VISIBLE_TO_RESIDENT)
    return queryset.filter(visible)


def _get(scope, case_id):
    case = _queryset(scope).filter(pk=case_id).first()
    if case is None:
        raise NotFound("El expediente no existe o no te corresponde.")
    return case


def _is_party(scope, case):
    return bool(scope.resident and case.resident_id == scope.resident.pk and case.status in VISIBLE_TO_RESIDENT)


def allowed_actions(scope, case):
    st, now = case.status, timezone.now()
    reporter = case.reported_by_id == scope.user.pk
    deadline_open = case.defense_deadline is None or case.defense_deadline >= now
    actions = {
        "edit": st == S.REPORTED and (scope.manage or (scope.report and reporter)),
        "add_evidence": (st in (S.REPORTED, S.VERIFIED) and scope.manage) or (st == S.REPORTED and scope.report and reporter),
        "request_info": st == S.REPORTED and scope.manage,
        "verify": st == S.REPORTED and scope.manage,
        "notify": st == S.VERIFIED and scope.manage,
        "start_review": st == S.NOTIFIED and scope.manage and not deadline_open,
        "defend": st in (S.NOTIFIED, S.IN_REVIEW) and _is_party(scope, case) and deadline_open,
        "resolve": scope.resolve and (st == S.IN_REVIEW or (st == S.NOTIFIED and not deadline_open)),
        "archive": scope.resolve and not case.is_final,
    }
    return [name for name, ok in actions.items() if ok]


# ---------------------------------------------------------------- representación

def _evidence(e):
    return {"id": e.pk, "kind": e.kind, "kind_label": e.get_kind_display(), "name": e.original_name, "size": e.size,
            "sha256": e.sha256, "uploaded_by": _user(e.uploaded_by), "uploaded_at": e.uploaded_at,
            "defense_id": e.defense_id}


def case_summary(case):
    return {
        "id": case.pk,
        "code": f"INF-{case.pk:05d}",
        "status": case.status,
        "status_label": case.get_status_display(),
        "occurred_at": case.occurred_at,
        "reason": case.reason,
        "unit": {"id": case.unit_id, "code": case.unit.code},
        "resident": {"id": case.resident_id, "name": _name(case.resident.person)} if case.resident_id else None,
        "vehicle": {"id": case.vehicle_id, "plate": case.vehicle.plate} if case.vehicle_id else None,
        "reported_by": _user(case.reported_by),
        "info_request": case.info_request,
        "defense_deadline": case.defense_deadline,
        "outcome": case.outcome,
        "outcome_label": case.get_outcome_display() if case.outcome else "",
        "evidence_count": getattr(case, "evidence_count", None),
        "defense_count": getattr(case, "defense_count", None),
        "created_at": case.created_at,
        "updated_at": case.updated_at,
    }


def timeline(scope, case):
    events = AuditEvent.objects.filter(resource_type=RESOURCE, resource_id=str(case.pk), condominium=scope.tenant,
                                       action_code__in=ACTION_LABELS)
    if not scope.staff:
        events = events.filter(action_code__in=RESIDENT_ACTIONS)
    return [
        {"id": e.pk, "action": e.action_code, "action_label": ACTION_LABELS[e.action_code], "description": e.description,
         "actor": _user(e.actor_user), "occurred_at": e.occurred_at,
         "from_status": (e.before_data or {}).get("status"), "to_status": (e.after_data or {}).get("status")}
        for e in events.select_related("actor_user__person").order_by("occurred_at", "pk")
    ]


def case_detail(scope, case):
    data = case_summary(case)
    evidences = case.evidences.select_related("uploaded_by__person")
    if not scope.staff:
        # El residente ve la evidencia del reporte solo desde la notificación; siempre ve la suya.
        evidences = evidences if case.status in VISIBLE_TO_RESIDENT else evidences.filter(kind=CaseEvidence.Kind.DEFENSE)
    data.update({
        "description": case.description,
        "rule_reference": case.rule_reference,
        "verification_notes": case.verification_notes if scope.staff else "",
        "resolution": case.resolution,
        "measures": case.measures,
        "decided_by": _user(case.decided_by),
        "decided_at": case.decided_at,
        "evidences": [_evidence(e) for e in evidences],
        "defenses": [
            {"id": d.pk, "statement": d.statement, "author": _user(d.author), "submitted_at": d.submitted_at,
             "resident": {"id": d.resident_id, "name": _name(d.resident.person)}}
            for d in case.defenses.select_related("author__person", "resident__person")
        ],
        "timeline": timeline(scope, case),
        "allowed_actions": allowed_actions(scope, case),
    })
    return data


def _snapshot(case):
    return {"status": case.status}


# ---------------------------------------------------------------- consulta

def options(scope: CaseScope):
    payload = {
        "permissions": {"report": scope.report, "manage": scope.manage, "resolve": scope.resolve,
                        "resident": scope.resident is not None and not scope.staff},
        "statuses": [{"value": v, "label": label} for v, label in S.choices],
        "outcomes": [{"value": v, "label": label} for v, label in InfractionCase.Outcome.choices],
        "rules_summary": scope.tenant.rules_summary or "",
        "units": [], "residents": [], "vehicles": [],
        "limits": {"max_file_mb": MAX_FILE_BYTES // (1024 * 1024), "extensions": sorted(ALLOWED_EXTENSIONS)},
    }
    if scope.report:
        units = _tenant_units(scope.tenant).filter(status=Unit.Status.ACTIVE).order_by("code")
        payload["units"] = [{"id": u.pk, "code": u.code} for u in units]
        links = {}
        for link in ResidentUnit.objects.all_tenants().filter(end_date__isnull=True, unit__sector__condominium=scope.tenant,
                                                              resident__status=Resident.Status.ACTIVE):
            links.setdefault(link.resident_id, []).append(link.unit_id)
        residents = (Resident.objects.all_tenants().filter(pk__in=links).select_related("person")
                     .order_by("person__last_name", "person__first_name"))
        payload["residents"] = [{"id": r.pk, "name": _name(r.person), "unit_ids": links[r.pk]} for r in residents]
        vehicles = DemoVehicle.objects.filter(condominium=scope.tenant, is_active=True, unit__isnull=False).order_by("plate")
        payload["vehicles"] = [{"id": v.pk, "plate": v.plate, "unit_id": v.unit_id} for v in vehicles]
    return payload


def list_cases(scope, *, status="", search="", unit_id=None, mine=False):
    queryset = _queryset(scope).select_related("unit", "resident__person", "vehicle", "reported_by__person")
    counts = dict(queryset.values_list("status").annotate(total=Count("pk")).order_by())
    if status:
        queryset = queryset.filter(status=status)
    if unit_id:
        queryset = queryset.filter(unit_id=unit_id)
    if mine:
        queryset = queryset.filter(reported_by=scope.user)
    if search:
        term = search.strip()
        filters = (Q(reason__icontains=term) | Q(description__icontains=term) | Q(unit__code__icontains=term)
                   | Q(resident__person__first_name__icontains=term) | Q(resident__person__last_name__icontains=term)
                   | Q(vehicle__plate__icontains=term.replace(" ", "").replace("-", "").upper()))
        digits = re.sub(r"\D", "", term)
        if digits:
            filters |= Q(pk=int(digits))
        queryset = queryset.filter(filters)
    queryset = queryset.annotate(evidence_count=Count("evidences", distinct=True),
                                 defense_count=Count("defenses", distinct=True))
    return {"results": [case_summary(c) for c in queryset.order_by("-created_at")[:LIST_LIMIT]],
            "counts": {value: counts.get(value, 0) for value, _ in S.choices}}


def get_case(scope, case_id):
    return case_detail(scope, _get(scope, case_id))


# ---------------------------------------------------------------- registro

def _validate_relations(scope, unit_id, resident_id=None, vehicle_id=None):
    unit = _tenant_units(scope.tenant).filter(pk=unit_id).first()
    if unit is None:
        raise ValidationError({"unit_id": "La unidad no pertenece al condominio activo."})
    resident = vehicle = None
    if resident_id:
        resident = Resident.objects.all_tenants().filter(pk=resident_id, condominium=scope.tenant,
                                                         status=Resident.Status.ACTIVE).first()
        if resident is None:
            raise ValidationError({"resident_id": "El residente no existe o no está activo en este condominio."})
        if unit.pk not in _active_units(resident):
            raise ValidationError({"resident_id": "El residente no está vinculado a la unidad indicada."})
    if vehicle_id:
        vehicle = DemoVehicle.objects.filter(pk=vehicle_id, condominium=scope.tenant).first()
        if vehicle is None:
            raise ValidationError({"vehicle_id": "El vehículo no está registrado en este condominio."})
        if vehicle.unit_id != unit.pk:
            raise ValidationError({"vehicle_id": "El vehículo no pertenece a la unidad indicada."})
    return unit, resident, vehicle


def create_case(scope, data, files=(), request=None):
    _require(scope.report, "No tienes permiso para registrar infracciones.")
    if data["occurred_at"] > timezone.now():
        raise ValidationError({"occurred_at": "La fecha del hecho no puede ser futura."})
    unit, resident, vehicle = _validate_relations(scope, data["unit_id"], data.get("resident_id"), data.get("vehicle_id"))
    uploads = [_validate_upload(f) for f in files]
    _check_file_count(0, len(uploads))
    stored = []
    try:
        with transaction.atomic():
            case = InfractionCase.objects.create(
                condominium=scope.tenant, occurred_at=data["occurred_at"], reason=data["reason"].strip(),
                description=data["description"].strip(), unit=unit, resident=resident, vehicle=vehicle,
                reported_by=scope.user,
            )
            for upload, name in uploads:
                stored.append(_store(scope, case, upload, name, CaseEvidence.Kind.REPORT))
    except Exception:
        for evidence in stored:
            _delete_file(evidence.file_path)
        raise
    _audit(request, case, "CU42_REPORTED", f"Se reportó una posible infracción: {case.reason} (unidad {unit.code}).",
           after={"status": case.status, "evidences": len(stored)})
    return case_detail(scope, case)


def update_case(scope, case_id, data, request=None):
    with transaction.atomic():
        case = _locked(scope, case_id)
        _require("edit" in allowed_actions(scope, case), "No puedes editar este expediente.")
        unit, resident, vehicle = _validate_relations(
            scope, data.get("unit_id", case.unit_id),
            data["resident_id"] if "resident_id" in data else case.resident_id,
            data["vehicle_id"] if "vehicle_id" in data else case.vehicle_id,
        )
        if "occurred_at" in data and data["occurred_at"] > timezone.now():
            raise ValidationError({"occurred_at": "La fecha del hecho no puede ser futura."})
        for field in ("occurred_at", "reason", "description"):
            if field in data:
                setattr(case, field, data[field].strip() if isinstance(data[field], str) else data[field])
        case.unit, case.resident, case.vehicle = unit, resident, vehicle
        pending = case.info_request
        case.info_request = ""
        case.save()
    _audit(request, case, "CU42_UPDATED", "Se completó la información del reporte."
           + (f" Respondía a: {pending}" if pending else ""), after={"status": case.status})
    return case_detail(scope, case)


# ---------------------------------------------------------------- evidencias

def _validate_upload(upload):
    raw = PurePosixPath(str(upload.name).replace("\\", "/")).name
    name = (re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("._") or "archivo")[:120]
    extension = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if extension not in ALLOWED_EXTENSIONS:
        raise ValidationError({"files": f"Formato no permitido ({raw}). Usa PDF, imágenes, video MP4 o Word."})
    if upload.size > MAX_FILE_BYTES:
        raise ValidationError({"files": f"{raw} supera el máximo de 10 MB."})
    if upload.size == 0:
        raise ValidationError({"files": f"{raw} está vacío."})
    return upload, name


def _check_file_count(current, adding):
    if current + adding > MAX_FILES_PER_CASE:
        raise ValidationError({"files": f"Un expediente admite como máximo {MAX_FILES_PER_CASE} archivos."})


def _prefix(tenant_id, case_id):
    return f"infractions/{tenant_id}/{case_id}/"


def _store(scope, case, upload, name, kind, defense=None):
    digest = hashlib.sha256()
    upload.seek(0)
    for chunk in upload.chunks():
        digest.update(chunk)
    upload.seek(0)
    path = default_storage.save(f"{_prefix(scope.tenant.pk, case.pk)}{uuid.uuid4().hex[:12]}-{name}", upload)
    return CaseEvidence.objects.create(case=case, defense=defense, kind=kind, file_path=path,
                                       original_name=PurePosixPath(str(upload.name)).name[:160], size=upload.size,
                                       sha256=digest.hexdigest(), uploaded_by=scope.user)


def _delete_file(path):
    try:
        if path and default_storage.exists(path):
            default_storage.delete(path)
    except Exception:  # noqa: BLE001 - un archivo huérfano no debe ocultar el error original
        pass


def add_evidence(scope, case_id, files, request=None):
    if not files:
        raise ValidationError({"files": "Adjunta al menos un archivo."})
    uploads = [_validate_upload(f) for f in files]
    stored = []
    try:
        with transaction.atomic():
            case = _locked(scope, case_id)
            _require("add_evidence" in allowed_actions(scope, case),
                     "No puedes adjuntar evidencias a este expediente en su estado actual.")
            _check_file_count(case.evidences.count(), len(uploads))
            for upload, name in uploads:
                stored.append(_store(scope, case, upload, name, CaseEvidence.Kind.REPORT))
            pending = case.info_request
            if pending:
                case.info_request = ""
                case.save(update_fields=["info_request", "updated_at"])
    except Exception:
        for evidence in stored:
            _delete_file(evidence.file_path)
        raise
    _audit(request, case, "CU42_EVIDENCE_ADDED", f"Se adjuntaron {len(stored)} evidencia(s): "
           + ", ".join(e.original_name for e in stored), after={"status": case.status})
    return case_detail(scope, case)


def evidence_file(scope, case_id, evidence_id):
    case = _get(scope, case_id)
    evidence = case.evidences.filter(pk=evidence_id).first()
    if evidence is None or (not scope.staff and case.status not in VISIBLE_TO_RESIDENT):
        raise NotFound("La evidencia no existe.")
    prefix = _prefix(scope.tenant.pk, case.pk)
    if not evidence.file_path.startswith(prefix) or ".." in PurePosixPath(evidence.file_path).parts:
        raise NotFound("La evidencia no existe.")
    if not default_storage.exists(evidence.file_path):
        raise NotFound("El archivo de la evidencia no está disponible.")
    return evidence


# ---------------------------------------------------------------- verificación y notificación

def request_info(scope, case_id, message, request=None):
    with transaction.atomic():
        case = _locked(scope, case_id)
        _require(scope.manage, "Solo la administración revisa los reportes.")
        _require_status(case, (S.REPORTED,), "Solo se puede solicitar información sobre reportes sin verificar.")
        case.info_request = message.strip()
        case.save(update_fields=["info_request", "updated_at"])
    _audit(request, case, "CU42_INFO_REQUESTED", f"Se solicitó completar el reporte: {case.info_request}",
           after={"status": case.status})
    if case.reported_by_id != scope.user.pk:
        _notify([case.reported_by_id], case, "INFRACTION_INFO_REQUEST", f"Completa el reporte INF-{case.pk:05d}",
                case.info_request)
    return case_detail(scope, case)


def verify(scope, case_id, data, request=None):
    with transaction.atomic():
        case = _locked(scope, case_id)
        _require(scope.manage, "Solo la administración verifica los reportes.")
        _require_status(case, (S.REPORTED,), "El reporte ya fue verificado o el expediente está cerrado.")
        if case.info_request:
            raise Conflict("Hay una solicitud de información pendiente; espera a que el reporte se complete.")
        if data.get("resident_id"):
            _, case.resident, _ = _validate_relations(scope, case.unit_id, data["resident_id"])
        if case.resident_id is None:
            raise ValidationError({"resident_id": "Indica el residente involucrado antes de verificar."})
        if not case.evidences.exists() and not data.get("without_evidence"):
            raise ValidationError({"without_evidence": "El reporte no tiene evidencias. Solicita completarlas o "
                                                       "confirma explícitamente que se verifica sin evidencia."})
        before = _snapshot(case)
        case.rule_reference = data["rule_reference"].strip()
        case.verification_notes = data.get("notes", "").strip()
        case.status = S.VERIFIED
        case.save()
    _audit(request, case, "CU42_VERIFIED", f"Se relacionó el reporte con la regla: {case.rule_reference}",
           before, _snapshot(case))
    return case_detail(scope, case)


def notify(scope, case_id, data, request=None):
    with transaction.atomic():
        case = _locked(scope, case_id)
        _require(scope.manage, "Solo la administración notifica al residente.")
        _require_status(case, (S.VERIFIED,), "Solo se notifican expedientes verificados.")
        deadline = data.get("defense_deadline")
        if deadline and deadline <= timezone.now():
            raise ValidationError({"defense_deadline": "El plazo para descargos debe ser posterior a este momento."})
        recipients = _resident_user_ids(case.resident)
        if not recipients:
            raise Conflict("El residente no tiene una cuenta activa para recibir la notificación.")
        before = _snapshot(case)
        case.defense_deadline = deadline
        case.status = S.NOTIFIED
        case.save()
    deadline_text = timezone.localtime(deadline).strftime("%d/%m/%Y %H:%M") if deadline else "sin plazo definido"
    _audit(request, case, "CU42_NOTIFIED", f"Se notificó al residente; plazo para descargos: {deadline_text}.",
           before, {**_snapshot(case), "recipients": len(recipients)})
    _notify(recipients, case, "INFRACTION_NOTICE", f"Expediente INF-{case.pk:05d}: {case.reason}",
            f"Se registró una posible infracción ({case.rule_reference}). Puedes presentar tu descargo "
            f"({deadline_text}). {data.get('message', '').strip()}".strip())
    return case_detail(scope, case)


# ---------------------------------------------------------------- descargos

def submit_defense(scope, case_id, statement, files=(), request=None):
    uploads = [_validate_upload(f) for f in files]
    stored = []
    try:
        with transaction.atomic():
            case = _locked(scope, case_id)
            if not _is_party(scope, case):
                raise NotFound("El expediente no existe o no te corresponde.")
            _require_status(case, (S.NOTIFIED, S.IN_REVIEW), "El expediente ya no admite descargos.")
            if case.defense_deadline and case.defense_deadline < timezone.now():
                raise Conflict("El plazo para presentar descargos ya venció.")
            _check_file_count(case.evidences.count(), len(uploads))
            defense = CaseDefense.objects.create(case=case, resident=scope.resident, author=scope.user,
                                                 statement=statement.strip())
            for upload, name in uploads:
                stored.append(_store(scope, case, upload, name, CaseEvidence.Kind.DEFENSE, defense))
            before = _snapshot(case)
            if case.status == S.NOTIFIED:
                case.status = S.IN_REVIEW
                case.save(update_fields=["status", "updated_at"])
    except Exception:
        for evidence in stored:
            _delete_file(evidence.file_path)
        raise
    _audit(request, case, "CU42_DEFENSE_SUBMITTED",
           f"El residente presentó su descargo con {len(stored)} documento(s).", before, _snapshot(case))
    managers = User.objects.filter(
        tenant_memberships__condominium=scope.tenant, tenant_memberships__is_active=True, is_active=True,
        is_approved=True, role__permissions__code=MANAGE_PERMISSION, role__permissions__is_active=True,
    ).distinct().values_list("pk", flat=True)
    _notify(list(managers), case, "INFRACTION_DEFENSE", f"Descargo recibido en INF-{case.pk:05d}",
            f"{_name(scope.resident.person)} presentó su descargo.")
    return case_detail(scope, case)


# ---------------------------------------------------------------- revisión y decisión

def start_review(scope, case_id, request=None):
    with transaction.atomic():
        case = _locked(scope, case_id)
        _require(scope.manage, "Solo la administración pasa expedientes a revisión.")
        _require_status(case, (S.NOTIFIED,), "Solo se pasan a revisión expedientes notificados.")
        if case.defense_deadline is None or case.defense_deadline >= timezone.now():
            raise Conflict("El plazo para descargos sigue abierto (o no fue definido): el expediente pasa a revisión "
                           "cuando el residente presenta su descargo o vence el plazo.")
        before = _snapshot(case)
        case.status = S.IN_REVIEW
        case.save(update_fields=["status", "updated_at"])
    _audit(request, case, "CU42_REVIEW_STARTED", "Venció el plazo sin descargo; el expediente pasa a revisión.",
           before, _snapshot(case))
    return case_detail(scope, case)


def resolve(scope, case_id, data, request=None):
    with transaction.atomic():
        case = _locked(scope, case_id)
        _require(scope.resolve, "Solo una autoridad habilitada puede resolver expedientes.")
        if "resolve" not in allowed_actions(scope, case):
            raise Conflict("El expediente debe estar en revisión (con descargo o con el plazo vencido) para resolverse.")
        before = _snapshot(case)
        case.status, case.outcome = S.RESOLVED, data["outcome"]
        case.resolution, case.measures = data["resolution"].strip(), data.get("measures", "").strip()
        case.decided_by, case.decided_at = scope.user, timezone.now()
        case.save()
    _audit(request, case, "CU42_RESOLVED", f"Resolución: {case.get_outcome_display()}.", before,
           {**_snapshot(case), "outcome": case.outcome})
    _notify(_resident_user_ids(case.resident) + [case.reported_by_id], case, "INFRACTION_RESOLVED",
            f"Resolución del expediente INF-{case.pk:05d}", f"{case.get_outcome_display()}. {case.resolution}")
    return case_detail(scope, case)


def archive(scope, case_id, reason, request=None):
    with transaction.atomic():
        case = _locked(scope, case_id)
        _require(scope.resolve, "Solo una autoridad habilitada puede archivar expedientes.")
        if case.is_final:
            raise Conflict("El expediente ya está finalizado y no puede modificarse.")
        was_notified = case.status in (S.NOTIFIED, S.IN_REVIEW)
        before = _snapshot(case)
        case.status, case.resolution = S.ARCHIVED, reason.strip()
        case.decided_by, case.decided_at = scope.user, timezone.now()
        case.save()
    _audit(request, case, "CU42_ARCHIVED", f"Expediente archivado: {case.resolution}"[:240], before, _snapshot(case))
    recipients = [case.reported_by_id] + (_resident_user_ids(case.resident) if was_notified and case.resident_id else [])
    _notify(recipients, case, "INFRACTION_ARCHIVED", f"Expediente INF-{case.pk:05d} archivado", case.resolution)
    return case_detail(scope, case)
