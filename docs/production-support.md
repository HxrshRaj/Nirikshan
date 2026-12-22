# MES-style production support (simulated fab)

Nirikshan's incident engine was built for software services. This module adds the
layer a manufacturing production-support team works in: problems behind repeated
incidents, a known-error database, structured RCA, a 24x7 on-call rotation,
severity-based escalation and a factory escalation bridge for line-down events.

> **All factory data is simulated.** Lines, tools, people, failure signatures and
> timings come from `nirikshan.production.seed` (seed `20261222`). Every seeded
> incident title starts with `[SIMULATED]`, every production context row has
> `simulated = true`, and people use the reserved `example` domain. Nothing here
> was measured on real equipment.

## Data model (migration `58fb689c0382`)

| Table | Purpose |
|---|---|
| `incident_production_context` | line, tool, failure signature, production-impacting flag, downtime minutes, `simulated` (one row per incident, optional) |
| `problems`, `problem_incident_links` | a Problem groups incidents; an incident belongs to at most one Problem |
| `known_errors` | root cause + workaround, matched to new incidents by failure signature |
| `oncall_rotations` | ordered members, shift length, anchor time, manager |
| `escalation_policies` | per severity: steps `{after_minutes, target}`, ack target, open-bridge flag |
| `incident_escalations` | each fired step (unique per incident and level), channel `record-only` |
| `factory_bridges`, `bridge_updates` | the bridge: owner, status, timed updates |

The incident tables themselves are unchanged.

## Problem management

* **Repeat detection** (`POST /api/problems/detect`): incidents are grouped by
  (failure signature, tool). A group with at least `min_incidents` (default 3)
  inside `window_days` (default 30) opens a Problem, or extends the open one.
  Running it again links only new incidents.
* **Lifecycle**: `OPEN → RCA_IN_PROGRESS → KNOWN_ERROR → RESOLVED → CLOSED`.
  Linking a new incident to a `RESOLVED` problem reopens it, because the fix did
  not hold.
* **Known error** (`POST /api/problems/{ref}/known-error`): needs an approved RCA
  and a workaround. `GET /api/known-errors/match?incident_ref=` returns the
  workaround for a new incident with the same signature; the bridge view shows it.

## RCA: 5 Whys and a 6M fishbone, agent-drafted, human-approved

`POST /api/problems/{ref}/rca/prefill` runs the RCA drafting agent
(`rca-agent/deterministic-v1`). It is deterministic and grounded, like the
platform's mock reasoner, and **calls no LLM**:

* **Fishbone**: every root cause and contributing factor recorded on the linked
  incidents goes into one of machine, method, material, man, measurement or
  environment, chosen by an ordered keyword classifier. Each cause cites the
  incident refs it came from. Text that matches no keyword goes to
  `unclassified`; the agent never invents a cause.
* **5 Whys**: why 1 is the symptom, why 2 is the most frequently recorded root
  cause (with the incidents that record it), whys 3 and 4 are the two most
  frequent contributing factors, and why 5 is the recurrence count. The draft
  notes say that whys 3 and 4 need human confirmation.

Review rules (enforced in `production/rca.py`, covered by tests):

| Rule | Enforced by |
|---|---|
| Engineers may draft and edit; only an Incident Commander or Admin may approve or reject | RBAC on the endpoints |
| The last editor cannot approve their own edit (two-person rule) | `rca.approve` |
| Approval needs 5 whys, all 6 fishbone categories and a non-empty root cause | `rca.validate` |
| An approved RCA is locked; reject it first to redraft | `rca.edit`, `rca.prefill` |
| A rejection needs a reason | `rca.reject` |

Every action is written to the audit log (`problem.rca.prefill`,
`problem.rca.approve` and so on).

## On-call, escalation and the bridge

* **Rotation**: shift *k* starts at `anchor + k × shift_hours`. The primary is
  `members[k mod n]` and the secondary is the next member, so primary and
  secondary always differ and the schedule has no gaps (tested over 30 days).
  `GET /api/oncall/now`, `GET /api/oncall/schedule?hours=168`.
