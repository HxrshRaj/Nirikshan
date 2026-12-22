"""Production support (MES-style): problems, RCA, known errors, on-call,
escalation policy, factory bridges and KPIs."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from nirikshan.api.deps import current_user, get_db, rate_limit, require_role
from nirikshan.core.errors import NotFoundError
from nirikshan.domain.enums import Role
from nirikshan.incidents.engine import get_by_ref
from nirikshan.models import FactoryBridge, Incident, KnownError, Problem, User
from nirikshan.production import bridge as bridge_svc
from nirikshan.production import escalation, kpis, oncall, problems, rca
from nirikshan.security import audit

router = APIRouter(tags=["production"])


# --------------------------------------------------------------------------- serializers
def _problem(db: Session, p: Problem, *, detail: bool = False) -> dict:
    out = {
        "ref": p.ref, "title": p.title, "status": p.status, "failure_signature": p.failure_signature,
        "line": p.line, "tool": p.tool, "owner": p.owner, "created_by": p.created_by, "created_at": p.created_at,
        "incident_count": len(p.links), "rca_status": p.rca_status, "workaround": p.workaround,
        "permanent_fix": p.permanent_fix, "resolved_at": p.resolved_at,
    }
    if detail:
        incs = problems.linked_incidents(db, p)
        ctx = {i.id: problems.context_for(db, i.id) for i in incs}
        out |= {
            "rca": p.rca, "rca_drafted_by": p.rca_drafted_by, "rca_edited_by": p.rca_edited_by,
            "rca_reviewed_by": p.rca_reviewed_by, "rca_reviewed_at": p.rca_reviewed_at,
            "rca_review_note": p.rca_review_note,
            "incidents": [{"ref": i.ref, "title": i.title, "severity": i.severity, "status": i.status,
                           "detected_at": i.detected_at, "root_cause": i.root_cause,
                           "downtime_minutes": ctx[i.id].downtime_minutes if ctx[i.id] else None} for i in incs],
            "known_error": next((_known_error(k) for k in db.scalars(select(KnownError).where(KnownError.problem_id == p.id))), None),
        }
    return out


def _known_error(k: KnownError) -> dict:
    return {"ref": k.ref, "title": k.title, "failure_signature": k.failure_signature, "symptom": k.symptom,
            "root_cause": k.root_cause, "workaround": k.workaround, "active": k.active, "created_by": k.created_by,
            "created_at": k.created_at}


def _shift(s: dict) -> dict:
    return {"index": s["index"], "start": s["start"], "end": s["end"], "primary": s["primary"],
            "secondary": s["secondary"], "manager": s["manager"]}


def _bridge(db: Session, b: FactoryBridge, *, detail: bool = False) -> dict:
    inc = db.get(Incident, b.incident_id)
    out = {"ref": b.ref, "status": b.status, "owner": b.owner, "line": b.line, "tool": b.tool,
           "incident_ref": inc.ref, "incident_title": inc.title, "severity": inc.severity,
           "incident_status": inc.status, "opened_at": b.opened_at, "closed_at": b.closed_at,
           "downtime_started_at": b.downtime_started_at, "downtime_minutes": round(bridge_svc.downtime_minutes(b), 1),
           "last_update": b.updates[-1].message if b.updates else None}
    if detail:
        out["updates"] = [{"at": u.at, "author": u.author, "status": u.status, "message": u.message} for u in b.updates]
        out["timeline"] = bridge_svc.timeline(db, b)
        out["escalations"] = [{"level": e.level, "target_role": e.target_role, "target": e.target, "due_at": e.due_at,
                               "fired_at": e.fired_at, "channel": e.channel}
                              for e in escalation.escalations_for(db, inc.id)]
        out["known_errors"] = [_known_error(k) for k in problems.match_known_errors(db, incident_ref=inc.ref)]
    return out


# --------------------------------------------------------------------------- KPIs
@router.get("/production/kpis")
def production_kpis(days: int = Query(90, ge=1, le=365), db: Session = Depends(get_db),
                    _u: User = Depends(current_user)) -> dict:
    return kpis.compute(db, days=days)


@router.post("/production/seed", dependencies=[Depends(rate_limit("default"))])
def seed_factory(db: Session = Depends(get_db), user: User = Depends(require_role(Role.ADMIN))) -> dict:
    from nirikshan.production.seed import seed_factory as run

    info = run(db)
    audit.record(db, actor=user.email, actor_role=user.role, action="production.seed", resource_type="production",
                 after=info)
    return info


# --------------------------------------------------------------------------- problems
class ProblemIn(BaseModel):
    title: str = Field(min_length=3, max_length=240)
    incident_refs: list[str] = Field(min_length=1)


class LinkIn(BaseModel):
    incident_ref: str
    reason: str = ""


class RcaEditIn(BaseModel):
    rca: dict


class ReviewIn(BaseModel):
    note: str = ""


class KnownErrorIn(BaseModel):
    workaround: str = Field(min_length=5)


class ProblemStatusIn(BaseModel):
    status: str
    permanent_fix: str = ""


@router.get("/problems")
def list_problems(status: str | None = None, db: Session = Depends(get_db), _u: User = Depends(current_user)) -> list[dict]:
    q = select(Problem).order_by(Problem.ref.desc())
    if status:
        q = q.where(Problem.status == status)
    return [_problem(db, p) for p in db.scalars(q)]


@router.post("/problems", status_code=201)
def create_problem(payload: ProblemIn, db: Session = Depends(get_db),
                   user: User = Depends(require_role(Role.ENGINEER))) -> dict:
    p = problems.create_problem(db, title=payload.title, incident_refs=payload.incident_refs, actor=user.email)
    audit.record(db, actor=user.email, actor_role=user.role, action="problem.create", resource_type="problem",
                 resource_id=p.ref, after={"incidents": payload.incident_refs})
    return _problem(db, p, detail=True)


@router.post("/problems/detect")
def detect(window_days: int = Query(30, ge=1, le=365), min_incidents: int = Query(3, ge=2, le=50),
           db: Session = Depends(get_db), user: User = Depends(require_role(Role.ENGINEER))) -> dict:
    found = problems.detect_repeats(db, actor=user.email, window_days=window_days, min_incidents=min_incidents)
    audit.record(db, actor=user.email, actor_role=user.role, action="problem.detect", resource_type="problem",
                 after={"problems": [p.ref for p in found]})
    return {"problems": [_problem(db, p) for p in found]}


@router.get("/problems/{ref}")
def get_problem(ref: str, db: Session = Depends(get_db), _u: User = Depends(current_user)) -> dict:
    return _problem(db, problems.get_problem(db, ref), detail=True)


@router.post("/problems/{ref}/link")
def link(ref: str, payload: LinkIn, db: Session = Depends(get_db),
         user: User = Depends(require_role(Role.ENGINEER))) -> dict:
    p = problems.get_problem(db, ref)
    problems.link_incident(db, p, payload.incident_ref, actor=user.email, reason=payload.reason)
    audit.record(db, actor=user.email, actor_role=user.role, action="problem.link", resource_type="problem",
                 resource_id=ref, after={"incident": payload.incident_ref})
    return _problem(db, p, detail=True)


@router.post("/problems/{ref}/status")
def set_status(ref: str, payload: ProblemStatusIn, db: Session = Depends(get_db),
               user: User = Depends(require_role(Role.INCIDENT_COMMANDER))) -> dict:
    p = problems.get_problem(db, ref)
    if payload.permanent_fix:
        p.permanent_fix = payload.permanent_fix
    problems.transition(db, p, payload.status)
    audit.record(db, actor=user.email, actor_role=user.role, action="problem.status", resource_type="problem",
                 resource_id=ref, after={"status": payload.status})
    return _problem(db, p, detail=True)


@router.post("/problems/{ref}/rca/prefill")
def rca_prefill(ref: str, db: Session = Depends(get_db), user: User = Depends(require_role(Role.ENGINEER))) -> dict:
    p = rca.prefill(db, problems.get_problem(db, ref))
    audit.record(db, actor=user.email, actor_role=user.role, action="problem.rca.prefill", resource_type="problem",
                 resource_id=ref, note=rca.AGENT_ID)
    return _problem(db, p, detail=True)


@router.put("/problems/{ref}/rca")
def rca_edit(ref: str, payload: RcaEditIn, db: Session = Depends(get_db),
             user: User = Depends(require_role(Role.ENGINEER))) -> dict:
    p = rca.edit(db, problems.get_problem(db, ref), payload.rca, actor=user.email)
    audit.record(db, actor=user.email, actor_role=user.role, action="problem.rca.edit", resource_type="problem",
                 resource_id=ref)
    return _problem(db, p, detail=True)


@router.post("/problems/{ref}/rca/approve")
def rca_approve(ref: str, payload: ReviewIn, db: Session = Depends(get_db),
                user: User = Depends(require_role(Role.INCIDENT_COMMANDER))) -> dict:
    p = rca.approve(db, problems.get_problem(db, ref), reviewer=user.email, note=payload.note)
    audit.record(db, actor=user.email, actor_role=user.role, action="problem.rca.approve", resource_type="problem",
                 resource_id=ref, note=payload.note)
    return _problem(db, p, detail=True)


@router.post("/problems/{ref}/rca/reject")
def rca_reject(ref: str, payload: ReviewIn, db: Session = Depends(get_db),
               user: User = Depends(require_role(Role.INCIDENT_COMMANDER))) -> dict:
    p = rca.reject(db, problems.get_problem(db, ref), reviewer=user.email, note=payload.note)
    audit.record(db, actor=user.email, actor_role=user.role, action="problem.rca.reject", resource_type="problem",
                 resource_id=ref, note=payload.note)
    return _problem(db, p, detail=True)


@router.post("/problems/{ref}/known-error", status_code=201)
def known_error(ref: str, payload: KnownErrorIn, db: Session = Depends(get_db),
                user: User = Depends(require_role(Role.INCIDENT_COMMANDER))) -> dict:
    ke = problems.promote_to_known_error(db, problems.get_problem(db, ref), workaround=payload.workaround,
                                         actor=user.email)
    audit.record(db, actor=user.email, actor_role=user.role, action="problem.known_error", resource_type="problem",
                 resource_id=ref, after={"known_error": ke.ref})
    return _known_error(ke)


@router.get("/known-errors")
def list_known_errors(db: Session = Depends(get_db), _u: User = Depends(current_user)) -> list[dict]:
    return [_known_error(k) for k in db.scalars(select(KnownError).order_by(KnownError.ref))]


@router.get("/known-errors/match")
def match(incident_ref: str | None = None, signature: str | None = None, db: Session = Depends(get_db),
          _u: User = Depends(current_user)) -> list[dict]:
    return [_known_error(k) for k in problems.match_known_errors(db, incident_ref=incident_ref, signature=signature)]


# --------------------------------------------------------------------------- on-call
@router.get("/oncall/now")
def oncall_now(rotation: str = oncall.DEFAULT_ROTATION, at: datetime | None = None, db: Session = Depends(get_db),
               _u: User = Depends(current_user)) -> dict:
    rot = oncall.get_rotation(db, rotation)
    return {"rotation": rot.name, "shift_hours": rot.shift_hours, **_shift(oncall.on_call_at(rot, at))}


@router.get("/oncall/schedule")
def oncall_schedule(rotation: str = oncall.DEFAULT_ROTATION, hours: int = Query(168, ge=1, le=24 * 31),
                    db: Session = Depends(get_db), _u: User = Depends(current_user)) -> dict:
    rot = oncall.get_rotation(db, rotation)
    return {"rotation": rot.name, "shift_hours": rot.shift_hours, "members": rot.members, "manager": rot.manager,
            "shifts": [_shift(s) for s in oncall.schedule(rot, hours=hours)]}


# --------------------------------------------------------------------------- escalation
class PolicyIn(BaseModel):
    steps: list[dict]
    open_bridge_when_production_down: bool | None = None
    ack_target_minutes: int | None = None


def _policy(p) -> dict:
    return {"severity": p.severity, "steps": p.steps, "open_bridge_when_production_down": p.open_bridge_when_production_down,
            "ack_target_minutes": p.ack_target_minutes}


@router.get("/escalation/policies")
def policies(db: Session = Depends(get_db), _u: User = Depends(current_user)) -> list[dict]:
    return [_policy(p) for p in escalation.list_policies(db)]


@router.put("/escalation/policies/{severity}")
def update_policy(severity: str, payload: PolicyIn, db: Session = Depends(get_db),
                  user: User = Depends(require_role(Role.ADMIN))) -> dict:
    p = escalation.update_policy(db, severity, steps=payload.steps, open_bridge=payload.open_bridge_when_production_down,
                                 ack_target_minutes=payload.ack_target_minutes)
    audit.record(db, actor=user.email, actor_role=user.role, action="escalation.policy.update",
                 resource_type="escalation_policy", resource_id=severity, after=_policy(p))
    return _policy(p)


@router.post("/escalation/evaluate")
def evaluate(db: Session = Depends(get_db), user: User = Depends(require_role(Role.INCIDENT_COMMANDER))) -> dict:
    res = escalation.evaluate(db)
    audit.record(db, actor=user.email, actor_role=user.role, action="escalation.evaluate", resource_type="escalation",
                 after={"escalations": len(res["escalations"]), "bridges": [b.ref for b in res["bridges_opened"]]})
    return {"escalations": [{"incident_id": e.incident_id, "level": e.level, "target_role": e.target_role,
                             "target": e.target, "channel": e.channel} for e in res["escalations"]],
            "bridges_opened": [b.ref for b in res["bridges_opened"]]}


# --------------------------------------------------------------------------- bridges
class BridgeOpenIn(BaseModel):
    incident_ref: str
    owner: str | None = None


class BridgeUpdateIn(BaseModel):
    message: str = Field(min_length=1)
    status: str | None = None
    owner: str | None = None


class BridgeCloseIn(BaseModel):
    message: str = "Production restored; bridge closed"


@router.get("/bridges")
def list_bridges(status: str | None = None, db: Session = Depends(get_db), _u: User = Depends(current_user)) -> list[dict]:
    return [_bridge(db, b) for b in bridge_svc.list_bridges(db, status=status)]


@router.post("/bridges", status_code=201)
def open_bridge(payload: BridgeOpenIn, db: Session = Depends(get_db),
                user: User = Depends(require_role(Role.ENGINEER))) -> dict:
    inc = get_by_ref(db, payload.incident_ref)
    if inc is None:
        raise NotFoundError(f"incident {payload.incident_ref} not found")
    b = bridge_svc.open_bridge(db, inc, owner=payload.owner or user.email, author=user.email)
    audit.record(db, actor=user.email, actor_role=user.role, action="bridge.open", resource_type="bridge",
                 resource_id=b.ref, after={"incident": inc.ref})
    return _bridge(db, b, detail=True)


@router.get("/bridges/{ref}")
def get_bridge(ref: str, db: Session = Depends(get_db), _u: User = Depends(current_user)) -> dict:
    return _bridge(db, bridge_svc.get_bridge(db, ref), detail=True)


@router.post("/bridges/{ref}/updates")
def bridge_update(ref: str, payload: BridgeUpdateIn, db: Session = Depends(get_db),
                  user: User = Depends(require_role(Role.ENGINEER))) -> dict:
    b = bridge_svc.get_bridge(db, ref)
    bridge_svc.post_update(db, b, author=user.email, message=payload.message, status=payload.status, owner=payload.owner)
    audit.record(db, actor=user.email, actor_role=user.role, action="bridge.update", resource_type="bridge",
                 resource_id=ref, after={"status": b.status, "owner": b.owner})
    return _bridge(db, b, detail=True)


@router.post("/bridges/{ref}/close")
def bridge_close(ref: str, payload: BridgeCloseIn, db: Session = Depends(get_db),
                 user: User = Depends(require_role(Role.INCIDENT_COMMANDER))) -> dict:
    b = bridge_svc.close_bridge(db, bridge_svc.get_bridge(db, ref), author=user.email, message=payload.message)
    audit.record(db, actor=user.email, actor_role=user.role, action="bridge.close", resource_type="bridge",
                 resource_id=ref)
    return _bridge(db, b, detail=True)
