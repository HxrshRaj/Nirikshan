"""Severity-based escalation.

Each severity has a policy of steps ``{after_minutes, target}`` where target is
``primary`` | ``secondary`` | ``manager``. ``evaluate`` walks open incidents and
records every step whose time has come and which the incident has not cleared
by being acknowledged. Escalations are *recorded* (channel ``record-only``) and
written to the incident timeline; no pager/SMS integration is wired up.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from nirikshan.core.clock import utcnow
from nirikshan.core.errors import NotFoundError, ValidationFailure
from nirikshan.incidents.engine import add_event
from nirikshan.models import EscalationPolicy, Incident, IncidentEscalation
from nirikshan.production import oncall
from nirikshan.production.problems import context_for

TARGETS = ("primary", "secondary", "manager")
OPEN_STATUSES = ("DETECTED", "INVESTIGATING", "ACKNOWLEDGED", "MITIGATING")

DEFAULT_POLICIES: dict[str, dict] = {
    "SEV-1": {"steps": [{"after_minutes": 0, "target": "primary"}, {"after_minutes": 5, "target": "secondary"},
                        {"after_minutes": 15, "target": "manager"}], "bridge": True, "ack": 5},
    "SEV-2": {"steps": [{"after_minutes": 0, "target": "primary"}, {"after_minutes": 15, "target": "secondary"},
                        {"after_minutes": 60, "target": "manager"}], "bridge": False, "ack": 15},
    "SEV-3": {"steps": [{"after_minutes": 0, "target": "primary"}, {"after_minutes": 120, "target": "secondary"}],
              "bridge": False, "ack": 60},
    "SEV-4": {"steps": [], "bridge": False, "ack": 480},
}


def validate_steps(steps: list[dict]) -> None:
    last = -1
    for s in steps:
        if s.get("target") not in TARGETS:
            raise ValidationFailure(f"step target must be one of {TARGETS}")
        m = s.get("after_minutes")
        if not isinstance(m, int) or m < 0 or m <= last:
            raise ValidationFailure("after_minutes must be non-negative integers in strictly increasing order")
        last = m


def ensure_default_policies(db: Session) -> list[EscalationPolicy]:
    out = []
    for sev, spec in DEFAULT_POLICIES.items():
        pol = db.scalar(select(EscalationPolicy).where(EscalationPolicy.severity == sev))
        if pol is None:
            pol = EscalationPolicy(severity=sev, steps=spec["steps"], open_bridge_when_production_down=spec["bridge"],
                                   ack_target_minutes=spec["ack"])
            db.add(pol)
        out.append(pol)
    db.flush()
    return out


def list_policies(db: Session) -> list[EscalationPolicy]:
    return list(db.scalars(select(EscalationPolicy).order_by(EscalationPolicy.severity)))


def update_policy(db: Session, severity: str, *, steps: list[dict], open_bridge: bool | None = None,
                  ack_target_minutes: int | None = None) -> EscalationPolicy:
    pol = db.scalar(select(EscalationPolicy).where(EscalationPolicy.severity == severity))
    if pol is None:
        raise NotFoundError(f"no escalation policy for {severity}")
    validate_steps(steps)
    pol.steps = steps
    if open_bridge is not None:
        pol.open_bridge_when_production_down = open_bridge
    if ack_target_minutes is not None:
        if ack_target_minutes <= 0:
            raise ValidationFailure("ack_target_minutes must be positive")
        pol.ack_target_minutes = ack_target_minutes
    db.flush()
    return pol


def _resolve_target(target: str, duty: dict) -> str:
    if target == "manager":
        return duty["manager"] or "unassigned-manager"
    return duty[target]["email"]


def due_steps(policy: EscalationPolicy, incident: Incident, now: datetime) -> list[tuple[int, dict, datetime]]:
    """(level, step, due_at) for steps that are due at ``now``.

    Level 1 always fires (page the primary). Later levels fire only while the
    incident is still unacknowledged at their due time.
    """
    out = []
    for level, step in enumerate(policy.steps, start=1):
        due = incident.detected_at + timedelta(minutes=step["after_minutes"])
        if due > now:
            break
        acked = incident.acknowledged_at is not None and incident.acknowledged_at <= due
        if level > 1 and acked:
            break
        out.append((level, step, due))
    return out


def evaluate(db: Session, *, now: datetime | None = None, rotation: str = oncall.DEFAULT_ROTATION) -> dict:
    """Fire due escalations for open incidents; open factory bridges where the policy says so."""
    from nirikshan.production import bridge as bridge_svc

    now = now or utcnow()
    rot = oncall.get_rotation(db, rotation)
    policies = {p.severity: p for p in list_policies(db)}
    fired: list[IncidentEscalation] = []
    bridges = []
    for inc in db.scalars(select(Incident).where(Incident.status.in_(OPEN_STATUSES))):
        pol = policies.get(inc.severity)
        if pol is None or inc.detected_at > now:
            continue
        existing = {e.level for e in db.scalars(select(IncidentEscalation).where(IncidentEscalation.incident_id == inc.id))}
        duty = oncall.on_call_at(rot, inc.detected_at)
        for level, step, due in due_steps(pol, inc, now):
            if level in existing:
                continue
            target = _resolve_target(step["target"], duty)
            esc = IncidentEscalation(incident_id=inc.id, level=level, target_role=step["target"], target=target,
                                     due_at=due, fired_at=now)
            db.add(esc)
            add_event(db, inc, kind="escalated", at=now, actor="escalation-policy", source="system",
                      message=f"Escalation L{level} to {step['target']} {target} ({inc.severity} policy, "
                              f"+{step['after_minutes']} min, record-only)",
                      data={"level": level, "target": target, "role": step["target"]})
            fired.append(esc)
        ctx = context_for(db, inc.id)
        if pol.open_bridge_when_production_down and ctx and ctx.production_impacting:
            if bridge_svc.bridge_for_incident(db, inc.id) is None:
                bridges.append(bridge_svc.open_bridge(db, inc, owner=duty["primary"]["email"], at=now,
                                                      author="escalation-policy"))
    db.flush()
    return {"escalations": fired, "bridges_opened": bridges}


def escalations_for(db: Session, incident_id: str) -> list[IncidentEscalation]:
    return list(db.scalars(select(IncidentEscalation).where(IncidentEscalation.incident_id == incident_id)
                           .order_by(IncidentEscalation.level)))
