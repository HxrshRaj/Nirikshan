"""Security detections: parsing, each detector, wording, and the path into alerts and incidents."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from evaluation import security_eval

from nirikshan.core.clock import utcnow
from nirikshan.core.ids import short_token
from nirikshan.detection.alerts import fingerprint
from nirikshan.incidents.engine import ingest_alert
from nirikshan.models import Alert
from nirikshan.secdetect.detectors import Tuning, decode, detect
from nirikshan.secdetect.events import parse
from nirikshan.secdetect.explain import explain, technique
from nirikshan.secdetect.service import scan_logs
from tests.helpers import make_service

pytestmark = pytest.mark.unit
T0 = datetime(2026, 11, 5, 11, 0, tzinfo=UTC)


def ssh(i: float, user: str, ip: str, ok: bool = False) -> str:
    return f"{(T0 + timedelta(seconds=i)).isoformat()} h sshd[1]: {'Accepted' if ok else 'Failed'} password for {user} from {ip} port 4242 ssh2"


def web(i: float, path: str, status: int = 200, user: str = "-", ua: str = "x", ip: str = "203.0.113.5") -> str:
    return f'{ip} - {user} [{T0 + timedelta(seconds=i):%d/%b/%Y:%H:%M:%S +0000}] "GET {path} HTTP/1.1" {status} 10 "-" "{ua}"'


def app(i: float, event: str, user: str, **kw) -> str:
    return json.dumps({"ts": (T0 + timedelta(seconds=i)).isoformat(), "event": event, "user": user, "ip": "192.0.2.1", **kw})


def found(*lines: str, tuning: Tuning | None = None):
    return detect(parse("\n".join(lines)).events, tuning)


def test_all_three_formats_parse_and_bad_lines_are_counted():
    r = parse("\n".join(["# comment", ssh(0, "a", "203.0.113.1"), web(1, "/x"), app(2, "login", "b"), "garbage", "{broken", '{"ts": 5, "event": "x"}']))
    assert [e.source for e in r.events] == ["auth", "web", "access"] and r.skipped == 3


def test_control_characters_in_logs_are_removed():
    e = parse(app(0, "login", "eve\u001b[31m\r\nfake line")).events[0]
    assert "\x1b" not in e.user and "\n" not in e.user


def test_brute_force_and_break_in():
    lines = [ssh(i * 5, "root", "203.0.113.1") for i in range(8)]
    (f,) = found(*lines)
    assert (f.kind, f.entity, f.severity) == ("brute_force", "root", "HIGH")
    (f,) = found(*lines, ssh(60, "root", "203.0.113.1", ok=True))
    assert f.severity == "CRITICAL" and "inside the account now" in explain(f).matters
    assert found(*lines[:7]) == []  # below the threshold


def test_a_login_from_elsewhere_is_not_called_a_break_in():
    (f,) = found(*[ssh(i * 5, "asha", "203.0.113.1") for i in range(9)], ssh(60, "asha", "192.0.2.10", ok=True))
    assert f.severity == "HIGH"


def test_slow_guessing_is_found_over_a_day():
    (f,) = found(*[ssh(i * 700, "omar", "203.0.113.1") for i in range(24)])
    assert (f.kind, f.severity) == ("brute_force", "MEDIUM")


def test_credential_stuffing_from_one_address_and_from_a_block():
    (f,) = found(*[ssh(i * 5, f"u{i}", "203.0.113.1") for i in range(12)])
    assert (f.kind, f.entity) == ("credential_stuffing", "203.0.113.1")
    (f,) = found(*[ssh(i * 5, f"u{i}", f"203.0.113.{i % 8 + 1}") for i in range(24)])
    assert (f.kind, f.entity) == ("credential_stuffing", "203.0.113.0/24")


GEO = {"Pune": {"city": "Pune", "lat": 18.5, "lon": 73.9}, "Toronto": {"city": "Toronto", "lat": 43.7, "lon": -79.4}}


def test_impossible_travel_and_the_trusted_vpn():
    lines = [app(0, "login", "ines", geo=GEO["Pune"]), app(3600, "login", "ines", geo=GEO["Toronto"], ip="192.0.2.9")]
    (f,) = found(*lines)
    assert f.kind == "impossible_travel" and f.facts["km"] > 12_000
    assert found(*lines, tuning=Tuning(trusted_ips=frozenset({"192.0.2.9"}))) == []
    assert found(lines[0], app(90_000, "login", "ines", geo=GEO["Toronto"])) == []  # a day later


@pytest.mark.parametrize(("lines", "how", "severity"), [
    ([f"{T0.isoformat()} h sudo:  www-data : user NOT in sudoers ; TTY=pts/0 ; PWD=/ ; USER=root ; COMMAND=/bin/sh"], "sudo", "MEDIUM"),
    ([f"{T0.isoformat()} h usermod[1]: add 'tom' to group 'sudo' by 'tom'"], "self_grant", "CRITICAL"),
    ([app(0, "role_change", "tom", target="tom", role="administrator")], "self_grant", "CRITICAL"),
    ([web(i, f"/admin/{i}", 403, "g") for i in range(4)], "forced_browsing", "MEDIUM"),
    ([*(web(i, f"/admin/{i}", 403, "g") for i in range(4)), web(9, "/admin/backup", 200, "g")], "forced_browsing", "CRITICAL"),
])
def test_privilege_escalation(lines, how, severity):
    (f,) = found(*lines)
    assert (f.kind, f.facts["how"], f.severity) == ("privilege_escalation", how, severity)


def test_a_role_given_by_someone_else_is_fine():
    assert found(app(0, "role_change", "boss", target="tom", role="admin")) == []


def test_suspicious_admin_actions():
    night = -9 * 3600  # 02:00
    assert found(app(0, "audit_disable", "x", target="all"))[0].facts["what"] == "audit_disabled"
    assert found(app(night, "user_create", "x", target="y", role="administrator"))[0].facts["what"] == "admin_created"
    assert found(*[app(night + i * 60, "export", "x", target="clients", rows=4000) for i in range(3)])[0].facts["rows"] == 12_000
    assert found(app(0, "export", "x", target="clients", rows=90_000), app(0, "user_create", "x", target="y", role="admin")) == []


@pytest.mark.parametrize("path", [
    "/s?q=1%27+OR+%271%27=%271", "/s?id=1%2527%2520OR%25201%253D1", "/s?id=1/**/UNION/**/SELECT/**/1", "/s?q=x%27;DROP+TABLE+a--", "/s?q=1+AND+SLEEP(5)"])
def test_sql_injection_probes(path):
    assert [f.kind for f in found(web(0, path))] == ["sqli_probe"]


@pytest.mark.parametrize("path", ["/s?q=%3Cscript%3Ealert(1)%3C/script%3E", "/s?q=%22%3E%3Cimg%20src=x%20onerror=alert(1)%3E", "/s?q=%26%2360%3Bsvg/onload=alert(1)%26%2362%3B"])
def test_xss_probes(path):
    assert [f.kind for f in found(web(0, path))] == ["xss_probe"]


@pytest.mark.parametrize("q", ["O%27Brien+and+Sons", "select+a+union+bank", "drop+off;+delete+later", "price+%3C500", "terms+and+conditions", "D%27Souza+or+Fernandes"])
def test_ordinary_searches_are_not_probes(q):
    assert found(web(0, "/search?q=" + q)) == []


def test_decode_undoes_layers():
    assert decode("%253Cscript%253E") == "<script>"


def test_every_finding_has_a_technique_and_the_three_parts():
    for name in ("dev", "test"):
        for f in detect(parse((security_eval.DATA / f"{name}.log").read_text("utf-8")).events):
            text = explain(f).text()
            assert technique(f).id.startswith("T1")
            assert all(h in text for h in ("What happened\n", "Why it matters\n", "What to do\n1. "))


def test_measured_quality_does_not_regress():
    r = security_eval.evaluate("test")
    assert r["precision"] >= security_eval.FLOOR["precision"] and r["recall"] >= security_eval.FLOOR["recall"], r


# --- the incident flow
def test_findings_become_alerts_and_an_incident_people_can_read(db):
    r = scan_logs(db, "\n".join(ssh(i * 5, "root", "203.0.113.1") for i in range(9)), service="portal")
    (alert,), (inc,) = r.alerts, r.incidents
    assert alert.signal_kind == "security" and alert.context["technique"]["id"] == "T1110.001"
    assert inc.title == "Password guessing: root" and "Why it matters" in inc.summary and inc.recommended_actions
    assert any(e.kind == "security_finding" and "T1110.001" in e.message for e in inc.events)


def test_scanning_the_same_log_twice_adds_nothing(db):
    text = "\n".join(ssh(i * 5, "root", "203.0.113.1") for i in range(9))
    scan_logs(db, text, service="portal")
    again = scan_logs(db, text, service="portal")
    assert again.alerts == [] and again.repeated == 1


def test_steps_by_the_same_person_join_one_incident_and_others_do_not(db):
    r = scan_logs(db, "\n".join([
        *(ssh(i * 5, "tom", "203.0.113.1") for i in range(9)), ssh(60, "tom", "203.0.113.1", ok=True),
        app(300, "role_change", "tom", target="tom", role="admin"), app(400, "audit_disable", "tom", target="all"),
        *(ssh(500 + i * 5, "zoe", "198.51.100.1") for i in range(9))]), service="portal")
    assert len(r.alerts) == 4 and len(r.incidents) == 2
    chain = next(i for i in r.incidents if "tom" in i.title)
    assert chain.alert_count == 3 and "Also seen: Audit log switched off by tom" in chain.summary


def test_security_and_outage_incidents_stay_apart(db):
    r = scan_logs(db, "\n".join(ssh(i * 5, "root", "203.0.113.1") for i in range(9)), service="portal")
    svc = make_service(db, "portal")
    outage = Alert(ref="ALR-" + short_token(6), environment_id=svc.environment_id, service_id=svc.id, service_name=svc.name, title="errors",
                   signal_kind="error_rate", subject="", severity="HIGH", state="FIRING", fired_at=utcnow(), fingerprint=fingerprint("portal", "err"))
    db.add(outage)
    db.flush()
    inc, created = ingest_alert(db, outage)
    assert created and inc.id != r.incidents[0].id


def test_the_outage_investigator_leaves_security_incidents_alone(db, monkeypatch):
    from nirikshan.ai import investigator
    from nirikshan.workers.handlers import on_incident_created

    monkeypatch.setattr(investigator, "investigate", lambda *a, **k: pytest.fail("should not run"))
    r = scan_logs(db, "\n".join(ssh(i * 5, "root", "203.0.113.1") for i in range(9)), service="portal")
    on_incident_created(db, {"incident_id": r.incidents[0].id})
