"""Problem management, RCA, on-call, escalation, bridge and KPI services."""

from datetime import UTC, datetime, timedelta

import pytest

from nirikshan.core.errors import ConflictError, NotFoundError, ValidationFailure
from nirikshan.incidents.engine import _incident_ref
from nirikshan.models import Incident, IncidentProductionContext
from nirikshan.production import bridge, escalation, kpis, oncall, problems, rca
from nirikshan.production.seed import MEMBERS, seed_factory
from tests.helpers import make_service

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


def _inc(db, *, tool="ETCH-01", sig="robot_vacuum_loss", minutes_ago=600, severity="SEV-2", ack=5.0, ttr=60.0,
         down=True, root="End effector vacuum cup worn on transfer robot", factors=("No vacuum-pressure trend alarm configured",)):
    svc = make_service(db, "equipment-interface")
    detected = NOW - timedelta(minutes=minutes_ago)
    inc = Incident(ref=_incident_ref(db), title=f"vacuum loss {tool}", severity=severity, status="RESOLVED",
                   environment_id=svc.environment_id, service_id=svc.id, service_name=svc.name, detected_at=detected,
                   dedup_key="k", root_cause=root, contributing_factors=list(factors))
    if ack is not None:
        inc.acknowledged_at = detected + timedelta(minutes=ack)
    if ttr is not None:
        inc.resolved_at = detected + timedelta(minutes=ttr)
    else:
        inc.status = "DETECTED"
    db.add(inc)
    db.flush()
    db.add(IncidentProductionContext(incident_id=inc.id, line="LINE-1", tool=tool, failure_signature=sig,
                                     production_impacting=down, downtime_minutes=ttr or 0.0 if down else 0.0))
    db.flush()
    return inc


def _rotation(db, anchor=NOW - timedelta(days=10)):
    return oncall.create_rotation(db, name=oncall.DEFAULT_ROTATION, members=MEMBERS[:3], shift_hours=12,
                                  anchor_at=anchor, manager="mgr@fab-sim.example")


# --------------------------------------------------------------------------- incident refs
def test_incident_ref_uses_highest_number_not_newest_row(db):
    a = _inc(db)
    a.ref = "INC-1500"
    db.flush()
    _inc(db, minutes_ago=10)  # created after, gets 1501
    assert _incident_ref(db) == "INC-1502"


# --------------------------------------------------------------------------- problems
def test_detect_repeats_groups_by_signature_and_tool(db):
    for m in (3000, 2000, 1000):
        _inc(db, minutes_ago=m)
    _inc(db, tool="ETCH-02", minutes_ago=500)  # same signature, different tool: not a repeat group
    _inc(db, sig="other", minutes_ago=400)
    found = problems.detect_repeats(db, window_days=30, min_incidents=3)
    assert len(found) == 1
    p = found[0]
    assert p.ref == "PRB-0001" and p.tool == "ETCH-01" and len(p.links) == 3
    # idempotent: a second run links nothing new and creates no second problem
    again = problems.detect_repeats(db, window_days=30, min_incidents=3)
    assert [x.ref for x in again] == ["PRB-0001"] and len(again[0].links) == 3
    # a new repeat is appended to the same problem
    _inc(db, minutes_ago=100)
    problems.detect_repeats(db, window_days=30, min_incidents=3)
    assert len(problems.get_problem(db, "PRB-0001").links) == 4


def test_incident_links_to_only_one_problem(db):
    a, b = _inc(db), _inc(db, minutes_ago=100)
    p = problems.create_problem(db, title="vacuum", incident_refs=[a.ref], actor="eng")
    with pytest.raises(ConflictError):
        problems.link_incident(db, p, a.ref, actor="eng")
    q = problems.create_problem(db, title="other", incident_refs=[b.ref], actor="eng")
    with pytest.raises(ConflictError, match=q.ref):
        problems.link_incident(db, p, b.ref, actor="eng")
    with pytest.raises(NotFoundError):
        problems.link_incident(db, p, "INC-9999", actor="eng")
    with pytest.raises(ValidationFailure):
        problems.create_problem(db, title="x", incident_refs=[], actor="eng")


