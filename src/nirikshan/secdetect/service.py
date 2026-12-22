"""Findings -> alerts -> incidents, using the same tables, engine and pages as every other alert."""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from nirikshan.catalog.service import get_or_create_service
from nirikshan.core.clock import utcnow
from nirikshan.core.events import EventType, emit
from nirikshan.core.ids import short_token
from nirikshan.detection.alerts import fingerprint
from nirikshan.detection.correlation import SECURITY_SIGNAL
from nirikshan.domain.enums import AlertSeverity, AlertState
from nirikshan.incidents.engine import add_event, ingest_alert
from nirikshan.models import Alert, Incident
from nirikshan.secdetect.detectors import Finding, Tuning, detect
from nirikshan.secdetect.events import parse
from nirikshan.secdetect.explain import Explanation, explain, technique


@dataclass
class ScanResult:
    events: int
    skipped: int
    alerts: list[Alert] = field(default_factory=list)
    incidents: list[Incident] = field(default_factory=list)
    repeated: int = 0  # findings that already had an open alert


def scan_logs(db: Session, text: str, *, service: str, environment: str = "production", tuning: Tuning | None = None,
              synthetic: bool = False) -> ScanResult:
    parsed = parse(text)
    result = ScanResult(events=len(parsed.events), skipped=parsed.skipped)
    findings = detect(parsed.events, tuning)
    if not findings:
        return result
    svc = get_or_create_service(db, service.lower(), environment=environment)
    incidents: dict[str, Incident] = {}
    for f in findings:
        fp = fingerprint(svc.environment_id, svc.name, SECURITY_SIGNAL, f.kind, f.entity, str(f.facts.get("how") or f.facts.get("what") or ""),
                         f.first.isoformat())
        if db.scalar(select(Alert).where(Alert.fingerprint == fp, Alert.state == AlertState.FIRING.value).limit(1)):
            result.repeated += 1
            continue
        words, tech = explain(f), technique(f)
        alert = Alert(
            ref="ALR-" + short_token(6), environment_id=svc.environment_id, service_id=svc.id, service_name=svc.name,
            title=words.title[:240], signal_kind=SECURITY_SIGNAL, subject=f.kind, severity=AlertSeverity(f.severity).value,
            state=AlertState.FIRING.value, observed_value=float(f.count), fired_at=utcnow(), fingerprint=fp,
            context={
                "detector": f.kind, "entity": f.entity, "entities": sorted(f.entities)[:200], "facts": f.facts,
                "first_seen": f.first.isoformat(), "last_seen": f.last.isoformat(), "log_lines": f.lines, "synthetic": synthetic,
                "technique": {"id": tech.id, "name": tech.name, "url": tech.url},
                "what_happened": words.happened, "why_it_matters": words.matters, "what_to_do": words.todo,
            },
        )
        db.add(alert)
        db.flush()
        incident, created = ingest_alert(db, alert)
        _describe(db, incident, alert, f, words, created, synthetic)
        emit(EventType.ALERT_CREATED, {"alert_ref": alert.ref, "alert_id": alert.id, "service": svc.name, "environment_id": svc.environment_id,
                                       "severity": alert.severity, "signal_kind": SECURITY_SIGNAL})
        result.alerts.append(alert)
        incidents[incident.id] = incident
    result.incidents = list(incidents.values())
    return result


def _describe(db: Session, inc: Incident, alert: Alert, f: Finding, words: Explanation, created: bool, synthetic: bool) -> None:
    tech = technique(f)
    if created:
        inc.title = words.title[:240]
        inc.summary = ("Built from synthetic sample logs, not a real attack.\n\n" if synthetic else "") + words.text()
        inc.recommended_actions = list(words.todo)
    else:
        inc.summary += f"\n\nAlso seen: {words.title}\n{words.happened}"
        inc.recommended_actions = list(dict.fromkeys([*(inc.recommended_actions or []), *words.todo]))
    db.add(inc)
    add_event(db, inc, kind="security_finding", message=f"{words.title}. MITRE ATT&CK {tech.id} ({tech.name}).", source="secdetect",
              data={"alert_ref": alert.ref, "technique": tech.id, "first_seen": f.first.isoformat(), "last_seen": f.last.isoformat()})
