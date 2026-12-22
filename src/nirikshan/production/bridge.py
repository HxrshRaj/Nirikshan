"""Factory escalation bridge: one coordination record per production-down event.

It has an owner, a status (OPEN -> MONITORING -> CLOSED, MONITORING may go back
to OPEN if the tool drops again), timed status updates, and a timeline that
merges the incident's own events, the escalations and the bridge updates.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from nirikshan.core.clock import utcnow
from nirikshan.core.errors import ConflictError, NotFoundError, ValidationFailure
from nirikshan.incidents.engine import add_event
from nirikshan.models import BridgeUpdate, FactoryBridge, Incident
from nirikshan.production.problems import context_for
from nirikshan.production.refs import next_ref

BRIDGE_TRANSITIONS = {"OPEN": {"MONITORING", "CLOSED"}, "MONITORING": {"OPEN", "CLOSED"}, "CLOSED": set()}


def bridge_for_incident(db: Session, incident_id: str) -> FactoryBridge | None:
    return db.scalar(select(FactoryBridge).where(FactoryBridge.incident_id == incident_id))


def get_bridge(db: Session, ref: str) -> FactoryBridge:
    b = db.scalar(select(FactoryBridge).where(FactoryBridge.ref == ref))
    if b is None:
        raise NotFoundError(f"bridge {ref} not found")
    return b


def list_bridges(db: Session, *, status: str | None = None) -> list[FactoryBridge]:
    q = select(FactoryBridge).order_by(FactoryBridge.opened_at.desc())
    if status:
        q = q.where(FactoryBridge.status == status)
    return list(db.scalars(q))


def open_bridge(db: Session, incident: Incident, *, owner: str, at: datetime | None = None,
                author: str | None = None) -> FactoryBridge:
    if bridge_for_incident(db, incident.id) is not None:
        raise ConflictError(f"{incident.ref} already has a bridge")
    if not owner.strip():
        raise ValidationFailure("a bridge needs an owner")
    at = at or utcnow()
    ctx = context_for(db, incident.id)
    b = FactoryBridge(ref=next_ref(db, FactoryBridge, "BRG"), incident_id=incident.id, status="OPEN", owner=owner,
                      line=ctx.line if ctx else "", tool=ctx.tool if ctx else "", opened_at=at,
                      downtime_started_at=incident.detected_at)
    db.add(b)
    db.flush()
    _post(db, b, author=author or owner, status="OPEN", at=at,
          message=f"Bridge opened for {incident.ref} ({incident.severity}); owner {owner}")
    add_event(db, incident, kind="bridge_opened", at=at, actor=author or owner, source="human",
              message=f"Factory escalation bridge {b.ref} opened; owner {owner}", data={"bridge": b.ref})
    return b


def _post(db: Session, b: FactoryBridge, *, author: str, status: str, message: str, at: datetime) -> BridgeUpdate:
    u = BridgeUpdate(bridge_id=b.id, at=at, author=author, status=status, message=message)
    db.add(u)
    db.flush()
    db.refresh(b)
    return u


def post_update(db: Session, b: FactoryBridge, *, author: str, message: str, status: str | None = None,
                owner: str | None = None, at: datetime | None = None) -> BridgeUpdate:
    if b.status == "CLOSED":
        raise ConflictError(f"bridge {b.ref} is closed")
    if not message.strip():
        raise ValidationFailure("an update needs a message")
    at = at or utcnow()
    if status and status != b.status:
        if status not in BRIDGE_TRANSITIONS[b.status]:
            raise ConflictError(f"bridge {b.ref}: {b.status} -> {status} is not allowed")
        if status == "CLOSED":
            raise ValidationFailure("use close to close a bridge")
        b.status = status
    if owner and owner != b.owner:
        message = f"{message} (owner {b.owner} -> {owner})"
        b.owner = owner
    return _post(db, b, author=author, status=b.status, message=message.strip(), at=at)


def close_bridge(db: Session, b: FactoryBridge, *, author: str, message: str, at: datetime | None = None) -> FactoryBridge:
    if b.status == "CLOSED":
        raise ConflictError(f"bridge {b.ref} is already closed")
    at = at or utcnow()
    b.status = "CLOSED"
    b.closed_at = at
    _post(db, b, author=author, status="CLOSED", at=at, message=message or "Bridge closed")
    return b


def timeline(db: Session, b: FactoryBridge) -> list[dict]:
    from nirikshan.production.escalation import escalations_for

    inc = db.get(Incident, b.incident_id)
    items = [{"at": e.at, "kind": f"incident:{e.kind}", "actor": e.actor, "message": e.message} for e in inc.events
             if e.kind not in ("bridge_opened", "escalated")]
    items += [{"at": e.fired_at, "kind": "escalation", "actor": "escalation-policy",
               "message": f"L{e.level} -> {e.target_role} {e.target} ({e.channel})"} for e in escalations_for(db, inc.id)]
    items += [{"at": u.at, "kind": f"bridge:{u.status.lower()}", "actor": u.author, "message": u.message} for u in b.updates]
    return sorted(items, key=lambda x: x["at"])


def downtime_minutes(b: FactoryBridge, now: datetime | None = None) -> float:
    end = b.closed_at or now or utcnow()
    return max(0.0, (end - b.downtime_started_at).total_seconds() / 60)
