"""Production-support API: seed, KPIs, problem/RCA review flow, on-call, bridges, RBAC."""

import pytest

pytestmark = pytest.mark.e2e


def test_production_support_flow(api_client, auth_headers):
    admin = auth_headers()
    api_client.post("/api/demo/seed", headers=admin)  # demo users, one per role
    ic = auth_headers("incident_commander@nirikshan.dev", "incident_commander12345")
    eng = auth_headers("engineer@nirikshan.dev", "engineer12345")
    viewer = auth_headers("viewer@nirikshan.dev", "viewer12345")

    assert api_client.post("/api/production/seed", headers=eng).status_code == 403
    r = api_client.post("/api/production/seed", headers=admin)
    assert r.status_code == 200, r.text
    assert r.json()["simulated"] is True
    assert api_client.post("/api/production/seed", headers=admin).status_code == 409

    k = api_client.get("/api/production/kpis", headers=viewer).json()
    assert k["incidents"] > 100 and k["mtta"]["mean_minutes"] > 0 and k["downtime_minutes_by_line"]

    probs = api_client.get("/api/problems", headers=viewer).json()
    draft = next(p for p in probs if p["rca_status"] == "DRAFT")
    ref = draft["ref"]
    detail = api_client.get(f"/api/problems/{ref}", headers=viewer).json()
    assert detail["incidents"] and len(detail["rca"]["five_whys"]) == 5

    # engineer edits, cannot approve; IC approves; viewer cannot mutate
    assert api_client.put(f"/api/problems/{ref}/rca", headers=viewer, json={"rca": {}}).status_code == 403
    r = api_client.put(f"/api/problems/{ref}/rca", headers=eng,
                       json={"rca": {"corrective_actions": ["Add trend alarm"]}})
    assert r.status_code == 200 and r.json()["rca_edited_by"] == "engineer@nirikshan.dev"
    assert api_client.post(f"/api/problems/{ref}/rca/approve", headers=eng, json={}).status_code == 403
    r = api_client.post(f"/api/problems/{ref}/rca/approve", headers=ic, json={"note": "agreed"})
    assert r.status_code == 200 and r.json()["rca_status"] == "APPROVED"
    r = api_client.post(f"/api/problems/{ref}/known-error", headers=ic, json={"workaround": "Apply the recovery SOP"})
    assert r.status_code == 201
    assert any(x["ref"] == r.json()["ref"] for x in api_client.get("/api/known-errors", headers=viewer).json())
    sig = r.json()["failure_signature"]
    assert api_client.get(f"/api/known-errors/match?signature={sig}", headers=viewer).json()

    # re-drafting an approved RCA is refused
    assert api_client.post(f"/api/problems/{ref}/rca/prefill", headers=eng).status_code == 409

    # on-call + escalation
    now = api_client.get("/api/oncall/now", headers=viewer).json()
    assert now["primary"]["email"] != now["secondary"]["email"]
    sched = api_client.get("/api/oncall/schedule?hours=48", headers=viewer).json()
    assert len(sched["shifts"]) == 4
    pols = api_client.get("/api/escalation/policies", headers=viewer).json()
    assert [p["severity"] for p in pols] == ["SEV-1", "SEV-2", "SEV-3", "SEV-4"]
    assert api_client.post("/api/escalation/evaluate", headers=eng).status_code == 403
    assert api_client.post("/api/escalation/evaluate", headers=ic).status_code == 200

    # bridges
    bridges = api_client.get("/api/bridges", headers=viewer).json()
    assert len(bridges) == 2
    bref = bridges[0]["ref"]
    b = api_client.get(f"/api/bridges/{bref}", headers=viewer).json()
    assert b["timeline"] and b["escalations"]
    r = api_client.post(f"/api/bridges/{bref}/updates", headers=eng, json={"message": "tool back up", "status": "MONITORING"})
    assert r.status_code == 200 and r.json()["status"] == "MONITORING"
    assert api_client.post(f"/api/bridges/{bref}/close", headers=eng, json={}).status_code == 403
    r = api_client.post(f"/api/bridges/{bref}/close", headers=ic, json={"message": "restored"})
    assert r.status_code == 200 and r.json()["status"] == "CLOSED"
    assert api_client.post(f"/api/bridges/{bref}/updates", headers=eng, json={"message": "late"}).status_code == 409
    assert api_client.get("/api/bridges/BRG-9999", headers=viewer).status_code == 404

    audit = api_client.get("/api/audit", headers=admin).json()
    actions = {a["action"] for a in (audit["items"] if isinstance(audit, dict) else audit)}
    assert {"production.seed", "problem.rca.approve", "bridge.close"} <= actions


def test_manual_problem_and_bridge(api_client, auth_headers):
    admin = auth_headers()
    api_client.post("/api/demo/seed", headers=admin)
    api_client.post("/api/production/seed", headers=admin)
    ic = auth_headers("incident_commander@nirikshan.dev", "incident_commander12345")
    eng = auth_headers("engineer@nirikshan.dev", "engineer12345")
    probs = api_client.get("/api/problems", headers=eng).json()
    linked = {i["ref"] for p in probs for i in api_client.get(f"/api/problems/{p['ref']}", headers=eng).json()["incidents"]}
    incs = api_client.get("/api/incidents?limit=200", headers=eng).json()
    items = incs["items"] if isinstance(incs, dict) else incs
    free = [i["ref"] for i in items if i["ref"] not in linked][:2]
    assert len(free) == 2
    r = api_client.post("/api/problems", headers=eng, json={"title": "Manual grouping", "incident_refs": [free[0]]})
    assert r.status_code == 201, r.text
    pref = r.json()["ref"]
    r = api_client.post(f"/api/problems/{pref}/link", headers=eng, json={"incident_ref": free[1]})
    assert r.status_code == 200 and r.json()["incident_count"] == 2
    assert api_client.post(f"/api/problems/{pref}/link", headers=eng, json={"incident_ref": free[1]}).status_code == 409
    assert api_client.post(f"/api/problems/{pref}/rca/prefill", headers=eng).json()["rca_status"] == "DRAFT"
    assert api_client.post(f"/api/problems/{pref}/rca/reject", headers=ic, json={"note": "redo"}).json()["rca_status"] == "REJECTED"
    r = api_client.post(f"/api/problems/{pref}/status", headers=ic, json={"status": "RESOLVED", "permanent_fix": "PM fixed"})
    assert r.status_code == 200 and r.json()["permanent_fix"] == "PM fixed"
    assert api_client.post("/api/problems/detect", headers=eng).status_code == 200
    r = api_client.post("/api/bridges", headers=eng, json={"incident_ref": free[0]})
    assert r.status_code == 201 and r.json()["owner"] == "engineer@nirikshan.dev"
    assert api_client.post("/api/bridges", headers=eng, json={"incident_ref": "INC-0"}).status_code == 404
    r = api_client.put("/api/escalation/policies/SEV-3", headers=admin,
                       json={"steps": [{"after_minutes": 0, "target": "primary"}], "ack_target_minutes": 30})
    assert r.status_code == 200 and r.json()["ack_target_minutes"] == 30
    assert api_client.put("/api/escalation/policies/SEV-3", headers=ic, json={"steps": []}).status_code == 403
