"""Writes the SYNTHETIC, labelled log sets in src/nirikshan/secdetect/samples/. Every person, address and event in them is invented.

    python evaluation/make_security_logs.py

* dev.log   used while writing the detectors and choosing thresholds
* test.log  other people, other numbers, and attack shapes that dev.log does not contain (slow, spread out, disguised).
            It was generated once, before the detectors were first run on it, and is what the reported numbers come from.

Addresses come from the documentation ranges (RFC 5737) and private ranges, so none belongs to a real host.
Labels name each attack as (kind, who, first line time, last line time). Ordinary traffic that looks like an attack is labelled
"trap" with a note, to show which false alarms were provoked on purpose.
"""

from __future__ import annotations

import json
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote, quote_plus

OUT = Path(__file__).resolve().parent.parent / "src" / "nirikshan" / "secdetect" / "samples"
CITY = {"Pune": (18.52, 73.86), "Mumbai": (19.08, 72.88), "Delhi": (28.61, 77.21), "Bengaluru": (12.97, 77.59),
        "Singapore": (1.35, 103.82), "Frankfurt": (50.11, 8.68), "Sao Paulo": (-23.55, -46.63), "Toronto": (43.65, -79.38)}
UA = ["Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/143.0", "Mozilla/5.0 (iPhone; CPU iPhone OS 19_1 like Mac OS X) Safari/605",
      "Mozilla/5.0 (X11; Linux x86_64) Firefox/146.0"]
PAGES = ["/", "/invoices", "/invoices/18", "/clients", "/help", "/api/invoices?page=2", "/static/app.js", "/search?q=october+report"]


class Log:
    def __init__(self, seed: int, day: datetime):
        self.rnd, self.day = random.Random(seed), day
        self.rows: list[tuple[datetime, str]] = []
        self.labels: list[dict] = []

    def at(self, clock: str, seconds: float = 0) -> datetime:
        h, m = map(int, clock.split(":"))
        return self.day + timedelta(hours=h, minutes=m, seconds=seconds)

    def ssh(self, ts: datetime, user: str, ip: str, ok: bool, unknown: bool = False) -> datetime:
        word = "Accepted" if ok else "Failed"
        who = f"invalid user {user}" if unknown else user
        self.rows.append((ts, f"{ts.isoformat()} web-1 sshd[{self.rnd.randint(900, 9999)}]: {word} password for {who} from {ip} port {self.rnd.randint(30000, 60000)} ssh2"))
        return ts

    def sudo(self, ts: datetime, user: str, cmd: str, problem: str = "") -> datetime:
        self.rows.append((ts, f"{ts.isoformat()} web-1 sudo:   {user} : {problem + ' ; ' if problem else ''}TTY=pts/0 ; PWD=/home/{user} ; USER=root ; COMMAND={cmd}"))
        return ts

    def group(self, ts: datetime, user: str, group: str, by: str) -> datetime:
        self.rows.append((ts, f"{ts.isoformat()} web-1 usermod[{self.rnd.randint(900, 9999)}]: add '{user}' to group '{group}' by '{by}'"))
        return ts

    def web(self, ts: datetime, ip: str, path: str, status: int = 200, user: str = "-", ua: str = "") -> datetime:
        self.rows.append((ts, f'{ip} - {user} [{ts:%d/%b/%Y:%H:%M:%S %z}] "GET {path} HTTP/1.1" {status} {self.rnd.randint(200, 9000)} "-" "{ua or self.rnd.choice(UA)}"'))
        return ts

    def app(self, ts: datetime, event: str, user: str, ip: str = "10.0.0.5", ok: bool = True, city: str = "", **extra: object) -> datetime:
        d: dict = {"ts": ts.isoformat(), "event": event, "user": user, "ip": ip, "outcome": "success" if ok else "failure", **extra}
        if city:
            d["geo"] = {"city": city, "lat": CITY[city][0], "lon": CITY[city][1]}
        self.rows.append((ts, json.dumps(d)))
        return ts

    def label(self, kind: str, who: str, times: list[datetime], note: str) -> None:
        self.labels.append({"kind": kind, "who": who, "first": min(times).isoformat(), "last": max(times).isoformat(), "note": note})

    def ordinary(self, people: list[tuple[str, str, str]], visits: int) -> None:
        for name, ip, city in people:
            self.app(self.at("08:30", self.rnd.randint(0, 5400)), "login", name, ip, city=city)
            if self.rnd.random() < 0.4:
                self.app(self.at("08:20", self.rnd.randint(0, 500)), "login", name, ip, ok=False, city=city)
            if self.rnd.random() < 0.4:
                self.app(self.at("14:00", self.rnd.randint(0, 9000)), "login", name, ip, city=city)
        for _ in range(visits):
            name, ip, _city = self.rnd.choice(people)
            self.web(self.at("09:00", self.rnd.randint(0, 36000)), ip, self.rnd.choice(PAGES), self.rnd.choice([200] * 12 + [304, 404]), self.rnd.choice(["-", name]))

    def write(self, name: str) -> None:
        self.rows.sort(key=lambda r: r[0])
        head = ["# SYNTHETIC DATA. Invented people, addresses and events, made by evaluation/make_security_logs.py.",
                "# Not real logs. Attacks are labelled in " + name + ".labels.json."]
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / f"{name}.log").write_text("\n".join(head + [r[1] for r in self.rows]) + "\n", "utf-8", newline="\n")
        (OUT / f"{name}.labels.json").write_text(json.dumps({"synthetic": True, "events": self.labels}, indent=1) + "\n", "utf-8", newline="\n")
        attacks = sum(x["kind"] != "trap" for x in self.labels)
        print(f"{name}: {len(self.rows)} lines, {attacks} attacks, {len(self.labels) - attacks} traps")