* **Default escalation policy** (`PUT /api/escalation/policies/{sev}`, Admin only):

  | Severity | Steps (minutes after detection) | Ack target | Bridge if production is down |
  |---|---|---|---|
  | SEV-1 | primary +0, secondary +5, manager +15 | 5 min | yes |
  | SEV-2 | primary +0, secondary +15, manager +60 | 15 min | no |
  | SEV-3 | primary +0, secondary +120 | 60 min | no |
  | SEV-4 | none | 480 min | no |

  `POST /api/escalation/evaluate` fires level 1 when it is due and each later
  level only if the incident was still unacknowledged at that level's due time.
  It is idempotent. Escalations are **recorded only**: they go to the incident
  timeline and `incident_escalations`. No pager, SMS or phone integration exists.
* **Factory escalation bridge**: opened automatically for production-down
  incidents whose policy says so, or by hand (`POST /api/bridges`). It has an
  owner (hand-over is logged), a status (`OPEN ⇄ MONITORING → CLOSED`), timed
  status updates and one timeline that merges incident events, escalations and
  bridge updates. Downtime counts from incident detection to bridge close.

## KPIs (`GET /api/production/kpis?days=90`)

The KPIs are computed from stored timestamps for incidents with a production
context that were detected inside the window:

* **MTTA**: mean, median and p90 of `acknowledged_at − detected_at`.
* **MTTR**: the same statistics for `resolved_at − detected_at`.
* **Downtime minutes** by line and by tool (production-impacting incidents only).
* **Repeat-incident rate**: the share of incidents whose (signature, tool) already
  occurred in the preceding 30 days.
* **Ack-target breaches**: incidents acknowledged later than the policy target,
  or not acknowledged yet with the target already passed.

### Measured on the simulated dataset

These numbers come from running `seed_factory(seed=20261222)` and then
`kpis.compute(days=90)`, both evaluated at 2026-12-22 12:00 UTC on SQLite
(the in-memory test setup). The dataset is simulated, so these describe the
generator, not a real fab.

| KPI | Value |
|---|---|
| Incidents in window | 140 (137 resolved history + 3 open), all simulated |
| MTTA mean / median / p90 | 19.0 / 11.2 / 46.0 min |
| MTTR mean / median / p90 | 181.9 / 169.9 / 288.4 min |
| SEV-1 MTTA mean / MTTR mean | 4.8 / 137.5 min (n = 31 / 30) |
| Production downtime | 11,969 min total; LINE-1 6,559, LINE-2 2,918, LINE-3 2,493 |
| Worst tool | ETCH-01, 3,542 min |
| Repeat-incident rate | 86.4 % (121 of 140) |
| Ack-target breach rate | 30.0 % (42 of 140) |
| Problems opened by repeat detection | 14, all with an agent-drafted RCA |
| Known errors | 1 (its review is part of the simulated data) |
| Escalations fired / bridges opened for the live events | 6 / 2 |

The repeat rate is high because the generator draws from only seven failure
signatures across six tools. That is a property of the simulation, not a finding.

## Running it

```bash
nirikshan-demo seed            # demo users (one per role) + topology
nirikshan-demo seed-factory    # SIMULATED fab data; refuses to run twice
```

or as Admin in the UI: **Production KPIs → Seed simulated fab data**. The UI
pages are `/production` (KPIs, on-call, policy), `/problems`, `/problems/[ref]`
(5 Whys, fishbone, review), `/bridges` and `/bridges/[ref]` (timeline, updates,
hand-over, close).

## Limitations

* The RCA classifier is a keyword list. It is transparent and testable, but it
  misfiles text that uses unexpected wording, which is why a human approves the result.
* Repeat detection matches exact failure-signature strings. It does not cluster
  similar text.
* Escalation is evaluated on request (`/escalation/evaluate`) or during seeding.
  It is not yet a periodic worker job, and it pages nobody.
* KPIs are computed on every request over the whole window, which is fine at demo
  scale (hundreds of incidents) but would need pre-aggregation at fab scale.
