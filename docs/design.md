# passplan: Architecture and Design

- Status: Draft for review
- Date: 2026-12-13
- Inputs: [CONOPS](conops.md) (rev. 5), SysML model in `model/` (use cases UC-01 to UC-14, requirements REQ-nnn, structure)
- Decisions: ADRs 0001 to 0007 in [docs/adr/](adr/)

> **Partly out of date (2026-12-19).** CONOPS rev. 7 and
> [behavior-decisions.md](behavior-decisions.md) changed the execution behavior
> and terminology: "pass" is now *contact execution*, "activity" is now *task*,
> templates are selected by contact type, procedure runs are started and
> cancelled by Kafka events (not HTTP), and contacts have prompts, holds and
> forced cancels. Sections 2 (topics and APIs), 4 (passplan internals) and 5
> (procedures and templates) still describe the earlier design. They will be
> revised after the behavior model and event catalog are done; until then, the
> CONOPS and the model take precedence.

This note describes how the demo is built: the applications, how they talk,
how simulated time works, passplan's internal design, the emulators, failure
handling, deployment and the build order. The logical structure (applications,
ports, items) is the `PassPlanStructure` package in `model/structure.sysml`.
This document describes the same system and adds the implementation choices.

---

## 1. Responsibilities and boundaries

Each application owns its own data. No databases are shared.

| Application | Owns | Does not do |
|---|---|---|
| **passplan** | Passes, activities, approvals, waiting SPC load references, execution modes, pause state, a cached copy of the catalog | Scheduling, commanding, telemetry decoding, procedure authoring |
| **passplan-ui** | Nothing (stateless backend-for-frontend) | Business logic; it only renders passplan's API |
| **procedure-manager** | Procedures (scripts and metadata) and pass templates | Running procedures |
| **mission-planning** (emulator) | Orbits, visibilities, contact schedule, template assignment, SPC loads, dynamic lists | Execution |
| **command-telemetry** (emulator) | Procedure runs, decoded spacecraft state | Deciding *when* to run procedures |
| **spacecraft** (emulator) | Vehicle state for *n* spacecraft, on-board SPC loads | Anything on the ground |
| **ground** (emulator) | Sites, antennas, link state | Scheduling (it follows the schedule) |
| **sim-clock** | Simulated time; scenario runner (scripted faults) | |

**Bounded context check.** passplan stays one service: building a pass and
executing it share the same aggregate (the pass and its activities) and the
same timing rules. If it grows, the natural split is a *pass builder* (schedule
→ passes) and a *pass executor* (passes → runs). The split is not needed for
this prototype.

---

## 2. Communication

### 2.1 Styles

- **Events (Kafka)** carry facts that several parties may care about:
  schedules, SPC loads, dynamic lists, catalog changes, spacecraft state,
  AOS/LOS, run status, pass status, the clock.
- **HTTP** is used for commands with a single owner and for queries:
  - starting a procedure run (command-telemetry);
  - reading the catalog (procedure-manager);
  - the operator API (passplan);
  - clock control and fault injection (demo).
- Every event uses a **CloudEvents 1.0** envelope (structured JSON mode):
  - `id`, `source`, `type`, `time` (simulated), `subject` (usually the SCID);
  - the `traceparent` extension for tracing (§8);
  - `data` holds the payload.
- Payload schemas live in the shared `contracts` package (ADR 0007).

### 2.2 Topics

Topic names carry **no producer or domain prefix**, so the demo uses the same
names as operations. The producer is identified by the CloudEvents `source`
attribute. Every topic is versioned (`.v1`). Keying by SCID keeps the events for
one spacecraft in order.

**Retention:** non-compacted topics keep **12 hours** by default (configurable).
Compacted topics keep the latest value per key.