def test_new_incident_reopens_resolved_problem(db):
    a, b = _inc(db), _inc(db, minutes_ago=100)
    p = problems.create_problem(db, title="vacuum", incident_refs=[a.ref], actor="eng")
    problems.transition(db, p, problems.RESOLVED)
    assert p.resolved_at is not None
    problems.link_incident(db, p, b.ref, actor="eng")
    assert p.status == problems.OPEN and p.resolved_at is None
    with pytest.raises(ConflictError):
        problems.transition(db, p, problems.CLOSED)  # OPEN -> CLOSED not allowed


# --------------------------------------------------------------------------- RCA
@pytest.mark.parametrize("text,category", [
    ("End effector vacuum cup worn on transfer robot", "machine"),
    ("Recipe release approved without diff review", "method"),
    ("Slurry filter change late", "material"),
    ("Operator manual override at shift handoff", "man"),
    ("Metrology gauge calibration drift", "measurement"),
    ("Cleanroom humidity excursion", "environment"),
    ("something nobody wrote a keyword for", None),
])
def test_fishbone_classifier(text, category):
    assert rca.classify(text) == category


def test_rca_prefill_is_grounded_and_needs_human_approval(db):
    incs = [_inc(db, minutes_ago=m) for m in (3000, 2000)]
    incs.append(_inc(db, minutes_ago=1000, root="Vacuum line valve sticking on transfer robot",
                     factors=("Operator re-seated wafer manually after the first alarm",)))
    p = problems.create_problem(db, title="vacuum", incident_refs=[i.ref for i in incs], actor="eng")
    rca.prefill(db, p)
    assert p.rca_status == "DRAFT" and p.status == problems.RCA_IN_PROGRESS
    assert p.rca_drafted_by == rca.AGENT_ID
    assert p.rca["root_cause"] == "End effector vacuum cup worn on transfer robot"
    assert len(p.rca["five_whys"]) == 5
    assert set(p.rca["fishbone"]) == set(rca.FISHBONE_CATEGORIES)
    machine = {c["cause"]: c for c in p.rca["fishbone"]["machine"]}
    assert machine["End effector vacuum cup worn on transfer robot"]["incidents"] == sorted(i.ref for i in incs[:2])
    assert p.rca["fishbone"]["man"][0]["incidents"] == [incs[2].ref]
    cited = {r for causes in p.rca["fishbone"].values() for c in causes for r in c["incidents"]}
    assert cited <= {i.ref for i in incs}  # every citation is a linked incident

    with pytest.raises(ConflictError):
        problems.promote_to_known_error(db, p, workaround="swap cups", actor="ic")  # not approved yet
    rca.edit(db, p, {"corrective_actions": ["Add vacuum trend alarm"]}, actor="eng@x")
    with pytest.raises(ConflictError, match="two-person"):
        rca.approve(db, p, reviewer="eng@x")
    rca.approve(db, p, reviewer="ic@x", note="ok")
    assert p.rca_status == "APPROVED" and p.rca_reviewed_by == "ic@x"
    with pytest.raises(ConflictError):
        rca.edit(db, p, {"root_cause": "x"}, actor="eng@x")
    with pytest.raises(ConflictError):
        rca.prefill(db, p)

    ke = problems.promote_to_known_error(db, p, workaround="Swap vacuum cups", actor="ic@x")
    assert ke.ref == "KE-0001" and p.status == problems.KNOWN_ERROR
    assert [k.ref for k in problems.match_known_errors(db, incident_ref=incs[0].ref)] == ["KE-0001"]
    assert problems.match_known_errors(db, signature="nope") == []
    with pytest.raises(ConflictError):
        problems.promote_to_known_error(db, p, workaround="again", actor="ic@x")


def test_rca_validation_and_reject(db):
    p = problems.create_problem(db, title="v", incident_refs=[_inc(db).ref], actor="eng")
    with pytest.raises(ConflictError):
        rca.approve(db, p, reviewer="ic")  # NONE, nothing to approve
    rca.prefill(db, p)
    with pytest.raises(ValidationFailure):
        rca.edit(db, p, {"five_whys": [{}]}, actor="eng")
    with pytest.raises(ValidationFailure):
        rca.edit(db, p, {"fishbone": {"machine": []}}, actor="eng")
    with pytest.raises(ValidationFailure):
        rca.reject(db, p, reviewer="ic", note=" ")
    rca.reject(db, p, reviewer="ic", note="whys 3-4 are guesses")
    assert p.rca_status == "REJECTED"
    rca.edit(db, p, {"root_cause": ""}, actor="eng")
    with pytest.raises(ValidationFailure, match="root cause"):
        rca.approve(db, p, reviewer="ic")