def dev() -> None:
    g = Log(11, datetime(2026, 11, 3, tzinfo=UTC))
    g.ordinary([(n, f"192.0.2.{i + 10}", c) for i, (n, c) in enumerate(
        [("asha", "Pune"), ("ravi", "Mumbai"), ("meena", "Delhi"), ("tom", "Bengaluru"), ("li", "Singapore"), ("sara", "Pune")])], 500)
    g.label("brute_force", "root", [g.ssh(g.at("02:10", i * 4), "root", "203.0.113.9", False) for i in range(40)], "fast SSH guessing")
    t = [g.app(g.at("11:00", i * 20), "login", "ravi", "203.0.113.20", ok=False) for i in range(12)]
    g.label("brute_force", "ravi", [*t, g.app(g.at("11:05"), "login", "ravi", "203.0.113.20")], "guessing that worked")
    g.label("brute_force", "sara", [g.app(g.at("19:00", i * 25), "login", "sara", f"203.0.113.{60 + i % 6}", ok=False) for i in range(24)], "guessing from six addresses")
    g.label("credential_stuffing", "198.51.100.7", [g.app(g.at("03:00", i * 3), "login", f"user{i}@example.com", "198.51.100.7", ok=False) for i in range(60)], "one try per account")
    t = [g.app(g.at("04:30", i * 9), "login", f"customer{i}", "198.51.100.8", ok=False) for i in range(25)]
    g.label("credential_stuffing", "198.51.100.8", [*t, g.app(g.at("04:34"), "login", "meena", "198.51.100.8")], "one account opened")
    g.label("impossible_travel", "li", [g.app(g.at("15:00"), "login", "li", "192.0.2.14", city="Singapore"), g.app(g.at("15:40"), "login", "li", "203.0.113.99", city="Sao Paulo")], "40 minutes, two continents")
    g.label("impossible_travel", "tom", [g.app(g.at("20:00"), "login", "tom", "192.0.2.13", city="Bengaluru"), g.app(g.at("21:30"), "login", "tom", "203.0.113.98", city="Frankfurt")], "90 minutes")
    g.label("privilege_escalation", "www-data", [g.sudo(g.at("05:00", i * 15), "www-data", c, "user NOT in sudoers") for i, c in enumerate(["/bin/bash", "/usr/bin/cat /etc/shadow", "/usr/bin/id"])], "web server account wants root")
    g.label("privilege_escalation", "tom", [g.group(g.at("21:40"), "tom", "sudo", "tom")], "self-granted sudo")
    paths = ["/admin", "/admin/users", "/api/admin/keys", "/internal/metrics", "/admin/export"]
    t = [g.web(g.at("16:20", i * 12), "192.0.2.77", p, 403, "guest7") for i, p in enumerate(paths)]
    g.label("privilege_escalation", "guest7", [*t, g.web(g.at("16:22"), "192.0.2.77", "/admin/backup", 200, "guest7")], "found an open admin page")
    g.label("suspicious_admin", "tom", [g.app(g.at("21:45"), "audit_disable", "tom", "203.0.113.98", target="all")], "log switched off")
    g.label("suspicious_admin", "ops", [g.app(g.at("02:30"), "export", "ops", target="customers", rows=48000)], "night export")
    g.label("suspicious_admin", "ops2", [g.app(g.at("01:15"), "user_create", "ops2", target="svc_backup2", role="admin")], "night admin account")
    q = ["1' OR '1'='1", "1 UNION SELECT name,pass FROM users--", "x'; DROP TABLE invoices;--", "1 AND SLEEP(5)", "1' ORDER BY 9--"]
    g.label("sqli_probe", "203.0.113.41", [g.web(g.at("12:10", i * 6), "203.0.113.41", "/search?q=" + quote_plus(p), 500 if i == 0 else 200) for i, p in enumerate(q)], "classic SQL injection")
    q = ["<script>alert(1)</script>", '"><img src=x onerror=alert(1)>', "javascript:alert(document.cookie)"]
    g.label("xss_probe", "203.0.113.42", [g.web(g.at("13:05", i * 8), "203.0.113.42", "/search?q=" + quote(p)) for i, p in enumerate(q)], "classic XSS")
    g.label("trap", "asha", [*(g.app(g.at("08:05", i * 30), "login", "asha", "192.0.2.10", ok=False) for i in range(5)), g.app(g.at("08:09"), "login", "asha", "192.0.2.10")], "forgot the password five times")
    g.label("trap", "192.0.2.200", [g.app(g.at("09:00", i * 60), "login", f"office{i}", "192.0.2.200", ok=False) for i in range(5)], "five typos behind one office address")
    g.label("trap", "192.0.2.10", [g.web(g.at("10:10", i * 40), "192.0.2.10", "/search?q=" + quote_plus(p)) for i, p in enumerate(["O'Brien and Sons", "select a union bank", "how to update or delete a client", "price <500"])], "ordinary words that look like SQL")
    g.label("trap", "meena", [g.app(g.at("07:30"), "login", "meena", "192.0.2.12", city="Delhi"), g.app(g.at("12:30"), "login", "meena", "192.0.2.90", city="Mumbai")], "a real flight")
    g.label("trap", "asha", [g.sudo(g.at("10:30"), "asha", "/usr/bin/apt update", "1 incorrect password attempt"), g.sudo(g.at("10:31"), "asha", "/usr/bin/apt update")], "one sudo typo")
    g.label("trap", "root", [g.group(g.at("11:30"), "li", "docker", "root")], "approved change by another admin")
    g.write("dev")


