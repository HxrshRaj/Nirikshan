"""Production-support KPIs, computed from stored incident timestamps.

Definitions (all over incidents that carry an ``IncidentProductionContext`` and
were detected inside the window):

* **MTTA**: mean of ``acknowledged_at - detected_at`` over acknowledged incidents.
* **MTTR**: mean of ``resolved_at - detected_at`` over resolved incidents
  (time to restore service, detection to resolution).
* **Downtime minutes**: sum of ``downtime_minutes`` for production-impacting
  incidents, grouped by line and by tool.
* **Repeat-incident rate**: share of incidents whose (failure signature, tool)
  had already occurred within the preceding ``repeat_window_days``.
* **Ack-target breaches**: acknowledged later than the severity policy's
  ``ack_target_minutes`` (or never acknowledged while the target has passed).
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nirikshan.core.clock import utcnow
from nirikshan.models import EscalationPolicy, Incident, IncidentProductionContext, KnownError, Problem


def _minutes(a: datetime, b: datetime) -> float:
    return (b - a).total_seconds() / 60


def _summary(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "mean_minutes": None, "median_minutes": None, "p90_minutes": None}
    ordered = sorted(values)
    p90 = ordered[min(len(ordered) - 1, int(round(0.9 * (len(ordered) - 1))))]
    return {"n": len(values), "mean_minutes": round(statistics.fmean(values), 1),
            "median_minutes": round(statistics.median(values), 1), "p90_minutes": round(p90, 1)}


def compute(db: Session, *, days: int = 90, now: datetime | None = None, repeat_window_days: int = 30) -> dict:
    now = now or utcnow()
    since = now - timedelta(days=days)
    rows = db.execute(
        select(Incident, IncidentProductionContext)
        .join(IncidentProductionContext, IncidentProductionContext.incident_id == Incident.id)
        .where(Incident.detected_at >= since - timedelta(days=repeat_window_days), Incident.detected_at <= now)
        .order_by(Incident.detected_at)
    ).all()
    ack_targets = {p.severity: p.ack_target_minutes for p in db.scalars(select(EscalationPolicy))}

    in_window = [(i, c) for i, c in rows if i.detected_at >= since]
    last_seen: dict[tuple[str, str], datetime] = {}
    repeats = 0
    for inc, ctx in rows:
        key = (ctx.failure_signature, ctx.tool)
        prev = last_seen.get(key)
        if inc.detected_at >= since and prev is not None and inc.detected_at - prev <= timedelta(days=repeat_window_days):
            repeats += 1
        last_seen[key] = inc.detected_at

    tta, ttr = [], []
    by_sev: dict[str, dict[str, list[float]]] = defaultdict(lambda: {"tta": [], "ttr": []})
    down_line: dict[str, float] = defaultdict(float)
    down_tool: dict[str, float] = defaultdict(float)
    breaches = 0
    simulated = 0
    for inc, ctx in in_window:
        simulated += int(bool(ctx.simulated))
        if inc.acknowledged_at:
            v = _minutes(inc.detected_at, inc.acknowledged_at)
            tta.append(v)
            by_sev[inc.severity]["tta"].append(v)
        target = ack_targets.get(inc.severity)
        if target is not None:
            if inc.acknowledged_at:
                breaches += int(_minutes(inc.detected_at, inc.acknowledged_at) > target)
            elif _minutes(inc.detected_at, now) > target:
                breaches += 1
        if inc.resolved_at:
            v = _minutes(inc.detected_at, inc.resolved_at)
            ttr.append(v)
            by_sev[inc.severity]["ttr"].append(v)
        if ctx.production_impacting:
            down_line[ctx.line] += ctx.downtime_minutes
            down_tool[ctx.tool] += ctx.downtime_minutes

    n = len(in_window)
    return {
        "window": {"from": since, "to": now, "days": days},
        "incidents": n,
        "simulated_incidents": simulated,
        "open_incidents": sum(1 for i, _ in in_window if i.resolved_at is None),
        "mtta": _summary(tta),
        "mttr": _summary(ttr),
        "by_severity": {s: {"mtta": _summary(v["tta"]), "mttr": _summary(v["ttr"])} for s, v in sorted(by_sev.items())},
        "downtime_minutes_total": round(sum(down_line.values()), 1),
        "downtime_minutes_by_line": {k: round(v, 1) for k, v in sorted(down_line.items())},
        "downtime_minutes_by_tool": {k: round(v, 1) for k, v in sorted(down_tool.items(), key=lambda kv: -kv[1])},
        "repeat_incidents": repeats,
        "repeat_incident_rate": round(repeats / n, 4) if n else None,
        "repeat_window_days": repeat_window_days,
        "ack_target_breaches": breaches,
        "ack_target_breach_rate": round(breaches / n, 4) if n else None,
        "problems_open": db.scalar(select(func.count(Problem.id)).where(Problem.status.notin_(["RESOLVED", "CLOSED"]))),
        "known_errors_active": db.scalar(select(func.count(KnownError.id)).where(KnownError.active.is_(True))),
    }
