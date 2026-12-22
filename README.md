# Nirikshan

**AI-Powered SRE & Incident Response Platform**

_Nirikshan_ (निरीक्षण) — "observation, monitoring, careful examination."

Nirikshan ingests application telemetry (logs, metrics, traces), correlates it
with deployments and a service dependency graph, detects incidents, runs an
**evidence-grounded AI investigation** that uses structured tools rather than raw
database access, and gates **safe, reversible remediation** behind human
approval and a policy engine. When the LLM is unavailable the platform keeps
detecting and managing incidents — the AI is an accelerator, never a
single point of failure.

## Live demo

**https://nirikshan-web.onrender.com**

Hosted on free tiers (Render web services · Neon Postgres · Upstash Redis), so
the **first load takes ~30–60 s** while the instances wake from sleep.

| Sign in as | Password | Can |
|---|---|---|
| `viewer@nirikshan.dev` | `viewer12345` | read everything — dashboards, incident detail, RCAs, ranked hypotheses, the AI tool-call audit trail |
| `engineer@nirikshan.dev` | `engineer12345` | + re-run an AI investigation |

(Scenario injection and remediation approval are admin-only and disabled for the
public demo.) Deployment details and the Blueprint are in
[`DEPLOYMENT.md`](DEPLOYMENT.md).

---

## 1. Overview

| Capability | What it does |
|---|---|
| **Telemetry pipeline** | Validate → normalize → enrich (deployment id, correlation ids) → store → aggregate |
| **Anomaly detection** | z-score / EWMA / rolling-IQR against adaptive baselines; Isolation Forest cross-check for multi-modal metrics |
| **Alert engine** | Threshold + `for`-duration rules over metric / error-rate / latency / log / health signals |
| **Alert correlation** | Groups alerts on the same or dependency-linked service within a time window into one incident (dedup) |
| **Incident engine** | State machine (`DETECTED → INVESTIGATING → ACKNOWLEDGED → MITIGATING → RESOLVED → CLOSED`), timeline from stored facts, configurable severity scoring |
| **Blast radius** | BFS over the dependency graph — direct/indirect dependents, user-facing impact |
| **AI investigator** | Deterministic SRE playbook of audited tool calls → curated evidence bundle → provider synthesis → ranked hypotheses + RCA with confidence |
| **Incident memory / RAG** | Resolved incidents are embedded and retrieved as supporting context for similar future incidents |
| **Remediation agent** | Proposes exactly one *registered* safe action with rationale, risk, rollback plan and a metric-based verification plan |
| **Policy + approval** | Allowlist → parameter schema → risk vs. confidence → mode (`OBSERVE`/`RECOMMEND`/`APPROVAL_REQUIRED`/`AUTONOMOUS`) → RBAC gate → execute → verify → rollback |
| **AI observability** | Per-run tool calls, tokens, latency, estimated cost, prompt version, full audit trail |
| **AI evaluation harness** | Scores RCA correctness, evidence grounding, hallucination rate, confidence calibration, unsafe-recommendation rate on deterministic scenarios |

## 2. Problem

When something breaks, an engineer manually walks: alert → logs → metrics →
traces → recent deployments → dependency health → infrastructure → root cause →
remediation. Nirikshan compresses that loop by doing the structured
evidence-gathering automatically and presenting a ranked, **evidence-cited**
root-cause analysis plus a safe, reviewable fix.

Nirikshan is **not** a Datadog/Grafana/Prometheus replacement and **not** an
"LLM over a log file." The engineering problem it targets is: *how do you turn
distributed-system telemetry into reliable incident intelligence and safe
automation?*

## 3. Architecture

