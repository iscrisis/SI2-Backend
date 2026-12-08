"""CU41 — reglas de vehículos, plazas, asignaciones y ocupación.

Todas las escrituras corren en ``transaction.atomic`` con ``select_for_update``
sobre la plaza (o el vehículo) y los índices únicos parciales del modelo actúan
como última barrera: si dos operaciones simultáneas pasan la validación, la base
rechaza la segunda y se responde 409.
"""

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import APIException, NotFound, PermissionDenied, ValidationError

from auditlog.models import AuditEvent
from auditlog.services import record_audit_event
from condominiums.models import Resident, ResidentUnit, Unit
from security.models import DemoVehicle
from security.plate import normalize_plate

from .models import ParkingSpot, SpotAssignment, SpotOccupancy
from .permissions import ParkingScope, active_unit_ids

RESOURCE_VEHICLE = "parking_vehicle"
RESOURCE_SPOT = "parking_spot"
LIST_LIMIT = 500
HISTORY_LIMIT = 150

ACTION_LABELS = {
    "CU41_VEHICLE_CREATED": "Vehículo registrado",
    "CU41_VEHICLE_UPDATED": "Vehículo actualizado",
    "CU41_VEHICLE_DEACTIVATED": "Vehículo dado de baja",
    "CU41_SPOT_CREATED": "Plaza registrada",
    "CU41_SPOT_UPDATED": "Plaza actualizada",
    "CU41_SPOT_ASSIGNED": "Plaza asignada",
    "CU41_SPOT_UNASSIGNED": "Plaza desasignada",
    "CU41_SPOT_OCCUPIED": "Ocupación registrada",
    "CU41_SPOT_RELEASED": "Plaza liberada",
}


