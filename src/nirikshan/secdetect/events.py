"""Log parsing. Three formats, recognised line by line:

* auth    OpenSSH, sudo and usermod lines from auth.log, with ISO 8601 timestamps
* web     nginx/Apache "combined" access log; the user field is the signed-in user
* access  JSON lines from an application's own audit log (logins with location, role changes, exports...)

Log text is written partly by attackers, so nothing here is trusted: unknown lines are counted and skipped, fields are
length-limited and control characters are removed.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime

MAX_FIELD = 300


@dataclass(frozen=True)
class Event:
    ts: datetime
    source: str  # auth | web | access
    action: str  # login | sudo | request | role_change | user_create | audit_disable | export | ...
    user: str = ""
    ip: str = ""
    ok: bool = True
    target: str = ""  # path, command, or the account acted on
    status: int = 0
    agent: str = ""
    lat: float | None = None
    lon: float | None = None
    place: str = ""
    role: str = ""
    count: int = 0  # rows exported
    line: int = 0


@dataclass
class ParseResult:
    events: list[Event] = field(default_factory=list)
    skipped: int = 0


def clean(value: object, limit: int = MAX_FIELD) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", " ", str(value if value is not None else ""))[:limit]


def _time(text: str) -> datetime:
    ts = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


_SYSLOG = re.compile(r"^(?P<ts>\d{4}-\d\d-\d\dT\S+) (?P<host>\S+) (?P<proc>[\w-]+)(\[\d+\])?: (?P<msg>.*)$")
_SSH = re.compile(r"^(?P<res>Failed|Accepted) \w+ for (invalid user )?(?P<user>\S+) from (?P<ip>[0-9a-fA-F.:]+) port \d+")
_SUDO = re.compile(r"^\s*(?P<user>\S+) : (?P<problem>user NOT in sudoers ; |command not allowed ; |\d+ incorrect password attempts? ; )?"
                   r"TTY=.*?COMMAND=(?P<cmd>.*)$")
_GROUP = re.compile(r"add '(?P<user>[^']+)' to group '(?P<group>[^']+)'(?: by '(?P<by>[^']+)')?")
_WEB = re.compile(r'^(?P<ip>\S+) \S+ (?P<user>\S+) \[(?P<ts>[^\]]+)\] "(?P<method>[A-Z]+) (?P<path>\S+)[^"]*" (?P<status>\d{3}) \S+'
                  r'(?: "(?P<ref>[^"]*)" "(?P<ua>[^"]*)")?')


def _auth(m: re.Match[str], n: int) -> Event | None:
    ts, msg = _time(m["ts"]), m["msg"]
    if m["proc"] == "sshd" and (s := _SSH.match(msg)):
        return Event(ts, "auth", "login", clean(s["user"], 80), s["ip"], s["res"] == "Accepted", line=n)
    if m["proc"] == "sudo" and (s := _SUDO.match(msg)):
        return Event(ts, "auth", "sudo", clean(s["user"], 80), ok=s["problem"] is None, target=clean(s["cmd"]),
                     role=clean(s["problem"] or "").strip(" ;"), line=n)
    if m["proc"] in ("usermod", "gpasswd") and (s := _GROUP.search(msg)):
        return Event(ts, "auth", "role_change", clean(s["by"] or "", 80), target=clean(s["user"], 80), role=clean(s["group"], 80), line=n)
    return None


def _web(m: re.Match[str], n: int) -> Event:
    ts = datetime.strptime(m["ts"], "%d/%b/%Y:%H:%M:%S %z")
    status = int(m["status"])
    user = "" if m["user"] == "-" else m["user"]
    return Event(ts, "web", "request", clean(user, 80), clean(m["ip"], 45), status < 400, clean(m["path"], 2000), status,
                 clean(m["ua"] or ""), line=n)


def _access(line: str, n: int) -> Event | None:
    d = json.loads(line)
    if not isinstance(d, dict) or "ts" not in d or "event" not in d:
        return None
    geo = d.get("geo") if isinstance(d.get("geo"), dict) else {}
    lat, lon = geo.get("lat"), geo.get("lon")
    located = isinstance(lat, int | float) and isinstance(lon, int | float)
    return Event(_time(str(d["ts"])), "access", clean(d["event"], 40), clean(d.get("user"), 80), clean(d.get("ip"), 45),
                 d.get("outcome", "success") == "success", clean(d.get("target")), agent=clean(d.get("ua")),
                 lat=float(lat) if located else None, lon=float(lon) if located else None, place=clean(geo.get("city"), 60),
                 role=clean(d.get("role"), 80), count=int(d.get("rows") or 0), line=n)


def parse(text: str) -> ParseResult:
    out = ParseResult()
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        ev = None
        try:
            if line.startswith("{"):
                ev = _access(line, n)
            elif m := _SYSLOG.match(line):
                ev = _auth(m, n)
            elif m := _WEB.match(line):
                ev = _web(m, n)
        except (ValueError, TypeError, OverflowError):
            ev = None
        if ev is None:
            out.skipped += 1
        else:
            out.events.append(ev)
    out.events.sort(key=lambda e: e.ts)
    return out