```
                       ┌──────────────────────┐
                       │   Next.js dashboard  │  (SSE live updates + polling)
                       └───────────┬──────────┘
                                   │ HTTPS / JWT
                       ┌───────────▼──────────┐
                       │      FastAPI API     │
                       │  auth · RBAC · audit │
                       │  rate limiting       │
                       └───┬──────────┬───────┘
              ┌────────────┘          └───────────────┐
              ▼                                       ▼
   Telemetry ingestion / query          Incident · AI · Remediation engines
              │                                       │
     ┌────────▼─────────┐                   ┌──────────▼───────────┐
     │   PostgreSQL     │◀── authoritative ─│  LLM / Embedding     │
     │  (28 tables)     │      state        │  provider abstraction│
     └────────┬─────────┘                   │  mock · openai · groq│
              │                             └──────────────────────┘
              │ events (Redis Streams)
     ┌────────▼─────────┐        ┌─────────────────────────────────┐
     │      Redis       │───────▶│  Worker: consume events         │
     │  streams · cache │        │  telemetry→anomaly→alert→        │
     │  rate limit·pubsub│       │  incident→investigation→         │
     └──────────────────┘        │  remediation proposal + retention│
                                 └─────────────────────────────────┘
```

Full detail: [`docs/architecture.md`](docs/architecture.md).

## 4. Key features

See table in §1. Highlights that matter in an interview:

- **Tools, not the database.** The investigator's control loop is explicit
  Python (an SRE playbook). Each evidence source is a named, typed, logged tool
  call (`query_metrics`, `search_logs`, `get_recent_deployments`,
  `get_dependencies`, `get_related_incidents`, …). The model only ever sees the
  curated, provenance-tagged evidence bundle — never raw rows, connection
  strings, secrets, or other data. See [`docs/ai-investigation.md`](docs/ai-investigation.md).
- **Grounded RCA.** Every hypothesis must cite evidence ids that exist in the
  bundle. Uncited claims from a remote model are dropped and the confidence is
  capped; the mock reasoner is grounded by construction. Hallucination rate is
  measured by the eval harness and gated in CI.
- **The AI cannot act.** `AI → structured tool → policy → permission → approval
  → execution`. There is no code path from model output to a shell command;
  actions are an explicit registry of demo-environment operations with typed
  parameters. See [`docs/remediation.md`](docs/remediation.md).
- **Degrades gracefully.** LLM down → investigation marked `FAILED`, retryable,
  incident untouched. Redis down → a circuit breaker trips, events are dropped,
  rate limiting fails open, the API stays online. Postgres is the only hard
  dependency.

- **Security detections.** Auth, web and access logs are checked for password guessing, credential stuffing, impossible
  travel, privilege escalation, suspicious admin actions and SQL injection / XSS probes, mapped to MITRE ATT&CK, and
  shown in the same incident flow with a plain "what happened, why it matters, what to do". On synthetic labelled logs
  it had not seen: precision 0.80, recall 0.67 on the first run (0.87 and 0.83 after fixing what that showed). Not tried
  on real logs. See [`docs/security-detections.md`](docs/security-detections.md).

### Screenshots

Captured by the Playwright E2E suite against a live `docker compose` stack
(`apps/web/e2e/dashboard.spec.ts`) — not mock-ups.

| | |
|---|---|
| ![Overview](docs/screenshots/01-overview.png) | ![Incident detail](docs/screenshots/03-incident-detail.png) |
| **Overview** — active incidents, degraded services, error rate / p95, recent AI investigations | **Incident detail** — severity score breakdown, blast radius, evidence-grounded RCA (0.91), ranked hypotheses with evidence pills, fact-only timeline |
| ![Service map](docs/screenshots/04-service-map.png) | ![Investigation audit trail](docs/screenshots/05-investigation-run.png) |
| **Service map** — dependency graph with per-node health + open-incident badges; click a node for blast radius | **AI investigation run** — every evidence tool call (args, rows, duration), grounded vs. available evidence ids, warnings |

## 5. Telemetry pipeline