def test() -> None:
    g = Log(47, datetime(2026, 11, 19, tzinfo=UTC))
    g.ordinary([(n, f"192.0.2.{i + 110}", c) for i, (n, c) in enumerate(
        [("farah", "Mumbai"), ("dev", "Delhi"), ("nisha", "Pune"), ("omar", "Toronto"), ("yuki", "Singapore"), ("ines", "Frankfurt"), ("kabir", "Bengaluru")])], 900)
    # --- password guessing
    g.label("brute_force", "admin", [g.ssh(g.at("01:20", i * 7), "admin", "203.0.113.130", False, True) for i in range(22)], "SSH, account does not exist")
    g.label("brute_force", "nisha", [g.app(g.at("22:00", i * 55), "login", "nisha", "203.0.113.131", ok=False) for i in range(14)], "about one a minute")
    g.label("brute_force", "omar", [g.app(g.at("12:00", i * 300), "login", "omar", "203.0.113.132", ok=False) for i in range(30)], "slow: one every five minutes")
    g.label("brute_force", "dev", [g.app(g.at("17:00", i * 28), "login", "dev", f"203.0.113.{150 + i}", ok=False) for i in range(20)], "every try from a new address")
    # --- credential stuffing and spraying
    t = [g.app(g.at("02:00", i * 11), "login", f"m{i}@example.org", "198.51.100.30", ok=False) for i in range(34)]
    g.label("credential_stuffing", "198.51.100.30", [*t, g.app(g.at("02:07"), "login", "ines", "198.51.100.30")], "one account opened")
    g.label("credential_stuffing", "198.51.100.31", [g.ssh(g.at("06:00", i * 25), n, "198.51.100.31", False, True) for i, n in enumerate("oracle test git ubuntu postgres deploy jenkins ftp backup guest".split())], "SSH spray over common names")
    g.label("credential_stuffing", "198.51.100.40", [g.app(g.at("05:00", i * 20), "login", f"c{i}@example.org", f"198.51.100.{40 + i % 10}", ok=False) for i in range(40)], "spread over ten addresses, four accounts each")
    # --- impossible travel
    g.label("impossible_travel", "ines", [g.app(g.at("18:00"), "login", "ines", "192.0.2.115", city="Frankfurt"), g.app(g.at("20:10"), "login", "ines", "203.0.113.170", city="Toronto")], "130 minutes")
    g.label("impossible_travel", "kabir", [g.app(g.at("19:00"), "login", "kabir", "192.0.2.116", city="Bengaluru"), g.app(g.at("19:12"), "login", "kabir", "203.0.113.171", city="Delhi")], "12 minutes, one country")
    g.label("impossible_travel", "yuki", [g.app(g.at("21:00"), "login", "yuki", "192.0.2.114", city="Singapore"), g.app(g.at("21:20"), "login", "yuki", "203.0.113.172")], "second login has no location")
    # --- privilege escalation
    g.label("privilege_escalation", "ftpuser", [g.sudo(g.at("03:10", i * 40), "ftpuser", c, "command not allowed") for i, c in enumerate(["/usr/bin/vi /etc/sudoers", "/bin/sh"])], "command outside the allowed list")
    g.label("privilege_escalation", "kabir", [g.sudo(g.at("19:30", i * 20), "kabir", "/bin/su -", "3 incorrect password attempts") for i in range(3)], "guessing the sudo password")
    g.label("privilege_escalation", "farah", [g.app(g.at("13:40"), "role_change", "farah", target="farah", role="owner")], "self-granted owner role in the app")
    paths = ["/manage", "/admin/settings", "/api/admin/users", "/actuator/env", "/admin/logs", "/internal/debug"]
    g.label("privilege_escalation", "trial22", [g.web(g.at("15:30", i * 9), "192.0.2.177", p, 403, "trial22") for i, p in enumerate(paths)], "admin pages, all refused")
    g.label("privilege_escalation", "temp1", [g.web(g.at("16:40"), "192.0.2.178", "/api/v2/users/1/make-admin", 200, "temp1")], "a single request to an unprotected action")
    # --- suspicious admin actions
    g.label("suspicious_admin", "ines", [g.app(g.at("20:20"), "audit_disable", "ines", "203.0.113.170", target="logins")], "log switched off after the odd login")
    g.label("suspicious_admin", "helpdesk", [g.app(g.at("23:50"), "user_create", "helpdesk", target="support-old", role="administrator")], "night admin account")
    g.label("suspicious_admin", "dba", [g.app(g.at("04:10"), "export", "dba", target="invoices", rows=15500)], "night export")
    g.label("suspicious_admin", "dba2", [g.app(g.at("03:00", i * 240), "export", "dba2", target="clients", rows=4000) for i in range(6)], "24,000 rows in six small exports")
    # --- injection
    q = ["1%2527%2520OR%25201%253D1", "1/**/UNION/**/SELECT/**/1,2,3", quote_plus("1);SELECT pg_sleep(6)--"), quote_plus("' or 'a' like 'a")]
    g.label("sqli_probe", "203.0.113.141", [g.web(g.at("10:15", i * 14), "203.0.113.141", "/api/invoices?id=" + p, 500 if i == 2 else 200) for i, p in enumerate(q)], "double encoding and comments")
    g.label("sqli_probe", "203.0.113.142", [g.web(g.at("11:20"), "203.0.113.142", "/login?next=/", ua="Mozilla' AND 1=1 -- -")], "hidden in the browser name")
    g.label("sqli_probe", "203.0.113.143", [g.web(g.at("14:20", i * 9), "203.0.113.143", "/clients?sort=" + quote_plus(p)) for i, p in enumerate(["(CASE WHEN (1=1) THEN name ELSE id END)", "name,(SELECT 1 FROM dual)"])], "no quotes and no UNION")
    q = [quote("<svg/onload=alert(1)>"), "%253Cscript%253Ealert(1)%253C%252Fscript%253E", quote("&#60;img src=x onerror=alert(1)&#62;")]
    g.label("xss_probe", "203.0.113.144", [g.web(g.at("12:40", i * 13), "203.0.113.144", "/help?topic=" + p) for i, p in enumerate(q)], "encoded in three ways")
    g.label("xss_probe", "203.0.113.145", [g.web(g.at("16:05"), "203.0.113.145", "/help?topic=" + quote("{{constructor.constructor('alert(1)')()}}"))], "template injection, no tag")
    # --- ordinary things that look bad
    g.label("trap", "backup-bot", [g.app(g.at("00:05", i * 30), "login", "backup-bot", "10.0.0.8", ok=False) for i in range(40)], "a script with an expired password")
    g.label("trap", "192.0.2.210", [g.app(g.at("09:00", i * 45), "login", f"staff{i}", "192.0.2.210", ok=False) for i in range(7)], "seven typos behind one office address")
    g.label("trap", "omar", [g.app(g.at("10:00"), "login", "omar", "192.0.2.113", city="Toronto"), g.app(g.at("10:25"), "login", "omar", "192.0.2.250", city="Frankfurt")], "company VPN exit in Frankfurt")
    g.label("trap", "farah", [*(g.app(g.at("08:00", i * 35), "login", "farah", "192.0.2.110", ok=False) for i in range(7)), g.app(g.at("08:05"), "login", "farah", "192.0.2.110")], "seven typos, then in")
    g.label("trap", "192.0.2.111", [g.web(g.at("11:00", i * 50), "192.0.2.111", "/search?q=" + quote_plus(p)) for i, p in enumerate(["D'Souza or Fernandes", "union territory gst rate", "drop off; delete later", "order by phone", "how do I use the <b> tag"])], "ordinary words that look like SQL or HTML")
    g.label("trap", "192.0.2.112", [g.web(g.at("15:00"), "192.0.2.112", "/help?topic=" + quote_plus("what does <script> mean in the template editor"))], "a help question about script tags")
    g.label("trap", "nisha", [g.sudo(g.at("11:10", i * 20), "nisha", "/usr/bin/systemctl restart web", "1 incorrect password attempt") for i in range(2)], "two sudo typos")
    g.label("trap", "dba", [g.app(g.at("11:45"), "export", "dba", target="invoices", rows=90000)], "monthly export in office hours")
    g.label("trap", "root", [g.app(g.at("14:15"), "user_create", "root", target="new.hire", role="admin")], "approved admin account by day")
    g.write("test")


if __name__ == "__main__":
    dev()
    test()
