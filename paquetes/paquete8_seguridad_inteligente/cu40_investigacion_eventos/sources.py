"""CU40: fuentes de eventos, aislamiento por condominio y normalización.

Cada fuente lee un modelo existente (solo lectura) con el mismo criterio de
tenant que usa su módulo de origen y lo convierte en un evento común:

    {id, source, source_label, category, occurred_at, title, description,
     result, result_label, person, unit, reference}

`meta` acompaña a cada evento solo dentro del backend: guarda los
identificadores que usan las reglas (autorización, persona, documento, unidad,
operador). Nunca se envía al cliente.
"""

from dataclasses import dataclass, field
from typing import Callable

from django.db.models import Q

from auditlog.models import AuditEvent
from incidents.models import Incident
from paquetes.paquete3_incidencias_ia.cu32_webcam.visual_reasoning import scoped_observations
from paquetes.paquete5_servicios_comunidad.cu30_dashboard_reportes.services import access_events
from security.models import AccessEvent, FaceVerification, ShiftLogEntry, VisitAuthorization, VisitQrScan

# Prefijo de las acciones que registra el propio CU40: se excluyen de la fuente
# de auditoría para que una investigación no se analice a sí misma.
OWN_AUDIT_PREFIX = "security.investigation."

RESULT_LABELS = {
    "success": "Aprobado",
    "denied": "Denegado",
    "failed": "Fallido",
    "review": "Requiere revisión",
    "open": "Abierto",
    "closed": "Cerrado",
    "info": "Informativo",
}


@dataclass
class Event:
    data: dict
    meta: dict = field(default_factory=dict)

    @property
    def occurred_at(self):
        return self.data["occurred_at"]

    @property
    def id(self):
        return self.data["id"]


def _person(person):
    return {"id": person.pk, "name": person.full_name} if person else None


def _unit(unit):
    return {"id": unit.pk, "code": unit.code} if unit else None


def _event(source, record, *, category, occurred_at, title, description, result, person=None, unit=None,
           public_code="", meta=None):
    return Event(
        data={
            "id": f"{source}:{record.pk}",
            "source": source,
            "source_label": SOURCES[source].label,
            "category": category,
            "occurred_at": occurred_at,
            "title": title,
            "description": (description or "").strip()[:500],
            "result": result,
            "result_label": RESULT_LABELS[result],
            "person": person,
            "unit": unit,
            "reference": {
                "model": record._meta.label,
                "id": str(record.pk),
                "public_code": public_code,
            },
        },
        meta=meta or {},
    )


def _visitor_document(value):
    normalized = "".join((value or "").split()).upper()
    return normalized or None


# --------------------------------------------------------------------------- #
# Accesos (CU11) — reutiliza el aislamiento del dashboard CU30
# --------------------------------------------------------------------------- #
def access_scope(tenant_id, user):
    return AccessEvent.objects.filter(
        Q(pk__in=access_events(tenant_id).values("pk"))
        # Accesos sin unidad ni autorización (p. ej. confirmados por
        # verificación facial): pertenecen al condominio del guardia.
        | Q(unit__isnull=True, authorization__isnull=True, guard_staff__condominium_id=tenant_id)
    ).select_related("person", "unit", "authorization__unit", "authorization__visitor_person", "guard_staff__person")


def access_filter(queryset, person_id, unit_id):
    if person_id:
        queryset = queryset.filter(Q(person_id=person_id) | Q(authorization__visitor_person_id=person_id))
    if unit_id:
        queryset = queryset.filter(Q(unit_id=unit_id) | Q(unit__isnull=True, authorization__unit_id=unit_id))
    return queryset


