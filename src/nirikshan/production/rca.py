"""Root-cause analysis for a Problem: 5 Whys plus a fishbone (Ishikawa) with the
six classic manufacturing categories.

The RCA *drafting agent* pre-fills the template from facts already stored on
the linked incidents (their recorded root causes, contributing factors, timeline
event kinds and production context). It is deterministic and grounded by
construction, like the platform's mock reasoner: every fishbone cause cites the
incident refs it came from, and nothing is invented. No LLM is called for RCA
drafting. A draft is never final: an Incident Commander must approve it, and the
approver may not be the person who last edited it.
"""

from __future__ import annotations

from collections import Counter

from sqlalchemy.orm import Session

from nirikshan.core.clock import utcnow
from nirikshan.core.errors import ConflictError, ValidationFailure
from nirikshan.models import Problem
from nirikshan.production import problems as pm

FISHBONE_CATEGORIES = ("machine", "method", "material", "man", "measurement", "environment")
AGENT_ID = "rca-agent/deterministic-v1"

# Ordered: the first category whose keywords appear wins. Measurement is checked
# before machine so "sensor calibration drift" is a measurement cause, and man
# before material so "operator re-seated the wafer" is a people cause.
_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("measurement", ("metrology", "calibration", "gauge", "spc", "measurement", "false alarm", "sensor offset", "thermocouple")),
    ("environment", ("humidity", "cleanroom", "facility", "power dip", "power sag", "ambient", "exhaust", "network", "chiller")),
    ("man", ("operator", "manual", "training", "shift handoff", "human", "technician")),
    ("material", ("wafer", "gas", "chemical", "slurry", "photoresist", "consumable", "pad", "lot ", "reticle")),
    ("method", ("recipe", "procedure", "sop", "parameter", "release", "deployment", "config", "software", "sequence", "interlock logic")),
    ("machine", ("robot", "chamber", "pump", "valve", "rf ", "generator", "controller", "vacuum", "motor", "bearing", "end effector", "hardware", "tool")),
]


def classify(text: str) -> str | None:
    t = f" {text.lower()} "
    for category, words in _KEYWORDS:
        if any(w in t for w in words):
            return category
    return None


def empty_template() -> dict:
    return {
        "problem_statement": "",
        "five_whys": [{"why": i + 1, "question": "", "answer": "", "evidence": []} for i in range(5)],
        "fishbone": {c: [] for c in FISHBONE_CATEGORIES},
        "unclassified": [],
        "root_cause": "",
        "corrective_actions": [],
    }