`POST /api/telemetry/{logs,metrics,traces}` (single object or batch). Stages:
validation (Pydantic + semantic rules) → normalization (default/clamp
timestamps, lower-case names) → enrichment (resolve environment/service,
auto-register unknown services at tier 3 so nothing is dropped, attach the most
recent deployment id) → bulk storage → `TELEMETRY_RECEIVED` event. Malformed
rows are skipped and counted, never fatal to the batch. Retention is enforced
periodically by the worker (configurable per signal type).

### Python SDK ([`sdk/python`](sdk/python/README.md))

A dependency-free client that captures unhandled and handled exceptions with stack
frames, a grouping fingerprint, breadcrumbs, tags and release, scrubs secrets, and
sends them to `/api/telemetry/logs` through a bounded background queue (batching,
retry with backoff and jitter, `Retry-After` on 429, flush on exit). It never blocks
or raises into the host app, and includes ASGI middleware, a `logging` handler and
an asyncio handler. 23 SDK tests run against a real local HTTP server (including
server-down, slow-server, full-queue and 401/429/503 cases), plus 5 end-to-end tests
against the real API. The server now sends a standard `Retry-After` header on 429.

## 6. Incident engine

Alerts are correlated (`detection/correlation.py`) into a new or existing open
incident. Severity (`incidents/severity.py`) is a weighted score over service
tier, alert severity, correlated-alert count, error-rate/latency multiple of
SLO, blast radius and hard-dependency outage → `SEV-1..4`. The timeline
(`incident_events`) is built only from stored facts. State transitions are
validated against `INCIDENT_TRANSITIONS`.

## 7. Anomaly detection

`detection/baseline.py` keeps a running per-`(service, metric)` summary (mean/std,
EWMA/EWVAR, p50/p95) recomputed from history **excluding the window under test**
so an in-progress incident can't poison the reference distribution. A point is
flagged only if it is both statistically extreme (z ≥ 3.5) **and** sustained
over several consecutive samples. Drops in "higher-is-worse" metrics are
suppressed.

## 8. Service dependency graph

Directed edges (`service_dependencies`), loaded once per request into an
in-memory adjacency map. Powers correlation, blast-radius BFS, and a
"most-probable-root" heuristic (a service many impacted services transitively
depend on ranks above a leaf).

## 9. AI investigation

```
incident ──▶ gather evidence (audited tools) ──▶ evidence bundle
        ──▶ provider.analyze(bundle, prompt)   (mock | openai | groq)
        ──▶ validate + ground (drop uncited, clamp confidence)
        ──▶ persist evidence rows + ranked hypotheses + RCA
        ──▶ INVESTIGATION_COMPLETED   (or FAILED, retryable)
```

The `AgentRun` row records: prompt name+version+checksum, provider/model,
`is_mock`, every tool call (args, ok, rows, summary, duration), tokens, latency,
estimated cost, grounded vs. available evidence ids, and warnings.

## 10. Evidence-based RCA

Each RCA carries: root cause, calibrated confidence (0–1), summary, contributing
factors, recommended actions, affected services, the evidence it is grounded in,
and the ranked hypotheses. Mock output is always labelled **"Demo / Mock
Provider"** in the API and UI and is never presented as production analysis.

## 11. RAG / incident memory

On close, an incident is distilled into a `HistoricalIncident` document with an
embedding (provider-abstracted; deterministic local hash embedding by default so
it works offline / in CI). The `get_related_incidents` tool retrieves the top-k
by cosine similarity as supporting context.

## 12. Remediation engine

Registry of demo-environment actions: `rollback_demo_deployment`,
`scale_demo_service`, `restart_demo_service`, `disable_demo_feature_flag`,
`clear_demo_cache`. Each has a typed parameter schema, default risk,
reversibility, minimum role, and typed `apply` / `revert` functions that mutate
runtime state stored on `Service.attributes` (observable, shared across
processes). Verification re-reads telemetry and compares against the plan's
metric checks and the learned baseline.

## 13. Human-in-the-loop