| Topic | Producer | Consumers | Key | Retention |
|---|---|---|---|---|
| `contact-schedule.v1` | mission-planning | passplan, ground | SCID | compacted: the latest complete schedule for each spacecraft |
| `spc-load.v1` | mission-planning | passplan | SCID | compacted |
| `dynamic-list.v1` | mission-planning | passplan | SCID | compacted: the latest list for each spacecraft |
| `contact-request.v1` | passplan | mission-planning | SCID | 12 h |
| `procedure-catalog.v1` | procedure-manager | passplan, mission-planning, command-telemetry | procedure ID | compacted (full definitions) |
| `template-catalog.v1` | procedure-manager | passplan, mission-planning | template name | compacted (full definitions) |
| `procedure-run.v1` | command-telemetry | passplan | SCID | 12 h |
| `spacecraft-state.v1` | command-telemetry | passplan, mission-planning | SCID | compacted (latest state) |
| `spacecraft-mode.v1` | command-telemetry | passplan, mission-planning | SCID | 12 h (each mode change) |
| `contact-status.v1` | ground | passplan | SCID | 12 h |
| `pass.v1` | passplan | mission-planning (dynamic item completions), archive | SCID | 12 h |
| `operator-action.v1` | passplan | archive, other consumers | SCID (`global` for pause/resume) | 12 h |
| `alert.v1` | passplan | operators, other consumers | SCID | 12 h |
| `sim-clock.v1` | sim-clock | all | `clock` | compacted |

The emulated RF path is internal to the emulators and not part of passplan's
contract. Its topics also have 12 h retention:
- `uplink.v1`: command-telemetry → ground
- `space-uplink.v1`: ground → spacecraft
- `space-downlink.v1`: spacecraft → ground
- `downlink.v1`: ground → command-telemetry

The ground emulator forwards uplink traffic only while a contact is up, and
downlink traffic only while the contact is up *and* the transmitter is on.

Compacted topics let a restarting application rebuild its view: the latest
schedules, dynamic lists, catalog, spacecraft state and the clock.

#### Replans, retraction and retirement

- **Contact schedules and dynamic lists** are snapshots per spacecraft. A replan
  publishes a new snapshot, which replaces the old one; an empty snapshot means
  "nothing scheduled" or "nothing queued".
- **SPC loads** can be withdrawn after a replan. Mission Planning publishes an
  `spc-load.retracted` event, followed by a tombstone (null value) for the SCID,
  so compaction drops the load.
- **Procedures and templates** are retired with a `procedure.retired` or
  `template.retired` event, followed by a tombstone for the key.

#### Dynamic list ownership

The dynamic list is **per spacecraft and independent of contacts**:
- **Mission Planning owns its content.** It publishes the full ordered list (each
  item: item ID, procedure ID, arguments).
- **passplan owns execution.** It runs items in order in the dynamic window of
  the spacecraft's passes. When an item succeeds, passplan removes it locally,
  publishes the completion on `pass.v1`, and never starts that item ID again.
- **Mission Planning reads completions** from `pass.v1` and leaves completed items
  out of its next list.
- **In manual mode** passplan keeps the operator's edited list and does not apply
  Mission Planning's lists.

### 2.3 HTTP APIs (summary)

Each FastAPI app publishes its OpenAPI document. All routes are under `/v1`, and
errors use RFC 9457 `application/problem+json`.

| Service | Main routes |
|---|---|
| **passplan** | `GET /v1/passes?from&to&scid&state`, `GET /v1/passes/{id}`, `GET /v1/spacecraft`, `PUT /v1/spacecraft/{scid}/execution-mode`, `PUT /v1/spacecraft/{scid}/dynamic-list`, `POST /v1/spacecraft/{scid}/dynamic-list/{item_id}/start`, `POST /v1/approvals/{id}/grant`, `POST /v1/approvals/{id}/deny`, `POST /v1/control/pause`, `POST /v1/control/resume`, `GET /v1/stream` (server-sent events) |
| **command-telemetry** | `POST /v1/procedure-runs` (`procedure_id`, `args`, `scid`, header `Idempotency-Key`) → `202` with run ID; `GET /v1/procedure-runs/{id}`; `GET /v1/procedure-runs?idempotency_key=` |
| **procedure-manager** | `GET /v1/procedures`, `GET /v1/procedures/{id}`, `GET /v1/procedures/{id}/script`, `GET /v1/templates`, `GET /v1/templates/{name}` |
| **sim-clock** | `GET /v1/clock`, `PUT /v1/clock` (speed, paused) |
| **emulators** | `POST /v1/faults` (demo fault injection) |

Every service also exposes `/healthz`, `/readyz` and `/metrics`.

---

