"""Turns a finding into words: what happened, why it matters, what to do. Also the MITRE ATT&CK mapping.

Written by templates, not by a language model, so the text can only say what the log shows.
Technique names and IDs were checked against attack.mitre.org in December 2026 (T1562 had been replaced by T1685).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from nirikshan.secdetect.detectors import Finding


@dataclass(frozen=True)
class Technique:
    id: str
    name: str

    @property
    def url(self) -> str:
        return "https://attack.mitre.org/techniques/" + self.id.replace(".", "/") + "/"


GUESSING = Technique("T1110.001", "Brute Force: Password Guessing")
STUFFING = Technique("T1110.004", "Brute Force: Credential Stuffing")
VALID = Technique("T1078", "Valid Accounts")
SUDO = Technique("T1548.003", "Abuse Elevation Control Mechanism: Sudo and Sudo Caching")
ELEVATE = Technique("T1548", "Abuse Elevation Control Mechanism")
GROUPS = Technique("T1098.007", "Account Manipulation: Additional Local or Domain Groups")
NEW_ACCOUNT = Technique("T1136", "Create Account")
DISABLE = Technique("T1685", "Disable or Modify Tools")
COLLECT = Technique("T1213", "Data from Information Repositories")
EXPLOIT = Technique("T1190", "Exploit Public-Facing Application")
JAVASCRIPT = Technique("T1059.007", "Command and Scripting Interpreter: JavaScript")


def technique(f: Finding) -> Technique:
    if f.kind == "privilege_escalation":
        return {"sudo": SUDO, "self_grant": GROUPS}.get(str(f.facts["how"]), ELEVATE)
    if f.kind == "suspicious_admin":
        return {"audit_disabled": DISABLE, "admin_created": NEW_ACCOUNT}.get(str(f.facts["what"]), COLLECT)
    return {"brute_force": GUESSING, "credential_stuffing": STUFFING, "impossible_travel": VALID, "sqli_probe": EXPLOIT,
            "xss_probe": JAVASCRIPT}[f.kind]


@dataclass(frozen=True)
class Explanation:
    title: str
    happened: str
    matters: str
    todo: list[str]

    def text(self) -> str:
        steps = "\n".join(f"{i}. {s}" for i, s in enumerate(self.todo, 1))
        return f"What happened\n{self.happened}\n\nWhy it matters\n{self.matters}\n\nWhat to do\n{steps}"


def _span(a: datetime, b: datetime) -> str:
    mins = round((b - a).total_seconds() / 60)
    length = "within a minute" if mins < 1 else f"over {mins} minute{'s' * (mins != 1)}" if mins < 120 else f"over {mins // 60} hours"
    return f"{length}, starting {a:%d %b %Y at %H:%M} {a.tzname() or 'UTC'}"


def explain(f: Finding) -> Explanation:
    x, when = f.facts, _span(f.first, f.last)
    if f.kind == "brute_force":
        where = "one address" if x["sources"] == 1 else f"{x['sources']} addresses"
        said = f"Someone tried {x['attempts']} wrong passwords for the account “{f.entity}” from {where}, {when}."
        if x["broke_in"]:
            return Explanation(
                f"Password guessing succeeded: {f.entity}", said + " Then a login from the same place worked.",
                "They probably guessed the password and are inside the account now.",
                [f"Sign “{f.entity}” out everywhere and reset the password.", "Check what the account did after that login.",
                 "Turn on a second login step for this account."])
        return Explanation(
            f"Password guessing: {f.entity}", said + " None of the logins worked in this log.",
            "If it goes on, a weak or reused password will eventually be found.",
            ["Block or slow down the address.", f"Make sure “{f.entity}” has a strong password and a second login step.",
             "If this is a script with an old password, update it."])
    if f.kind == "credential_stuffing":
        said = f"The address {f.entity} tried to log in to {x['accounts']} different accounts, only a few times each, {when}."
        worked = f" A login to “{x['broke_in']}” from that address worked." if x["broke_in"] else " None of the logins worked in this log."
        return Explanation(
            f"Stolen passwords being tried from {f.entity}", said + worked,
            "This is what it looks like when passwords leaked from another site are tried here, or one common password is tried "
            "on everyone. Anyone who reuses a password is at risk.",
            ([f"Sign “{x['broke_in']}” out everywhere and reset the password."] if x["broke_in"] else [])
            + ["Block the address.", "Add a check such as a CAPTCHA after a few failed logins from one address.",
               "Ask the accounts that were tried to change reused passwords."])
    if f.kind == "impossible_travel":
        return Explanation(
            f"Two places at once: {f.entity}",
            f"“{f.entity}” logged in from {x['origin'] or 'one place'} and, {x['minutes']} minutes later, from "
            f"{x['destination'] or 'another'}, about {x['km']:,} km away.",
            "Nobody travels that fast, so two people may be using this account. A VPN or a phone network can also cause this.",
            [f"Ask the owner of “{f.entity}” whether both logins were theirs, by phone or in person, not by email.",
             "If not, sign the account out everywhere and reset the password.", "If it was the company VPN, add its address to the trusted list."])
    if f.kind == "privilege_escalation":
        how = x["how"]
        if how == "self_grant":
            return Explanation(
                f"{f.entity} gave themself admin rights", f"“{f.entity}” added their own account to the group “{x['role']}”, {when}.",
                "People should not approve their own access. An intruder does this to keep control.",
                ["Remove the new right until someone else has approved it.", f"Ask “{f.entity}” why it was needed.",
                 "Check what the account has done since."])
        if how == "sudo":
            return Explanation(
                f"{f.entity} tried to run commands as administrator",
                f"“{f.entity}” was refused administrator rights {x['attempts']} time{'s' * (x['attempts'] != 1)}, {when}. Last command: {x['command']}",
                "It can be an honest mistake, or an intruder testing how far a stolen account reaches.",
                [f"Ask “{f.entity}” whether they ran this.", "If not, lock the account and look at its earlier activity.",
                 "If they need it for work, grant only that one command."])
        opened = f" After that, {x['opened']} opened." if x["opened"] else " None of them opened."
        return Explanation(
            f"{f.entity} searched for admin pages", f"“{f.entity}” was refused {x['attempts']} admin pages, {when}.{opened}",
            "An ordinary user has no reason to try many admin addresses." + (" One of them let them in, so an access check may be missing." if x["opened"] else ""),
            ([f"Close access to {x['opened']} and check its permission test."] if x["opened"] else [])
            + [f"Review what “{f.entity}” did in this session.", "Lock the account if its owner can't explain it."])
    if f.kind == "suspicious_admin":
        what = x["what"]
        if what == "audit_disabled":
            return Explanation(
                f"Audit log switched off by {f.entity}", f"“{f.entity}” switched off the audit log ({x['target'] or 'all'}), {when}.",
                "Without the log nobody can see what happens next. Intruders do this first to hide their steps.",
                ["Switch the log back on now.", f"Ask “{f.entity}” why, and who approved it.", "Treat the time without a log as unknown, and review other sources."])
        if what == "admin_created":
            return Explanation(
                f"New admin account made at night by {f.entity}", f"“{f.entity}” created the admin account “{x['target']}”, {when}.",
                "A spare admin account is an easy way back in after the first one is closed.",
                [f"Disable “{x['target']}” until someone confirms it.", f"Confirm with “{f.entity}” by phone.", "List all admin accounts and remove any nobody recognises."])
        return Explanation(
            f"Large export at night by {f.entity}", f"“{f.entity}” exported {x['rows']:,} rows from {x['target'] or 'the system'}, {when}.",
            "Copying a lot of data outside working hours can be the last step of a break-in, or someone leaving with company data.",
            [f"Ask “{f.entity}” what the export was for.", "If nobody can explain it, lock the account and find out where the file went.",
             "Check whether personal data was included. That can start a legal deadline for reporting."])
    label = "database commands" if f.kind == "sqli_probe" else "script code"
    errors = f" The server answered {x['server_errors']} of them with an error." if x["server_errors"] else ""
    risk = ("If one works, the sender could read or change the database." if f.kind == "sqli_probe"
            else "If one works, the sender could act as any user who opens the page.")
    return Explanation(
        f"{'SQL injection' if f.kind == 'sqli_probe' else 'Script injection (XSS)'} attempts from {f.entity}",
        f"The address {f.entity} sent {x['requests']} request{'s' * (x['requests'] != 1)} with {label} hidden in them, {when}.{errors} Example: {x['example']}",
        risk + " This shows an attempt, not that it worked.",
        ["Block the address if it goes on."] + (["Look at the requests that caused errors first. They may have reached the database."] if x["server_errors"] else [])
        + ["Check that the page in the example handles this input safely."])