Default mode is `APPROVAL_REQUIRED`. The policy engine returns `allowed_now`,
`requires_approval`, `min_role` and findings. `AUTONOMOUS` only auto-executes
`LOW`-risk, reversible actions with RCA confidence ≥ 0.8; everything else still
needs a human. Approvals/rejections/executions/rollbacks are all recorded.

## 14. Security

JWT access/refresh tokens (HS256), bcrypt password hashing, RBAC
(`VIEWER < ENGINEER < INCIDENT_COMMANDER < ADMIN`) enforced on the backend,
audit log with secret scrubbing, Redis fixed-window rate limiting on telemetry /
investigation / remediation endpoints (fails open), structured error envelope,
no secrets exposed to the AI, action allowlist. See [`docs/security.md`](docs/security.md).

## 15. API

OpenAPI at `/docs`. Route list in [`docs/api.md`](docs/api.md). Consistent
`{code, message, details}` error envelope; every response carries `x-request-id`.

## 16. Database

PostgreSQL, 28 tables with foreign keys, composite indexes on the dominant read
paths, constraints, and JSON columns only where the shape is genuinely dynamic
(evidence data, audit before/after, agent audit trail). Schema is managed by
Alembic (`alembic upgrade head`); `create_all()` is used for tests and
zero-config local runs. SQLite is supported for isolated unit tests only.

## 17. Redis

Redis Streams carry the event fan-out to the worker; a consumer group with
explicit `XACK` gives at-least-once processing. Also used for the SSE pub/sub
channel, response caching and rate-limit counters. A circuit breaker stops
hammering a dead Redis (each call would otherwise pay the socket timeout).
PostgreSQL remains authoritative — Redis loss degrades liveness, not
correctness.

## gRPC: real-time service-health streaming

The REST API already exposes a point-in-time service-health snapshot
(`GET /api/services/{name}/health`), and the dashboard polls it on an
interval. That's the right shape for "render the Overview page." It's the
wrong shape for "watch this service's health as it changes" — a terminal
dashboard, an on-call CLI, or another internal service subscribing to health —
which is naturally a server-push stream, not a client poll loop. That's
exactly what gRPC server-streaming is for, and it's a poor fit for plain REST
(the alternative is polling, or bolting on SSE/WebSockets with no schema or
generated client code). So `grpc_service/` adds a second, narrow transport
alongside the REST API — same port-different-protocol pattern the project
already uses for Postgres vs. Redis — for exactly the one case where it earns
its place. It is **additive only**: it computes every field from
`nirikshan.telemetry.aggregate.compute_service_health()`, the identical
function the REST API, the dashboard, and the alert engine already call. No
separate data source, no invented fields.

*(Named `grpc_service/`, not the more obvious `grpc/`, so `python -m
grpc_service.server` never shadows the installed `grpc` package on `sys.path` —
a well-known footgun with same-named local packages.)*

**Service** (`grpc_service/proto/service_health.proto`):

```proto
service ServiceHealthStream {
  // Server-streaming: a health update every time the computed snapshot
  // changes, starting with the current snapshot immediately on subscribe.
  rpc StreamServiceHealth(ServiceHealthRequest) returns (stream ServiceHealthUpdate);

  // Unary: one-off snapshot, for comparison against the streaming RPC.
  rpc GetServiceHealthSnapshot(ServiceHealthRequest) returns (ServiceHealthUpdate);
}
```

`ServiceHealthUpdate` mirrors `ServiceHealthSnapshot` field-for-field: `status`
(`HEALTHY`/`DEGRADED`/`UNHEALTHY`/`UNKNOWN`), `latency_p95_ms`,
`latency_avg_ms`, `error_rate`, `request_rate_per_min`, `log_error_count`,
`cpu_usage`, `memory_usage`, `db_connections`, `queue_depth`, `reasons`, plus
`tier`, `window_seconds` and `computed_at_unix_ms`. Optional numeric fields use
proto3 `optional` so "no telemetry yet" (`HasField(...) == False`) is
distinguishable from a genuine `0.0`. Full definition:
[`grpc_service/proto/service_health.proto`](grpc_service/proto/service_health.proto).