## 3. Simulated time (ADR 0005)

Time is never ticked over the network. sim-clock publishes an **anchor** to the
compacted `sim-clock.v1` topic: `sim_epoch`, `wall_anchor`, `speed` and
`paused`. Every service computes simulated time locally:

```
sim_now = sim_epoch + (wall_now - wall_anchor) * speed      (frozen while paused)
```

A shared `simclock` library provides `now()` and **timers in simulated time**.
A timer is converted to a wall-clock delay, and all timers are re-armed whenever
a new anchor arrives (speed change or pause). Event `time` fields, start rules
and AOS/LOS are all simulated UTC. The UI gets the anchor too, so its countdown
runs in the browser without polling.

sim-clock also runs the **scenario runner**: it reads the scenario file and
calls emulator fault APIs at the scripted simulated times. The scenario file is
mounted read-only into every container, and each one reads its own section.

---

## 4. passplan design

### 4.1 Internal structure (ports and adapters)

```
          ┌────────────────────────── adapters (in) ───────────────────────────┐
          │ Kafka consumers: schedule, spc-load, dynamic-list, catalog,        │
          │   spacecraft-state, contact-status, procedure-run, clock           │
          │ HTTP API + SSE (operators)                                          │
          └───────────────────────────────┬─────────────────────────────────────┘
                                          ▼
   ┌──────────────── application services ────────────────┐
   │ PassBuilder · DynamicListService · SpcLoadService     │
   │ ExecutionEngine · ApprovalService · ControlService    │
   └───────────────┬───────────────────────┬───────────────┘
                   ▼                       ▼
   ┌──────── domain (pure, no I/O) ────────┐   ┌──────── adapters (out) ─────────┐
   │ Pass, Activity, state machines        │   │ PostgreSQL repositories + outbox │
   │ start-rule resolution, pre-start      │   │ command-telemetry HTTP client    │
   │ checks, constraint evaluator,         │   │ Kafka producer (outbox relay)    │
   │ dynamic-list rules                    │   │ simclock                         │
   └───────────────────────────────────────┘   └──────────────────────────────────┘
```

The **domain** is pure Python with no I/O and receives time as an argument, so
it is unit-tested quickly and deterministically. Most requirements are verified
there.

### 4.2 Pass building (REQ-001 to REQ-008)

On each schedule version, `PassBuilder` diffs the contacts against existing
passes:
- new contacts become new passes;
- changed contacts are updated in place;
- removed contacts are cancelled, unless the pass is `Active`.

For each pass it expands the template into activities:
- `AOS + t` and `LOS − t` become absolute planned times;
- `after P` becomes a dependency edge;
- the dynamic window becomes `[AOS + a, LOS − b]`.

It runs the static checks (procedure exists, mode, rough fit) and stores
feasibility flags. Dynamic lists are not part of a pass: they belong to the
spacecraft (§2.2), and their items are picked at run time (§4.3). The same code runs on catalog changes (REQ-007) and mode
changes (REQ-046).

### 4.3 Execution engine (REQ-020 to REQ-041)

- **One executor per spacecraft** (an asyncio task) enforces sequential
  execution (REQ-032). Different spacecraft run concurrently.
- Each executor wakes on **the next due time**: the earliest of a template
  start rule, the dynamic window opening, the AOS tolerance or LOS. It also
  wakes on **any relevant event**: AOS/LOS, run finished, approval, mode change,
  pause/resume, list edit or execution-mode change.
- On each wake it picks at most one activity to start:
  1. a due template procedure (start rule fired, dependencies satisfied);
  2. otherwise, if the window is open, the execution mode is automated and no
     template procedure is due, the **head of the spacecraft's dynamic list**, if
     it fits the remaining window. If it doesn't fit, no more dynamic items run in
     this window (REQ-035);
  3. in manual mode, a dynamic item only after an operator `start` request.
- A dynamic item that succeeds is removed from the list and its completion is
  published (REQ-037). Items that fail stay in their position.
- Before every start it runs the **pre-start checks** (§4.4). Any failure means
  `Skipped` with a reason.
- **Pause** is a global flag checked before every start (REQ-040). On resume,
  overdue template activities are skipped; dynamic items just stay in the list (REQ-041).
