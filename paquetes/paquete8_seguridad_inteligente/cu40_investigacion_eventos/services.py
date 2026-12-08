"""CU40: orquestación de la investigación (consulta, reglas y resumen)."""

from collections import Counter
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError

from accounts.models import Person
from condominiums.models import Resident, Staff, Unit
from security.models import AccessEvent

from . import rules
from .sources import RESULT_LABELS, SOURCES, access_scope, normalize_access

DEFAULT_RANGE_DAYS = 7
MAX_RANGE_DAYS = 92
SOURCE_LIMIT = 300
EXIT_LOOKUP_LIMIT = 5000
OPTION_LIMIT = 500
HIDDEN_FIELD_TYPES = {"BinaryField", "JSONField"}
HIDDEN_FIELDS = {"captured_image", "reference_image", "embedding", "qr_token_hash", "scanned_token_hash",
                 "payload", "evidence", "before_data", "after_data", "user_agent", "ip_address"}


def tenant_zone(tenant):
    try:
        return ZoneInfo(tenant.timezone or "America/La_Paz")
    except Exception:  # zona mal configurada en el condominio
        return ZoneInfo("America/La_Paz")


def available_sources(user):
    return [source for source in SOURCES.values() if source.requires is None or source.requires(user)]


def tenant_people(tenant):
    """Personas relacionadas con el condominio: residentes, personal y visitantes."""
    visit_people = Person.objects.filter(
        Q(visit_authorizations__unit__sector__condominium=tenant)
        | Q(visit_authorizations__unit__isnull=True,
            visit_authorizations__authorized_by_resident__condominium=tenant)
    )
    return Person.objects.filter(
        Q(resident__condominium=tenant) | Q(staff__condominium=tenant) | Q(pk__in=visit_people.values("pk"))
    ).distinct()


def tenant_units(tenant):
    return Unit.objects.all_tenants().filter(sector__condominium=tenant)


def options(tenant, user):
    zone = tenant_zone(tenant)
    today = timezone.localdate(timezone=zone)
    residents = set(Resident.objects.all_tenants().filter(condominium=tenant).values_list("person_id", flat=True))
    staff = set(Staff.objects.all_tenants().filter(condominium=tenant).values_list("person_id", flat=True))
    people = []
    for person in tenant_people(tenant).order_by("last_name", "first_name")[:OPTION_LIMIT]:
        kind = "Residente" if person.pk in residents else "Personal" if person.pk in staff else "Visitante"
        people.append({"id": person.pk, "name": person.full_name, "kind": kind})
    units = [{"id": unit.pk, "code": unit.code} for unit in tenant_units(tenant).order_by("code")[:OPTION_LIMIT]]
    return {
        "condominium": {"id": tenant.pk, "name": tenant.name, "timezone": str(zone)},
        "defaults": {"date_from": (today - timedelta(days=DEFAULT_RANGE_DAYS - 1)).isoformat(), "date_to": today.isoformat()},
        "limits": {"max_range_days": MAX_RANGE_DAYS, "events_per_source": SOURCE_LIMIT},
        "people": people,
        "units": units,
        "sources": [{"key": source.key, "label": source.label} for source in available_sources(user)],
        "rules": [{"key": key, "label": label} for key, label in rules.RULES],
    }


def resolve_filters(tenant, data):
    zone = tenant_zone(tenant)
    today = timezone.localdate(timezone=zone)
    date_to = data.get("date_to") or today
    date_from = data.get("date_from") or (date_to - timedelta(days=DEFAULT_RANGE_DAYS - 1))
    if date_from > date_to:
        raise ValidationError({"date_to": ["La fecha final debe ser igual o posterior a la inicial."]})
    if (date_to - date_from).days + 1 > MAX_RANGE_DAYS:
        raise ValidationError({"date_from": [f"El rango máximo de una investigación es de {MAX_RANGE_DAYS} días."]})

    person = None
    if data.get("person"):
        person = tenant_people(tenant).filter(pk=data["person"]).first()
        if person is None:
            raise ValidationError({"person": ["La persona no pertenece al condominio activo."]})
    unit = None
    if data.get("unit"):
        unit = tenant_units(tenant).filter(pk=data["unit"]).first()
        if unit is None:
            raise ValidationError({"unit": ["La unidad no pertenece al condominio activo."]})

    start = datetime.combine(date_from, time.min, tzinfo=zone)
    end = datetime.combine(date_to + timedelta(days=1), time.min, tzinfo=zone)
    return {"date_from": date_from, "date_to": date_to, "start": start, "end": end, "person": person, "unit": unit}


def collect(tenant, user, filters):
    person_id = filters["person"].pk if filters["person"] else None
    unit_id = filters["unit"].pk if filters["unit"] else None
    events, by_source, notes = [], [], []
    for source in SOURCES.values():
        if source.requires is not None and not source.requires(user):
            notes.append(f"La fuente «{source.label}» no está disponible para tu rol.")
            continue
        if (person_id and not source.person_filter) or (unit_id and not source.unit_filter):
            notes.append(f"La fuente «{source.label}» se omitió porque sus registros no se pueden relacionar con "
                         "la persona o unidad filtrada.")
            continue
        queryset = source.scope(tenant.pk, user).filter(
            **{f"{source.time_field}__gte": filters["start"], f"{source.time_field}__lt": filters["end"]}
        )
        if source.apply_filter is not None:
            queryset = source.apply_filter(queryset, person_id, unit_id)
        total = queryset.count()
        records = list(queryset.order_by(f"-{source.time_field}", "-pk")[:SOURCE_LIMIT])
        truncated = total > SOURCE_LIMIT
        if truncated:
            notes.append(f"«{source.label}» tiene {total} registros; se analizaron los {SOURCE_LIMIT} más recientes. "
                         "Acota el rango de fechas para revisar el resto.")
        events.extend(source.normalize(record) for record in records)
        by_source.append({"source": source.key, "label": source.label, "count": len(records), "total": total,
                          "truncated": truncated})
    events.sort(key=lambda event: (event.occurred_at, event.id))
    return events, by_source, notes


