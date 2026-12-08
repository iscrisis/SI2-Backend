"""CU39: ocupación estimada y simulacros de evacuación.

Ocupación estimada (solo lectura sobre `AccessEvent`, CU11):

* Se consideran movimientos aprobados (entradas y salidas) de los últimos
  `LOOKBACK_DAYS` días del condominio activo.
* Cada movimiento se asigna a una identidad estable, en este orden: persona
  (la del evento o el visitante de su autorización), autorización de visita,
  documento del visitante. Así una misma persona nunca se cuenta dos veces.
* Una identidad está presente si su último movimiento es una entrada ocurrida
  dentro de `PRESENCE_WINDOW_HOURS`. Las entradas más antiguas sin salida se
  informan como registros incompletos y no se suman a la ocupación.
* Los movimientos sin identidad, rechazados o en revisión manual tampoco se
  suman y se informan aparte.
"""

from collections import Counter
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import APIException, NotFound

from auditlog.services import record_audit_event
from condominiums.models import Condominium, Resident, Staff
from security.models import AccessEvent

from ..cu40_investigacion_eventos.sources import access_scope
from .models import EvacuationDrill, EvacuationRollCallEntry, OccupancySetting

LOOKBACK_DAYS = 30
PRESENCE_WINDOW_HOURS = 24
MOVEMENT_LIMIT = 20000
WARNING_RATIO = 0.8
HISTORY_LIMIT = 50