def normalize_access(record):
    denied = record.event_type == AccessEvent.Type.DENIED or record.validation_result == AccessEvent.Result.REJECTED
    if denied:
        result = "denied"
    elif record.validation_result == AccessEvent.Result.MANUAL_REVIEW:
        result = "review"
    else:
        result = "success"
    # El visitante de una autorización es la persona del acceso aunque el
    # evento no la tenga en `person` (así lo registra la validación QR).
    person = record.person or (record.authorization.visitor_person if record.authorization else None)
    who = person.full_name if person else (record.visitor_name or "Persona no identificada")
    unit = record.unit or (record.authorization.unit if record.authorization else None)
    title = {
        AccessEvent.Type.ENTRY: "Entrada registrada",
        AccessEvent.Type.EXIT: "Salida registrada",
        AccessEvent.Type.DENIED: "Acceso denegado",
    }.get(record.event_type, "Evento de acceso")
    description = f"{who} · validación {record.get_validation_method_display().lower()}"
    if record.notes:
        description += f" · {record.notes}"
    return _event(
        "access", record, category="access", occurred_at=record.occurred_at, title=title,
        description=description, result=result, person=_person(person), unit=_unit(unit),
        meta={
            "kind": "access",
            "event_type": record.event_type,
            "denied": denied,
            "authorization_id": record.authorization_id,
            "visit_valid_until": record.authorization.valid_until if record.authorization else None,
            "person_id": person.pk if person else None,
            "document": _visitor_document(record.visitor_document_number),
            "is_visitor": bool(record.authorization_id or record.visitor_name or record.visitor_document_number),
            "unit_id": unit.pk if unit else None,
        },
    )


# --------------------------------------------------------------------------- #
# Visitas autorizadas (CU08)
# --------------------------------------------------------------------------- #
def visit_scope(tenant_id, user):
    return VisitAuthorization.objects.all_tenants().filter(
        Q(unit__sector__condominium_id=tenant_id)
        | Q(unit__isnull=True, authorized_by_resident__condominium_id=tenant_id)
    ).select_related("visitor_person", "authorized_by_resident__person", "unit")


def visit_filter(queryset, person_id, unit_id):
    if person_id:
        queryset = queryset.filter(Q(visitor_person_id=person_id) | Q(authorized_by_resident__person_id=person_id))
    if unit_id:
        queryset = queryset.filter(unit_id=unit_id)
    return queryset


def normalize_visit(record):
    status = record.status
    result = {
        VisitAuthorization.Status.CANCELLED: "closed",
        VisitAuthorization.Status.EXPIRED: "closed",
        VisitAuthorization.Status.FINISHED: "closed",
    }.get(status, "open")
    visitor = record.visitor_person.full_name if record.visitor_person else "Visitante"
    host = record.authorized_by_resident.person.full_name if record.authorized_by_resident else "residente"
    description = f"{visitor} autorizado por {host} · {record.get_status_display()}"
    if record.purpose:
        description += f" · {record.purpose}"
    return _event(
        "visit", record, category="visit", occurred_at=record.created_at, title="Visita autorizada",
        description=description, result=result, person=_person(record.visitor_person), unit=_unit(record.unit),
        meta={"kind": "visit", "authorization_id": record.pk, "person_id": record.visitor_person_id,
              "unit_id": record.unit_id},
    )


# --------------------------------------------------------------------------- #
# Validaciones QR (CU10)
# --------------------------------------------------------------------------- #
def qr_scope(tenant_id, user):
    return VisitQrScan.objects.filter(
        Q(authorization__unit__sector__condominium_id=tenant_id)
        | Q(authorization__isnull=False, authorization__unit__isnull=True,
            authorization__authorized_by_resident__condominium_id=tenant_id)
        # Códigos desconocidos no tienen autorización: son del condominio del guardia.
        | Q(authorization__isnull=True, guard_staff__condominium_id=tenant_id)
    ).select_related("authorization__visitor_person", "authorization__unit", "guard_staff__person")


def qr_filter(queryset, person_id, unit_id):
    if person_id:
        queryset = queryset.filter(authorization__visitor_person_id=person_id)
    if unit_id:
        queryset = queryset.filter(authorization__unit_id=unit_id)
    return queryset


def normalize_qr(record):
    denied = record.result != VisitQrScan.Result.VALID
    authorization = record.authorization
    visitor = authorization.visitor_person if authorization else None
    who = visitor.full_name if visitor else (record.visitor_name or "Código sin titular")
    description = f"{who} · {record.get_result_display()}"
    if record.message:
        description += f" · {record.message}"
    return _event(
        "qr", record, category="access", occurred_at=record.occurred_at,
        title="Validación QR rechazada" if denied else "Validación QR aceptada",
        description=description, result="denied" if denied else "success", person=_person(visitor),
        unit=_unit(authorization.unit if authorization else None),
        meta={
            "kind": "qr",
            "denied": denied,
            "authorization_id": record.authorization_id,
            "person_id": visitor.pk if visitor else None,
            "document": _visitor_document(record.visitor_document_number),
            "token": record.scanned_token_hash or None,
            "unit_id": authorization.unit_id if authorization else None,
        },
    )


