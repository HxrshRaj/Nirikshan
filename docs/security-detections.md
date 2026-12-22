# Security detections

Nirikshan can read authentication, web and access logs, find common attacks in them and open incidents that say, in plain words, what happened, why it matters and what to do. Everything below was measured on **synthetic** logs. It has **not been tried on real production logs**.

## Try it

```bash
curl -X POST localhost:8000/api/security/sample -H "Authorization: Bearer $TOKEN"     # the bundled synthetic log (admin)
jq -Rs '{service: "portal", content: .}' auth.log |
  curl -X POST localhost:8000/api/security/logs -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d @-   # your own (engineer)
```

Then open **Alerts** and **Incidents**.

## What it detects

| Detection | Fires when | MITRE ATT&CK |
| --- | --- | --- |
| Brute force | 8 failed logins on one account from one address, no more than 10 minutes apart; or 15 from at least 4 addresses; or 20 in a day however slowly | [T1110.001](https://attack.mitre.org/techniques/T1110/001/) Password Guessing |
| Credential stuffing | One address fails on 8 or more accounts with 3 tries or fewer each; or a /24 block fails on 16 or more | [T1110.004](https://attack.mitre.org/techniques/T1110/004/) Credential Stuffing |
| Impossible travel | Two logins at least 500 km apart, faster than 900 km/h. Company VPN addresses can be trusted | [T1078](https://attack.mitre.org/techniques/T1078/) Valid Accounts |
| Privilege escalation | Refused `sudo` | [T1548.003](https://attack.mitre.org/techniques/T1548/003/) Sudo and Sudo Caching |
| | Someone gives themself an admin role | [T1098.007](https://attack.mitre.org/techniques/T1098/007/) Additional Local or Domain Groups |
| | 4 or more refused admin pages in a row | [T1548](https://attack.mitre.org/techniques/T1548/) Abuse Elevation Control Mechanism |
| Suspicious admin action | Audit log switched off | [T1685](https://attack.mitre.org/techniques/T1685/) Disable or Modify Tools |
| | Admin account created between 21:00 and 07:00 | [T1136](https://attack.mitre.org/techniques/T1136/) Create Account |
| | 10,000 rows or more exported between 21:00 and 07:00 | [T1213](https://attack.mitre.org/techniques/T1213/) Data from Information Repositories |
| SQL injection probe | SQL syntax in a URL or browser name, after undoing encoding | [T1190](https://attack.mitre.org/techniques/T1190/) Exploit Public-Facing Application |
| XSS probe | Script tags, event handlers or `javascript:` in a URL | [T1059.007](https://attack.mitre.org/techniques/T1059/007/) JavaScript |

A failed login doesn't say which password was used, so stuffing (leaked passwords) and spraying (one common password, T1110.003) look the same in a log. The alert text says so. An account that is broken into raises the alert to `CRITICAL`.

## From log line to incident

```mermaid
flowchart LR
  L[auth, web, access logs] --> P[parse<br/>unknown lines counted] --> D[detectors<br/>plain rules] --> X[explain<br/>text templates + ATT&CK] --> A[Alert] --> C{shares an account<br/>or address with an<br/>open security incident?}
  C -- yes --> I1[joins it]
  C -- no --> I2[new incident]
```

- Alerts use the normal `alerts` and `incidents` tables, pages, status steps and live updates.
- Security alerts join an incident through a shared **account or address**, so "guessed password → gave themself admin → switched off the log" reads as one story. They never mix with outage incidents.
- The AI investigator does not run on security incidents by itself. It knows outages, and its fixes (restart, roll back) would be wrong and could destroy evidence.
- The text comes from templates, not a language model: attackers write part of every log, and a template can't be talked into anything.
- Scanning the same log again adds nothing.

## Measured quality

`python evaluation/security_eval.py` prints this. An alert counts as right when a labelled attack has the same kind, the same account or address, and overlapping times.

| Data | Precision | Recall |
| --- | --- | --- |
| `dev.log`: 718 lines, 15 attacks, 6 look-alikes. Used while writing the rules | 15/15 = 1.00 | 15/15 = 1.00 |
| **`test.log`, first run**: 1,191 lines, 24 attacks, 9 look-alikes. Written before the detectors ever ran on it, with slower, more spread out and disguised attacks | **16/20 = 0.80** | **16/24 = 0.67** |
| `test.log` after fixing what the first run showed | 20/23 = 0.87 | 20/24 = 0.83 |

The first run is the fairest number. The last row is better partly because the misses had been seen by then. Between the two runs: `administrator` counted as an admin role, small exports added up, slow and spread-out guessing covered, one SQL rule narrowed, and the scoring now accepts a /24 block that contains the labelled address. CI fails below 0.85 precision or 0.80 recall on `test.log`.

By kind, after the fixes:

| Kind | Precision | Recall |
| --- | --- | --- |
| Brute force | 4/5 | 4/4 |
| Credential stuffing | 3/3 | 3/3 |
| Impossible travel | 2/3 | 2/3 |
| Privilege escalation | 4/4 | 4/5 |
| SQL injection probe | 2/2 | 2/3 |
| Suspicious admin action | 4/4 | 4/4 |
| XSS probe | 1/2 | 1/2 |

**Still wrong**

- False alarms: a script with an expired password (looks like guessing), a company VPN that isn't on the trusted list, and a help search containing the text `<script>`.
- Missed: a second login without a location, a single request to an unprotected admin action, SQL injection without quotes or `UNION`, and template injection without a tag.

## Limits

- The same person wrote the logs, the labels and the rules, and the sets are small: one alert moves a figure by about four points. Expect worse on real traffic, with far more ordinary lines and so more false alarms.
- Logs are scanned when sent. There is no agent that follows a file, and an attack split across two uploads can be missed.
- Working hours use the time zone in the log. Location comes from the log; Nirikshan doesn't look addresses up.
- Request bodies aren't in web logs, so injection through forms is invisible here.
- An injection probe alert means someone tried. It doesn't mean it worked.
