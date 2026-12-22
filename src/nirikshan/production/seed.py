"""Deterministic SIMULATED fab production-support data.

Everything here is invented for demonstration: tools, lines, people, failure
signatures, timings. Every incident is tagged ``[SIMULATED]`` in its title and
has ``simulated=True`` on its production context; people use the reserved
``example`` domain. The same seed always produces the same incidents relative
to ``now``, so KPI numbers in the docs are reproducible.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nirikshan.catalog.service import get_or_create_service
from nirikshan.core.clock import utcnow
from nirikshan.core.errors import ConflictError, NotFoundError
from nirikshan.incidents.engine import _incident_ref, add_event
from nirikshan.models import Incident, IncidentProductionContext
from nirikshan.production import bridge, escalation, oncall, problems, rca

ENVIRONMENT = "fab-sim"
DEFAULT_SEED = 20261222
LINES = {"LINE-1": ["ETCH-01", "ETCH-02"], "LINE-2": ["LITHO-01", "LITHO-02"], "LINE-3": ["CMP-01", "CMP-02"]}
TOOL_LINE = {t: line for line, tools in LINES.items() for t in tools}
SERVICES = ("mes-dispatch", "equipment-interface", "recipe-management", "spc-monitor")
MEMBERS = [
    {"email": f"{n}@fab-sim.example", "name": n.replace(".", " ").title()}
    for n in ("asha.k", "ravi.m", "lena.o", "tomas.r", "mei.c", "dev.p")
]
MANAGER = "shift.manager@fab-sim.example"


@dataclass(frozen=True)
class Signature:
    key: str
    service: str
    tools: tuple[str, ...]
    weights: tuple[float, ...]
    title: str
    root_cause: str
    alt_root_cause: str
    factors: tuple[str, ...]
    sev_weights: tuple[float, float, float, float]  # SEV-1..SEV-4
    p_production_down: float
    frequency: float


SIGNATURES = (
    Signature("robot_vacuum_loss", "equipment-interface", ("ETCH-01", "ETCH-02"), (0.8, 0.2),
              "Wafer transfer robot vacuum loss on {tool}", "End effector vacuum cup worn on transfer robot",
              "Vacuum line valve sticking on transfer robot",
              ("PM interval for vacuum cups exceeded", "No vacuum-pressure trend alarm configured",
               "Operator re-seated wafer manually after the first alarm"), (0.35, 0.5, 0.15, 0.0), 0.9, 0.22),
    Signature("rf_reflected_power", "equipment-interface", ("ETCH-01", "ETCH-02"), (0.3, 0.7),
              "RF reflected power fault on {tool}", "RF generator match unit drift",
              "RF cable connector loose on chamber lid",
              ("Chamber seasoning procedure skipped after wet clean", "Reflected power SPC limits too wide"),
              (0.2, 0.5, 0.3, 0.0), 0.8, 0.14),
    Signature("recipe_mismatch", "recipe-management", ("LITHO-01", "LITHO-02"), (0.5, 0.5),
              "Recipe parameter mismatch rejected lot on {tool}", "Recipe parameter mismatch after recipe release",
              "Stale recipe cached on tool controller",
              ("Recipe release approved without diff review", "Operator manual override at shift handoff"),
              (0.1, 0.5, 0.4, 0.0), 0.6, 0.16),
    Signature("slurry_flow_low", "equipment-interface", ("CMP-01", "CMP-02"), (0.4, 0.6),
              "Slurry flow low alarm on {tool}", "Slurry supply pressure low from consumable filter clog",
              "Slurry pump diaphragm wear", ("Slurry filter change late", "Facility DI water pressure dip"),
              (0.1, 0.6, 0.3, 0.0), 0.7, 0.14),
    Signature("mes_dispatch_timeout", "mes-dispatch", ("LITHO-01", "ETCH-02", "CMP-01"), (0.4, 0.3, 0.3),
              "MES dispatch timeout starving {tool}",
              "MES dispatch database connection pool exhausted after software release",
              "Dispatch rule config change increased query load",
              ("Deployment during shift change", "No load test for dispatch release"), (0.3, 0.5, 0.2, 0.0),
              0.5, 0.12),
    Signature("spc_false_alarm", "spc-monitor", ("LITHO-02", "CMP-02"), (0.6, 0.4),
              "SPC out-of-control alarm on {tool}", "Metrology gauge calibration drift causing SPC false alarm",
              "Thermocouple offset after sensor replacement", ("Calibration overdue", "Cleanroom humidity excursion"),
              (0.0, 0.2, 0.5, 0.3), 0.2, 0.12),
    Signature("chiller_temp_excursion", "equipment-interface", ("ETCH-02", "CMP-01"), (0.7, 0.3),
              "Process chiller temperature excursion on {tool}",
              "Chiller temperature excursion from facility chiller fault", "Ambient temperature rise in sub-fab",
              ("No redundant chiller on the loop", "Facility chiller alarm not routed to fab support"),
              (0.3, 0.4, 0.3, 0.0), 0.8, 0.10),
)

_ACK_MEDIAN = {"SEV-1": 4.0, "SEV-2": 11.0, "SEV-3": 35.0, "SEV-4": 120.0}
_RESTORE_MEDIAN = {"SEV-1": 75.0, "SEV-2": 95.0, "SEV-3": 140.0, "SEV-4": 300.0}


def _lognormal(rng: random.Random, median: float, sigma: float = 0.55) -> float:
    import math

    return rng.lognormvariate(math.log(median), sigma)


def _pick(rng: random.Random, items, weights):
    return rng.choices(items, weights=weights, k=1)[0]


def _new_incident(db: Session, *, sig: Signature, tool: str, severity: str, detected: datetime, services: dict) -> Incident:
    svc = services[sig.service]
    inc = Incident(ref=_incident_ref(db), title=f"[SIMULATED] {sig.title.format(tool=tool)}", severity=severity,
                   status="DETECTED", environment_id=svc.environment_id, service_id=svc.id, service_name=svc.name,
                   detected_at=detected, created_at=detected,
                   summary=f"Simulated fab incident on {tool} ({TOOL_LINE[tool]}); signature {sig.key}.",
                   dedup_key=f"fab-sim:{sig.key}:{tool}", affected_services=[svc.name], blast_radius={})
    db.add(inc)
    db.flush()
    add_event(db, inc, kind="detected", at=detected, actor="fab-sim", source="system",
              message=f"[SIMULATED] {sig.key} alarm raised by {tool}")
    return inc


def seed_factory(db: Session, *, seed: int = DEFAULT_SEED, days: int = 90, now: datetime | None = None) -> dict:
    """Create the simulated fab dataset. Refuses to run twice on the same database."""
    if db.scalar(select(func.count(IncidentProductionContext.id))):
        raise ConflictError("factory data already seeded")
    now = (now or utcnow()).replace(microsecond=0)
    rng = random.Random(seed)
    services = {name: get_or_create_service(db, name, environment=ENVIRONMENT, kind="service", tier=1)
                for name in SERVICES}

    anchor = (now - timedelta(days=days + 1)).replace(hour=6, minute=0, second=0)
    try:
        rot = oncall.get_rotation(db)
    except NotFoundError:
        rot = oncall.create_rotation(db, name=oncall.DEFAULT_ROTATION, members=MEMBERS, shift_hours=12,
                                     anchor_at=anchor, manager=MANAGER)
    escalation.ensure_default_policies(db)

    # ----- 90 days of resolved history -------------------------------------------------
    incidents = []
    t = now - timedelta(days=days)
    end_history = now - timedelta(hours=6)
    while True:
        t += timedelta(hours=rng.expovariate(1 / 16.0))  # about 1.5 incidents a day
        if t >= end_history:
            break
        sig = _pick(rng, SIGNATURES, [s.frequency for s in SIGNATURES])
        tool = _pick(rng, sig.tools, sig.weights)
        severity = _pick(rng, ("SEV-1", "SEV-2", "SEV-3", "SEV-4"), sig.sev_weights)
        down = rng.random() < sig.p_production_down
        inc = _new_incident(db, sig=sig, tool=tool, severity=severity, detected=t, services=services)
        duty = oncall.on_call_at(rot, t)
        ack = t + timedelta(minutes=_lognormal(rng, _ACK_MEDIAN[severity]))
        restore = ack + timedelta(minutes=_lognormal(rng, _RESTORE_MEDIAN[severity]))
        resolved = restore + timedelta(minutes=rng.uniform(10, 90))
        root = sig.root_cause if rng.random() < 0.8 else sig.alt_root_cause
        factors = [f for f in sig.factors if rng.random() < 0.6] or [sig.factors[0]]
        who = duty["primary"]["email"]
        inc.status, inc.acknowledged_at, inc.acknowledged_by = "RESOLVED", ack, who
        inc.mitigated_at, inc.resolved_at, inc.resolved_by = restore, resolved, who
        inc.root_cause, inc.contributing_factors = root, factors
        add_event(db, inc, kind="status_changed", at=ack, actor=who, source="human", message="Status DETECTED -> ACKNOWLEDGED")
        add_event(db, inc, kind="status_changed", at=restore, actor=who, source="human",
                  message=f"Status ACKNOWLEDGED -> MITIGATING: {tool} returned to production")
        add_event(db, inc, kind="status_changed", at=resolved, actor=who, source="human",
                  message=f"Status MITIGATING -> RESOLVED: {root}")
        db.add(IncidentProductionContext(incident_id=inc.id, line=TOOL_LINE[tool], tool=tool, failure_signature=sig.key,
                                         production_impacting=down,
                                         downtime_minutes=round((restore - t).total_seconds() / 60, 1) if down else 0.0,
                                         simulated=True))
        incidents.append(inc)
    db.flush()

    # ----- problems from repeats, RCA drafted by the agent ------------------------------
    found = problems.detect_repeats(db, actor="problem-detector", window_days=days + 1, min_incidents=3)
    for p in found:
        rca.prefill(db, p)
    # One problem taken through human review so the known-error database is not empty.
    # The reviewer is a simulated person; this approval is part of the simulated dataset.
    if found:
        top = max(found, key=lambda p: len(p.links))
        rca.approve(db, top, reviewer="asha.k@fab-sim.example", note="[SIMULATED] review seeded for the demo dataset")
        problems.promote_to_known_error(
            db, top, actor="asha.k@fab-sim.example",
            workaround="[SIMULATED] Swap end effector vacuum cups from the spares kit and re-teach the transfer station; "
                       "check vacuum pressure > -70 kPa before releasing the tool." if top.failure_signature == "robot_vacuum_loss"
                       else "[SIMULATED] Apply the documented recovery for this signature and hold the tool for engineering.",
        )

    # ----- live production-down events: escalations + bridges ---------------------------
    live = []
    for minutes_ago, key, tool, severity, ack_after in ((42, "robot_vacuum_loss", "ETCH-01", "SEV-1", 6),
                                                         (12, "slurry_flow_low", "CMP-02", "SEV-1", None),
                                                         (25, "recipe_mismatch", "LITHO-01", "SEV-2", None)):
        sig = next(s for s in SIGNATURES if s.key == key)
        detected = now - timedelta(minutes=minutes_ago)
        inc = _new_incident(db, sig=sig, tool=tool, severity=severity, detected=detected, services=services)
        db.add(IncidentProductionContext(incident_id=inc.id, line=TOOL_LINE[tool], tool=tool, failure_signature=key,
                                         production_impacting=severity == "SEV-1", downtime_minutes=0.0, simulated=True))
        if ack_after is not None:
            who = oncall.on_call_at(rot, detected)["primary"]["email"]
            inc.status, inc.acknowledged_at, inc.acknowledged_by = "ACKNOWLEDGED", detected + timedelta(minutes=ack_after), who
            add_event(db, inc, kind="status_changed", at=inc.acknowledged_at, actor=who, source="human",
                      message="Status DETECTED -> ACKNOWLEDGED")
        live.append(inc)
    db.flush()
    for inc in live:
        p = next((p for p in found if p.failure_signature == problems.context_for(db, inc.id).failure_signature
                  and p.tool == problems.context_for(db, inc.id).tool), None)
        if p is not None and p.status != problems.CLOSED:
            problems.link_incident(db, p, inc.ref, actor="problem-detector", reason="repeat of a known signature")
    # Evaluate the policy as the escalation worker would have: once mid-event, once now.
    early = escalation.evaluate(db, now=now - timedelta(minutes=35))
    result = escalation.evaluate(db, now=now)
    result = {k: early[k] + result[k] for k in result}
    first = bridge.bridge_for_incident(db, live[0].id)
    if first is not None:
        bridge.post_update(db, first, author=first.owner, at=now - timedelta(minutes=30),
                           message="[SIMULATED] Known error KE matched; swapping vacuum cups per workaround. "
                                   "Lots on ETCH-01 rerouted to ETCH-02.")
        bridge.post_update(db, first, author=first.owner, at=now - timedelta(minutes=8), status="MONITORING",
                           message="[SIMULATED] Tool re-qualified with a test wafer; monitoring the first production lot.")
    db.flush()
    return {
        "seed": seed,
        "history_incidents": len(incidents),
        "open_incidents": len(live),
        "problems": len(found),
        "escalations_fired": len(result["escalations"]),
        "bridges_opened": len(result["bridges_opened"]),
        "environment": ENVIRONMENT,
        "simulated": True,
    }