def test_prefill_without_incidents_fails(db):
    p = problems.create_problem(db, title="v", incident_refs=[_inc(db).ref], actor="eng")
    p.links.clear()
    db.flush()
    with pytest.raises(ValidationFailure):
        rca.prefill(db, p)


# --------------------------------------------------------------------------- on-call
def test_oncall_rotation_is_24x7_without_gaps(db):
    rot = _rotation(db)
    anchor = rot.anchor_at
    s0 = oncall.on_call_at(rot, anchor + timedelta(hours=1))
    s1 = oncall.on_call_at(rot, anchor + timedelta(hours=13))
    s3 = oncall.on_call_at(rot, anchor + timedelta(hours=37))
    assert s0["primary"] == MEMBERS[0] and s0["secondary"] == MEMBERS[1]
    assert s1["primary"] == MEMBERS[1] and s1["secondary"] == MEMBERS[2]
    assert s3["primary"] == MEMBERS[0]  # wraps after 3 members
    week = oncall.schedule(rot, start=anchor, hours=168)
    assert len(week) == 14
    assert all(s["primary"] != s["secondary"] for s in week)
    assert oncall.coverage_gaps(rot, start=anchor, hours=24 * 30) == []
    before = oncall.on_call_at(rot, anchor - timedelta(hours=1))  # before the anchor still resolves
    assert before["index"] == -1 and before["primary"] == MEMBERS[2]


def test_oncall_validation(db):
    with pytest.raises(ValidationFailure):
        oncall.create_rotation(db, name="r", members=MEMBERS[:1], anchor_at=NOW)
    with pytest.raises(ValidationFailure):
        oncall.create_rotation(db, name="r", members=MEMBERS[:2], shift_hours=7, anchor_at=NOW)
    with pytest.raises(ValidationFailure):
        oncall.create_rotation(db, name="r", members=[MEMBERS[0], MEMBERS[0]], anchor_at=NOW)
    with pytest.raises(NotFoundError):
        oncall.get_rotation(db, "missing")


# --------------------------------------------------------------------------- escalation + bridge
def test_escalation_follows_severity_policy(db):
    _rotation(db)
    escalation.ensure_default_policies(db)
    unacked = _inc(db, minutes_ago=20, severity="SEV-1", ack=None, ttr=None)
    acked = _inc(db, tool="ETCH-02", minutes_ago=20, severity="SEV-1", ack=3.0, ttr=None)
    acked.status = "ACKNOWLEDGED"
    sev3 = _inc(db, tool="CMP-01", sig="slurry", minutes_ago=20, severity="SEV-3", ack=None, ttr=None, down=False)
    db.flush()

    res = escalation.evaluate(db, now=NOW)
    levels = {(e.incident_id, e.level, e.target_role) for e in res["escalations"]}
    assert {(unacked.id, 1, "primary"), (unacked.id, 2, "secondary"), (unacked.id, 3, "manager")} <= levels
    assert (acked.id, 1, "primary") in levels and (acked.id, 2, "secondary") not in levels
    assert {lvl for i, lvl, _ in levels if i == sev3.id} == {1}  # SEV-3 secondary is due at +120 min
    assert all(e.channel == "record-only" for e in res["escalations"])
    manager = next(e for e in res["escalations"] if e.target_role == "manager")
    assert manager.target == "mgr@fab-sim.example"
    # production-down SEV-1s get a bridge; SEV-3 does not
    assert {b.incident_id for b in res["bridges_opened"]} == {unacked.id, acked.id}
    # idempotent
    again = escalation.evaluate(db, now=NOW)
    assert again["escalations"] == [] and again["bridges_opened"] == []
    assert any(e.kind == "escalated" for e in unacked.events)


def test_escalation_policy_validation(db):
    escalation.ensure_default_policies(db)
    with pytest.raises(ValidationFailure):
        escalation.update_policy(db, "SEV-2", steps=[{"after_minutes": 5, "target": "primary"},
                                                     {"after_minutes": 5, "target": "secondary"}])
    with pytest.raises(ValidationFailure):
        escalation.update_policy(db, "SEV-2", steps=[{"after_minutes": 0, "target": "ceo"}])
    with pytest.raises(NotFoundError):
        escalation.update_policy(db, "SEV-9", steps=[])
    p = escalation.update_policy(db, "SEV-2", steps=[{"after_minutes": 0, "target": "primary"}], open_bridge=True,
                                 ack_target_minutes=10)
    assert p.open_bridge_when_production_down and p.ack_target_minutes == 10
    with pytest.raises(ValidationFailure):
        escalation.update_policy(db, "SEV-2", steps=[], ack_target_minutes=0)


