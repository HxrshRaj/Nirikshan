"""Problem management: group repeated incidents under one Problem record and
promote a diagnosed problem to a Known Error with a workaround.

A *repeat* is two or more incidents with the same ``failure_signature`` (from
``IncidentProductionContext``) on the same tool. ``detect_repeats`` creates or
extends a Problem per signature+tool group once it reaches ``min_incidents``
inside ``window_days``.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from nirikshan.core.clock import utcnow
from nirikshan.core.errors import ConflictError, NotFoundError, ValidationFailure
from nirikshan.models import (
    Incident,
    IncidentProductionContext,
    KnownError,
    Problem,
    ProblemIncidentLink,
)
from nirikshan.production.refs import next_ref

OPEN, RCA_IN_PROGRESS, KNOWN_ERROR, RESOLVED, CLOSED = "OPEN", "RCA_IN_PROGRESS", "KNOWN_ERROR", "RESOLVED", "CLOSED"
PROBLEM_TRANSITIONS: dict[str, set[str]] = {
    OPEN: {RCA_IN_PROGRESS, KNOWN_ERROR, RESOLVED},
    RCA_IN_PROGRESS: {KNOWN_ERROR, RESOLVED},
    KNOWN_ERROR: {RESOLVED},
    RESOLVED: {CLOSED, OPEN},  # reopen if the failure recurs after the fix
    CLOSED: set(),
}


def get_problem(db: Session, ref: str) -> Problem:
    p = db.scalar(select(Problem).where(Problem.ref == ref))
    if p is None:
        raise NotFoundError(f"problem {ref} not found")
    return p


def _incident(db: Session, ref: str) -> Incident:
    inc = db.scalar(select(Incident).where(Incident.ref == ref))
    if inc is None:
        raise NotFoundError(f"incident {ref} not found")
    return inc


def context_for(db: Session, incident_id: str) -> IncidentProductionContext | None:
    return db.scalar(select(IncidentProductionContext).where(IncidentProductionContext.incident_id == incident_id))


def problem_for_incident(db: Session, incident_id: str) -> Problem | None:
    link = db.scalar(select(ProblemIncidentLink).where(ProblemIncidentLink.incident_id == incident_id))
    return db.get(Problem, link.problem_id) if link else None


def transition(db: Session, problem: Problem, to: str) -> Problem:
    if to not in PROBLEM_TRANSITIONS.get(problem.status, set()):
        raise ConflictError(f"problem {problem.ref}: {problem.status} -> {to} is not allowed")
    problem.status = to
    if to == RESOLVED:
        problem.resolved_at = utcnow()
    db.flush()
    return problem


def create_problem(db: Session, *, title: str, incident_refs: list[str], actor: str, reason: str = "") -> Problem:
    if not title.strip():
        raise ValidationFailure("title must not be empty")
    if not incident_refs:
        raise ValidationFailure("a problem needs at least one incident")
    incidents = [_incident(db, r) for r in incident_refs]
    first_ctx = context_for(db, incidents[0].id)
    problem = Problem(
        ref=next_ref(db, Problem, "PRB"),
        title=title.strip(),
        status=OPEN,
        failure_signature=first_ctx.failure_signature if first_ctx else "",
        line=first_ctx.line if first_ctx else "",
        tool=first_ctx.tool if first_ctx else "",
        created_by=actor,
        rca={},
    )
    db.add(problem)
    db.flush()
    for inc in incidents:
        link_incident(db, problem, inc.ref, actor=actor, reason=reason or "linked at creation")
    return problem


def link_incident(db: Session, problem: Problem, incident_ref: str, *, actor: str, reason: str = "") -> ProblemIncidentLink:
    inc = _incident(db, incident_ref)
    existing = problem_for_incident(db, inc.id)
    if existing is not None:
        if existing.id == problem.id:
            raise ConflictError(f"{incident_ref} is already linked to {problem.ref}")
        raise ConflictError(f"{incident_ref} is already linked to {existing.ref}")
    if problem.status == CLOSED:
        raise ConflictError(f"problem {problem.ref} is closed")
    link = ProblemIncidentLink(problem_id=problem.id, incident_id=inc.id, linked_at=utcnow(), linked_by=actor, reason=reason)
    db.add(link)
    if problem.status == RESOLVED:
        # The fix did not hold: a new incident of this kind reopens the problem.
        problem.status = OPEN
        problem.resolved_at = None
    db.flush()
    db.refresh(problem)
    return link


def linked_incidents(db: Session, problem: Problem) -> list[Incident]:
    ids = [link.incident_id for link in problem.links]
    if not ids:
        return []
    return list(db.scalars(select(Incident).where(Incident.id.in_(ids)).order_by(Incident.detected_at)))


def detect_repeats(db: Session, *, actor: str = "problem-detector", window_days: int = 30, min_incidents: int = 3) -> list[Problem]:
    """Group incidents by (signature, tool); open/extend a Problem for every group with a repeat."""
    since = utcnow() - timedelta(days=window_days)
    rows = db.execute(
        select(Incident, IncidentProductionContext)
        .join(IncidentProductionContext, IncidentProductionContext.incident_id == Incident.id)
        .where(Incident.detected_at >= since)
        .order_by(Incident.detected_at)
    ).all()
    groups: dict[tuple[str, str], list[Incident]] = defaultdict(list)
    for inc, ctx in rows:
        groups[(ctx.failure_signature, ctx.tool)].append(inc)

    touched: list[Problem] = []
    for (signature, tool), incidents in sorted(groups.items()):
        if len(incidents) < min_incidents:
            continue
        problem = db.scalar(
            select(Problem).where(Problem.failure_signature == signature, Problem.tool == tool, Problem.status != CLOSED)
        )
        unlinked = [i for i in incidents if problem_for_incident(db, i.id) is None]
        if problem is None:
            if not unlinked:
                continue
            title = f"Repeated {signature.replace('_', ' ')} on {tool}"
            problem = create_problem(
                db, title=title, incident_refs=[i.ref for i in unlinked], actor=actor,
                reason=f"{len(incidents)} incidents with signature {signature} on {tool} in {window_days} days",
            )
        else:
            for inc in unlinked:
                link_incident(db, problem, inc.ref, actor=actor, reason=f"repeat of {signature}")
        touched.append(problem)
    return touched


def promote_to_known_error(db: Session, problem: Problem, *, workaround: str, actor: str) -> KnownError:
    if not workaround.strip():
        raise ValidationFailure("a known error needs a workaround")
    if problem.rca_status != "APPROVED":
        raise ConflictError(f"problem {problem.ref}: the RCA must be approved before it becomes a known error")
    if db.scalar(select(KnownError).where(KnownError.problem_id == problem.id)) is not None:
        raise ConflictError(f"problem {problem.ref} already has a known error")
    ke = KnownError(
        ref=next_ref(db, KnownError, "KE"),
        problem_id=problem.id,
        title=problem.title,
        failure_signature=problem.failure_signature,
        symptom=(problem.rca or {}).get("problem_statement", ""),
        root_cause=(problem.rca or {}).get("root_cause", ""),
        workaround=workaround.strip(),
        created_by=actor,
    )
    problem.workaround = workaround.strip()
    db.add(ke)
    transition(db, problem, KNOWN_ERROR)
    return ke


def match_known_errors(db: Session, *, incident_ref: str | None = None, signature: str | None = None) -> list[KnownError]:
    """Known errors whose signature matches an incident (for first-line support: apply the workaround)."""
    if incident_ref:
        ctx = context_for(db, _incident(db, incident_ref).id)
        signature = ctx.failure_signature if ctx else None
    if not signature:
        return []
    return list(db.scalars(select(KnownError).where(KnownError.failure_signature == signature, KnownError.active.is_(True))))