# --------------------------------------------------------------------------- #
# Incidencias (CU18-CU21)
# --------------------------------------------------------------------------- #
def incident_scope(tenant_id, user):
    return Incident.objects.filter(condominium_id=tenant_id).select_related(
        "unit", "reporter_resident__person", "priority", "category"
    )


def incident_filter(queryset, person_id, unit_id):
    if person_id:
        queryset = queryset.filter(Q(reporter_resident__person_id=person_id) | Q(reporter_user__person_id=person_id))
    if unit_id:
        queryset = queryset.filter(unit_id=unit_id)
    return queryset


def normalize_incident(record):
    closed = record.status in (Incident.Status.RESOLVED, Incident.Status.CLOSED, Incident.Status.CANCELLED)
    parts = [record.get_status_display()]
    if record.priority_id:
        parts.append(f"prioridad {record.priority.name.lower()}")
    if record.category_id:
        parts.append(record.category.name)
    reporter = record.reporter_resident.person if record.reporter_resident else None
    return _event(
        "incident", record, category="incident", occurred_at=record.created_at,
        title=f"Incidencia {record.public_code}: {record.title}"[:160], description=" · ".join(parts),
        result="closed" if closed else "open", person=_person(reporter), unit=_unit(record.unit),
        public_code=record.public_code,
        meta={"kind": "incident", "unit_id": record.unit_id, "person_id": reporter.pk if reporter else None},
    )


# --------------------------------------------------------------------------- #
# Novedades de turno (CU14) — mismo criterio que `tenant_shifts()` de CU13
# --------------------------------------------------------------------------- #
def shift_log_scope(tenant_id, user):
    return ShiftLogEntry.objects.filter(
        shift__condominium_id=tenant_id, shift__guard_staff__condominium_id=tenant_id
    ).exclude(entry_type=ShiftLogEntry.Type.HANDOVER_NOTE).select_related("shift__guard_staff__person", "sector")


def normalize_shift_log(record):
    severe = record.severity in (ShiftLogEntry.Severity.HIGH, ShiftLogEntry.Severity.CRITICAL)
    guard = record.shift.guard_staff.person.full_name if record.shift.guard_staff_id else "guardia"
    description = f"{record.get_entry_type_display()} · severidad {record.get_severity_display().lower()} · {guard}"
    if record.description:
        description += f" · {record.description}"
    return _event(
        "shift_log", record, category="security_log", occurred_at=record.occurred_at,
        title=record.title or "Novedad de turno", description=description,
        result="review" if severe else "info",
        meta={"kind": "shift_log", "severe": severe},
    )


# --------------------------------------------------------------------------- #
# Verificaciones faciales (CU17)
# --------------------------------------------------------------------------- #
def face_scope(tenant_id, user):
    return FaceVerification.objects.filter(
        Q(condominium_id=tenant_id) | Q(condominium__isnull=True, matched_resident__condominium_id=tenant_id)
    ).defer("captured_image").select_related("matched_resident__person", "guard_staff__person")


def face_filter(queryset, person_id, unit_id):
    if person_id:
        queryset = queryset.filter(matched_resident__person_id=person_id)
    if unit_id:
        queryset = queryset.filter(
            matched_resident__unit_links__unit_id=unit_id, matched_resident__unit_links__end_date__isnull=True
        ).distinct()
    return queryset


