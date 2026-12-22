"""The security log endpoints through HTTP: permissions, limits and what the incident page receives."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.e2e
LOG = "\n".join(f"2026-11-05T11:00:{i:02d}+00:00 h sshd[1]: Failed password for root from 203.0.113.1 port 42 ssh2" for i in range(20))


def test_scan_opens_an_incident_visible_on_the_normal_pages(api_client, auth_headers):
    h = auth_headers()
    r = api_client.post("/api/security/logs", json={"service": "portal", "content": LOG}, headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["events"] == 20 and len(body["alerts"]) == 1
    detail = api_client.get(f"/api/incidents/{body['incidents'][0]}", headers=h).json()
    assert detail["summary"].startswith("What happened\n") and detail["recommended_actions"]
    alerts = api_client.get("/api/alerts", headers=h).json()
    assert alerts[0]["context"]["technique"]["id"] == "T1110.001"


def test_sample_is_marked_synthetic(api_client, auth_headers):
    h = auth_headers()
    body = api_client.post("/api/security/sample", headers=h).json()
    assert len(body["alerts"]) == 15 and all(a["context"]["synthetic"] for a in body["alerts"])
    assert api_client.get(f"/api/incidents/{body['incidents'][0]}", headers=h).json()["summary"].startswith("Built from synthetic sample logs")


def test_login_is_required_and_input_is_checked(api_client, auth_headers):
    assert api_client.post("/api/security/logs", json={"service": "portal", "content": LOG}).status_code == 401
    h = auth_headers()
    assert api_client.post("/api/security/logs", json={"service": "../x", "content": LOG}, headers=h).status_code == 422
    assert api_client.post("/api/security/logs", json={"service": "portal", "content": "x" * 2_000_001}, headers=h).status_code == 422