class Conflict(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = "La operación entra en conflicto con el estado actual."
    default_code = "conflict"


# ---------------------------------------------------------------- utilidades

def _name(person):
    return (getattr(person, "full_name", "") or str(person or "")).strip()


def _user(user):
    return {"id": user.pk, "name": user.full_name or user.email} if user else None


def _tenant_units(tenant):
    return Unit.objects.all_tenants().filter(sector__condominium=tenant)


def _audit(request, action, resource, pk, description, before=None, after=None):
    record_audit_event(action_code=action, resource_type=resource, resource_id=pk, description=description[:240],
                       before_data=before, after_data=after, request=request)


def _require_manage_parking(scope):
    if not scope.manage_parking:
        raise PermissionDenied("Solo la administración del condominio puede modificar plazas y asignaciones.")


def _require_operate(scope):
    if not scope.can_operate:
        raise PermissionDenied("Solo seguridad o la administración pueden registrar la ocupación de plazas.")


def _locked_spot(scope, spot_id):
    spot = ParkingSpot.objects.select_for_update().filter(condominium=scope.tenant, pk=spot_id).first()
    if spot is None:
        raise NotFound("La plaza no existe en el condominio activo.")
    return spot


# ---------------------------------------------------------------- representación

def vehicle_payload(vehicle, spots_by_unit=None, occupancy=None):
    spots = (spots_by_unit or {}).get(vehicle.unit_id, []) if vehicle.unit_id else []
    return {
        "id": vehicle.pk,
        "plate": vehicle.plate,
        "vehicle_type": vehicle.vehicle_type,
        "vehicle_type_label": vehicle.get_vehicle_type_display(),
        "brand": vehicle.brand,
        "model": vehicle.model,
        "color": vehicle.color,
        "description": vehicle.description,
        "is_active": vehicle.is_active,
        "resident": {"id": vehicle.resident_id, "name": _name(vehicle.resident.person)} if vehicle.resident_id else None,
        "unit": {"id": vehicle.unit_id, "code": vehicle.unit.code} if vehicle.unit_id else None,
        "authorized_spots": spots,
        "current_spot": {"id": occupancy.spot_id, "code": occupancy.spot.code, "entered_at": occupancy.entered_at}
        if occupancy else None,
        "created_at": vehicle.created_at,
        "updated_at": vehicle.updated_at,
        "deactivated_at": vehicle.deactivated_at,
    }


def _spot_state(spot, assignment, occupancy):
    if occupancy:
        return "OCCUPIED", "Ocupada"
    if not spot.is_active:
        return "INACTIVE", "Inactiva"
    if assignment:
        return "ASSIGNED", "Asignada · libre"
    return "AVAILABLE", "Disponible"


def spot_payload(spot, assignment=None, occupancy=None, authorized=None):
    state, label = _spot_state(spot, assignment, occupancy)
    return {
        "id": spot.pk,
        "code": spot.code,
        "location": spot.location,
        "is_active": spot.is_active,
        "state": state,
        "state_label": label,
        "assignment": {
            "id": assignment.pk, "unit": {"id": assignment.unit_id, "code": assignment.unit.code},
            "started_at": assignment.started_at, "notes": assignment.notes,
        } if assignment else None,
        "occupancy": {
            "id": occupancy.pk, "entered_at": occupancy.entered_at,
            "vehicle": {"id": occupancy.vehicle_id, "plate": occupancy.vehicle.plate},
            "registered_by": _user(occupancy.registered_by),
        } if occupancy else None,
        "authorized_vehicles": authorized if authorized is not None else [],
    }


def _active_maps(tenant, spot_ids=None):
    assignments = SpotAssignment.objects.filter(condominium=tenant, ended_at__isnull=True).select_related("unit")
    occupancies = SpotOccupancy.objects.filter(condominium=tenant, released_at__isnull=True).select_related(
        "vehicle", "spot", "registered_by__person")
    if spot_ids is not None:
        assignments = assignments.filter(spot_id__in=spot_ids)
        occupancies = occupancies.filter(spot_id__in=spot_ids)
    return {a.spot_id: a for a in assignments}, {o.spot_id: o for o in occupancies}


def _authorized_by_unit(tenant, unit_ids):
    result = {}
    vehicles = DemoVehicle.objects.filter(condominium=tenant, is_active=True, unit_id__in=unit_ids).order_by("plate")
    for vehicle in vehicles:
        result.setdefault(vehicle.unit_id, []).append({"id": vehicle.pk, "plate": vehicle.plate,
                                                       "label": vehicle.get_vehicle_type_display()})
    return result


def _spots_by_unit(tenant, unit_ids):
    result = {}
    rows = (SpotAssignment.objects.filter(condominium=tenant, ended_at__isnull=True, unit_id__in=unit_ids)
            .select_related("spot").order_by("spot__code"))
    for row in rows:
        result.setdefault(row.unit_id, []).append({"id": row.spot_id, "code": row.spot.code})
    return result


# ---------------------------------------------------------------- opciones y resumen

def options(scope: ParkingScope):
    units = _tenant_units(scope.tenant).filter(status=Unit.Status.ACTIVE).order_by("code")
    residents = Resident.objects.all_tenants().filter(condominium=scope.tenant, status=Resident.Status.ACTIVE)
    if not scope.manage_vehicles:
        units = units.filter(pk__in=scope.unit_ids)
        residents = residents.filter(pk=scope.resident.pk) if scope.resident else residents.none()
    links = {}
    for link in (ResidentUnit.objects.all_tenants().filter(resident__in=residents, end_date__isnull=True,
                                                            unit__sector__condominium=scope.tenant)):
        links.setdefault(link.resident_id, []).append(link.unit_id)
    return {
        "units": [{"id": u.pk, "code": u.code} for u in units],
        "residents": [
            {"id": r.pk, "name": _name(r.person), "unit_ids": links.get(r.pk, [])}
            for r in residents.select_related("person").order_by("person__last_name", "person__first_name")
        ],
        "vehicle_types": [{"value": v, "label": label} for v, label in DemoVehicle.Type.choices],
        "permissions": {
            "manage_parking": scope.manage_parking,
            "manage_vehicles": scope.manage_vehicles,
            "operate": scope.can_operate,
            "resident": bool(scope.unit_ids) and not scope.sees_all,
            "history": scope.sees_all,
        },
    }


def summary(scope: ParkingScope):
    spots = ParkingSpot.objects.filter(condominium=scope.tenant)
    vehicles = DemoVehicle.objects.filter(condominium=scope.tenant, is_active=True)
    if not scope.sees_all:
        assigned = SpotAssignment.objects.filter(condominium=scope.tenant, ended_at__isnull=True,
                                                 unit_id__in=scope.unit_ids).values("spot_id")
        spots = spots.filter(pk__in=assigned)
        vehicles = vehicles.filter(unit_id__in=scope.unit_ids)
    spot_ids = list(spots.values_list("pk", flat=True))
    active = set(spots.filter(is_active=True).values_list("pk", flat=True))
    assignments, occupancies = _active_maps(scope.tenant, spot_ids)
    occupied = set(occupancies)
    assigned = set(assignments) - occupied
    return {
        "spots": {
            "total": len(spot_ids),
            "available": len(active - set(assignments) - occupied),
            "assigned_free": len(assigned & active),
            "occupied": len(occupied),
            "inactive": len(set(spot_ids) - active),
        },
        "vehicles": {"active": vehicles.count(), "parked": vehicles.filter(pk__in=SpotOccupancy.objects.filter(
            condominium=scope.tenant, released_at__isnull=True).values("vehicle_id")).count()},
    }


# ---------------------------------------------------------------- vehículos

def _vehicle_queryset(scope):
    queryset = DemoVehicle.objects.filter(condominium=scope.tenant).select_related("resident__person", "unit")
    if not scope.sees_all:
        queryset = queryset.filter(unit_id__in=scope.unit_ids)
    return queryset


def list_vehicles(scope, *, search="", unit_id=None, vehicle_type="", state="active"):
    queryset = _vehicle_queryset(scope)
    if state == "active":
        queryset = queryset.filter(is_active=True)
    elif state == "inactive":
        queryset = queryset.filter(is_active=False)
    if unit_id:
        queryset = queryset.filter(unit_id=unit_id)
    if vehicle_type:
        queryset = queryset.filter(vehicle_type=vehicle_type)
    if search:
        plate = normalize_plate(search)
        filters = (Q(brand__icontains=search) | Q(model__icontains=search) | Q(color__icontains=search)
                   | Q(unit__code__icontains=search) | Q(resident__person__first_name__icontains=search)
                   | Q(resident__person__last_name__icontains=search))
        if plate:
            filters |= Q(plate__contains=plate)
        queryset = queryset.filter(filters)
    vehicles = list(queryset.order_by("plate")[:LIST_LIMIT])
    spots = _spots_by_unit(scope.tenant, {v.unit_id for v in vehicles if v.unit_id})
    parked = {o.vehicle_id: o for o in SpotOccupancy.objects.filter(
        condominium=scope.tenant, released_at__isnull=True, vehicle__in=vehicles).select_related("spot")}
    return [vehicle_payload(v, spots, parked.get(v.pk)) for v in vehicles]


def _vehicle_detail(scope, vehicle):
    spots = _spots_by_unit(scope.tenant, {vehicle.unit_id}) if vehicle.unit_id else {}
    occupancy = SpotOccupancy.objects.filter(vehicle=vehicle, released_at__isnull=True).select_related("spot").first()
    return vehicle_payload(vehicle, spots, occupancy)


def get_vehicle(scope, vehicle_id):
    vehicle = _vehicle_queryset(scope).filter(pk=vehicle_id).first()
    if vehicle is None:
        raise NotFound("El vehículo no existe o no está vinculado a tus unidades.")
    return _vehicle_detail(scope, vehicle)


def _validate_owner(scope, resident_id, unit_id):
    resident = Resident.objects.all_tenants().filter(
        pk=resident_id, condominium=scope.tenant, status=Resident.Status.ACTIVE).select_related("person").first()
    if resident is None:
        raise ValidationError({"resident_id": "El residente no existe o no está activo en este condominio."})
    unit = _tenant_units(scope.tenant).filter(pk=unit_id).first()
    if unit is None:
        raise ValidationError({"unit_id": "La unidad no pertenece al condominio activo."})
    if unit_id not in active_unit_ids(resident):
        raise ValidationError({"unit_id": "El residente no tiene un vínculo activo con esa unidad."})
    if not scope.manage_vehicles:
        if scope.security and not scope.unit_ids:
            raise PermissionDenied("Seguridad puede consultar vehículos, pero no registrarlos ni modificarlos.")
        if not scope.resident or resident.pk != scope.resident.pk or unit_id not in scope.unit_ids:
            raise PermissionDenied("Solo puedes gestionar vehículos propios vinculados a tus unidades autorizadas.")
    return resident, unit


def _clean_plate(value):
    plate = normalize_plate(value)
    if not plate:
        raise ValidationError({"plate": "Placa inválida: usa letras y números (se admiten espacios y guiones)."})
    return plate


def _snapshot(vehicle):
    return {"plate": vehicle.plate, "resident_id": vehicle.resident_id, "unit_id": vehicle.unit_id,
            "vehicle_type": vehicle.vehicle_type, "brand": vehicle.brand, "model": vehicle.model,
            "color": vehicle.color, "is_active": vehicle.is_active}


VEHICLE_FIELDS = ("vehicle_type", "brand", "model", "color", "description")


def create_vehicle(scope, data, request=None):
    resident, unit = _validate_owner(scope, data["resident_id"], data["unit_id"])
    plate = _clean_plate(data["plate"])
    try:
        with transaction.atomic():
            existing = DemoVehicle.objects.select_for_update().filter(condominium=scope.tenant, plate=plate).first()
            if existing and existing.is_active:
                raise Conflict(f"La placa {plate} ya está registrada en este condominio.")
            vehicle = existing or DemoVehicle(condominium=scope.tenant, plate=plate)
            before = _snapshot(existing) if existing else None
            vehicle.resident, vehicle.unit = resident, unit
            for name in VEHICLE_FIELDS:
                setattr(vehicle, name, data.get(name, "") or ("CAR" if name == "vehicle_type" else ""))
            vehicle.is_active, vehicle.deactivated_at = True, None
            vehicle.save()
    except IntegrityError as exc:
        raise Conflict(f"La placa {plate} ya está registrada en este condominio.") from exc
    _audit(request, "CU41_VEHICLE_CREATED", RESOURCE_VEHICLE, vehicle.pk,
           f"Vehículo {plate} registrado para la unidad {unit.code}.", before, _snapshot(vehicle))
    return _vehicle_detail(scope, vehicle)


def update_vehicle(scope, vehicle_id, data, request=None):
    with transaction.atomic():
        vehicle = _vehicle_queryset(scope).select_for_update(of=("self",)).filter(pk=vehicle_id, is_active=True).first()
        if vehicle is None:
            raise NotFound("El vehículo no existe, está dado de baja o no está vinculado a tus unidades.")
        before = _snapshot(vehicle)
        resident_id = data.get("resident_id", vehicle.resident_id)
        unit_id = data.get("unit_id", vehicle.unit_id)
        resident, unit = _validate_owner(scope, resident_id, unit_id)
        plate = _clean_plate(data["plate"]) if "plate" in data else vehicle.plate
        parked = SpotOccupancy.objects.filter(vehicle=vehicle, released_at__isnull=True).exists()
        if parked and (unit.pk != vehicle.unit_id or plate != vehicle.plate):
            raise Conflict("El vehículo ocupa una plaza: registra la salida antes de cambiar su placa o unidad.")
        if plate != vehicle.plate and DemoVehicle.objects.filter(condominium=scope.tenant, plate=plate).exclude(
                pk=vehicle.pk).exists():
            raise Conflict(f"La placa {plate} ya está registrada en este condominio.")
        vehicle.plate, vehicle.resident, vehicle.unit = plate, resident, unit
        for name in VEHICLE_FIELDS:
            if name in data:
                setattr(vehicle, name, data[name])
        try:
            with transaction.atomic():
                vehicle.save()
        except IntegrityError as exc:
            raise Conflict(f"La placa {plate} ya está registrada en este condominio.") from exc
    _audit(request, "CU41_VEHICLE_UPDATED", RESOURCE_VEHICLE, vehicle.pk, f"Vehículo {plate} actualizado.",
           before, _snapshot(vehicle))
    return _vehicle_detail(scope, vehicle)


def deactivate_vehicle(scope, vehicle_id, request=None):
    with transaction.atomic():
        vehicle = _vehicle_queryset(scope).select_for_update(of=("self",)).filter(pk=vehicle_id, is_active=True).first()
        if vehicle is None:
            raise NotFound("El vehículo no existe, ya fue dado de baja o no está vinculado a tus unidades.")
        if not scope.manage_vehicles and (not scope.resident or vehicle.unit_id not in scope.unit_ids):
            raise PermissionDenied("Seguridad puede consultar vehículos, pero no darlos de baja.")
        if SpotOccupancy.objects.filter(vehicle=vehicle, released_at__isnull=True).exists():
            raise Conflict("El vehículo ocupa una plaza: registra la salida antes de darlo de baja.")
        before = _snapshot(vehicle)
        vehicle.is_active, vehicle.deactivated_at = False, timezone.now()
        vehicle.save(update_fields=["is_active", "deactivated_at", "updated_at"])
    _audit(request, "CU41_VEHICLE_DEACTIVATED", RESOURCE_VEHICLE, vehicle.pk,
           f"Vehículo {vehicle.plate} dado de baja.", before, _snapshot(vehicle))
    return _vehicle_detail(scope, vehicle)


# ---------------------------------------------------------------- plazas

def _spot_queryset(scope):
    queryset = ParkingSpot.objects.filter(condominium=scope.tenant)
    if not scope.sees_all:
        queryset = queryset.filter(assignments__ended_at__isnull=True, assignments__unit_id__in=scope.unit_ids)
    return queryset


def list_spots(scope, *, search="", state="", unit_id=None):
    spots = list(_spot_queryset(scope).order_by("code")[:LIST_LIMIT])
    assignments, occupancies = _active_maps(scope.tenant, [s.pk for s in spots])
    authorized = _authorized_by_unit(scope.tenant, {a.unit_id for a in assignments.values()})
    rows = []
    for spot in spots:
        assignment = assignments.get(spot.pk)
        payload = spot_payload(spot, assignment, occupancies.get(spot.pk),
                               authorized.get(assignment.unit_id, []) if assignment else [])
        if state and payload["state"] != state:
            continue
        if unit_id and (not assignment or assignment.unit_id != unit_id):
            continue
        if search:
            needle = search.lower()
            haystack = " ".join(filter(None, [spot.code, spot.location, assignment.unit.code if assignment else "",
                                              payload["occupancy"]["vehicle"]["plate"] if payload["occupancy"] else ""]))
            compact = normalize_plate(search)
            if needle not in haystack.lower() and not (compact and compact in haystack.replace(" ", "").upper()):
                continue
        rows.append(payload)
    return rows


def get_spot(scope, spot_id):
    spot = _spot_queryset(scope).filter(pk=spot_id).first()
    if spot is None:
        raise NotFound("La plaza no existe en el condominio activo.")
    assignments, occupancies = _active_maps(scope.tenant, [spot.pk])
    assignment = assignments.get(spot.pk)
    authorized = _authorized_by_unit(scope.tenant, {assignment.unit_id}) if assignment else {}
    payload = spot_payload(spot, assignment, occupancies.get(spot.pk),
                           authorized.get(assignment.unit_id, []) if assignment else [])
    payload["assignment_history"] = [
        {"id": a.pk, "unit": {"id": a.unit_id, "code": a.unit.code}, "started_at": a.started_at,
         "ended_at": a.ended_at, "assigned_by": _user(a.assigned_by), "ended_by": _user(a.ended_by), "notes": a.notes}
        for a in spot.assignments.select_related("unit", "assigned_by__person", "ended_by__person")[:20]
    ]
    payload["occupancy_history"] = [
        {"id": o.pk, "vehicle": {"id": o.vehicle_id, "plate": o.vehicle.plate}, "unit_code": o.assignment.unit.code,
         "entered_at": o.entered_at, "released_at": o.released_at,
         "registered_by": _user(o.registered_by), "released_by": _user(o.released_by)}
        for o in spot.occupancies.select_related("vehicle", "assignment__unit", "registered_by__person",
                                                 "released_by__person")[:20]
    ]
    return payload


def _clean_code(value):
    code = " ".join(str(value or "").split()).upper()
    if not code:
        raise ValidationError({"code": "El código de la plaza es obligatorio."})
    return code


def create_spot(scope, data, request=None):
    _require_manage_parking(scope)
    code = _clean_code(data["code"])
    try:
        with transaction.atomic():
            spot = ParkingSpot.objects.create(condominium=scope.tenant, code=code, location=data.get("location", ""))
    except IntegrityError as exc:
        raise Conflict(f"Ya existe una plaza con el código {code} en este condominio.") from exc
    _audit(request, "CU41_SPOT_CREATED", RESOURCE_SPOT, spot.pk, f"Plaza {code} registrada.",
           after={"code": code, "location": spot.location})
    return get_spot(scope, spot.pk)


def update_spot(scope, spot_id, data, request=None):
    _require_manage_parking(scope)
    with transaction.atomic():
        spot = _locked_spot(scope, spot_id)
        before = {"code": spot.code, "location": spot.location, "is_active": spot.is_active}
        if "code" in data:
            spot.code = _clean_code(data["code"])
        if "location" in data:
            spot.location = data["location"]
        if "is_active" in data and data["is_active"] is False and spot.is_active:
            if SpotAssignment.objects.filter(spot=spot, ended_at__isnull=True).exists():
                raise Conflict("Desasigna la plaza antes de desactivarla.")
            spot.is_active = False
        elif data.get("is_active") is True:
            spot.is_active = True
        try:
            with transaction.atomic():
                spot.save()
        except IntegrityError as exc:
            raise Conflict(f"Ya existe una plaza con el código {spot.code} en este condominio.") from exc
    _audit(request, "CU41_SPOT_UPDATED", RESOURCE_SPOT, spot.pk, f"Plaza {spot.code} actualizada.", before,
           {"code": spot.code, "location": spot.location, "is_active": spot.is_active})
    return get_spot(scope, spot.pk)


def assign_spot(scope, spot_id, unit_id, notes="", request=None):
    _require_manage_parking(scope)
    unit = _tenant_units(scope.tenant).filter(pk=unit_id).first()
    if unit is None:
        raise ValidationError({"unit_id": "La unidad no pertenece al condominio activo."})
    if unit.status != Unit.Status.ACTIVE:
        raise ValidationError({"unit_id": "Solo se pueden asignar plazas a unidades activas."})
    try:
        with transaction.atomic():
            spot = _locked_spot(scope, spot_id)
            if not spot.is_active:
                raise Conflict("La plaza está inactiva; actívala antes de asignarla.")
            current = SpotAssignment.objects.filter(spot=spot, ended_at__isnull=True).select_related("unit").first()
            if current:
                raise Conflict(f"La plaza {spot.code} ya está asignada a la unidad {current.unit.code}. "
                               "Desasígnala antes de asignarla a otra unidad.")
            assignment = SpotAssignment.objects.create(condominium=scope.tenant, spot=spot, unit=unit,
                                                       notes=notes, assigned_by=scope.user)
    except IntegrityError as exc:
        raise Conflict("Otra operación asignó esta plaza al mismo tiempo. Actualiza y vuelve a intentarlo.") from exc
    _audit(request, "CU41_SPOT_ASSIGNED", RESOURCE_SPOT, spot.pk, f"Plaza {spot.code} asignada a {unit.code}.",
           after={"assignment_id": assignment.pk, "unit_id": unit.pk, "unit_code": unit.code})
    return get_spot(scope, spot.pk)


def unassign_spot(scope, spot_id, request=None):
    _require_manage_parking(scope)
    with transaction.atomic():
        spot = _locked_spot(scope, spot_id)
        assignment = SpotAssignment.objects.select_for_update().filter(spot=spot, ended_at__isnull=True).first()
        if assignment is None:
            raise Conflict("La plaza no tiene una asignación activa.")
        if SpotOccupancy.objects.filter(spot=spot, released_at__isnull=True).exists():
            raise Conflict("La plaza está ocupada: registra la salida del vehículo antes de desasignarla.")
        assignment.ended_at, assignment.ended_by = timezone.now(), scope.user
        assignment.save(update_fields=["ended_at", "ended_by"])
    _audit(request, "CU41_SPOT_UNASSIGNED", RESOURCE_SPOT, spot.pk,
           f"Plaza {spot.code} desasignada de {assignment.unit.code}.",
           before={"assignment_id": assignment.pk, "unit_code": assignment.unit.code})
    return get_spot(scope, spot.pk)


# ---------------------------------------------------------------- ocupación

def _find_vehicle(scope, vehicle_id=None, plate=""):
    queryset = DemoVehicle.objects.filter(condominium=scope.tenant).select_related("resident__person", "unit")
    if vehicle_id:
        return queryset.filter(pk=vehicle_id).first()
    normalized = normalize_plate(plate)
    return queryset.filter(plate=normalized).first() if normalized else None


def check_authorization(scope, plate):
    """Seguridad verifica si una placa tiene plazas autorizadas y dónde está estacionada."""
    _require_operate(scope)
    normalized = normalize_plate(plate)
    if not normalized:
        raise ValidationError({"plate": "Placa inválida."})
    vehicle = _find_vehicle(scope, plate=normalized)
    if vehicle is None or not vehicle.is_active or not vehicle.unit_id:
        reason = ("La placa no está registrada en este condominio." if vehicle is None else
                  "El vehículo está dado de baja." if not vehicle.is_active else
                  "El vehículo no está vinculado a ninguna unidad.")
        return {"plate": normalized, "authorized": False, "reason": reason,
                "vehicle": vehicle_payload(vehicle) if vehicle else None, "spots": []}
    spot_ids = list(SpotAssignment.objects.filter(condominium=scope.tenant, ended_at__isnull=True,
                                                  unit_id=vehicle.unit_id).values_list("spot_id", flat=True))
    assignments, occupancies = _active_maps(scope.tenant, spot_ids)
    spots = [spot_payload(s, assignments.get(s.pk), occupancies.get(s.pk))
             for s in ParkingSpot.objects.filter(pk__in=spot_ids).order_by("code")]
    detail = _vehicle_detail(scope, vehicle)
    return {"plate": normalized, "authorized": bool(spots),
            "reason": "" if spots else f"La unidad {vehicle.unit.code} no tiene plazas asignadas.",
            "vehicle": detail, "spots": spots}


def occupy_spot(scope, spot_id, *, vehicle_id=None, plate="", request=None):
    _require_operate(scope)
    try:
        with transaction.atomic():
            spot = _locked_spot(scope, spot_id)
            if not spot.is_active:
                raise Conflict("La plaza está inactiva.")
            assignment = SpotAssignment.objects.filter(spot=spot, ended_at__isnull=True).select_related("unit").first()
            if assignment is None:
                raise Conflict("La plaza no está asignada a ninguna unidad; no hay vehículos autorizados.")
            found = _find_vehicle(scope, vehicle_id, plate)
            if found is None:
                raise ValidationError({"vehicle": "El vehículo no está registrado en este condominio."})
            vehicle = DemoVehicle.objects.select_for_update().get(pk=found.pk)
            if not vehicle.is_active:
                raise Conflict(f"El vehículo {vehicle.plate} está dado de baja.")
            if vehicle.unit_id != assignment.unit_id:
                raise Conflict(f"El vehículo {vehicle.plate} no está autorizado: la plaza {spot.code} pertenece a "
                               f"la unidad {assignment.unit.code}.")
            if SpotOccupancy.objects.filter(spot=spot, released_at__isnull=True).exists():
                raise Conflict(f"La plaza {spot.code} ya está ocupada.")
            elsewhere = SpotOccupancy.objects.filter(vehicle=vehicle, released_at__isnull=True).select_related("spot").first()
            if elsewhere:
                raise Conflict(f"El vehículo {vehicle.plate} ya ocupa la plaza {elsewhere.spot.code}.")
            occupancy = SpotOccupancy.objects.create(condominium=scope.tenant, spot=spot, vehicle=vehicle,
                                                     assignment=assignment, registered_by=scope.user)
    except IntegrityError as exc:
        raise Conflict("Otra operación registró una ocupación al mismo tiempo. Actualiza y vuelve a intentarlo.") from exc
    _audit(request, "CU41_SPOT_OCCUPIED", RESOURCE_SPOT, spot.pk,
           f"Vehículo {vehicle.plate} ocupa la plaza {spot.code}.",
           after={"occupancy_id": occupancy.pk, "vehicle_id": vehicle.pk, "plate": vehicle.plate,
                  "unit_code": assignment.unit.code})
    return get_spot(scope, spot.pk)


def release_spot(scope, spot_id, request=None):
    _require_operate(scope)
    with transaction.atomic():
        spot = _locked_spot(scope, spot_id)
        occupancy = (SpotOccupancy.objects.select_for_update().filter(spot=spot, released_at__isnull=True)
                     .select_related("vehicle").first())
        if occupancy is None:
            raise Conflict(f"La plaza {spot.code} no está ocupada.")
        occupancy.released_at, occupancy.released_by = timezone.now(), scope.user
        occupancy.save(update_fields=["released_at", "released_by"])
    _audit(request, "CU41_SPOT_RELEASED", RESOURCE_SPOT, spot.pk,
           f"Vehículo {occupancy.vehicle.plate} salió de la plaza {spot.code}.",
           before={"occupancy_id": occupancy.pk, "plate": occupancy.vehicle.plate})
    return get_spot(scope, spot.pk)


# ---------------------------------------------------------------- trazabilidad

def history(scope, *, resource="", resource_id=None, action=""):
    if not scope.sees_all:
        raise PermissionDenied("El historial de operaciones está disponible para administración y seguridad.")
    events = AuditEvent.objects.filter(condominium=scope.tenant, action_code__in=ACTION_LABELS)
    if resource in (RESOURCE_VEHICLE, RESOURCE_SPOT):
        events = events.filter(resource_type=resource)
        if resource_id:
            events = events.filter(resource_id=str(resource_id))
    if action in ACTION_LABELS:
        events = events.filter(action_code=action)
    events = events.select_related("actor_user__person").order_by("-occurred_at", "-pk")[:HISTORY_LIMIT]
    return [
        {"id": e.pk, "action": e.action_code, "action_label": ACTION_LABELS[e.action_code],
         "resource": e.resource_type, "resource_id": e.resource_id, "description": e.description,
         "actor": _user(e.actor_user), "occurred_at": e.occurred_at}
        for e in events
    ]
