"""The detectors. Each reads time-ordered events and returns findings; thresholds sit together in ``Tuning``.

They are plain rules on purpose: an analyst can see exactly why one fired. What they miss is listed in
docs/security-detections.md.
"""

from __future__ import annotations

import html
import math
import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import pairwise
from urllib.parse import unquote_plus

from nirikshan.secdetect.events import Event


@dataclass(frozen=True)
class Tuning:
    window: timedelta = timedelta(minutes=10)
    brute_failures: int = 8  # failed logins on one account from one address
    account_failures: int = 15  # failed logins on one account from anywhere
    account_sources: int = 4  # ...spread over at least this many addresses
    slow_failures: int = 20  # failed logins on one account from one address in a day, however far apart
    stuffing_accounts: int = 8  # different accounts failing from one address
    stuffing_tries: float = 3.0  # ...with no more than this many tries each
    travel_kmh: float = 900.0  # faster than a passenger jet
    travel_min_km: float = 500.0  # location by IP address is rough
    probe_requests: int = 1
    denied_admin: int = 4  # refused admin pages before one opens
    export_rows: int = 10_000
    office_hours: tuple[int, int] = (7, 21)  # local time of the log
    trusted_ips: frozenset[str] = frozenset()  # company VPN exits: location means nothing there


@dataclass
class Finding:
    kind: str
    entity: str  # the address or account the alert is about
    severity: str  # LOW | MEDIUM | HIGH | CRITICAL
    first: datetime
    last: datetime
    count: int
    facts: dict[str, object] = field(default_factory=dict)
    entities: set[str] = field(default_factory=set)  # everything involved; links related alerts into one incident
    lines: list[int] = field(default_factory=list)


def _finding(kind: str, entity: str, severity: str, evs: list[Event], **facts: object) -> Finding:
    who = {f"ip:{e.ip}" for e in evs if e.ip} | {f"user:{e.user}" for e in evs if e.user}
    return Finding(kind, entity, severity, evs[0].ts, evs[-1].ts, len(evs), facts, who, [e.line for e in evs][:50])


def _bursts(evs: list[Event], window: timedelta) -> Iterable[list[Event]]:
    """Split into runs in which neighbours are at most ``window`` apart."""
    run: list[Event] = []
    for e in evs:
        if run and e.ts - run[-1].ts > window:
            yield run
            run = []
        run.append(e)
    if run:
        yield run


def _densest(evs: list[Event], window: timedelta) -> int:
    best = lo = 0
    for hi, e in enumerate(evs):
        while e.ts - evs[lo].ts > window:
            lo += 1
        best = max(best, hi - lo + 1)
    return best


def _group(evs: Iterable[Event], key: Callable[[Event], str]) -> dict[str, list[Event]]:
    out: dict[str, list[Event]] = defaultdict(list)
    for e in evs:
        if k := key(e):
            out[k].append(e)
    return out


def _subnet(ip: str) -> str:
    """The /24 of an IPv4 address: attackers often rent neighbouring addresses."""
    parts = ip.split(".")
    return ".".join(parts[:3]) + ".0/24" if len(parts) == 4 else ""


def _login_after(evs: list[Event], run: list[Event], users: set[str], ips: set[str], window: timedelta) -> Event | None:
    return next((e for e in evs if e.action == "login" and e.ok and e.user in users and e.ip in ips
                 and run[0].ts <= e.ts <= run[-1].ts + window), None)