def prefill(db: Session, problem: Problem) -> Problem:
    """Draft the RCA from the linked incidents. Replaces any earlier draft; refuses if already approved."""
    if problem.rca_status == "APPROVED":
        raise ConflictError(f"problem {problem.ref}: RCA already approved; reject it first to redraft")
    incidents = pm.linked_incidents(db, problem)
    if not incidents:
        raise ValidationFailure(f"problem {problem.ref} has no linked incidents to draft from")

    rca = empty_template()
    refs = [i.ref for i in incidents]
    first, last = incidents[0], incidents[-1]
    downtime = sum((pm.context_for(db, i.id).downtime_minutes if pm.context_for(db, i.id) else 0.0) for i in incidents)
    rca["problem_statement"] = (
        f"{len(incidents)} incidents with signature '{problem.failure_signature or 'n/a'}' on "
        f"{problem.tool or 'n/a'} ({problem.line or 'n/a'}) between {first.detected_at:%Y-%m-%d} and "
        f"{last.detected_at:%Y-%m-%d}, {downtime:.0f} production-down minutes in total."
    )

    # Fishbone: every recorded root cause and contributing factor, classified, with citations.
    cited: dict[tuple[str, str], set[str]] = {}
    for inc in incidents:
        for text in [inc.root_cause, *(inc.contributing_factors or [])]:
            text = (text or "").strip()
            if not text or text == "not yet determined":
                continue
            category = classify(text) or "unclassified"
            cited.setdefault((category, text), set()).add(inc.ref)
    for (category, text), sources in sorted(cited.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        entry = {"cause": text, "incidents": sorted(sources), "count": len(sources)}
        (rca["unclassified"] if category == "unclassified" else rca["fishbone"][category]).append(entry)

    # 5 Whys: a chain from the symptom down to the most frequently recorded cause.
    root_counts = Counter((i.root_cause or "").strip() for i in incidents if (i.root_cause or "").strip())
    top_cause, top_n = (root_counts.most_common(1)[0] if root_counts else ("", 0))
    factor_counts = Counter(f for i in incidents for f in (i.contributing_factors or []))
    top_factors = [f for f, _ in factor_counts.most_common(2)]
    chain = [
        (f"Why did {problem.tool or 'the tool'} stop production?", first.title, [first.ref]),
        ("Why did that failure occur?", top_cause or "not recorded on the incidents", sorted(r for r, i in zip(refs, incidents, strict=True) if (i.root_cause or "").strip() == top_cause)),
        ("Why was the cause not prevented?", top_factors[0] if top_factors else "", []),
        ("Why was it not caught earlier?", top_factors[1] if len(top_factors) > 1 else "", []),
        ("Why did it repeat?", f"Recurred {len(incidents)} times; no permanent corrective action recorded" if not problem.permanent_fix else problem.permanent_fix, refs),
    ]
    for step, (question, answer, evidence) in zip(rca["five_whys"], chain, strict=True):
        step["question"], step["answer"], step["evidence"] = question, answer, evidence
    rca["root_cause"] = top_cause
    rca["draft_notes"] = (
        f"Drafted by {AGENT_ID} from {len(incidents)} linked incidents; {top_n} of them record this root cause. "
        "Whys 3-4 come from the most frequent contributing factors and need human confirmation."
    )

    problem.rca = rca
    problem.rca_status = "DRAFT"
    problem.rca_drafted_by = AGENT_ID
    problem.rca_edited_by = AGENT_ID
    problem.rca_reviewed_by = None
    problem.rca_reviewed_at = None
    if problem.status == pm.OPEN:
        pm.transition(db, problem, pm.RCA_IN_PROGRESS)
    db.flush()
    return problem


def validate(rca: dict) -> None:
    whys = rca.get("five_whys")
    if not isinstance(whys, list) or len(whys) != 5:
        raise ValidationFailure("five_whys must contain exactly 5 entries")
    fishbone = rca.get("fishbone")
    if not isinstance(fishbone, dict) or set(fishbone) != set(FISHBONE_CATEGORIES):
        raise ValidationFailure(f"fishbone must have exactly these categories: {', '.join(FISHBONE_CATEGORIES)}")


def edit(db: Session, problem: Problem, rca: dict, *, actor: str) -> Problem:
    if problem.rca_status == "APPROVED":
        raise ConflictError(f"problem {problem.ref}: RCA is approved and locked")
    merged = {**empty_template(), **(problem.rca or {}), **rca}
    validate(merged)
    problem.rca = merged
    problem.rca_status = "DRAFT"
    problem.rca_edited_by = actor
    db.flush()
    return problem


def approve(db: Session, problem: Problem, *, reviewer: str, note: str = "") -> Problem:
    if problem.rca_status != "DRAFT":
        raise ConflictError(f"problem {problem.ref}: only a DRAFT RCA can be approved (is {problem.rca_status})")
    validate(problem.rca or {})
    if not (problem.rca or {}).get("root_cause", "").strip():
        raise ValidationFailure("an RCA needs a root cause before approval")
    if problem.rca_edited_by and problem.rca_edited_by.lower() == reviewer.lower():
        raise ConflictError("the last editor of an RCA cannot approve it (two-person rule)")
    problem.rca_status = "APPROVED"
    problem.rca_reviewed_by = reviewer
    problem.rca_reviewed_at = utcnow()
    problem.rca_review_note = note
    db.flush()
    return problem


def reject(db: Session, problem: Problem, *, reviewer: str, note: str) -> Problem:
    if problem.rca_status not in ("DRAFT", "APPROVED"):
        raise ConflictError(f"problem {problem.ref}: nothing to reject (RCA is {problem.rca_status})")
    if not note.strip():
        raise ValidationFailure("a rejection needs a reason")
    problem.rca_status = "REJECTED"
    problem.rca_reviewed_by = reviewer
    problem.rca_reviewed_at = utcnow()
    problem.rca_review_note = note
    db.flush()
    return problem