- A start calls command-telemetry with `Idempotency-Key = activity ID` (REQ-030).
  The run is tracked from `procedure-run` events, with a timeout fallback query
  (REQ-031).
- **Pass state machine:** `Planned → Ready → Active → Completed | Partial | Failed | Missed`, or `Cancelled`.
- **Activity state machine:** `Pending → Waiting-approval → Running → Succeeded | Failed | Skipped`.
- Both state machines are modeled in SysML next (`behavior.sysml`) and become
  table-driven code with one test per transition.

### 4.4 Pre-start checks and constraint language

- **Mode:** the spacecraft's mode (latest `spacecraft-state`) must be in the
  procedure's `modes` (REQ-020).
- **Constraints** (REQ-021): a list of expressions, all of which must hold.
  - Each expression is `<telemetry-name> <op> <literal>`, where `op` is one of
    `== != < <= > >=` and a literal is a number, `true`/`false` or a quoted string.
  - They are parsed by a small grammar, never `eval`.
  - A value older than the staleness limit counts as false.
- **Time fit:** `now + expected_duration_s + margin` must be no later than LOS
  (template) or the window end (dynamic) (REQ-022).
- **Approval:** hazardous activities need a granted approval (REQ-023).

### 4.5 Persistence (ADR 0006)

passplan uses **PostgreSQL**, with schema migrations versioned by Alembic. The
main tables are:
- `contact`, `pass`, `activity` (with planned time, dependencies, status, reason, run ID);
- `approval`, `spc_load`;
- `dynamic_item` (per spacecraft: order, item ID, procedure, arguments, source, completed);
- `spacecraft` (mode, execution mode, latest state values used by constraints);
- `control` (pause flag);
- `catalog_procedure`, `catalog_template`;
- `outbox`, `inbox` (consumed event IDs, for de-duplication).

Every state change and its event go in **one transaction** with an `outbox` row.
A relay publishes outbox rows to Kafka and marks them sent (REQ-061). Consumers
record handled event IDs in `inbox`, so redelivery is harmless.

On startup passplan:
1. loads its state from PostgreSQL;
2. replays compacted topics (catalog, spacecraft state, clock) to refresh its caches;
3. reconciles `Running` activities with `GET /v1/procedure-runs?idempotency_key=` (REQ-062).

### 4.6 Scaling

passplan runs as a **single active instance**, because two instances would run
the same timers. On Kubernetes this means `replicas: 1` with a `Recreate`
strategy. Keying by SCID leaves room to shard by spacecraft later, with each
instance owning a set of Kafka partitions.

### 4.7 Operator API and UI

passplan serves the read models (upcoming, active, history) and a **server-sent
events** stream of changes (REQ-050 to REQ-053).

**passplan-ui** is a FastAPI app using Jinja2 templates, HTMX and SSE, acting
as a backend-for-frontend. The browser talks only to passplan-ui, which calls
passplan. Countdowns are computed in the browser from LOS and the clock anchor.

**Roles (demo level, REQ-054):** the user picks a role in the UI, and passplan-ui
sends `X-Demo-User` and `X-Demo-Role` headers. passplan trusts them only because
the Compose network is private. In production this would be OIDC at the edge,
with passplan checking token claims.

---

## 5. Procedures and templates

Procedures live in the procedure-manager catalog directory, one folder per
procedure:

```
procedures/tx-on/
  procedure.yaml     # id, version, description, args schema, constraints,
                     # expected_duration_s, hazardous, modes
  tx-on.py           # async def run(ctx, args): ...
templates/nominal.yaml   # procedures (id, args, start rule, blocking), dynamic window
```

A procedure script uses only the small `ctx` API that command-telemetry
provides:
- `await ctx.send("TX_ON", **params)`: sends a command and waits for its
  command verification in telemetry, or fails;
- `await ctx.wait_for("tx_on == true", timeout_s=10)`: waits for a telemetry
  condition;
- `ctx.log(...)`.

Because the script only ever sees `ctx` and `args`, it is spacecraft-agnostic:
command-telemetry binds `ctx` to the target SCID.

**Trust model (demo):** scripts are trusted code reviewed in git. command-telemetry
runs them in its own process as asyncio tasks. Production would need a sandbox,
such as a subprocess per run with resource limits.