class Conflict(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = "La operación entra en conflicto con el estado actual."
    default_code = "conflict"


def _normalized_document(value):
    return "".join((value or "").split()).upper()


def _identity(event):
    person = event.person or (event.authorization.visitor_person if event.authorization_id else None)
    if person is not None:
        return f"person:{person.pk}", person
    if event.authorization_id:
        return f"authorization:{event.authorization_id}", None
    document = _normalized_document(event.visitor_document_number)
    if document:
        return f"document:{document}", None
    return None, None


def _latest_movement_per_identity(events):
    """Último movimiento aprobado de cada identidad (deduplicación) y lo que no se puede atribuir."""
    last, incomplete = {}, Counter()
    for event in events:
        if event.validation_result != AccessEvent.Result.APPROVED:
            incomplete["not_approved"] += 1
            continue
        key, person = _identity(event)
        if key is None:
            incomplete["unidentified"] += 1
            continue
        last[key] = (event, person)
    return last, incomplete


def _kind(event, person, people):
    if person is not None and person.pk in people["residents"]:
        return EvacuationRollCallEntry.Kind.RESIDENT
    if person is not None and person.pk in people["staff"]:
        return EvacuationRollCallEntry.Kind.STAFF
    if event.authorization_id or event.visitor_name or event.visitor_document_number:
        return EvacuationRollCallEntry.Kind.VISITOR
    return EvacuationRollCallEntry.Kind.OTHER


def _present_row(key, event, person, people, now):
    authorization = event.authorization if event.authorization_id else None
    unit = event.unit or (authorization.unit if authorization else None)
    kind = _kind(event, person, people)
    expired = bool(authorization and authorization.valid_until and authorization.valid_until < now)
    return {
        "identity_key": key,
        "person": {"id": person.pk, "name": person.full_name} if person else None,
        "display_name": (person.full_name if person else event.visitor_name) or "Visitante sin nombre",
        "kind": kind,
        "kind_label": EvacuationRollCallEntry.Kind(kind).label,
        "unit_code": unit.code if unit else "",
        "entered_at": event.occurred_at,
        "access_event_id": event.pk,
        "flags": ["visit_expired"] if expired else [],
    }


def estimate_presence(tenant, now=None):
    """Personas estimadas dentro del condominio y los registros que no permiten concluir."""
    now = now or timezone.now()
    window_start = now - timedelta(hours=PRESENCE_WINDOW_HOURS)
    events = list(
        access_scope(tenant.pk, None)
        .filter(occurred_at__gte=now - timedelta(days=LOOKBACK_DAYS), occurred_at__lte=now,
                event_type__in=(AccessEvent.Type.ENTRY, AccessEvent.Type.EXIT))
        .order_by("occurred_at", "pk")[:MOVEMENT_LIMIT]
    )
    people = {
        "residents": set(Resident.objects.all_tenants().filter(condominium=tenant).values_list("person_id", flat=True)),
        "staff": set(Staff.objects.all_tenants().filter(condominium=tenant).values_list("person_id", flat=True)),
    }
    last, incomplete = _latest_movement_per_identity(events)
    present = []
    for key, (event, person) in last.items():
        if event.event_type != AccessEvent.Type.ENTRY:
            continue
        if event.occurred_at < window_start:
            incomplete["stale_entries"] += 1
            continue
        present.append(_present_row(key, event, person, people, now))
    present.sort(key=lambda row: row["entered_at"], reverse=True)
    return present, {
        "stale_entries": incomplete["stale_entries"],
        "unidentified": incomplete["unidentified"],
        "not_approved": incomplete["not_approved"],
        "truncated": len(events) >= MOVEMENT_LIMIT,
    }


def capacity_status(occupancy, capacity):
    if not capacity:
        return {"level": "unconfigured", "percentage": None,
                "message": "Configura el aforo máximo para controlar la ocupación."}
    percentage = round(occupancy * 100 / capacity, 1)
    if occupancy > capacity:
        return {"level": "exceeded", "percentage": percentage,
                "message": f"Aforo superado: {occupancy - capacity} persona(s) por encima del máximo."}
    if occupancy == capacity:
        return {"level": "full", "percentage": percentage, "message": "Se alcanzó el aforo máximo."}
    if occupancy >= capacity * WARNING_RATIO:
        return {"level": "warning", "percentage": percentage,
                "message": f"Ocupación al {percentage}% del aforo máximo."}
    return {"level": "normal", "percentage": percentage, "message": "Ocupación dentro del aforo."}


def _drill_counts(drill):
    total = getattr(drill, "total_entries", None)
    confirmed = getattr(drill, "confirmed_entries", None)
    if total is None:
        total = drill.entries.count()
        confirmed = drill.entries.filter(confirmed_at__isnull=False).count()
    return {"total": total, "confirmed": confirmed, "pending": total - confirmed}


def _user(user):
    if user is None:
        return None
    return {"id": user.pk, "name": user.full_name or user.email}


def drill_summary(drill):
    return {
        "id": drill.pk,
        "status": drill.status,
        "status_label": drill.get_status_display(),
        "notes": drill.notes,
        "started_at": drill.started_at,
        "started_by": _user(drill.started_by),
        "finished_at": drill.finished_at,
        "finished_by": _user(drill.finished_by),
        "capacity_at_start": drill.capacity_at_start,
        "counts": _drill_counts(drill),
    }


def entry_payload(entry):
    return {
        "id": entry.pk,
        "person": {"id": entry.person_id, "name": entry.display_name} if entry.person_id else None,
        "display_name": entry.display_name,
        "kind": entry.kind,
        "kind_label": entry.get_kind_display(),
        "unit_code": entry.unit_code,
        "entered_at": entry.entered_at,
        "confirmed": entry.confirmed_at is not None,
        "confirmed_at": entry.confirmed_at,
        "confirmed_by": _user(entry.confirmed_by),
    }


def _drills(tenant):
    return EvacuationDrill.objects.filter(condominium=tenant).select_related("started_by__person", "finished_by__person")


def occupancy(tenant):
    present, incomplete = estimate_presence(tenant)
    setting = OccupancySetting.objects.filter(condominium=tenant).first()
    capacity = setting.max_occupancy if setting else None
    active = _drills(tenant).filter(status=EvacuationDrill.Status.ACTIVE).first()
    return {
        "condominium": {"id": tenant.pk, "name": tenant.name, "timezone": tenant.timezone},
        "estimated": True,
        "as_of": timezone.now(),
        "occupancy": len(present),
        "capacity": capacity,
        "capacity_updated_at": setting.updated_at if setting else None,
        **capacity_status(len(present), capacity),
        "by_kind": dict(Counter(row["kind"] for row in present)),
        "present": present,
        "incomplete": incomplete,
        "method": {
            "lookback_days": LOOKBACK_DAYS,
            "presence_window_hours": PRESENCE_WINDOW_HOURS,
            "description": (
                "Estimación basada en las entradas y salidas aprobadas de portería. Cada persona se cuenta una vez; "
                f"las entradas de hace más de {PRESENCE_WINDOW_HOURS} horas sin salida registrada se informan como "
                "incompletas y no se suman."
            ),
        },
        "active_drill": drill_summary(active) if active else None,
    }


def set_capacity(tenant, user, max_occupancy, request=None):
    with transaction.atomic():
        setting = OccupancySetting.objects.select_for_update().filter(condominium=tenant).first()
        before = setting.max_occupancy if setting else None
        if setting is None:
            setting = OccupancySetting(condominium=tenant)
        setting.max_occupancy = max_occupancy
        setting.updated_by = user
        setting.save()
        record_audit_event(
            action_code="security.occupancy.capacity_updated", resource_type="OccupancySetting", resource_id=setting.pk,
            description=f"Aforo máximo actualizado de {before if before is not None else 'sin configurar'} a {max_occupancy}.",
            actor_user=user, before_data={"max_occupancy": before}, after_data={"max_occupancy": max_occupancy},
            request=request,
        )
    return setting


def start_drill(tenant, user, notes="", request=None):
    with transaction.atomic():
        # Serializa los inicios concurrentes del mismo condominio.
        Condominium.objects.select_for_update().filter(pk=tenant.pk).first()
        if EvacuationDrill.objects.filter(condominium=tenant, status=EvacuationDrill.Status.ACTIVE).exists():
            raise Conflict("Ya hay un simulacro en curso en este condominio. Finalízalo antes de iniciar otro.")
        present, _ = estimate_presence(tenant)
        setting = OccupancySetting.objects.filter(condominium=tenant).first()
        try:
            with transaction.atomic():
                drill = EvacuationDrill.objects.create(
                    condominium=tenant, started_by=user, notes=(notes or "").strip()[:300],
                    capacity_at_start=setting.max_occupancy if setting else None,
                )
        except IntegrityError as exc:
            raise Conflict("Ya hay un simulacro en curso en este condominio.") from exc
        EvacuationRollCallEntry.objects.bulk_create([
            EvacuationRollCallEntry(
                drill=drill, identity_key=row["identity_key"], person_id=row["person"]["id"] if row["person"] else None,
                display_name=row["display_name"][:220], kind=row["kind"], unit_code=row["unit_code"][:40],
                entered_at=row["entered_at"], source_access_event_id=row["access_event_id"],
            )
            for row in present
        ])
        record_audit_event(
            action_code="security.evacuation.started", resource_type="EvacuationDrill", resource_id=drill.pk,
            description=f"Simulacro de evacuación iniciado con {len(present)} persona(s) en la lista.",
            actor_user=user, after_data={"people": len(present), "capacity": drill.capacity_at_start}, request=request,
        )
    return drill


def _locked_active_drill(tenant, drill_id):
    drill = EvacuationDrill.objects.select_for_update().filter(condominium=tenant, pk=drill_id).first()
    if drill is None:
        raise NotFound("El simulacro no existe en el condominio activo.")
    if drill.status != EvacuationDrill.Status.ACTIVE:
        raise Conflict("El simulacro ya finalizó; sus resultados no se pueden modificar.")
    return drill


def confirm_entry(tenant, user, drill_id, entry_id, request=None):
    with transaction.atomic():
        drill = _locked_active_drill(tenant, drill_id)
        entry = EvacuationRollCallEntry.objects.select_for_update().filter(drill=drill, pk=entry_id).first()
        if entry is None:
            raise NotFound("La persona no está en la lista de este simulacro.")
        if entry.confirmed_at is not None:
            raise Conflict("La evacuación de esta persona ya fue confirmada.")
        entry.confirmed_at = timezone.now()
        entry.confirmed_by = user
        entry.save(update_fields=["confirmed_at", "confirmed_by"])
        record_audit_event(
            action_code="security.evacuation.confirmed", resource_type="EvacuationRollCallEntry", resource_id=entry.pk,
            description=f"Evacuación confirmada de {entry.display_name} (simulacro #{drill.pk}).",
            actor_user=user, after_data={"drill": drill.pk, "entry": entry.pk}, request=request,
        )
    return entry


def finish_drill(tenant, user, drill_id, request=None):
    with transaction.atomic():
        drill = _locked_active_drill(tenant, drill_id)
        drill.status = EvacuationDrill.Status.FINISHED
        drill.finished_at = timezone.now()
        drill.finished_by = user
        drill.save(update_fields=["status", "finished_at", "finished_by"])
        counts = _drill_counts(drill)
        record_audit_event(
            action_code="security.evacuation.finished", resource_type="EvacuationDrill", resource_id=drill.pk,
            description=(f"Simulacro de evacuación finalizado: {counts['confirmed']} de {counts['total']} "
                         f"persona(s) confirmadas, {counts['pending']} pendiente(s)."),
            actor_user=user, after_data=counts, request=request,
        )
    return drill


def history(tenant):
    drills = _drills(tenant).annotate(
        total_entries=Count("entries"),
        confirmed_entries=Count("entries", filter=Q(entries__confirmed_at__isnull=False)),
    ).order_by("-started_at", "-pk")[:HISTORY_LIMIT]
    return [drill_summary(drill) for drill in drills]


def drill_detail(tenant, drill_id, search="", status_filter="", kind=""):
    drill = _drills(tenant).filter(pk=drill_id).first()
    if drill is None:
        raise NotFound("El simulacro no existe en el condominio activo.")
    entries = drill.entries.select_related("confirmed_by__person")
    if search:
        entries = entries.filter(Q(display_name__icontains=search) | Q(unit_code__icontains=search))
    if status_filter == "confirmed":
        entries = entries.filter(confirmed_at__isnull=False)
    elif status_filter == "pending":
        entries = entries.filter(confirmed_at__isnull=True)
    if kind:
        entries = entries.filter(kind=kind)
    return {**drill_summary(drill), "entries": [entry_payload(entry) for entry in entries]}
