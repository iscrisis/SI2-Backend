"""CU40: reglas de detección de patrones.

Principios (reglas de negocio 4 y 5):

* Un hallazgo solo agrupa eventos que comparten un identificador concreto
  (autorización de visita, persona, documento del visitante, código QR
  escaneado, operador de la verificación facial o unidad). Dos eventos que solo
  coinciden en el tiempo nunca se relacionan.
* Si falta información para concluir (por ejemplo, una entrada demasiado
  reciente para exigir su salida), la regla no produce hallazgo.
* Los hallazgos son indicadores para revisión humana, no pruebas de infracción.
"""

from collections import defaultdict
from datetime import timedelta

from django.utils import timezone

DENIAL_WINDOW = timedelta(minutes=30)
DENIAL_THRESHOLD = 3
FACE_WINDOW = timedelta(minutes=60)
FACE_THRESHOLD = 3
EXIT_GRACE = timedelta(hours=12)
CORRELATION_WINDOW = timedelta(hours=24)
HIGH_REPEAT = 5

LEVEL_LABELS = {"high": "Atención alta", "medium": "Atención media", "low": "Atención baja"}
LEVEL_ORDER = {"high": 0, "medium": 1, "low": 2}

KEY_LABELS = {
    "authorization": "la misma autorización de visita",
    "person": "la misma persona",
    "document": "el mismo documento de visitante",
    "token": "el mismo código QR escaneado",
    "unit": "la misma unidad",
}


def _evidence(event):
    data = event.data
    return {
        "event_id": data["id"],
        "source": data["source"],
        "source_label": data["source_label"],
        "occurred_at": data["occurred_at"],
        "title": data["title"],
        "result_label": data["result_label"],
    }


def _finding(rule, level, title, explanation, events):
    ordered = sorted(events, key=lambda event: event.occurred_at)
    return {
        "rule": rule,
        "level": level,
        "level_label": LEVEL_LABELS[level],
        "title": title,
        "explanation": explanation,
        "event_count": len(ordered),
        "first_at": ordered[0].occurred_at,
        "last_at": ordered[-1].occurred_at,
        "evidence": [_evidence(event) for event in ordered],
        "requires_human_review": True,
    }


def _identity_keys(meta):
    keys = []
    if meta.get("authorization_id"):
        keys.append(("authorization", meta["authorization_id"]))
    if meta.get("person_id"):
        keys.append(("person", meta["person_id"]))
    if meta.get("document"):
        keys.append(("document", meta["document"]))
    if meta.get("token"):
        keys.append(("token", meta["token"]))
    return keys


def _densest_window(events, window):
    """Mayor grupo de eventos (ordenados) que cabe dentro de `window`."""
    ordered = sorted(events, key=lambda event: event.occurred_at)
    best, start = [], 0
    for end in range(len(ordered)):
        while ordered[end].occurred_at - ordered[start].occurred_at > window:
            start += 1
        if end - start + 1 > len(best):
            best = ordered[start:end + 1]
    return best


def _grouped_bursts(events, key_fn, window, threshold):
    """Ráfagas por identificador; un mismo evento no se reporta dos veces."""
    groups = defaultdict(list)
    for event in events:
        for key in key_fn(event):
            groups[key].append(event)
    bursts, used = [], set()
    # Primero los grupos más grandes, para que un evento con varios
    # identificadores quede en su ráfaga más significativa.
    for key, members in sorted(groups.items(), key=lambda item: -len(item[1])):
        available = [event for event in members if event.id not in used]
        burst = _densest_window(available, window)
        if len(burst) >= threshold:
            used.update(event.id for event in burst)
            bursts.append((key, burst))
    return bursts


def repeated_denials(events):
    """Varios accesos o validaciones QR rechazados para un mismo identificador."""
    denials = [event for event in events if event.meta.get("kind") in ("access", "qr") and event.meta.get("denied")]
    findings = []
    for (key_type, _), burst in _grouped_bursts(
        denials, lambda event: _identity_keys(event.meta), DENIAL_WINDOW, DENIAL_THRESHOLD
    ):
        minutes = max(1, round((burst[-1].occurred_at - burst[0].occurred_at).total_seconds() / 60))
        findings.append(_finding(
            "repeated_denials",
            "high" if len(burst) >= HIGH_REPEAT else "medium",
            "Intentos de acceso rechazados repetidamente",
            f"Se registraron {len(burst)} accesos o validaciones QR rechazados en {minutes} minuto(s) para "
            f"{KEY_LABELS[key_type]}. El umbral de revisión es {DENIAL_THRESHOLD} rechazos en "
            f"{int(DENIAL_WINDOW.total_seconds() // 60)} minutos.",
            burst,
        ))
    return findings