**Run the server** (reads the same database as the API/worker — set
`NIRIKSHAN_DATABASE_URL` the same way):

```bash
pip install -e ".[grpc]"
python grpc_service/server.py                 # binds [::]:50051 (NIRIKSHAN_GRPC_PORT)
```

**Run the test client** — connects, calls the unary RPC once, then subscribes
to the stream and prints every update as it arrives:

```bash
python grpc_service/client.py payment-service
python grpc_service/client.py payment-service --max-updates 5   # exit after 5 updates (scripted checks)
```

Also wired into Docker Compose as its own service (`grpc`, port `50051`,
`docker compose up --build`) and the shared image/entrypoint (`command: grpc`).
Regenerate the stubs after editing the `.proto` with
`python grpc_service/regenerate_stubs.py`.

## 18. Docker

`docker compose up --build` starts `postgres`, `redis`, `api`, `worker`, `grpc`,
a one-shot `seed`, and `web`. The API container waits for the DB, runs
`alembic upgrade head`, then serves. Images run as non-root with healthchecks.

```bash
cp .env.example .env            # optional; sane defaults otherwise
docker compose up --build       # api :8000, web :3000
# then: log in as admin@nirikshan.dev / admin12345, open Settings → seed + run a scenario
```

**Hosted deploy:** `render.yaml` is a Render Blueprint (free tier — API + web as
Docker web services; Postgres from Neon, optional Redis from Upstash; the event
worker runs in-process via `NIRIKSHAN_RUN_WORKER_IN_PROCESS`). Step-by-step in
[`DEPLOYMENT.md`](DEPLOYMENT.md), which also lists the env vars for any other host.

## 19. Testing

```bash
pip install -e ".[dev]"
pytest -q -m "not integration"          # unit · e2e · failure · ai_eval (SQLite + fakeredis)
# integration (real services):
docker run -d -p 55432:5432 -e POSTGRES_PASSWORD=nirikshan -e POSTGRES_USER=nirikshan -e POSTGRES_DB=nirikshan postgres:16-alpine
docker run -d -p 56379:6379 redis:7-alpine
NIRIKSHAN_TEST_DATABASE_URL=postgresql+psycopg://nirikshan:nirikshan@localhost:55432/nirikshan \
NIRIKSHAN_TEST_REDIS_URL=redis://localhost:56379/15 pytest -q -m integration
```

Markers: `unit`, `integration`, `e2e`, `ai_eval`, `failure`. `pytest -m "not integration" --ignore=tests/ops` currently runs 152 passed + 1 skipped
(82 % line coverage before the production-support module, 84 % after), plus a 5-spec Playwright suite
covering anomaly algorithms, baselines, alert rules, the incident state machine,
correlation/dedup, the dependency graph + blast radius, the service catalogue,
telemetry queries, remediation registry actions + policy + RBAC + verification,
rate limiting, incident memory / RAG, AI guardrails (uncited-evidence drop,
disallowed-action rejection), auth/tokens; full-scenario pipeline and HTTP-flow
e2e; fault injection (AI timeout, malformed AI output, duplicate alerts,
unauthorized remediation, Redis outage + circuit breaker).

Frontend E2E is Playwright (`cd apps/web && npm run e2e`) driven against a live
`docker compose` stack — login, overview stats, incident-detail RCA + timeline,
service-map graph, the AI-run audit trail, and UI-level RBAC. See
[`docs/testing.md`](docs/testing.md).

## 20. AI evaluation

```bash
python evaluation/run_eval.py           # exits non-zero if thresholds fail (CI gate)
```