def test_bridge_lifecycle_and_timeline(db):
    inc = _inc(db, minutes_ago=30, severity="SEV-1", ack=None, ttr=None)
    b = bridge.open_bridge(db, inc, owner="asha@x", at=NOW - timedelta(minutes=25))
    assert b.ref == "BRG-0001" and b.status == "OPEN" and b.line == "LINE-1"
    with pytest.raises(ConflictError):
        bridge.open_bridge(db, inc, owner="asha@x")
    bridge.post_update(db, b, author="asha@x", message="cups swapped", status="MONITORING", owner="ravi@x",
                       at=NOW - timedelta(minutes=10))
    assert b.status == "MONITORING" and b.owner == "ravi@x"
    with pytest.raises(ValidationFailure):
        bridge.post_update(db, b, author="x", message="")
    with pytest.raises(ValidationFailure):
        bridge.post_update(db, b, author="x", message="m", status="CLOSED")
    bridge.close_bridge(db, b, author="ravi@x", message="restored", at=NOW)
    with pytest.raises(ConflictError):
        bridge.post_update(db, b, author="x", message="late")
    with pytest.raises(ConflictError):
        bridge.close_bridge(db, b, author="x", message="again")
    assert bridge.downtime_minutes(b) == pytest.approx(30.0)
    kinds = [t["kind"] for t in bridge.timeline(db, b)]
    assert kinds[0] == "incident:detected" or kinds[0].startswith("bridge")
    assert kinds[-1] == "bridge:closed" and "bridge:monitoring" in kinds
    assert [x.ref for x in bridge.list_bridges(db, status="CLOSED")] == ["BRG-0001"]


# --------------------------------------------------------------------------- KPIs
def test_kpis_from_known_timestamps(db):
    escalation.ensure_default_policies(db)  # SEV-2 ack target 15 min
    _inc(db, minutes_ago=5000, ack=10, ttr=100)
    _inc(db, minutes_ago=4000, ack=20, ttr=200)            # repeat (same sig+tool within 30 d), ack breach
    _inc(db, tool="CMP-01", sig="s2", minutes_ago=3000, ack=30, ttr=300, down=False)  # breach
    k = kpis.compute(db, days=30, now=NOW)
    assert k["incidents"] == 3
    assert k["mtta"]["mean_minutes"] == 20.0 and k["mtta"]["median_minutes"] == 20.0
    assert k["mttr"]["mean_minutes"] == 200.0
    assert k["downtime_minutes_by_tool"] == {"ETCH-01": 300.0}
    assert k["downtime_minutes_by_line"] == {"LINE-1": 300.0}
    assert k["repeat_incidents"] == 1 and k["repeat_incident_rate"] == round(1 / 3, 4)
    assert k["ack_target_breaches"] == 2
    empty = kpis.compute(db, days=1, now=NOW - timedelta(days=60))
    assert empty["incidents"] == 0 and empty["mtta"]["mean_minutes"] is None and empty["repeat_incident_rate"] is None


def test_seed_is_deterministic_and_labelled_simulated(db):
    info = seed_factory(db, now=NOW)
    assert info["simulated"] is True and info["history_incidents"] > 100
    assert info["problems"] >= 5 and info["bridges_opened"] == 2
    k = kpis.compute(db, days=90, now=NOW)
    assert k["simulated_incidents"] == k["incidents"]
    assert k["known_errors_active"] == 1
    titles = [i.title for i in db.query(Incident).all()]
    assert all(t.startswith("[SIMULATED]") for t in titles)
    with pytest.raises(ConflictError):
        seed_factory(db, now=NOW)
    b = bridge.list_bridges(db)
    assert {x.status for x in b} == {"OPEN", "MONITORING"}
    assert all(t["at"] >= x.opened_at - timedelta(hours=1) for x in b for t in bridge.timeline(db, x) if
               t["kind"].startswith("bridge"))