def later_exits(tenant, user, events):
    """Salidas posteriores a la entrada más antigua, aunque caigan fuera del rango."""
    entries = [event.occurred_at for event in events
               if event.meta.get("kind") == "access" and event.meta.get("event_type") == "ENTRY"]
    if not entries:
        return []
    queryset = access_scope(tenant.pk, user).filter(event_type=AccessEvent.Type.EXIT, occurred_at__gt=min(entries))
    return [normalize_access(record) for record in queryset.order_by("occurred_at")[:EXIT_LOOKUP_LIMIT]]


def _filters_phrase(filters):
    parts = []
    if filters["person"]:
        parts.append(f"la persona {filters['person'].full_name}")
    if filters["unit"]:
        parts.append(f"la unidad {filters['unit'].code}")
    return f" para {' y '.join(parts)}" if parts else ""


def summary_text(tenant, filters, events, by_source, findings):
    period = f"entre el {filters['date_from']:%d/%m/%Y} y el {filters['date_to']:%d/%m/%Y}"
    scope = _filters_phrase(filters)
    if not events:
        return (f"No se encontraron eventos {period}{scope} en {tenant.name}. "
                "No hay evidencia suficiente para identificar patrones de riesgo.")
    sources_with_data = [row for row in by_source if row["count"]]
    top = max(sources_with_data, key=lambda row: row["count"])
    negatives = sum(1 for event in events if event.data["result"] in ("denied", "failed"))
    text = (f"Se analizaron {len(events)} eventos de {len(sources_with_data)} fuente(s) {period}{scope} en "
            f"{tenant.name}. La mayor actividad proviene de {top['label'].lower()} ({top['count']}). ")
    text += (f"{negatives} evento(s) fueron rechazados o fallidos. " if negatives
             else "No hubo eventos rechazados ni fallidos. ")
    if findings:
        levels = Counter(finding["level"] for finding in findings)
        detail = ", ".join(f"{levels[level]} de {rules.LEVEL_LABELS[level].lower()}"
                           for level in ("high", "medium", "low") if levels[level])
        main = findings[0]
        text += (f"Se detectaron {len(findings)} patrón(es) para revisión ({detail}). El más relevante: "
                 f"«{main['title']}», con {main['event_count']} evento(s) relacionados. ")
    else:
        text += "Ningún patrón superó los umbrales de revisión; los registros no permiten concluir un riesgo. "
    text += "Los hallazgos son indicadores para revisión humana y no constituyen prueba de una infracción."
    return text


def investigate(tenant, user, data):
    filters = resolve_filters(tenant, data)
    events, by_source, notes = collect(tenant, user, filters)
    findings = rules.detect(events, later_exits(tenant, user, events))
    results = Counter(event.data["result"] for event in events)
    levels = Counter(finding["level"] for finding in findings)
    return {
        "condominium": {"id": tenant.pk, "name": tenant.name, "timezone": str(tenant_zone(tenant))},
        "filters": {
            "date_from": filters["date_from"].isoformat(),
            "date_to": filters["date_to"].isoformat(),
            "person": {"id": filters["person"].pk, "name": filters["person"].full_name} if filters["person"] else None,
            "unit": {"id": filters["unit"].pk, "code": filters["unit"].code} if filters["unit"] else None,
        },
        "summary": {
            "total_events": len(events),
            "by_source": by_source,
            "by_result": [{"result": key, "label": RESULT_LABELS[key], "count": results[key]}
                          for key in RESULT_LABELS if results[key]],
            "findings_by_level": {level: levels[level] for level in ("high", "medium", "low")},
            "text": summary_text(tenant, filters, events, by_source, findings),
            "notes": notes,
            "has_sufficient_evidence": bool(events),
        },
        "findings": findings,
        "events": [event.data for event in events],
    }


def _field_value(record, field):
    if field.is_relation:
        related = getattr(record, field.name, None)
        return str(related) if related is not None else None
    value = getattr(record, field.attname)
    if hasattr(record, f"get_{field.name}_display") and field.choices:
        return getattr(record, f"get_{field.name}_display")()
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def event_detail(tenant, user, source_key, pk):
    """Detalle de solo lectura del registro original, dentro del condominio activo."""
    source = SOURCES.get(source_key)
    if source is None or (source.requires is not None and not source.requires(user)):
        raise NotFound("Fuente de evento no disponible.")
    record = source.scope(tenant.pk, user).filter(pk=pk).first()
    if record is None:
        raise NotFound("El evento no existe en el condominio activo.")
    fields = [
        {"name": field.name, "label": str(field.verbose_name).capitalize(), "value": _field_value(record, field)}
        for field in record._meta.concrete_fields
        if field.name not in HIDDEN_FIELDS and field.get_internal_type() not in HIDDEN_FIELD_TYPES
    ]
    return {"event": source.normalize(record).data, "fields": fields, "read_only": True}