def repeated_face_failures(events):
    """Verificaciones faciales fallidas repetidas en un mismo puesto u operador."""
    failures = [event for event in events if event.meta.get("kind") == "face" and event.meta.get("failed")]

    def keys(event):
        result = []
        if event.meta.get("operator"):
            result.append(("operator",) + tuple(event.meta["operator"]))
        if event.meta.get("person_id"):
            result.append(("person", event.meta["person_id"]))
        return result

    findings = []
    for key, burst in _grouped_bursts(failures, keys, FACE_WINDOW, FACE_THRESHOLD):
        subject = "el mismo operador o puesto de control" if key[0] == "operator" else "la misma persona"
        findings.append(_finding(
            "repeated_face_failures",
            "high" if len(burst) >= HIGH_REPEAT else "medium",
            "Verificaciones faciales fallidas repetidas",
            f"{len(burst)} verificaciones faciales sin coincidencia o rechazadas por el operador en "
            f"{subject}, dentro de {int(FACE_WINDOW.total_seconds() // 60)} minutos. Puede deberse a "
            "condiciones de captura (luz, encuadre) o a un intento de suplantación; requiere revisión.",
            burst,
        ))
    return findings


def entries_without_exit(events, later_exits, now=None):
    """
    Ingresos de visitantes sin salida posterior registrada.

    Solo visitantes: las salidas de residentes no siempre se registran y
    concluir algo sobre ellos sería inventar. Se ignoran entradas con menos de
    `EXIT_GRACE` de antigüedad (información insuficiente). `later_exits` son
    las salidas del condominio posteriores a la entrada más antigua, incluso
    fuera del rango consultado.
    """
    now = now or timezone.now()
    entries = [
        event for event in events
        if event.meta.get("kind") == "access" and event.meta.get("event_type") == "ENTRY"
        and not event.meta.get("denied") and event.meta.get("is_visitor") and _identity_keys(event.meta)
        and now - event.occurred_at >= EXIT_GRACE
    ]
    findings = []
    for entry in sorted(entries, key=lambda event: event.occurred_at):
        keys = set(_identity_keys(entry.meta))
        if any(exit_.occurred_at > entry.occurred_at and keys & set(_identity_keys(exit_.meta)) for exit_ in later_exits):
            continue
        valid_until = entry.meta.get("visit_valid_until")
        expired = bool(valid_until and valid_until < now)
        hours = int((now - entry.occurred_at).total_seconds() // 3600)
        explanation = (
            f"El visitante ingresó hace {hours} hora(s) y no hay una salida registrada posterior para "
            f"{KEY_LABELS[sorted(keys)[0][0]]}."
        )
        if expired:
            explanation += " La vigencia de su autorización ya terminó."
        explanation += " Puede tratarse de una salida no registrada en portería."
        findings.append(_finding(
            "entry_without_exit", "high" if expired else "medium", "Ingreso sin salida registrada",
            explanation, [entry],
        ))
    return findings


def correlated_unit_events(events):
    """Rechazos de acceso e incidencias en la misma unidad dentro de 24 horas."""
    by_unit = defaultdict(lambda: {"denials": [], "incidents": []})
    for event in events:
        unit_id = event.meta.get("unit_id")
        if not unit_id:
            continue
        if event.meta.get("kind") in ("access", "qr") and event.meta.get("denied"):
            by_unit[unit_id]["denials"].append(event)
        elif event.meta.get("kind") == "incident":
            by_unit[unit_id]["incidents"].append(event)

    findings = []
    for unit_id, group in by_unit.items():
        related = {}
        for incident in group["incidents"]:
            for denial in group["denials"]:
                if abs(incident.occurred_at - denial.occurred_at) <= CORRELATION_WINDOW:
                    related[incident.id] = incident
                    related[denial.id] = denial
        if not related:
            continue
        events_ = list(related.values())
        unit_code = next((event.data["unit"]["code"] for event in events_ if event.data.get("unit")), str(unit_id))
        incidents = sum(1 for event in events_ if event.meta["kind"] == "incident")
        findings.append(_finding(
            "correlated_unit_events", "medium", "Rechazos de acceso e incidencias en la misma unidad",
            f"En la unidad {unit_code} coinciden {len(events_) - incidents} rechazo(s) de acceso y "
            f"{incidents} incidencia(s) con menos de 24 horas de diferencia. La relación es por unidad y "
            "tiempo; no implica que los eventos tengan la misma causa.",
            events_,
        ))
    return findings


RULES = (
    ("repeated_denials", "Accesos o QR rechazados repetidamente"),
    ("repeated_face_failures", "Verificaciones faciales fallidas repetidas"),
    ("entry_without_exit", "Ingresos de visitantes sin salida registrada"),
    ("correlated_unit_events", "Rechazos e incidencias relacionados por unidad"),
)


def detect(events, later_exits, now=None):
    findings = (
        repeated_denials(events)
        + repeated_face_failures(events)
        + entries_without_exit(events, later_exits, now=now)
        + correlated_unit_events(events)
    )
    return sorted(findings, key=lambda finding: (LEVEL_ORDER[finding["level"]], finding["first_at"]))