def normalize_face(record):
    failed = record.result == FaceVerification.Result.NO_MATCH or record.human_confirmed is False
    if failed:
        result = "failed"
    elif record.result == FaceVerification.Result.REVIEW and record.human_confirmed is None:
        result = "review"
    else:
        result = "success"
    person = record.matched_resident.person if record.matched_resident else None
    score = f"{float(record.similarity_score):.2f}" if record.similarity_score is not None else "s/d"
    description = f"{person.full_name if person else 'Rostro sin coincidencia'} · {record.get_result_display()} · similitud {score}"
    if record.human_confirmed is not None:
        description += " · confirmado por operador" if record.human_confirmed else " · rechazado por operador"
    # Puesto de control: el guardia; si no hay, el usuario que operó la cámara.
    operator = None
    if record.guard_staff_id:
        operator = ("staff", record.guard_staff_id)
    elif record.confirmed_by_user_id:
        operator = ("user", record.confirmed_by_user_id)
    return _event(
        "face", record, category="biometric", occurred_at=record.verified_at,
        title="Verificación facial fallida" if failed else "Verificación facial", description=description,
        result=result, person=_person(person),
        meta={"kind": "face", "failed": failed, "person_id": person.pk if person else None, "operator": operator},
    )


# --------------------------------------------------------------------------- #
# Auditoría (CU16)
# --------------------------------------------------------------------------- #
def audit_scope(tenant_id, user):
    return AuditEvent.objects.filter(condominium_id=tenant_id).exclude(
        action_code__startswith=OWN_AUDIT_PREFIX
    ).select_related("actor_user__person")


def audit_filter(queryset, person_id, unit_id):
    if person_id:
        queryset = queryset.filter(actor_user__person_id=person_id)
    return queryset


def normalize_audit(record):
    actor = record.actor_user
    person = actor.person if actor and actor.person_id else None
    failure = any(token in record.action_code for token in ("failed", "locked", "denied"))
    who = person.full_name if person else (actor.email if actor else "Sistema")
    return _event(
        "audit", record, category="audit", occurred_at=record.occurred_at, title=record.action_code,
        description=f"{who} · {record.description or record.resource_type}",
        result="failed" if failure else "info", person=_person(person),
        meta={"kind": "audit", "person_id": person.pk if person else None},
    )


# --------------------------------------------------------------------------- #
# Observaciones de cámara (CU32) — reutiliza `scoped_observations`
# --------------------------------------------------------------------------- #
def camera_scope(tenant_id, user):
    return scoped_observations(tenant_id, user).defer("payload", "evidence").select_related("session__sector")


def normalize_camera(record):
    result = {
        "succeeded": "info",
        "failed": "failed",
    }.get(record.status, "info")
    if record.review_status not in ("", "pending") and record.review_text:
        result = "review"
    sector = record.session.sector.name if record.session.sector_id else "Sin sector"
    description = record.description or record.provider_error or f"Observación {record.get_status_display().lower()}"
    return _event(
        "camera", record, category="camera", occurred_at=record.observed_from,
        title=f"Observación de cámara · {sector}", description=description, result=result,
        meta={"kind": "camera"},
    )


@dataclass(frozen=True)
class Source:
    key: str
    label: str
    time_field: str
    scope: Callable
    normalize: Callable
    # Sin función de filtro la fuente no puede relacionarse con una persona o
    # unidad: con ese filtro activo se omite en vez de mostrar datos ajenos.
    person_filter: bool = False
    unit_filter: bool = False
    apply_filter: Callable | None = None
    requires: Callable | None = None


def can_view_audit(user):
    return bool(user.is_superuser or user.has_system_permission("manage_roles")
                or user.has_system_permission("view_audit_log"))


SOURCES = {
    source.key: source
    for source in (
        Source("access", "Accesos", "occurred_at", access_scope, normalize_access, True, True, access_filter),
        Source("visit", "Visitas", "created_at", visit_scope, normalize_visit, True, True, visit_filter),
        Source("qr", "Validaciones QR", "occurred_at", qr_scope, normalize_qr, True, True, qr_filter),
        Source("incident", "Incidencias", "created_at", incident_scope, normalize_incident, True, True, incident_filter),
        Source("shift_log", "Novedades de seguridad", "occurred_at", shift_log_scope, normalize_shift_log),
        Source("face", "Verificaciones faciales", "verified_at", face_scope, normalize_face, True, True, face_filter),
        Source("audit", "Auditoría", "occurred_at", audit_scope, normalize_audit, True, False, audit_filter,
               requires=can_view_audit),
        Source("camera", "Cámara", "observed_from", camera_scope, normalize_camera),
    )
}