---

## 6. Emulators

| Emulator | Design |
|---|---|
| **mission-planning** | Builds TLEs for *n* spacecraft from the scenario, and uses Skyfield (SGP4) to find rise/set times above each antenna's elevation mask (default 5°). It assigns antennas greedily (earliest AOS first, one spacecraft per antenna, turnaround gap), and picks a template from each spacecraft's last known mode (LEOP / Nominal / Contingency; blind-acquisition for ad-hoc contacts). It publishes one schedule per spacecraft, one SPC load per spacecraft (transmitter on/off at AOS/LOS), and one dynamic list per spacecraft drawn from a scenario-defined pool. It drops items that `pass.v1` reports completed. Contact requests trigger a rescheduled version |
| **command-telemetry** | `POST /v1/procedure-runs` loads the script (cached by version) and runs it as an asyncio task bound to the SCID. It publishes run status (started, step progress, succeeded or failed with the step). It decodes downlink telemetry into `spacecraft-state` |
| **spacecraft** | One state machine per vehicle: mode, battery (charge and discharge), storage, transmitter, the on-board SPC load and a command counter. It executes commands from a small command dictionary (`NOOP`, `TX_ON`, `TX_OFF`, `LOAD_SPC`, `SET_MODE`, `DUMP`, …), runs SPC timed actions, and emits SOH plus command verification (`cmd_seq`, `accepted`, `executed`) every few simulated seconds while transmitting |
| **ground** | Follows the latest contact schedule: emits AOS/LOS at the scheduled times (or not, or early, if a fault is injected) and gates the RF topics as in §2.2 |
| **sim-clock** | Publishes the clock anchor; `PUT /v1/clock` changes speed or pauses; runs the scenario runner |

The emulators deliberately trade fidelity for simplicity. They only need to
exercise passplan's behavior.

---

## 7. Failure modes

| Failure | Detection | Handling |
|---|---|---|
| command-telemetry unreachable on start | HTTP error or timeout (2 s connect, 5 s total) | Retry the same idempotency key with backoff while it still fits (REQ-022); otherwise `Failed` with the reason |
| Run outcome never reported | No terminal event by expected duration + timeout | Query the run; mark `Failed` if unresolved (REQ-031) |
| Duplicate or replayed events | Event ID already in `inbox` | Ignore |
| No AOS | AOS tolerance timer | Pass `Missed`; dynamic items stay in the list (OS-11) |
| Early LOS | LOS before the scheduled end | Pass closes `Partial`; the running activity stays tracked to its result |
| Unknown template / procedure | Lookup at build time | Pass or activity flagged invalid and an alert raised (REQ-004) |
| Stale telemetry | Value age > staleness limit | Constraint counts as false → `Skipped` (REQ-021) |
| passplan restart | Startup | Reload, replay, reconcile (REQ-062) |
| Kafka or PostgreSQL down | Readiness check | `/readyz` returns 503; clients reconnect with backoff. Degraded operations are otherwise out of scope (CONOPS §1.3) |

---

## 8. Observability

- **Logs:** structured JSON on stdout, carrying `trace_id`, `scid`, `pass_id`
  and `activity_id` where relevant.
- **Metrics:** Prometheus at `/metrics`.
  - RED metrics for HTTP;
  - plus domain metrics: passes by state, activities by result, start lateness,
    skips by reason, consumer lag.
- **Tracing:** OpenTelemetry. W3C `traceparent` goes in HTTP headers and in the
  CloudEvents `traceparent` extension, so a pass's trace follows a procedure run
  through command-telemetry.
- An optional Compose profile `observability` adds Prometheus, Grafana and
  Jaeger, so the default demo stays within the laptop budget.

---

## 9. Deployment