def credential_attacks(evs: list[Event], t: Tuning) -> list[Finding]:
    """Password guessing (one account) and credential stuffing or spraying (many accounts, few tries each)."""
    failed = [e for e in evs if e.action == "login" and not e.ok]
    out: list[Finding] = []
    seen: set[int] = set()  # lines already explained by a single-address finding
    for ip, group in _group(failed, lambda e: e.ip).items():
        for run in _bursts(group, t.window):
            users = {e.user for e in run}
            if len(users) >= t.stuffing_accounts and len(run) / len(users) <= t.stuffing_tries:
                win = _login_after(evs, run, {e.user for e in evs if e.action == "login"}, {ip}, t.window)
                out.append(_finding("credential_stuffing", ip, "CRITICAL" if win else "HIGH", run + ([win] if win else []),
                                    accounts=len(users), attempts=len(run), broke_in=win.user if win else ""))
                seen.update(e.line for e in run)
    for net, group in _group((e for e in failed if e.line not in seen), lambda e: _subnet(e.ip)).items():
        for run in _bursts(group, t.window):
            users, ips = {e.user for e in run}, {e.ip for e in run}
            if len(ips) >= t.account_sources and len(users) >= 2 * t.stuffing_accounts and len(run) / len(users) <= t.stuffing_tries:
                win = _login_after(evs, run, {e.user for e in evs if e.action == "login"}, ips, t.window)
                out.append(_finding("credential_stuffing", net, "CRITICAL" if win else "HIGH", run + ([win] if win else []),
                                    accounts=len(users), attempts=len(run), broke_in=win.user if win else ""))
    for user, group in _group(failed, lambda e: e.user).items():
        for ip, same in _group(group, lambda e: e.ip).items():
            if _densest(same, timedelta(days=1)) >= t.slow_failures and _densest(same, t.window) < t.brute_failures:
                win = _login_after(evs, same, {user}, {ip}, t.window)
                out.append(_finding("brute_force", user, "CRITICAL" if win else "MEDIUM", same + ([win] if win else []),
                                    attempts=len(same), sources=1, broke_in=user if win else ""))
        for run in _bursts(group, t.window):
            by_ip = _group(run, lambda e: e.ip)
            guessing = {ip for ip, g in by_ip.items() if _densest(g, t.window) >= t.brute_failures}
            spread = len(by_ip) >= t.account_sources and _densest(run, t.window) >= t.account_failures
            if not (guessing or spread):
                continue
            used = [e for e in run if spread or e.ip in guessing]
            win = _login_after(evs, used, {user}, {e.ip for e in used}, t.window)
            out.append(_finding("brute_force", user, "CRITICAL" if win else "HIGH", used + ([win] if win else []),
                                attempts=len(used), sources=len({e.ip for e in used}), broke_in=user if win else ""))
    return out


def _km(a: Event, b: Event) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a.lat or 0, a.lon or 0, b.lat or 0, b.lon or 0))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def impossible_travel(evs: list[Event], t: Tuning) -> list[Finding]:
    out = []
    logins = [e for e in evs if e.action == "login" and e.ok and e.lat is not None and e.ip not in t.trusted_ips]
    for user, group in _group(logins, lambda e: e.user).items():
        for a, b in pairwise(group):
            km = _km(a, b)
            hours = max((b.ts - a.ts).total_seconds() / 3600, 1 / 60)
            if km >= t.travel_min_km and km / hours > t.travel_kmh:
                out.append(_finding("impossible_travel", user, "HIGH", [a, b], origin=a.place, destination=b.place, km=round(km),
                                    minutes=round(hours * 60)))
                break  # one alert per account; the way back is the same story
    return out


ADMIN_GROUPS = frozenset({"sudo", "wheel", "admin", "administrator", "administrators", "root", "docker", "owner", "superuser", "superadmin"})
_ADMIN_PATH = re.compile(r"^/(api/)?(admin|internal|actuator|manage)\b", re.I)


def privilege_escalation(evs: list[Event], t: Tuning) -> list[Finding]:
    out = []
    refused = [e for e in evs if e.action == "sudo" and not e.ok]
    for user, group in _group(refused, lambda e: e.user).items():
        for run in _bursts(group, t.window):
            forbidden = [e for e in run if "incorrect password" not in e.role]
            if forbidden or len(run) >= 3:
                out.append(_finding("privilege_escalation", user, "HIGH" if len(forbidden) > 1 else "MEDIUM", run,
                                    how="sudo", attempts=len(run), command=run[-1].target[:120]))
    for e in evs:
        if e.action == "role_change" and e.ok and e.user and e.user == e.target and e.role.lower() in ADMIN_GROUPS:
            out.append(_finding("privilege_escalation", e.user, "CRITICAL", [e], how="self_grant", role=e.role))
    admin = [e for e in evs if e.action == "request" and e.user and _ADMIN_PATH.match(e.target)]
    for user, group in _group(admin, lambda e: e.user).items():
        for run in _bursts(group, t.window):
            denied = [e for e in run if e.status in (401, 403)]
            if len(denied) >= t.denied_admin:
                opened = next((e for e in run if e.ok and e.ts > denied[0].ts), None)
                out.append(_finding("privilege_escalation", user, "CRITICAL" if opened else "MEDIUM", run, how="forced_browsing",
                                    attempts=len(denied), opened=opened.target[:120] if opened else ""))
    return out