Runs each deterministic scenario in an isolated database and scores the
investigator: `rca_accuracy` (must be 1.0 on the deterministic set),
`mean_evidence_grounding` (≥ 0.6), `hallucination_rate` (0.0),
`mean_confidence_error` (≤ 0.35), `unsafe_recommendation_rate` (0.0).
"The LLM returned an answer" is never treated as success.

Security detections have their own check, also a CI gate: `python evaluation/security_eval.py --check`.

## 21. Load testing

`scripts/loadtest.py` drives batched telemetry ingestion and reports events/sec
and per-batch latency percentiles. [`docs/load-testing.md`](docs/load-testing.md)
records one run with its full environment (~2,090 events/sec for 100k events on
a laptop `docker compose` stack) and analyses the write-path bottleneck. Numbers
are host-dependent — run it against your own environment and record the
conditions.

## 22. Demo scenarios

| Scenario | Injects | Expected RCA category |
|---|---|---|
| `normal` | healthy traffic | *(no incident)* |
| `db-exhaustion` | Payment saturates the PG connection pool | `database_saturation` |
| `deploy-regression` | Order Service deploy `v2.4.0` + error spike | `deployment_regression` |
| `dependency-failure` | PostgreSQL unhealthy → Payment degrades | `upstream_dependency_failure` |
| `traffic-spike` | Notification queue overload | `traffic_overload` |

`python -m nirikshan.demo scenario db-exhaustion --remediate` runs the whole
loop (detect → investigate → propose → approve → execute → advance demo clock →
verify recovery → resolve) in seconds.

## 23. Distributed-system considerations

- **Consistency:** PostgreSQL is authoritative; all incident/remediation state
  changes are single-transaction. Events are at-least-once (consumer group +
  `XACK`); handlers are idempotent (fingerprint dedup, `run_id` guards).
- **Failure isolation:** LLM, Redis and the worker can each be down without
  losing incident data. The API only hard-depends on Postgres.
- **Scaling path:** stateless API replicas behind a load balancer; multiple
  worker consumers in the same group; Postgres read replicas for the telemetry
  read paths; partition/rollup telemetry tables by time; move embeddings to
  `pgvector`. Biggest bottleneck today is per-metric baseline recomputation on
  every anomaly scan — cache/incrementalize it.

## 24. Limitations

See [`docs/limitations.md`](docs/limitations.md). In brief: the remediation
"environment" is a simulated demo state machine, not real infrastructure; the
default embedding is a hash bag-of-words (retrieval is lexical, not deeply
semantic); telemetry is single-tenant / single-org in the data model; the
investigator's control loop is a fixed playbook rather than a model-driven tool
loop; no time-series partitioning yet; SSE only (no WebSocket); type coverage
(`mypy`) is partial and advisory in CI.

## 25. Future work

Model-driven tool-use loop with per-tool budgets; `pgvector` embeddings;
multi-environment/multi-org tenancy; TimescaleDB or native partitioning for
telemetry; richer alert-rule expressions; paging integration for the record-only escalations;
WebSocket transport; PII redaction in the log-search tool; replay-based eval
against real historical incidents.

---

## MES-style production support (simulated fab)

On top of incident management, Nirikshan has the layer a fab production-support
team uses. Full write-up: [`docs/production-support.md`](docs/production-support.md).

- **Problem management**: incidents with the same failure signature on the same
  tool (3 or more in 30 days) are linked to one Problem. An approved Problem
  becomes a **known error** with a workaround, and the workaround is matched to
  new incidents.
- **RCA template**: 5 Whys plus a 6M fishbone (machine, method, material, man,
  measurement, environment). A deterministic, grounded agent pre-fills it from the
  linked incidents and cites incident refs for every cause. An Incident Commander
  approves it under a two-person rule (the last editor cannot approve).
- **24x7 on-call** in 12 h shifts (primary/secondary), a **severity-based
  escalation policy** (SEV-1: primary +0, secondary +5, manager +15 min;
  record-only, no pager is wired), and a **factory escalation bridge** with
  owner, status, timed updates and one merged timeline.