**Compose** (`deploy/compose/docker-compose.yml`):
- containers:
  - the eight applications;
  - `kafka` (official `apache/kafka` image, single KRaft node);
  - `postgres` (passplan's database only);
  - a one-shot `kafka-init` that creates the topics;
- every container has CPU and memory limits within the laptop budget (REQ-701);
- `depends_on` with health conditions sets the start order;
- one command brings everything up:
  ```
  docker compose up
  ```

**Images:** multi-stage builds on `python:3.13-slim`, pinned by digest. Each
runs as a non-root user with a read-only root filesystem (plus a tmpfs for
`/tmp`). Dependencies are installed from the lockfile with uv in the build stage.

**Kubernetes (passplan only):** Kustomize base plus `dev` and `prod` overlays,
covering the REQ-9xx platform requirements:
- Deployment (replicas 1, Recreate) with probes and securityContext;
- Service, ConfigMap, Secret reference, NetworkPolicy, ServiceAccount.

The emulators are Compose-only.

---

## 10. Repository layout and tooling (ADR 0004)

```
apps/
  passplan/            src/passplan/{domain,app,adapters,api}/, tests/, Dockerfile
  passplan-ui/
  procedure-manager/
  mission-planning/
  command-telemetry/
  spacecraft/
  ground/
  sim-clock/
libs/
  contracts/           CloudEvents envelope, event and API payload models, topic names
  simclock/            simulated time and timers
  service-kit/         logging, metrics, tracing, health, Kafka helpers
catalog/               procedures/ and templates/ served by procedure-manager
scenarios/             default.yaml, fault scenarios
deploy/compose/        docker-compose.yml
deploy/k8s/            passplan Kustomize base and overlays
model/  docs/  tools/sysml/
```

**Tooling:**
- one **uv workspace** with a single lockfile;
- Python 3.13;
- ruff (lint and format) and mypy (strict for `passplan`, `contracts`, `simclock`);
- pytest with pytest-asyncio, and Testcontainers for Kafka and PostgreSQL;
- main libraries: FastAPI, Pydantic v2, aiokafka, SQLAlchemy 2 (async) with asyncpg, Alembic, httpx, Skyfield, prometheus-client, OpenTelemetry.

The Makefile and `scripts/dev.ps1` gain `build`, `test`, `lint`, `run`,
`image`, `up`/`down` (Compose) and `deploy-local` (kind).

---

## 11. Testing and traceability

| Level | What | Where |
|---|---|---|
| Unit | Domain rules (start rules, checks, state machines, dynamic-list rules). Most REQ-0xx | `apps/*/tests/unit` |
| Integration | Repositories and outbox against PostgreSQL; consumers and producers against Kafka (Testcontainers) | `apps/*/tests/integration` |
| Contract | Event payloads against `contracts` JSON Schemas; HTTP against OpenAPI | `libs/contracts/tests`, per app |
| System | Scenario runs in Compose at high clock speed, checking pass results (OS-04 to OS-11) | `tests/system` |
| Smoke | passplan on kind: probes, `/metrics`, one API call | `tests/smoke` |

Tests carry the IDs they verify (pytest marker `@pytest.mark.req("REQ-022")`).
A script lists requirements with no test, and verification cases in the model
map to these tests.

---

## 12. Build order

Each step ends with something runnable and tested:

1. **Walking skeleton:** uv workspace, `contracts`, `simclock`, `service-kit`; passplan with health, metrics and Kafka + PostgreSQL connectivity; sim-clock; Compose with kafka, postgres, sim-clock and passplan.
2. **Catalog:** procedure-manager plus the first procedures and the Nominal template.
3. **Planning input:** mission-planning visibilities, schedule, SPC loads, dynamic lists.
4. **RF path and execution:** ground, spacecraft and command-telemetry with the procedure runner.
5. **passplan core:** pass building, sequential execution engine in automated mode, outbox.
6. **UI:** upcoming, active and history views with live updates.
7. **Remaining behavior:** manual mode, approvals, pause/resume, SPC handling and retraction, dynamic-list completion, failure handling.
8. **Demo hardening:** scenarios, fault injection, system tests, passplan Kubernetes manifests and smoke test on kind.

---

## 13. Open items

- **Verification cases:** REQ-0xx and REQ-7xx have no verification cases in the model yet. They are added as each increment lands.
- **Behavior model:** the pass and activity state machines (`behavior.sysml`) come before step 5.
- **Contracts:** event payload field lists are drafted in `contracts` during step 1, then reviewed.
- **Topics:** to be revisited in a dedicated session. Open points include the dynamic-list ownership handshake (§2.2), keys for operator actions, and whether `spacecraft-mode.v1` should be compacted.