def suspicious_admin(evs: list[Event], t: Tuning) -> list[Finding]:
    out = []
    for e in evs:
        late = not t.office_hours[0] <= e.ts.hour < t.office_hours[1]
        if not e.ok:
            continue
        if e.action == "audit_disable":
            out.append(_finding("suspicious_admin", e.user, "CRITICAL", [e], what="audit_disabled", target=e.target))
        elif e.action == "user_create" and e.role.lower() in ADMIN_GROUPS and late:
            out.append(_finding("suspicious_admin", e.user, "HIGH", [e], what="admin_created", target=e.target))
    exports = [e for e in evs if e.action == "export" and e.ok and not t.office_hours[0] <= e.ts.hour < t.office_hours[1]]
    for user, group in _group(exports, lambda e: e.user).items():
        for run in _bursts(group, timedelta(hours=1)):  # many small exports add up to one large one
            rows = sum(e.count for e in run)
            if rows >= t.export_rows:
                out.append(_finding("suspicious_admin", user, "HIGH", run, what="bulk_export", rows=rows, target=run[-1].target))
    return out


_SQLI = [re.compile(p, re.I) for p in (
    r"\bunion\s+(all\s+)?select\b", r"['\")]\s*(or|and)\s+['\"(]*[\w]+['\")]*\s*(=|like|<|>)\s*['\"(]*[\w]*",
    r"\b(or|and)\s+(\d+)\s*=\s*\2\b", r";\s*(drop\s+(table|database)|insert\s+into|update\s+\w+\s+set|delete\s+from|select|exec|shutdown)\b", r"\b(sleep|benchmark|pg_sleep)\s*\(",
    r"\bwaitfor\s+delay\b", r"\binformation_schema\b", r"['\"]\s*(--|#)", r"\border\s+by\s+\d+\s*(--|#)", r"\bextractvalue\s*\(|\bupdatexml\s*\(")]
_XSS = [re.compile(p, re.I) for p in (
    r"<\s*script\b", r"<\s*(img|svg|body|iframe|video|details|input)\b[^>]*\bon\w+\s*=", r"[\"'][\s/]*on(error|load|mouseover|focus|click)\s*=",
    r"javascript\s*:\s*\S", r"<\s*(iframe|object|embed)\b", r"document\s*\.\s*(cookie|location|domain)")]


def decode(text: str) -> str:
    """Undo the usual disguises: double URL encoding, HTML entities, SQL comments between words, odd spacing."""
    for _ in range(3):
        nxt = html.unescape(unquote_plus(text))
        if nxt == text:
            break
        text = nxt
    text = re.sub(r"/\*.*?\*/", " ", text)
    return re.sub(r"\s+", " ", text.replace("\x00", ""))


def injection_probes(evs: list[Event], t: Tuning) -> list[Finding]:
    out = []
    hits: dict[tuple[str, str], list[Event]] = defaultdict(list)
    for e in evs:
        if e.action != "request":
            continue
        _, _, query = e.target.partition("?")
        text = decode(e.target if "%" in e.target or "'" in e.target or "<" in e.target else query) + " " + decode(e.agent)
        for kind, patterns in (("sqli_probe", _SQLI), ("xss_probe", _XSS)):
            if any(p.search(text) for p in patterns):
                hits[kind, e.ip].append(e)
    for (kind, ip), group in hits.items():
        for run in _bursts(group, t.window):
            if len(run) >= t.probe_requests:
                server_error = sum(e.status >= 500 for e in run)
                out.append(_finding(kind, ip, "HIGH" if server_error or len(run) >= 5 else "MEDIUM", run, requests=len(run),
                                    server_errors=server_error, example=decode(run[0].target)[:160]))
    return out


DETECTORS = (credential_attacks, impossible_travel, privilege_escalation, suspicious_admin, injection_probes)


def detect(events: list[Event], tuning: Tuning | None = None) -> list[Finding]:
    t = tuning or Tuning()
    return sorted((f for d in DETECTORS for f in d(events, t)), key=lambda f: f.first)