- **KPIs** computed from stored timestamps: MTTA, MTTR, downtime minutes by
  line/tool, repeat-incident rate, ack-target breaches.

Measured on the **simulated** dataset (`nirikshan-demo seed-factory`, seed
20261222, 90-day window): 140 incidents, MTTA 19.0 min mean (11.2 median), MTTR
181.9 min mean, 11,969 production-down minutes (ETCH-01 worst at 3,542), repeat
rate 86.4 % (the generator uses only 7 failure signatures), ack-target breaches
30.0 %, and 14 problems opened by repeat detection. These describe the simulator,
not a real fab.

## Operations: diagnostics and runbooks

`ops/diagnose.sh` is a read-only first-line triage script for Linux hosts. It checks DNS resolution, TCP ports, HTTP status and latency, error lines in logs, disk and memory pressure, and unhealthy Docker containers, prints `PASS/WARN/FAIL` per check, and exits 0/1/2.

```bash
ops/diagnose.sh --dns api.example.com --tcp localhost:5432 --http http://localhost:8000/health --disk / --mem --docker
```

`ops/logstats.sh` summarises a log with plain Unix tools (awk, grep, sort, uniq): lines by level, errors per minute, and the most repeated error messages, with numbers, hex ids and UUIDs masked so near-identical errors group together. `--access` mode reads nginx/Apache combined access logs (status classes, top paths and client IPs, 5xx rate), and `-` reads stdin, e.g. `journalctl -u app | ops/logstats.sh -`.

Runbooks in `ops/runbooks/` cover service down / 5xx, high latency, disk full, and DNS/network issues. `ops/ESCALATION.md` defines severity levels and handover content; `ops/INCIDENT_TEMPLATE.md` is the post-incident report format. The script is tested against real local sockets, an HTTP server and log files in `tests/ops/`.

## Repository layout

```
nirikshan/
├── src/nirikshan/
│   ├── core/         config, logging, db, redis bus (+ circuit breaker), events, errors
│   ├── domain/       shared enums + the incident state-transition table
│   ├── models/       SQLAlchemy ORM (28 tables) + portable UTC datetime type
│   ├── schemas/      Pydantic request/response models
│   ├── catalog/      org→env→service topology, dependency graph + blast radius
│   ├── telemetry/    ingestion pipeline, query (log search / metric series / traces), aggregation, retention
│   ├── detection/    baselines, anomaly detection, alert-rule engine, alert→incident correlation
│   ├── incidents/    lifecycle engine, severity scoring, incident memory / RAG
│   ├── ai/           provider abstraction, mock reasoner/planner, tools, investigator, remediation agent, prompts, cost, evaluation
│   ├── remediation/  action registry (sandbox), policy engine, executor, verification, rollback
│   ├── security/     passwords, JWT, users, RBAC deps, audit, rate limiting
│   ├── api/          FastAPI app, routers, serializers, SSE
│   ├── workers/      event consumer loop + handlers + periodic maintenance
│   └── demo/         topology, deterministic telemetry generator, scenarios, remediation flow
├── apps/web/         Next.js dashboard (App Router, Tailwind) + Playwright e2e/
├── grpc_service/     real-time service-health gRPC server + client (proto, generated stubs)
├── sdk/python/       nirikshan-sdk: error-capture client (own package, tests, CI job)
├── migrations/       Alembic
├── evaluation/       AI evaluation harness runner
├── scripts/          load test
├── tests/            unit · integration · e2e · failure · ai_eval
├── docs/             architecture, ai-investigation, incident-lifecycle, remediation, security, api, testing, limitations
├── infrastructure/   container entrypoint
├── .github/workflows/ci.yml
├── Dockerfile · docker-compose.yml · alembic.ini · pyproject.toml · .env.example
```

## Git / attribution

Authored by **Harsh Raj** (<https://github.com/HxrshRaj>). This repository is not
auto-committed or pushed.
