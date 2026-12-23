# passplan: Architecture and Design

- Status: approved for the build (2026-12-21). Sections marked *detailed before increment N*
  get their last details just before that increment starts.
- Inputs: [CONOPS](conops.md) (rev. 7), the SysML model in `model/`, the
  [behavior decisions](behavior-decisions.md) (BD-01 to BD-98) and the
  [event catalog](event-catalog.md)
- Decisions: ADRs 0001 to 0012 in [docs/adr/](adr/)

This note says how the demo is built: the applications, how they talk, simulated time, the
inside of passplan-executive and passplan-administrator, the emulators, the UI, failure
handling, deployment, and the order of the increments. **What** the system does is in the
model; where this note and the model disagree, the model wins and this note is corrected.

---

## 1. Responsibilities and boundaries

Each application owns its data. No database is shared.

| Application | Owns | Does not do |
|---|---|---|
| **passplan-executive** | Contact executions, their activities and tasks, holds, prompts, approvals, PassplanMode and DynamicListMode per spacecraft, the as-run history, forecasts. Copies of the catalog and the dynamic lists, read from passplan-administrator's events | Scheduling, running procedures, editing lists or content |
| **passplan-administrator** | Procedures and contact templates (read from `content/`, BD-50), and the dynamic list of every spacecraft (BD-51) | Running anything; deciding when activities run |
| **passplan-ui** | Nothing that can't be rebuilt; a Redis view of the events | Business rules. It shows events and passes the operator's requests on (BD-74) |
| **mission-planning** (emulator) | The contact schedule, from the scenario's visibility files; the activities it adds to the lists, such as the daily `spc-load`; load files | Execution; ordering or removing listed activities |
| **command-control** (emulator) | Task executions: it runs the Python procedures (BD-97); decoded spacecraft state | Deciding what runs and when |
| **spacecraft** (emulator) | Vehicle state of *n* spacecraft, the on-board load | Anything on the ground |
| **ground** (emulator) | Antennas and link state; AOS and LOS | Scheduling: it follows the schedule |
| **sim-clock** | Simulated time; the scenario runner (scripted faults) | |

**The contact executor runs inside passplan-executive** (BD-98). One executor per
spacecraft decides what starts and when, and grades each contact. The procedures run in
command-control.

**Bounded context.** passplan-executive stays one service, because building a contact
execution and running it share one aggregate and one set of timing rules. If it grows, the
split would be a *contact builder* (schedule → contact executions) and a *contact executor*
(contact executions → tasks).

---

## 2. Communication

### 2.1 Styles

- **Events (Kafka)** carry facts: schedules, lists, catalog changes, task requests and
  results, contact states, spacecraft state, AOS and LOS, the clock. The full list is the
  [event catalog](event-catalog.md).
- **HTTP** carries queries and the operator's requests (§2.3). Nothing that changes a
  contact or task goes over HTTP between applications: passplan-executive starts and cancels
  tasks with `passplan.task.execute` and `passplan.task.cancel`.
- **Envelope:** CloudEvents 1.0, structured JSON mode, as the Kafka message value:
  - `specversion` `1.0`; `id` a UUID; `source` the application name, such as
    `passplan-executive`; `type` from the catalog; `time` simulated (§2.4);
    `subject` the SCID when the event concerns one spacecraft; `datacontenttype`
    `application/json`;
  - extension `traceparent` (W3C), so a trace follows a task through command-control;
  - `data` holds the payload. Its models are in `libs/contracts`.
- The Kafka **key** is the SCID, except on reference topics (§2.2).

### 2.2 Topics

The topics, keys, producers and consumers are those in the
[event catalog §3](event-catalog.md#3-topic-allocation), with the decisions E-1 to E-19 applied.
Every topic has **3 partitions** in the demo, enough to show keyed ordering. The one-shot
`kafka-init` container creates them all, with their retention and compaction, before any
application starts. Applications never create topics.

**One producer per topic** (BD-103). passplan-executive's `activity.complete` is on
`passplan.activity.v1`; passplan-administrator's `activity.remove` has a topic of its own,
**`passplan-administrator.activity.v1`**: producer passplan-administrator, consumer
mission-planning, key SCID, 3 partitions, retention 7 days, like `passplan.activity.v1`.
mission-planning reads both; passplan-administrator reads only `passplan.activity.v1`. In
the model, both read passplan-executive's `ActivityOutcomeFeed` (`activity.complete` and
`contact.complete`) instead of all of `ContactExecutionFeed`.

The emulated RF path is internal to the emulators: `command-control.uplink.v1`,
`ground.space-uplink.v1`, `spacecraft.space-downlink.v1` and `ground.downlink.v1`, 12 h.
ground forwards uplink only while a link is up, and downlink only while it is up and the
transmitter is on.

**Replans** publish a new schedule snapshot for the spacecraft, which replaces the previous
one (BD-08); an empty snapshot means nothing is scheduled. **Procedures and templates** are
retired with `procedure.retire` or `template.retire`, followed by a tombstone.

**Consumer groups:** one per application, named after it. Where an application keeps its
state only in Redis, it saves each partition's offset in the same Redis transaction as the
state (ADR 0008, [redis-keys.md](redis-keys.md)) and starts from it. Where state is in
PostgreSQL, the handled event IDs go in an `inbox` table in the same transaction, and the
Kafka offset is committed after it. Either way an application never reads the history again
after a restart (REQ-705).

### 2.3 HTTP APIs

Each application serves its OpenAPI document at `/openapi.json`. Routes are under `/v1`.
Errors use RFC 9457 `application/problem+json`. Requests that change something accept an
`Idempotency-Key` header. Every application also serves `/healthz`, `/readyz`, `/metrics`
and `GET /v1/clock`.

| Application | Routes |
|---|---|
| **passplan-executive** (operator API) | `GET /v1/contacts?view=active\|upcoming\|history&scid=&from=&to=`; `GET /v1/contacts/{contact_id}` (activities, tasks, prompts, approvals); `GET /v1/spacecraft` (modes, pause, active `schedule_version`, uploaded load); `GET /v1/spacecraft/{scid}/forecast`; `POST /v1/contacts/{contact_id}/hold` and `/resume`; `POST /v1/contacts/{contact_id}/activities/{activity_id}/start` and `/cancel`; `POST /v1/prompts/{prompt_id}/respond` (`retry` or `cancel`); `POST /v1/approvals/{approval_id}/grant` and `/deny`; `POST /v1/selections/pause` and `/resume`; `PUT /v1/selections/dynamic-list-mode` |
| **passplan-administrator** | `GET /v1/procedures`, `GET /v1/procedures/{procedure_id}`, `GET /v1/procedures/{procedure_id}/script`; `GET /v1/templates`, `GET /v1/templates/{contact_type}`; `GET /v1/spacecraft/{scid}/dynamic-list`; `POST /v1/spacecraft/{scid}/dynamic-list/activities` (add, with optional position); `DELETE /v1/spacecraft/{scid}/dynamic-list/activities/{activity_id}`; `POST /v1/spacecraft/{scid}/dynamic-list/activities/{activity_id}/move` |
| **passplan-ui** | The HTML pages and their HTMX fragments (§7); `GET /events` (server-sent events to the browser) |
| **sim-clock** | `PUT /v1/clock` (`speed` 0 < s ≤ 30, `paused`); `POST /v1/scenario/start` |
| **command-control** | `GET /v1/executions/{execution_id}` (used when passplan-executive restarts, REQ-062); `POST /v1/faults` |
| **mission-planning**, **ground**, **spacecraft** | `POST /v1/faults` (on-demand fault injection, REQ-704) |

Operator requests carry `reason` (optional text) and, for a selection, `scids`. Each
accepted request is published as one `passplan.operator-action.record` per spacecraft
(REQ-063).

**Roles (demo level, REQ-054).** The operator picks a demo user and role in the UI, and
passplan-ui sends `X-Demo-User` and `X-Demo-Role` (`operator` or `ops-lead`). Only the Ops
Lead may grant or deny approvals and pause or resume; anything else is open to both. Other
roles get 403. passplan-executive trusts the headers only because the Compose network is
private; production would use OIDC at the edge and check token claims.

### 2.4 Field conventions

- **IDs are strings**, letters, digits, `-`, `_` and `.`, at most 64 characters, everywhere,
  SCIDs included (`"101"`). IDs a person reads come from the scenario or Mission Planning.
  A **contact ID** is `c-<16 lowercase hex>` (`^c-[0-9a-f]{16}$`, e.g. `c-3f9a0c71d24be856`):
  an identity assigned once by Mission Planning, not a position (REQ-065, BD-106, §6.9).
  A `contact_id` of another form fails validation like any other bad field. IDs passplan generates (task, execution, prompt, approval,
  activities an operator adds) are UUIDs.
- **Times** are RFC 3339 UTC with `Z` and milliseconds. They are **simulated** unless the
  field name starts with `wall_`.
- **Durations** are seconds, as numbers, in fields ending `_s`.
- **Enumerations** are lowercase with `-`: `pass`, `fail`, `cancelled`, `skipped`.
- **Optional fields** are left out rather than sent as `null`.
- **Event payloads** refuse unknown fields when they are built, and ignore them when they are
  read, so a producer can add an optional field without breaking a consumer.
- **HTTP request bodies** refuse unknown fields with 422, so a mistyped field in an operator's
  request is never silently dropped.

---

## 3. Simulated time (ADR 0005)

sim-clock publishes an **anchor** to the compacted `sim-clock.clock.v1` topic
(`sim-clock.clock.set.v1`): `sim_epoch`, `wall_anchor`, `speed`, `paused` and a
`clock_version` that goes up by one each time. Every application computes simulated time
locally:

```
sim_now = sim_epoch + (wall_now - wall_anchor) * speed      (frozen while paused)
```

- The `simclock` library gives `now()` and **timers in simulated time**. A timer becomes a
  wall-clock delay, and every timer is re-armed when a new anchor arrives. Nothing in the
  applications calls `datetime.now()` for simulated time; a lint rule enforces it.
- **Speed:** `PUT /v1/clock` accepts 0 < s ≤ 30 and refuses anything else with 422. Tests
  use 1x to 30x (BD-94, BD-99).
- **Pause:** the pause anchor carries the frozen time as `sim_epoch` and the moment of
  pausing as `wall_anchor`, so while paused every application shows exactly `sim_epoch`.
- **A change takes effect 250 ms (real, ± 50 ms) after it is made** (#17). For every anchor after the
  first, sim-clock sets `wall_anchor` to now + 250 ms and `sim_epoch` to the simulated time
  at that moment by the current anchor. Each application keeps the current anchor until
  `wall_anchor` and then switches, so all switch at the same instant although the event
  reaches them up to tens of milliseconds apart. Without this, an anchor arriving 80 ms late
  at 30x moves a timer by more than 2 s simulated. `PUT /v1/clock` returns the new anchor;
  `GET /v1/clock` shows the old speed until it takes effect. A `PUT` that asks for the speed and pause
  state already in the latest anchor changes nothing: it returns that anchor and publishes
  nothing.
- sim-clock keeps the anchor in Redis and publishes it again when it restarts, so time
  continues rather than jumping.
- `GET /v1/clock` on every application returns its own view: `sim_time`, `speed`,
  `paused`, `clock_version`. TC-50 compares them.
- **Until an application has an anchor it isn't ready** (`/readyz` 503).
- **Agreement** (TC-50) means between applications: any two agree within 50 ms (real) once
  request latency is allowed for. Comparing with the anchor itself also involves the host
  and Docker VM clocks, so a skew common to all applications is reported, not failed.
- **Timeouts that protect the software are real time;** timeouts that are part of the
  operations concept (the 30 s watchdog, the 10 s telemetry staleness limit, the 2 min
  contact offsets) are simulated, as the CONOPS defines them. Processing-latency limits
  (REQ-007, REQ-008, REQ-053, REQ-055) are real time.
- **Real-time headroom at 30x.** A simulated timeout of *t* s leaves *t* / 30 s of real time
  at the maximum speed, and every real delay on the path it guards (Kafka hops, CPU
  throttling, Redis and PostgreSQL writes) eats into it. The tightest is the telemetry
  staleness limit:
  - 10 s simulated is 333 ms real at 30x;
  - a frame comes every 2 s simulated, which is 67 ms real (§6.4);
  - so the path spacecraft → ground → command-control → passplan-executive has a budget of
    (10 s − 2 s) / 30 ≈ **265 ms real**, end to end, including any CFS throttling (§10.1).
  The 30 s watchdog and the 30 s command verification each leave 1 s real; command
  acknowledgements stay under 300 ms real (§6.4). A change to CPU limits, consumer polling
  or the outbox relay is checked against these budgets, for example with TC-62.
- The **scenario** (`content/scenarios/<name>.yaml`, chosen by `SCENARIO`) fixes the start
  time, the spacecraft, antennas, visibilities, the initial speed and the faults with their
  simulated times. sim-clock's scenario runner calls the emulators' fault APIs at those times.
  The default scenario starts at `2027-01-04T00:00:00.000Z`.

---

## 4. passplan-executive

### 4.1 Structure (ports and adapters)

[components.md](components.md) draws these components from `model/components.sysml`.

```
  adapters in:  Kafka consumers (schedule, procedures, templates, dynamic lists,
                command-control tasks, spacecraft state, ground signals, clock)
                operator HTTP API
                        │
  application:  ContactBuilder · ContactExecutor (one per spacecraft) · Watchdog
                Approvals · Forecaster · Operator commands
                        │
  domain (pure, no I/O, `now` passed in): contact execution, activity, task and
                task execution state machines; start rules; pre-start checks;
                constraint parser; dynamic-list selection; grading
                        │
  adapters out: PostgreSQL repositories + outbox · Kafka producer (outbox relay)
                Redis cache · simclock
```

The **state machines in `behavior.sysml`** (contact execution, template activity, dynamic
activity, task, task execution, PassplanMode, DynamicListMode, SpacecraftCommanding) become
table-driven code: one table per machine, one unit test per transition, refused transitions
included. Names of states and events are those of the model, and
[state-machines.md](state-machines.md) draws each one from it. The task execution machine
belongs to command-control, which runs it (§6.3); passplan-executive keeps a copy of each
execution's state, driven by command-control's events.

### 4.2 Building contact executions (REQ-001 to REQ-009)

[activities.md](activities.md) draws the decision flows of this section, §4.4 and grading
from `model/activities.sysml`.

On each `contact-schedule.update`, ContactBuilder compares the contacts with the existing
contact executions of that spacecraft (BD-08):
- a new contact becomes a `scheduled` contact execution, with its template's activities and
  their absolute times;
- a changed contact is updated in place;
- a contact left out is cancelled internally (`contact.cancel`, never published, BD-82),
  unless it is active, in which case it finishes as it started (REQ-003);
- a contact that overlaps the previous contact of the same spacecraft is rejected with
  `contact.reject` and an alert (BD-09: LOS₁ ≤ AOS₂ is accepted);
- a contact type with no template is rejected with an alert (REQ-004).

**A contact that comes back (BD-105).** A rejection or a cancellation is final for its
contact execution, not for the contact. The old execution is **replaced**: its row is
deleted and a new `scheduled` one is created with a new `contact_execution_id`, its
activities built from the template. Nothing is published for the replacement; the events
already published (`contact.reject`, alerts) and the logs are the record of the old one
(REQ-060), and history lists complete contacts only (REQ-052). It is replaced when:
- a newer schedule has the contact again after it was cancelled (left out earlier);
- a newer schedule changes a rejected contact (AOS, LOS, antenna or type); the new one is
  then checked for overlaps like any other;
- a template arrives for a contact rejected as `template-missing` (REQ-007);
- **the overlap is gone** (`RecheckOverlapRejection`, REQ-009): after every schedule update
  (with the contacts it left out already cancelled) and every catalog change that rebuilds
  contacts, before the overlap check, each contact rejected for an overlap whose contact is
  still in the latest schedule is replaced if no `scheduled`, `active` or `complete` contact
  of its spacecraft overlaps it (other rejected contacts don't count) and its
  `contact.start` is still ahead. An accepted contact is never rejected to make room for
  one coming back; two restored contacts that overlap each other leave the later one
  rejected again (a new `contact.reject`).

Only contacts whose `contact.start` is still ahead are replaced for an overlap; a rejected
contact whose start has passed stays rejected.

A catalog change (template or procedure) rebuilds the upcoming, not active, contact
executions that use it within 5 s (real, REQ-007). 1,000 contacts must build within 5 s
(real, REQ-008).

### 4.3 Executing contacts (REQ-020 to REQ-047)

- **One executor per spacecraft,** an asyncio task. It wakes at the next due time (a start
  rule, `contact.start`, the dynamic window, a bound, `contact.stop`) and on every event
  that concerns its spacecraft.
- `contact.start` is published at AOS − 2 min and `contact.stop` at LOS + 2 min (BD-11).
  Times follow the schedule; ground AOS and LOS are informational (BD-30).
- **One task at a time per contact** (REQ-032); contacts of one spacecraft on different
  antennas may overlap in their setup and teardown (BD-15), but only one contact commands the
  spacecraft (REQ-028).
- Before every start, the **pre-start checks** run (§4.4). A failed check cancels a template
  activity, or leaves a dynamic one on the list, with the reason (REQ-024).
- A start publishes `passplan.task.execute` with a new `execution_id`, which command-control
  uses as its idempotency key (REQ-030). A retry is a new execution of the same task
  (BD-56). A paused spacecraft starts no new execution, a retry included: a retry answer is
  refused with 409 `paused`, and a retry accepted before the pause completes the task as
  cancelled when the old execution finishes (REQ-040, D-36). A hold doesn't stop a retry.
- **Bounds:** a running task is sent `task.cancel` at its bound (LOS for spacecraft tasks,
  the end of the dynamic window for dynamic ones, `contact.stop` for ground tasks, BD-18),
  and completes as cancelled once command-control confirms (REQ-039).
- **Watchdog:** 30 s simulated without `task.begin`, progress or a cancel confirmation
  publishes `task.stall`; progress publishes `task.recover` (BD-43, REQ-031).
- **Grading** at `contact.stop` publishes `contact.complete` with every template activity's
  result (BD-71, REQ-047).

### 4.4 Pre-start checks

- **Scope** (REQ-026): a spacecraft task starts only between AOS and LOS, a ground task only
  between `contact.start` and `contact.stop`.
- **Constraints** (REQ-021): every expression must hold. An expression is
  `<telemetry-name> <op> <literal>`, `op` one of `== != < <= > >=`, a literal a number,
  `true`/`false` or a quoted string. They are parsed by a small grammar, never `eval`. A
  value older than 10 s (simulated) counts as false.
- **Time fit** (REQ-022): `now + expected_duration_s` must be no later than the task's bound.
- **Approval** (REQ-023): a hazardous activity needs an approval granted for the contact it
  would run in (BD-101, §4.5).
- **Expired load** (REQ-027): an `spc-load` whose day has ended is never started; during its day a late load is allowed (BD-54).

### 4.5 Approvals and alerts

- **Approvals** are per contact (REQ-023, BD-101). For a hazardous activity,
  passplan-executive publishes one `approval.request` per activity and contact, 15 min
  (simulated, the approval lead time) before that contact's `contact.start`, or at once if
  the contact execution is built later. Without a grant by the deadline the alert
  `approval-missing` is raised. A grant or deny after the deadline, or a second decision, is
  refused (409 `approval-closed`). An operator start of a hazardous activity without a valid grant for
  the current contact, whether none came or it was denied, is refused with 409 `approval-missing`.
  - **Template activity:** the deadline is the activity's earliest start. Without a grant by
    then, the activity is cancelled with reason `approval-missing`; a deny cancels it at once
    with `approval-denied`. The deadline is absolute (lead decision D-27): both cancel the
    activity even while its contact is held or its spacecraft paused, unlike the other
    pre-start checks, which wait for the hold or pause to end (model:
    `TemplateActivityStates`, transitions `approvalMissing` and `approvalDenied`).
  - **Dynamic activity:** a request goes for each contact of the spacecraft, at that
    contact's request time, for every hazardous activity on the list then (valid and not
    expired). An activity listed later is not requested for that contact; it waits for the
    next one. The deadline is the contact's `contact.start` (D-26). Without a grant by then,
    or after a deny, the activity stays on the list and is neither selected nor started by
    an operator in that contact (guard `approved` of `DynamicActivityStates`); a deny raises
    no alert, its `operator-action.record` is the record. A grant covers that contact only
    and lapses at its `contact.stop` if the activity didn't run there; the next contact
    gets a new request. A retry of the same task needs no new approval (BD-85).
- **Alerts** (`passplan.alert.raise`) have a code from this list, a severity (`info`,
  `warning`, `critical`) and the IDs concerned:

| Code | Severity | When |
|---|---|---|
| `contact-rejected` | warning | A contact overlaps the previous one (REQ-009) |
| `template-missing` | warning | A contact's type has no template (REQ-004) |
| `activity-invalid` | warning | A listed or template activity names a procedure that doesn't exist or was retired (REQ-005, REQ-007) |
| `load-at-risk` | critical | An `spc-load` is listed and no contact is left before its day (REQ-012); a contact request is sent too (REQ-045). Or an uploaded load isn't active (REQ-011, BD-107, below); no contact request then |
| `contact-held-up` | warning | A contact's spacecraft tasks wait for an earlier contact's task to confirm its cancel (BD-90, REQ-028) |
| `approval-missing` | warning | A hazardous activity reached its deadline without a grant |

**SPC loads: uploaded and active (REQ-011, BD-107).** Two separate facts per spacecraft:
- **Uploaded:** when an `spc-load` task passes, passplan-executive records the load as
  uploaded: its `schedule_version` and `load_date` (the task's arguments), `activity_id`
  and `uploaded_at` (the simulated time of the passing `task.finish`). A failed or
  cancelled load changes nothing. A later upload replaces the record.
- **Active:** the `schedule_version` in the spacecraft's latest state report (BD-36), as
  before. passplan-executive never sets it.
- **Not active:** the first state report with `sampled_at` more than **2 s** (one telemetry
  frame) after `uploaded_at` whose `schedule_version` is lower than the uploaded one raises
  `load-at-risk` (critical), refs `activity_id`, `schedule_version` (uploaded) and
  `reported_schedule_version`, message `load <v> uploaded but spacecraft reports <w>`. Once
  per uploaded load: the alert is not raised again for that load, even if the version
  later recovers and drops again. A higher reported version is not an alert. Reports arrive
  only while the transmitter is on, so the check runs when they do; no report is no alert.
- **Grading is unchanged.** The task passed, so the contact grades as before; the alert is
  the record that the spacecraft didn't take the load. In v1 the procedure's own
  `wait_for` (§6.2) means a pass already saw the new version, so the alert shows a load the
  spacecraft lost afterwards (a reset, or `set-telemetry` in TC-66).
- `GET /v1/spacecraft` adds `uploaded_load` {schedule_version, load_date, activity_id,
  uploaded_at} (absent before the first upload) next to the active `schedule_version` and
  Mission Planning's `contact_schedule_version`.

### 4.6 Persistence (ADR 0006)

PostgreSQL database `passplan_executive`, migrations with Alembic. Each state change and its
events are written in **one transaction** with `outbox` rows; a relay publishes them and
marks them sent (REQ-061). Handled event IDs go in `inbox`, so a repeated event changes
nothing (TC-48). Main tables: contact execution, activity, task, task execution, prompt,
approval, spacecraft (modes, pause, commanding, uploaded load), dynamic list copies, outbox,
inbox. Procedures and templates are not stored: passplan-executive reads their compacted
topics from the start on every start-up. Telemetry is kept in Redis and memory, not here,
and may feed start decisions (constraints). These are REQ-705's two exceptions (BD-108,
ADR 0008).

On startup passplan-executive loads its state from PostgreSQL and Redis, continues each
topic from its saved position (REQ-705), applies contact times that passed while it was down,
and asks command-control about running executions with `GET /v1/executions/{id}` (REQ-062).

**Tables** (increment 4; the builder may add columns and indexes, and prompts and approvals
get their tables in increment 6). Times are `timestamptz` in simulated time; documents are
`jsonb`; IDs are text.

| Table | Key | Main columns |
|---|---|---|
| `contact_execution` | `contact_execution_id` (UUID); unique (`scid`, `contact_id`) | scid, contact_id, schedule_version, contact_type, antenna, aos, los, start_at (AOS − 2 min), stop_at (LOS + 2 min), state (model names), result, reason, held |
| `activity` | `activity_id` | contact_execution_id, kind (`template`/`dynamic`), procedure_id, arguments, position, earliest_start, expected_duration_s, bound, constraints, hazardous, state, result, reason |
| `task` | `task_id` | activity_id, scid, state, current_execution_id, result, failed_step, reason |
| `task_execution` | `execution_id` | task_id, state, step, step_count, result, message, last_progress_at (real and simulated), started_at, finished_at |
| `spacecraft` | `scid` | passplan_mode, dynamic_list_mode, paused, commanding, commanding_execution_id, schedule_version (Mission Planning's), uploaded_load (`jsonb`: schedule_version, load_date, activity_id, uploaded_at, not_active_alerted; increment 8, BD-107) |
| `dynamic_list` | `scid` | version, activities (ordered) |
| `outbox` | `id` (bigserial) | event_id, topic, key, type, data, created_at, sent_at |
| `inbox` | `event_id` | topic, handled_at |

The outbox relay publishes unsent rows in `id` order and marks them sent. Without a pending
row it waits at most 20 ms real, like the consumers (§6.6). Redis keys follow
[redis-keys.md §3](redis-keys.md); PostgreSQL stays the source of truth.

### 4.8 What increment 4 covers

- **In:** §4.2 in full; §4.3 except the watchdog and prompts; §4.4 scope, constraints and
  time fit; alerts `contact-rejected`, `template-missing` and `activity-invalid`; outbox,
  inbox and the Redis cache; startup that reloads state and reconciles with
  `GET /v1/executions/{id}`; the read routes `GET /v1/contacts`, `GET /v1/contacts/{id}` and
  `GET /v1/spacecraft`; `passplan.activity.complete`.
- **Increment 5** (TC-41 needs them): forecasts (REQ-055, REQ-056, `GET
  /v1/spacecraft/{scid}/forecast`, `passplan.forecast.update`); publishing
  `passplan.task.prompt` for a `command-control.task.prompt`; the watchdog (`task.stall`,
  `task.recover`).
- **Increment 6:** prompt responses and retry, hold, manual mode, pause, approvals, roles,
  `spc-load` checks, contact requests, operator-action records and every operator
  `POST`/`PUT` route. Until increment 5 a `command-control.task.prompt` is logged and the
  task waits for its bound.
- **Settled with the verifier (phase 1):**
  - `GET /v1/contacts?view=&scid=&from=&to=` returns `{"contacts": [...]}`; each item has
    `scid`, `contact_id`, `contact_execution_id`, `contact_type`, `antenna`, `aos`, `los`,
    `start_at`, `stop_at`, `state` (the model's state names, `rejected` and
    `cancelled` included), `result`, `reason`. `GET /v1/contacts/{contact_id}` adds `dynamic_window`
    `{start, end}`, `activities` (`activity_id`, `kind`, `procedure_id`, `arguments`,
    `earliest_start`, `expected_duration_s`, `state`, `result`, `reason`) and `tasks`.
    `upcoming` is every `scheduled` contact, `from`/`to` filter on AOS.
  - Schedules for any valid SCID are accepted; a new spacecraft starts in the automated
    modes.
  - A contact left out of a new schedule stays readable with state `cancelled`, `reason`
    `schedule-replaced` and `cancelled_at`; it leaves `upcoming` (REQ-060's time, actor and
    reason, without an event, BD-82).
  - Time fit uses REQ-022's margin of 5 s: `now + expected_duration_s + 5 s ≤ bound`.
  - LOS-phase template activities start no earlier than the end of the dynamic window.
  - Of two overlapping contacts the later AOS is rejected (BD-09).
  - Telemetry age is measured from the report's `sampled_at`.
  - The outbox hold is not saved: a restarted passplan-executive publishes its pending rows.
  - `tx-on` has no constraint (no telemetry is fresh before the transmitter is on);
    `health-check` carries `battery_soc >= 20` instead.
- **Settled with the builder:** procedures and templates are not stored in PostgreSQL;
  passplan-executive reads their compacted topics from the start on every start-up and is
  ready once it has caught up (no `procedure` or `template` table; REQ-705's first
  exception, BD-108).
  The latest event for a procedure or template wins, even with a lower `version`, so that
  reverting a content file takes effect (BD-111, D-31).
  Telemetry is kept in Redis and memory, not PostgreSQL. A missing value counts as false.
  It feeds the constraint check: REQ-705's second exception (BD-108).
  Until increment 6 a hazardous activity is refused with `approval-missing`. A rejected or
  cancelled contact that comes back in a later schedule gets a new contact execution. A
  contact passes when every template activity and every task passed and at least one task
  ran (or the template is empty). Contact times that passed while passplan-executive was down
  are applied at the first evaluation. Without `view`, `GET /v1/contacts` lists every contact;
  `history` lists complete ones, newest first.
- **Fault hook for TC-45:** `POST /v1/faults` with `{"kind": "hold-outbox"}` stops the outbox
  relay from publishing (rows still commit), and `{"kind": "release-outbox"}` starts it again;
  422 for another kind. The route exists only when `FAULTS_ENABLED=true`, which the Compose
  demo sets. The test holds the outbox, makes a change, kills the container, starts it, and
  checks each event is published exactly once.
- The stand-in for passplan-executive in the acceptance tests is removed; the Nominal contact
  is run by passplan-executive (TC-11).

### 4.9 Operator requests (increment 6)

- Every operator `POST`/`PUT` of §2.3 answers **200** with the resulting state of what it
  changed (the contact, task, prompt, approval or the spacecraft list), **403** problem for a
  role that may not do it (REQ-054), **404** for an unknown ID, and **409** problem when the
  request is refused by a rule, with `detail` giving the reason code (for example
  `held`, `does-not-fit`, `constraint-false`, `approval-missing`, `approval-closed`, `cancel-pending`,
  `not-running`, `another-contact-commanding`, `expired-load`). Codes are listed in
  `docs/logging.md`. A refused request changes nothing.
- Each accepted request publishes one `passplan.operator-action.record` per spacecraft
  (REQ-063); a refused one is logged only.
- An `Idempotency-Key` makes a repeated request return the first answer.

- **Settled with the verifier (increment 6, phase 1):** request bodies, read shapes, reason
  codes, record fields, fault semantics and UI names are those in
  `tests/acceptance/support/operator.py`, `support/faults.py` and `support/ui.py`
  (`ASSUMED`). In short: respond `{"response": "retry"|"cancel", "reason"?}`; mode
  `{"scids", "mode": "manual"|"automated", "reason"?}`; pause and resume `{"scids",
  "reason"?}`; others `{"reason"?}`. A 409's `detail` starts with its code. Records carry
  `scid`, `action`, `actor` (`X-Demo-User`), `reason`, and `selection_id` for a selection.
  An operator start is evaluated by the pre-start checks in any mode (held or not, manual
  or automated; the model's `operatorStart` guards, D-35); `expired-load` wins
  over `held`, and `another-contact-commanding` over the rest. A dynamic activity started by
  an operator must still be inside the dynamic window. `contact-held-up` may come at once.
  `contact.request` is sent once per at-risk load, `window_start` about the request time and
  `window_end` the load's day start. An expired load is left out of the forecast entirely.
  `approval.request` goes at `contact.start` − 15 min with `deadline` the earliest start
  for a template activity, and the contact's `contact.start` for a dynamic one (per
  contact, BD-101, §4.5).
  `contact.complete` lists activities cancelled during a hold, and a skipped contact's, as
  `cancelled` (reason `paused` for skipped). `task.complete.executions` is a count. Several
  pending faults may apply to one execution; `fail-step` doesn't perform the step;
  `ignore-cancel` lets the script run to its natural end and report its real result; a
  `prompt` fault applies to the next execution only.

### 4.7 Scaling

One active instance, because two would run the same timers. On Kubernetes: `replicas: 1`,
strategy `Recreate`. Keying by SCID leaves room to shard by spacecraft later.

---

## 5. passplan-administrator

### 5.1 Content files (ADR 0010, REQ-101)

Procedures and templates are files under `content/`, mounted read-only. They are YAML on disk
and JSON in events and the API.

```yaml
# content/procedures/<procedure_id>/procedure.yaml, next to <procedure_id>.py
procedure_id: tx-on            # must equal the folder name
version: 1                     # bumped by the author
description: Turn on the transmitter
scope: spacecraft              # spacecraft | ground (BD-14)
arguments: []                  # argument names only in v1 (BD-32)
constraints: ["battery_soc >= 20"]   # grammar in §4.4
expected_duration_s: 20
hazardous: false
```

```yaml
# content/templates/<contact_type>.yaml
contact_type: nominal          # must equal the file name; lowercase with '-'
version: 1
description: Nominal contact
activities:                    # in order (BD-27)
  - activity_id: gep-check     # unique in the template; the activity's ID in every contact
    procedure_id: gep-check
    arguments: {}
    earliest_start: {ref: aos, offset_s: -30}   # ref aos or los; also sets the phase (BD-48)
dynamic_window:
  start: {ref: aos, offset_s: 60}
  end:   {ref: los, offset_s: -60}
```

- The script is `async def run(ctx, args)`; its API belongs to command-control (§6.2). The
  administrator only stores and serves it.
- Every **2 s (real)** the folders are read again. A **revision** (SHA-256 of the YAML and,
  for a procedure, the script) tells whether an item changed. A new or changed item publishes
  `procedure.update` or `template.update`; a removed one publishes `procedure.retire` or
  `template.retire` and then a tombstone (null value) for its key.
- On startup, the administrator compares the files with the revisions it last published
  (table `catalog_item`) and publishes only the differences.
- **An invalid file** (bad YAML, a missing field, an ID that doesn't match its folder or file
  name) is logged as `warn` with action `content-rejected` and treated as absent: a valid
  earlier revision is retired. A template that names an unknown procedure is still
  published; passplan-executive marks that activity invalid (REQ-005, REQ-007).

### 5.2 Events (payload `data`)

| Event | Key | Fields |
|---|---|---|
| `passplan.procedure.update.v1` | procedure_id | procedure_id, version, revision, description, scope, arguments[], constraints[], expected_duration_s, hazardous |
| `passplan.procedure.retire.v1` | procedure_id | procedure_id, version, revision |
| `passplan.template.update.v1` | contact_type | contact_type, version, revision, description, activities[activity_id, procedure_id, arguments{}, earliest_start{ref, offset_s}], dynamic_window{start{ref, offset_s}, end{ref, offset_s}} |
| `passplan.template.retire.v1` | contact_type | contact_type, version, revision |
| `passplan.dynamic-list.update.v1` | SCID | scid, list_version, activities[activity_id, procedure_id, arguments{}, added_at, source (`mission-planning` or `operator`)] in priority order, change{kind (`add`, `remove`, `move`, `complete`), activity_id}, changed_by, reason |
| `passplan-administrator.activity.remove.v1` (on `passplan-administrator.activity.v1`, BD-103) | SCID | scid, activity_id, procedure_id, actor, reason |

Argument values are strings, numbers or booleans. `list_version` goes up by one with every
change to that spacecraft's list. The envelope's `time` is the simulated time of the change.

### 5.3 Dynamic lists (REQ-102 to REQ-105)

- **Mission Planning** adds with `mission-planning.activity.add`: at the end of the list,
  `added_at` = the event's `time`, source `mission-planning`. An activity ID that is listed,
  completed or removed is ignored, so each ID is added once (BD-53).
- **Operators** edit over HTTP (§2.3), with `X-Demo-User` and `X-Demo-Role` (`operator` or
  `ops-lead`; anything else 403):
  - **add**: `{procedure_id, arguments, position?, reason?}` → 201 with the new
    `activity_id` (UUID). `position` is 0-based, default the end. An unknown or retired
    procedure is refused with 422;
  - **remove**: `DELETE …/activities/{activity_id}?reason=` → 204, and `activity.remove`;
  - **move**: `{position, reason?}` → 200.
  - An activity that isn't listed gives 404.
- **`passplan.activity.complete`** marks the activity completed and drops it (REQ-104), with
  `changed_by` `passplan-executive`. If it was already removed, only the record changes.
- **Every change** is one transaction: it locks the spacecraft's list row, applies the
  change to the list as it is, records the edit, bumps `list_version` and writes the
  `dynamic-list.update` (and `activity.remove`) to the outbox. A relay publishes the outbox.
- `GET …/dynamic-list` returns the same body as the latest `dynamic-list.update`. A
  spacecraft with no list yet returns an empty list with `list_version` 0.
- DynamicListMode doesn't affect any of this (REQ-102, REQ-103).

### 5.4 Tables (database `passplan_administrator`, Alembic)

| Table | Columns |
|---|---|
| `dynamic_list` | scid (PK), list_version |
| `dynamic_activity` | activity_id (PK), scid, procedure_id, arguments (jsonb), source, added_at, added_by, position (null unless listed), state (`listed`, `completed`, `removed`), closed_at, closed_by, reason |
| `list_edit` | edit_id (PK), scid, kind, activity_id, actor, sim_time, reason, list_version |
| `catalog_item` | kind (`procedure`, `template`), key, version, revision, retired, published_at; PK (kind, key) |
| `outbox`, `inbox` | as in increment 1 |

### 5.5 Details settled during increment 2

- **IDs:** `procedure_id` and `contact_type` follow §2.4 and are lowercase letters, digits and
  `-`, starting with a letter. Acceptance tests name their temporary items `zz-test-…`.
- **`revision`:** lowercase hex SHA-256 (64 characters) of the YAML bytes followed, for a
  procedure, by the script bytes. A retire carries the version and revision last published.
- **Not found:** an unknown or retired procedure or template (and its script) gives 404
  problem+json. GETs need no role headers; edits need both `X-Demo-User` (non-empty) and
  `X-Demo-Role`, otherwise 403.
- **Any valid SCID** has a list; the administrator doesn't check SCIDs against the scenario.
- **Positions:** `position` beyond the end of the list means the end; a negative one is 422.
- **Arguments** are not checked against the procedure's argument names (BD-32).
- **`Idempotency-Key`** on an add: a repeated key returns the first response (same
  `activity_id`) and changes nothing. Keys are kept 24 h (simulated).
- **Latency:** a list change is published within 2 s (real) of the edit or of the event that
  caused it. Tests allow 5 s.
- `changed_by` is the operator's `X-Demo-User`, `mission-planning` or `passplan-executive`.

---

## 6. Emulators

They trade fidelity for simplicity: they only need to exercise passplan.

| Emulator | Design |
|---|---|
| **mission-planning** | §6.1 |
| **command-control** | Runs the Python procedures (BD-97, ADR 0012) and decodes telemetry: §6.3 |
| **spacecraft** | One small state machine per vehicle; executes commands and sends telemetry while transmitting: §6.4 |
| **ground** | Follows the latest schedule: AOS and LOS, and gates the RF topics: §6.5 |
| **sim-clock** | Publishes the anchor; `PUT /v1/clock`; runs the scenario |

**Faults** (REQ-704), from the scenario or `POST /v1/faults`: a procedure fails at step *k*,
prompts, stalls for *t* seconds, overruns by *t* seconds or never confirms a cancel
(command-control); the link never comes up, drops early or comes up late (ground); a command
is rejected (spacecraft).

### 6.1 Scenario and mission-planning

```yaml
# content/scenarios/<name>.yaml (REQ-703)
scenario: default
clock: {start_time: "2027-01-04T00:00:00.000Z", speed: 10, paused: false}
spacecraft:                    # SCIDs "101" to "112", two planes
  - {scid: "101", dynamic_list_mode: automated, passplan_mode: operating}
sites:
  - {site: svalbard,  antennas: [SVB-1, SVB-2, SVB-3]}
  - {site: fairbanks, antennas: [FBK-1, FBK-2, FBK-3]}
visibilities: default/visibilities.csv   # relative to this file
planning:
  daily_at: "12:00:00"         # when the next day's schedule and loads are made
  turnaround_s: 240            # BD-91: LOS + 2 min to next AOS − 2 min on one antenna
  contact_type: nominal        # unless the visibility row names one
activities: []                 # extra activities Mission Planning adds: {at, scid, procedure_id, arguments}
faults: []                     # increment 7
```

- **Visibilities** stand in for Flight Dynamics (BD-33): a CSV `scid,site,aos,los[,contact_type]`
  in simulated UTC. The default file covers three days for 12 spacecraft over both sites. It
  is made once by `tools/scenario/make_visibilities.py` from a fixed seed (synthetic polar
  orbits, about 95 min period, Svalbard on most orbits, Fairbanks on some), and committed.
- **Scheduling** is deterministic. Visibilities are taken in order of AOS (then SCID). Each
  gets the first antenna at its site that is free with the turnaround time; a visibility
  that would overlap the same spacecraft's previous contact (LOS₁ > AOS₂) or finds no antenna
  is left out. **Contact IDs** (REQ-065, BD-106, increment 8) are `c-` and the first 16
  hexadecimal characters of SHA-256 over `<scenario>|<scid>|<site>|<visibility AOS>` (UTF-8,
  AOS in the §2.4 time format), worked out once when the scenario is planned and the same in
  every later version. They don't depend on any other contact, so leaving one out or adding
  one changes no other ID. Two visibilities giving the same ID in one scenario stop
  mission-planning at start-up with a scenario error. (Up to increment 7 they were
  `C-<scid>-<nnnn>`, numbered per spacecraft by AOS.)
- **Daily cycle (BD-36):** at the scenario start, Mission Planning publishes for each
  spacecraft a schedule from the start to the end of that day. Every day at `daily_at` it
  publishes a schedule from then to the end of the next day, writes the next day's load file
  and adds the `spc-load` activity. A schedule is a snapshot: it lists every contact whose LOS is
  after the horizon start and whose AOS is before its end, so a contact in progress is
  included (BD-08). After a restart Mission Planning doesn't publish again what it already
  published for the current cycle.
- **Timing:** the first schedules follow the scenario start within 60 s (simulated), and a
  daily cycle's schedules and `spc-load` additions follow `daily_at` within 20 s (simulated). `schedule_version` counts per spacecraft from 1.
- **`mission-planning.contact-schedule.update.v1`** (key SCID): scid, schedule_version,
  horizon{start, end}, contacts[contact_id, antenna, aos, los, contact_type].
- **Load files** (BD-37): `data/loads/<scid>/<yyyy-mm-dd>.json`, holding scid, load_date,
  schedule_version and `contacts[contact_id, antenna, aos, los]`, the contacts with AOS on that
  day (transmitter on at AOS, off at LOS). The folder
  is mounted at `/data/loads` in both containers, so the path is absolute and the same.
- **`mission-planning.activity.add.v1`** (key SCID): scid, activity_id, procedure_id,
  arguments{}. The daily load is `activity_id` `spc-load-<scid>-<yyyy-mm-dd>`, procedure
  `spc-load`, arguments `{loadfile, load_date, schedule_version}`. Extra activities from the
  scenario get `act-<scid>-<nnnn>`.
- Mission Planning keeps the IDs it issued in Redis and reads `passplan.activity.v1` and
  `passplan-administrator.activity.v1` (BD-103); an
  `activity.complete` or `activity.remove` for an ID it didn't issue is ignored (BD-83), and
  one it did is logged and recorded.
- Contact requests (REQ-045) come in increment 6, faults in increment 7.

### 6.2 Demo content

| Procedure | Scope | Expected (s) | Hazardous | Constraints | Used by | Steps (`STEPS`) | Typical run (s) |
|---|---|---|---|---|---|---|---|
| `gep-check` | ground | 10 | no | | templates | `GEP_CHECK`; `gep_ready == true` (8 s) | 5 |
| `tx-on` | spacecraft | 20 | no | none (no fresh telemetry before the transmitter is on) | nominal, blind-acquisition | `TX_ON`; `tx_state == 'on'` (10 s) | 7 |
| `no-operation` | spacecraft | 10 | no | | templates | `NOOP` | 0 to 2 |
| `health-check` | spacecraft | 20 | no | `battery_soc >= 20` | templates | `battery_soc >= 10`; `safe_mode == false`; `temperature_c < 50`; `storage_used_pct < 95` (8 s each) | 2 to 8 |
| `tx-off` | spacecraft | 15 | no | | nominal, blind-acquisition | `TX_OFF`; `tx_state == 'off'` (10 s) | 3 |
| `archive-telemetry` | ground | 20 | no | | templates | `ARCHIVE_TELEMETRY`; `archive_done == true` (15 s) | 10 |
| `spc-load` | spacecraft | 60 | no | `battery_soc >= 30` | daily load (dynamic) | `LOAD_SPC`; `schedule_version == <argument>` (45 s) | 30 |
| `dump-storage` | spacecraft | 120 | no | `storage_used_pct > 0` | dynamic | `DUMP`; `storage_used_pct == 0` (110 s) | 1 per % stored |
| `set-heater` | spacecraft | 15 | no | | dynamic, argument `state` | `SET_HEATER`; `heater_state == '<state>'` (10 s) | 2 to 4 |
| `thruster-burn` | spacecraft | 90 | **yes** | `battery_soc >= 50` | dynamic (approvals) | `THRUSTER_BURN`; `burn_complete == true` (75 s); prompts if step 2 fails | 60 |

In the Steps column, a command is a `ctx.send` step and an expression a `ctx.wait_for` step
with its timeout (§6.3). Each script declares `STEPS` to match. `thruster-burn` prompts
only when its burn isn't confirmed (`ctx.prompt` in an `except ctx.StepFailed`), so it passes
without an operator when nothing goes wrong.

Templates: **`nominal`** as in CONOPS §4.3 and test-cases.md §1, and **`blind-acquisition`**
(`gep-check` at AOS − 30 s, `tx-on` at AOS + 0 s, `no-operation` and `health-check` at AOS + 30 s, dynamic window
AOS + 60 s to LOS − 60 s, `tx-off` at LOS − 30 s, `archive-telemetry` at LOS).

### 6.3 command-control (increment 3)

**Task events** (`libs/contracts`; key SCID; `traceparent` copied from the `task.execute`):

| Event | Payload |
|---|---|
| `passplan.task.execute.v1` | scid, task_id, execution_id, procedure_id, arguments{}, activity_id, kind (`template` or `dynamic`), contact_execution_id |
| `passplan.task.cancel.v1` | scid, task_id, execution_id, reason |
| `command-control.task.begin.v1` | scid, task_id, execution_id, step_count |
| `command-control.task.advance.v1` | scid, task_id, execution_id, step, step_count |
| `command-control.task.prompt.v1` | scid, task_id, execution_id, prompt_id (UUID), failed_step (only if the latest step failed), text (at most 500 characters) |
| `command-control.task.finish.v1` | scid, task_id, execution_id, result (`pass`, `fail`, `cancelled`), step (the last verified step, 0 if none), failed_step (only for a failed step, BD-78), message |

All IDs follow §2.4. An event that doesn't validate is logged at `warn` with
`event-rejected` and skipped.

**Running an execution** (model: `TaskExecutionStates`):
1. A `task.execute` whose `execution_id` command-control already knows, in any state, is
   ignored and logged at `info` with `execution-duplicate` (REQ-030).
2. Otherwise the execution is `requested`, and command-control fetches
   `GET /v1/procedures/{procedure_id}/script` from passplan-administrator: 2 s connect, 5 s
   total (real), at most 3 attempts with backoff and jitter. 404 finishes it as `fail`,
   message `procedure unknown`; any other failure as `fail`, `script unavailable`. Scripts
   aren't cached in v1.
3. The script must define an integer `STEPS` ≥ 1 and `async def run(ctx, args)`; otherwise
   it finishes as `fail`, `script invalid`. These three failures carry no `failed_step`.
4. command-control publishes `task.begin` with `step_count` = `STEPS`, then runs
   `run(ctx, arguments)` as an asyncio task. `task.begin` follows `task.execute` within
   2 s (real) while passplan-administrator is up.
5. Any number of executions run at once, also for one spacecraft: deciding what may run is
   passplan-executive's job.

**Steps.** Each `await ctx.send(...)` and each `await ctx.wait_for(...)` is one step,
numbered from 1 in the order they start. A verified step publishes `task.advance`. A failed
step raises `ctx.StepFailed` (attributes `step`, `message`) in the script, which may catch it
and carry on (the model's `recover`) or prompt.

**How an execution ends** (each row is a transition of `TaskExecutionStates`, BD-104):

| What happens | `task.finish` | Transition (trigger) |
|---|---|---|
| Fetching or checking the script fails (steps 2, 3 above) | `fail`, as in step 2 or 3 | `unavailable` (`ScriptFail`) |
| `run` returns and step `STEPS` was verified | `pass`, message `completed <N> steps` | `lastStepVerified` (`StepVerify`, `lastStep`) |
| `run` returns otherwise | `fail`, `ended after step <k> of <N>`, no `failed_step` | `endedEarly` (`RunEnd`) |
| A step past `STEPS` starts | `fail`, `more steps than STEPS`, no `failed_step` | `tooManySteps` (`StepOverrun`) |
| `StepFailed` isn't caught | `fail`, `failed_step` and the step's message | `failed` (`StepFail`, neither guard) |
| Any other exception | `fail`, `script error: <exception class name>`, no `failed_step` | `scriptError` (`ScriptError`) |
| `task.cancel` while requested, running or prompting | `cancelled`, `cancelled: <reason>`, once the run has ended (command-control waits at most 2 s real for the script to unwind) | `cancelledEarly` or `cancelledRunning` (`TaskCancel`) |
| `task.cancel` after `task.finish` | Nothing; logged at `info` with `cancel-after-finish`. A pass published first stands (TC-17) | None: `complete` accepts nothing |
| `task.cancel` for an unknown `execution_id` | `cancelled`, `cancelled before execute`; the ID is recorded, so a later `task.execute` with it is ignored | The machine is created in `requested`, then `cancelledEarly` |
| command-control restarts while the execution isn't complete | `fail`, `interrupted by restart` (**Restart** below) | `interruptedRequested` or `interruptedRunning` (`ExecutorRestart`) |

A failed step the script catches is `recover` (`StepFail`, `recoverable`); a prompt after a
failed step is `prompt` (`StepFail`, `promptDefined`), and `ctx.prompt` with no failed step
is `promptWithoutFailure` (`ScriptPrompt`). Whether a failed step was recoverable or had a
prompt is known only from what the script does next, so the runner fires `StepFail` then.
passplan-executive's copy of the machine sees only the task events: it fires
`ScriptPrompt` for a `task.prompt` without `failed_step` and `StepFail` (`promptDefined`)
for one with it, and records every `fail` finish after `task.begin` as `failed`, and before
it as `unavailable` (the message says which path it was).

**The cancel guarantee (REQ-064, BD-102).** passplan-executive releases a spacecraft for its
next task of scope spacecraft only on `task.finish` (`SpacecraftCommanding`, REQ-028), so
command-control guarantees that a cancel ends the execution: a cancelled execution that
hasn't finished gets `task.finish` `cancelled` within 2 s (real) of the `task.cancel`, even
if its script ignores the cancel and keeps running (`CANCEL_WAIT_S` = 2.0), and a restart
finishes every open execution as `fail` (**Restart** below). The code already does both;
REQ-064 states them as an interface requirement (TC-63). The `ignore-cancel` fault (§6.7)
breaks the guarantee on purpose, to test how passplan-executive copes (TC-22); it is a demo
fault, not a contradiction. At more than 15x, 2 s real is longer than the 30 s (simulated)
watchdog, so a script that doesn't unwind may show a `task.stall` (`waiting_for` finish)
before its `task.finish`; that is not a failure (REQ-031). Once that `task.finish` is published, anything the
still-running script does (`ctx.send`, `ctx.prompt`) is dropped: nothing more is published for
that execution, and the script is abandoned when it next yields.

**The procedure API** (`ctx`). All times are simulated (simclock); a paused clock pauses
every timeout.

- `await ctx.send(command, **params)`: one step. `command` matches `[A-Z][A-Z0-9_]{0,31}`;
  params are JSON values.
  - **Ground commands** don't use the RF path. command-control's ground-equipment mock
    accepts them at once, which verifies the step: `GEP_CHECK` sets the ground value
    `gep_ready` to true 5 s later, `ARCHIVE_TELEMETRY` sets `archive_done` true 10 s later.
    Ground values belong to the execution and start false.
  - **Every other command** is published on `command-control.uplink.v1` as
    {scid, command_id (UUID), command, params{}, execution_id}. The step is verified when a
    telemetry frame acknowledges `command_id` as accepted within **30 s**. It fails with
    `command rejected: <reason>` or `command not verified within 30 s` (for example, no link
    or the transmitter off).
  - **`LOAD_SPC`** {loadfile, schedule_version}: command-control first reads the load file,
    which must be inside `LOADS_DIR`, parse as a load file (§6.1) and have the same scid and
    schedule_version. If not, the step fails with `load file invalid` and nothing is uplinked.
    It uplinks {load_date, schedule_version, contact_count}.
- `await ctx.wait_for(condition, timeout_s)`: one step. The condition uses the constraint
  grammar of §4.4 (`contracts.constraints`). It is checked against the execution's ground
  values and the telemetry of frames **sampled at or after the start of the execution's
  latest `send` step** (or of this step if none was sent), so a value from before the command
  never verifies it, and the frame a command causes is not missed when the ack arrives late
  (issue #24). A name with no such value doesn't hold. The step is verified as soon
  as the condition holds, and fails with `condition not met within <t> s` at the timeout, or
  `invalid condition` if it doesn't parse.
- `await ctx.prompt(text)`: not a step. Publishes `task.prompt` and moves the execution to
  `prompting` (`prompt` after a failed step, else `promptWithoutFailure`). It never returns: in v1 every prompt response cancels the execution (BD-20,
  BD-56).
- `await ctx.sleep(seconds)`: not a step.
- `ctx.log(text)`: not a step. Appends to the execution's log (at most 50 entries of 200
  characters), shown by `GET /v1/executions/{id}`. It never goes to stdout, so argument
  values stay out of the logs (TC-56).
- `ctx.scid`, `ctx.task_id`, `ctx.execution_id`, `ctx.StepFailed`.

**Telemetry.** For each frame on `ground.downlink.v1`, command-control publishes
`command-control.spacecraft-state.report.v1` (key SCID): scid, `sampled_at` (the frame's
simulated time), tx_state, battery_soc, storage_used_pct, schedule_version, and `values{}`
with every telemetry value by name, those four included (constraints look names up there).

**API.** `GET /v1/executions/{execution_id}`: execution_id, task_id, scid, procedure_id,
arguments, state (`requested`, `running`, `prompting`, `complete`), step, step_count (from
`task.begin`), result, failed_step, message, prompt {prompt_id, text} while prompting, log[],
requested_at, finished_at; fields without a value are left out. 404 if unknown. Records are
kept in Redis for 24 h (real) once finished.

**Restart.** Executions that weren't complete are finished as `fail`, `interrupted by
restart`, when command-control starts, since their scripts can't continue. Topics continue
from the offsets saved in Redis (ADR 0008).

### 6.4 spacecraft (increment 3)

- **Vehicles:** one per spacecraft of the scenario (`SCENARIO`). Each starts with
  `tx_state` `off`, `battery_soc` 80, `storage_used_pct` 40, `schedule_version` 0,
  `heater_state` `off`, `safe_mode` false, `temperature_c` 20, `command_count` 0,
  `burn_complete` false. `load_date` appears once a load is stored. Its state is saved in
  Redis on every change; changes over time are worked out from simulated time.
- **Commands** arrive on `ground.space-uplink.v1`; a command for an unknown SCID is ignored.
  An accepted command adds 1 to `command_count`. Each command's acknowledgement
  {command_id, result `accepted` or `rejected`, reason} goes in the next frame.

| Command | Params | Effect |
|---|---|---|
| `NOOP` | | None |
| `TX_ON` | | `tx_state` `on` after 5 s; frames start |
| `TX_OFF` | | After 3 s, one last frame with `tx_state` `off`; frames stop |
| `SET_HEATER` | state `on` or `off` | `heater_state` after 2 s |
| `LOAD_SPC` | load_date, schedule_version, contact_count | After 30 s, `schedule_version` and `load_date` are those of the load |
| `DUMP` | | `storage_used_pct` falls 1 per second to 0 while the transmitter is on |
| `THRUSTER_BURN` | | `burn_complete` false at once; after 60 s true, and `battery_soc` 10 lower |

  Anything else, or missing or wrong params, is rejected with a reason. A repeated command
  restarts its effect. Storage grows 0.0005 per second (about 43 a day) up to 100, except while dumping.
  The vehicle doesn't act on the stored load's contacts in v1.
- **Frames** on `spacecraft.space-downlink.v1` (key SCID; envelope `time` = sampled time):
  scid, frame_seq, values{every telemetry value}, acks[]. Sent while `tx_state` is `on`,
  every 2 s, and at once after any command is received.
- **API:** `GET /v1/spacecraft` and `GET /v1/spacecraft/{scid}`: the vehicle's actual values
  (404 if unknown). `POST /v1/faults` with `{kind: "set-telemetry", scid, values{}}` sets
  `battery_soc`, `storage_used_pct`, `temperature_c`, `safe_mode` or (increment 8)
  `schedule_version` (an integer ≥ 0) and returns the new values; TC-15 and TC-66 use it. Other kinds come in increment 7 and get 422 until then.

### 6.5 ground (increment 3)

- Follows the latest `mission-planning.contact-schedule.update.v1` per spacecraft (a
  snapshot replaces the previous one, BD-08).
- **Link:** a spacecraft's link is up while the simulated time is in [AOS, LOS) of one of
  its contacts in the latest snapshot. The link follows time, not the signal events, so an
  uplink at AOS + 0 s gets through.
- **Signals** (`ground.contact-status.v1`, key SCID): `signal.acquire` at AOS and
  `signal.lose` at LOS, with scid, contact_id, antenna, time. A contact learned after its
  AOS and before its LOS is acquired at once; one dropped from a newer snapshot while
  acquired is lost at once. A signal isn't published twice, also across restarts.
- **Gating:** `command-control.uplink.v1` goes on to `ground.space-uplink.v1` unchanged, and
  `spacecraft.space-downlink.v1` to `ground.downlink.v1` with contact_id and antenna added,
  only while the link is up. Anything else is dropped, logged at `info` with
  `uplink-dropped` or `downlink-dropped`, and counted.
- **API:** `GET /v1/links`: the links up now, each with scid, contact_id, antenna, aos and
  los.
- Faults (no link, early LOS, late AOS) come in increment 7.

### 6.6 Details settled during increment 3

- **Log codes** (`execution-duplicate`, `cancel-after-finish`, `event-rejected`,
  `uplink-dropped`, `downlink-dropped`, `content-rejected`) go in `event.action`.
- **RF event types** follow §2.2's naming, one per topic: `command-control.uplink.send.v1`,
  `ground.space-uplink.send.v1`, `spacecraft.space-downlink.send.v1`,
  `ground.downlink.send.v1`.
- **Response shapes:** `GET /v1/spacecraft` is `{"spacecraft": [{scid, values{}}]}`;
  `GET /v1/spacecraft/{scid}` and the `set-telemetry` response are `{scid, values{}}`;
  `GET /v1/links` is `{"links": [...]}`; each `log[]` entry of an execution is
  `{time, text}`.
- **Fault requests:** no `kind`, an unknown kind or a value `set-telemetry` can't set: 422.
  An unknown vehicle: 404.
- **Command names:** a name that doesn't match the pattern fails the step with
  `invalid command`, and nothing is uplinked. A well-formed name the spacecraft doesn't know
  is uplinked and rejected with `unknown command`, so the step fails with
  `command rejected: unknown command`.
- **Numbers in messages** use Python's `{:g}` format: `condition not met within 3 s`,
  `within 2.5 s`.
- **`ended after step <k> of <N>`:** k is the last step started, whether verified or failed.
- **Limits:** a prompt text over 500 characters and a log text over 200 are cut to the
  limit. The first 50 log entries are kept; later ones are dropped.
- **A cancel for an unknown execution** creates a record: `GET` gives 200, state `complete`,
  result `cancelled`, with the scid and task_id of the cancel; procedure_id and arguments are
  left out.
- **Repeated commands:** the newer command's params apply and its timer starts again. A
  repeated `THRUSTER_BURN` lowers the battery once, when the last burn completes.
- **A late acquire** carries the time ground learned of the contact; a normal one carries the
  AOS. `signal.lose` likewise carries the LOS, or the time the contact was dropped.
- **Clock skew at 30x:** every container takes wall time from the same Docker VM clock, and
  TC-50 measured spreads under 1 ms, so the 2 s tolerance holds at 30x. A failure there is a
  finding.
- **Script exceptions** include `BaseException` subclasses other than command-control's
  own cancel: `SystemExit`, `KeyboardInterrupt` and the like finish the execution as
  `fail`, `script error: <class name>`, and never stop the service (#14).
- **When a dump ends:** a dump drains storage while the transmitter is on, and ends when
  storage reaches 0 or the transmitter goes off; a `DUMP` received while the transmitter is
  off ends at once. Storage grows whenever no dump is active (#11).
- **Rejection reasons** in an ack, and so in `command rejected: <reason>`, are short codes:
  `unknown-command`, `bad-params` (#15). §6.6's `unknown command` above is read as
  `unknown-command`.
- **A message that isn't a CloudEvent** is logged at `warn` with `event-ignored` and
  skipped, in every application; `event-rejected` is for a CloudEvent whose payload doesn't
  validate (#13).
- **Latency** (#16, #17, found at 60x before BD-99): at 60x, 30 s simulated is 0.5 s real, and an anchor that
  arrives 35 ms late moves a timer by 2 s simulated. Consumers therefore wait at most 20 ms
  real for new events (`fetch_max_wait_ms`), producers send at once, and the RF round trip
  must stay under 300 ms real. This is a latency fix, not a looser tolerance.
- **spacecraft** sends a tick's frames without waiting for each in turn and saves
  every changed vehicle in one Redis pipeline. A tick doesn't wait for the acks or the save:
  a commit per tick, in order, waits for the acks and then saves, so a vehicle is saved only
  after its frames are acknowledged; at most 8 commits are outstanding, then ticks wait.
  This keeps frames on time with all twelve
  vehicles transmitting: each frame is sent less than one frame period late (67 ms real at
  30x) (#18). No acceptance test can set that load up until passplan-executive runs
  contacts; the builder's measurement and unit tests cover it in increment 3.
- **The stand-in for passplan-executive** in the acceptance tests is replaced in increment 4,
  when passplan-executive runs contacts itself. Tests that move the clock far must stay within
  the scenario's three days of visibilities.

### 6.7 Faults (increment 6 on demand, increment 7 from the scenario)

Every emulator's `POST /v1/faults` takes `{"kind": ..., ...}` and answers 202 with
`{fault_id, kind}` (except `set-telemetry`, which takes effect at once and answers 200 with `{scid, values{}}`, §6.4); an unknown kind or a missing or bad field is 422; `{"kind": "clear"}`
removes the pending faults of that emulator. Faults are kept in memory only (a restart
clears them) and each applies once unless it has `count`.

| Emulator | Kind | Fields | Effect |
|---|---|---|---|
| command-control | `fail-step` | scid, procedure_id, step | The next execution of that procedure for that spacecraft fails at `step` with `injected failure at step <k>` |
| command-control | `prompt` | scid, procedure_id, step, text | At `step` the execution prompts with `text` instead of going on (and never returns, like `ctx.prompt`) |
| command-control | `stall` | scid, procedure_id, phase (`begin`, `advance`, `finish`), seconds | `task.begin`, the next `task.advance`, or `task.finish` is held back `seconds` (simulated) |
| command-control | `overrun` | scid, procedure_id, seconds | The execution runs `seconds` (simulated) longer before it finishes |
| command-control | `ignore-cancel` | scid, procedure_id | The execution never confirms a cancel: it publishes no `task.finish` after `task.cancel`. This breaks REQ-064 on purpose (§6.3) |
| ground | `no-link` | scid, contact_id | The link never comes up for that contact: no `signal.acquire`, RF dropped |
| ground | `drop-early` | scid, contact_id, seconds_before_los | The link goes down that long before LOS: `signal.lose` then |
| ground | `late-aos` | scid, contact_id, seconds | The link comes up that long after AOS |
| spacecraft | `reject-command` | scid, command, reason | The next command of that name is rejected with `reason` |
| spacecraft | `set-telemetry` | scid, values{} | As in §6.4 |

Faults that name a procedure apply to that procedure's next execution for that spacecraft
(after the fault is accepted). The scenario's `faults:` list (increment 7) holds the same
bodies with an `at` time and the emulator's name; sim-clock's scenario runner posts them.

### 6.8 Scenario faults and hardening (increment 7)

- **Scenario faults.** Each entry of the scenario's `faults:` list is
  `{at: <RFC 3339 simulated time>, target: command-control | ground | spacecraft, fault: {<a §6.7 body>}}`.
  sim-clock's scenario runner posts `fault` to the target's `POST /v1/faults` once simulated
  time reaches `at` (checked on every clock tick and anchor change, so it follows the speed).
  Each entry is posted once: its index is added to the Redis set `sim-clock:faults:posted`
  after a 2xx answer, so a restart doesn't post it again. A failed post is retried with backoff
  until it succeeds; a 422 is logged as an `error` and not retried. The runner logs
  `fault-posted` with the target and kind.
- **Adding scripted faults at run time.** `POST /v1/scenario/faults` on sim-clock takes one
  entry (same shape) and appends it to the runner's list (in Redis, so it survives a
  restart); `GET /v1/scenario/faults` lists every entry with `state` (`pending` or
  `posted`) and `posted_at`. TC-52 uses this to check the scenario path without editing the
  mounted scenario file. `content/scenarios/default.yaml` keeps `faults: []` so the demo runs
  clean.
- **Restarts (TC-44, TC-46, TC-47).** Every consumer logs `consumer-resumed` at start with
  each partition's starting offset (`details.offsets`), so a test can check that an
  application reads only after its saved position. Losing Redis loses nothing that matters:
  passplan-executive rebuilds from PostgreSQL, passplan-ui from passplan-executive's API and
  the compacted topics, the emulators from their compacted topics.
- **Determinism (TC-51).** Two runs of one scenario from `clean` give the same contacts,
  tasks, results and grades, compared on `(contact_id, activity_id, procedure_id, result,
  grade)`; IDs and wall times may differ. Emulators take any randomness from the scenario's
  seed.
- **Settled with the verifier (increment 7, phase 1):** assumptions are those in
  `tests/acceptance/support/hardening.py` (`ASSUMED`). Redis has a read-only `inspector`
  ACL user (password from `.env`, placeholder in `.env.example`) allowed only `SCAN`, `TYPE`,
  `PTTL`, `TTL`, `EXISTS` and `DBSIZE` on all keys, so TC-59 can list keys without reading
  values. `GET /v1/scenario/faults` returns `{"faults": [{at, target, fault, state,
  posted_at}]}`; `POST` answers 201 with the entry; a bad entry is 422; entries can't be
  removed. `fault-posted` and `consumer-resumed` put their data in `details`;
  `details.offsets` maps `"<topic>:<partition>"` to the next offset to read. Consumers
  that re-read a compacted topic from the start by design (clock followers, the executive's
  catalog) log `consumer-replayed` with the same `details` instead. sim-clock
  consumes no topic. The emulators' `{service}:offset:…` row in `redis-keys.md` means the
  emulators only.
- **Footprint (TC-49).** The test reports each container's peak memory and image size
  against §10.1's targets; it fails only above the 4-core and 8 GB totals.

---

### 6.9 Contact identity: what changes (increment 8, REQ-065, BD-106)

The rule is in REQ-065 and §2.4: a contact ID is `c-<16 lowercase hex>`, assigned once by
Mission Planning, kept in every schedule version even when the contact's times, antenna or
type change, never reused, and independent of any other contact. passplan-executive
identifies a contact by its ID only (REQ-003): the same ID with new times is the same
contact, updated in place; a new ID is a new contact. Activity IDs don't change:
`act-<scid>-<nnnn>` numbers the scenario file's extra activities, which no replan changes,
and `spc-load-<scid>-<yyyy-mm-dd>` names its load. Every place that changes:

- **Contracts** (`libs/contracts`): add `ContactId = Annotated[str,
  StringConstraints(pattern=r"^c-[0-9a-f]{16}$")]` in `fields.py` and use it for every
  contact ID field: `schedule.py` (scheduled contact; load-file contact), `contacts.py`
  (`contact_id` of the contact events, `overlapped_contact_id`, the contact-complete
  payload), `forecast.py`, `lists.py`, `operations.py` (operator-action record, optional),
  `rf.py` and `status.py`. Regenerate `api/*.openapi.json` (the `contact_id` fields and
  path parameters of passplan-executive, ground and passplan-ui).
- **mission-planning:** `planning.py` (module doc and `schedule()`): the derived ID
  instead of the per-spacecraft counter, and the collision check. Load files carry the new
  IDs (they copy the schedule's).
- **passplan-executive:** no format dependency. `apply_schedule` and `_changed` already
  match by `contact_id` only, which is the rule. Path parameter `{contact_id}` of the
  operator API takes the new form.
- **PostgreSQL:** no schema change (`contact_execution.contact_id` is text, unique with
  `scid`). No data migration: old `C-` rows aren't converted.
- **Redis:** key patterns are unchanged (`passplan-executive:contact:{contact_id}`,
  `passplan-ui:contact:{contact_id}`, `ground:contact:{contact_id}`, …); only the values
  of `{contact_id}` change.
- **Topics:** no new topic or type; `contact_id` in `contact-schedule.update`,
  `contact.*`, `task.execute`, `activity.complete`, `forecast.update`, the RF and ground
  signal events and `operator-action.record` takes the new form. Old events on the
  retained topics would fail validation.
- **UI:** URLs `/upcoming/{contact_id}`, `/contacts/{contact_id}/hold`, `…/resume`,
  `…/activities/{activity_id}/start` and `…/cancel`, element ids and SSE event names
  `contact-{contact_id}` take the new form; nothing parses the ID.
- **Docs:** this section, §2.4, §6.1, the event catalog's `contact-schedule.update` row,
  and the label example in `logging.md`.
- **Unit tests** with `C-…` fixtures: mission-planning `test_planning.py`,
  `test_planner.py` (assert the numbering; rewrite for the derivation) and `test_faults.py`;
  passplan-executive `test_engine.py`, `test_api_and_reconcile.py`,
  `test_operator_api.py`; ground `test_ground.py`; contracts `test_contact_payloads.py`,
  `test_contracts.py`, `test_payloads.py`, `test_task_payloads.py`,
  `test_operator_payloads.py`, `test_forecast_and_watchdog_payloads.py`; service-kit
  `test_logs.py` and `test_plumbing.py` (examples only; change them for consistency).
- **Acceptance tests (the verifier's):** `support/planning.py` (`CONTACT_ID` regex),
  `test_spec_mission_planning.py` (format check; the "consecutive, no gaps" check goes),
  `support/rf.py` and `support/standins.py` (stand-in IDs) and
  `test_spec_command_control_ctx.py` (a fixture); TC-67 is new.
- **Deploying:** `make clean` before the first start of this version, because PostgreSQL,
  Redis and the topics hold `C-` IDs.

## 7. passplan-ui (ADR 0011)

FastAPI, Jinja2 templates and HTMX (vendored in the repository), one CSS file and a few lines
of JavaScript for countdowns, which run in the browser from LOS and the clock anchor. It
reads events from Kafka into Redis and pushes changes to the browser with server-sent
events. It reads passplan-executive's and passplan-administrator's APIs to load what it
doesn't have, and sends the operator's requests to them.

Four screens: **active contacts** (all, without selection, with prompts, approvals and
alerts), **upcoming contacts** (forecast on opening one, marked as predicted), **one
spacecraft's dynamic list** (edit, modes), and **history**.

### 7.1 Screens and updates (increment 5)

Keep it plain: server-rendered tables, no client framework, readable on a laptop screen and
a projector. HTMX and its SSE extension are vendored under `apps/passplan-ui/static/`, pinned
by version with their SHA-256 in a comment, from the projects' official releases.

- **Layout.** Every page has a header with the simulated time and speed (ticking in the
  browser from the clock anchor, paused when the clock is), the demo user and role picker
  (a free user name and a role, `operator` or `ops-lead`, kept in cookies and sent as
  `X-Demo-User` / `X-Demo-Role`), links to the four screens, and the count of open prompts
  and alerts.
- **Active** (`/`, the default): one panel per active contact, all of them, no selection
  (REQ-051). Each shows SCID, contact ID, antenna, contact window, scheduled AOS and LOS,
  ground AOS and LOS when known, a countdown to LOS, held, and a table of tasks: activity,
  procedure, kind (template or dynamic), state, step k of N, result, reason, stalled. The
  running task is highlighted. An open prompt shows its text. Below: the latest alerts.
- **Upcoming** (`/upcoming?scid=&from=&to=`, default the next 24 h): contacts by AOS, with
  antenna, AOS, LOS, contact type, and rejected ones with their reason. Opening one
  (`/upcoming/{contact_id}`) loads its forecast then, never before (TC-42): template
  activities with predicted start and end, and the dynamic activities projected into the
  dynamic window, in a visibly different style (italic, tinted, labelled "dynamic"). The
  whole forecast panel is labelled **Predicted** and uses a dashed border; as-run results
  never appear in it (REQ-056).
- **Spacecraft** (`/spacecraft/{scid}`): its dynamic list in order, PassplanMode,
  DynamicListMode and the `schedule_version` the spacecraft reports (Mission Planning's
  contact-schedule version is shown separately). From increment 8 it shows the SPC load as
  two values (BD-107): **uploaded** (`schedule_version`, load date and time, or "none") and
  **active** (the reported `schedule_version`), with `data-load-state` `none`,
  `active` (reported ≥ uploaded) or `not-active` (reported < uploaded after the 2 s
  tolerance of §4.5); `not-active` is shown in the alert style. From increment 6 it has list edits and
  pause and mode buttons for a selection of spacecraft (§4.9). Buttons are never hidden:
  a refused request shows the problem's status and `detail`.
- **History** (`/history?scid=`): completed contacts newest first with grade; opening one
  shows every task's result and reason (REQ-052). passplan-executive keeps completed contacts
  for 7 simulated days and then deletes them.
- **Active (beta)** (`/active-beta?before=&before_unit=h|n&after=&after_unit=h|n`, default
  1 h either side; REQ-066, BD-112): the contact timeline, dark, for a wall display. One
  table `#timeline-table`: completed contacts, then the active ones (all of them,
  whatever the window), then a now line (`#timeline-now`), then the upcoming ones, each
  group in AOS order; a contact keeps its row
  (`#tl-{contact_id}`, with `data-group` `past|active|upcoming`, `data-state`,
  `data-result`, `data-ran`, `data-total`) from scheduled to complete; its last cell,
  `td.status`, holds the contact status, and a step reads `step k/N`. Columns: SCID, contact, antenna, AOS, LOS,
  state (`scheduled`, `active`, `paused`, `complete`, `rejected`), procedures run or
  running / planned (k/N), a track of the contact window with one mark per activity
  (`i.mark` with `data-state` `forecast|running|pass|fail|notrun` and `data-procedure`;
  a failure is a cross, not only red) and the contact status (`pass`; otherwise the result
  in a box with its reason, e.g. "health-check failed at step 3/4"; the running procedure
  and step; or the next procedure). Held and paused both show `paused` until issue #55
  settles them. No buttons. The window is read with one `GET /v1/contacts?from=&to=`; an
  active or completed contact's detail comes from the cache (passplan-executive on a miss,
  cached if finished); the forecast of each spacecraft with an upcoming or active row is
  read while the view is open and cached for 5 min (BD-112 amends BD-75 here). The table is
  the fragment `/fragments/timeline`, reloaded on the SSE event `timeline` (throttled to
  1 s) and every 5 s; `static/timeline.js` moves the now marks and keeps the now line in
  view. Active (`/`) stays the start page.
- **Live updates** (REQ-053, within 1 s real): passplan-ui's consumers update Redis
  ([redis-keys.md §4](redis-keys.md)) and send an SSE event named after the fragment that
  changed (`contact-{contact_id}`, `contacts-active`, `alerts`, `clock`; and `timeline`
  whenever a contact, the upcoming list, a forecast or a spacecraft changes). The page's HTMX
  elements reload that fragment on the event. A browser that reconnects reloads the page.
- **Loading.** On start, and on a cache miss, passplan-ui reads passplan-executive's API and
  then follows events. Pages render from Redis.
- **Settled with the verifier (increment 5, phase 1):** routes, element ids, `data-`
  attributes and SSE event names are those in `tests/acceptance/support/ui.py` (`ASSUMED`):
  task changes go on `contact-{contact_id}`; a contact leaves `/` on `contact.complete`;
  booleans are `"true"`/`"false"`; times are RFC 3339 with milliseconds. passplan-executive's
  `GET /v1/contacts/{id}` adds `los_remaining_s`. Forecasts: a template activity starts at
  max(earliest start, previous projected end) and ends `expected_duration_s` later; dynamic
  activities follow in list order inside the dynamic window; an activity that won't fit has a
  `reason` instead of times; `computed_at` is simulated time; `GET
  /v1/spacecraft/{scid}/forecast` returns the latest forecast event's body. The watchdog doesn't
  run while a task is prompting; `since` is the last progress (or `task.execute`); a stalled
  task that completes or is cancelled gets no `recover`. Prompts are published only for the
  task's current execution. `view=history` lists complete contacts, newest first.
- **Tests** check the HTML over HTTP and the SSE stream; no browser is needed. Elements carry
  stable `id` and `data-` attributes (state, kind, predicted) for this.

---

## 8. Failure modes

| Failure | Detection | Handling |
|---|---|---|
| command-control doesn't begin, progress or confirm a cancel | Watchdog, 30 s simulated | `task.stall`; the task doesn't fail; the bound still applies (REQ-031) |
| A result for an execution that a retry replaced | Execution ID isn't current | Ignored, logged as `warn` (BD-56) |
| Repeated or replayed events | Event ID in `inbox` or offset already applied | Ignored |
| No AOS, or an early LOS | Ground events, and the spacecraft tasks fail | Contact times don't move; tasks fail or are cancelled; graded fail; dynamic activities stay listed (TC-31, TC-32) |
| Unknown template or procedure | At build time and on catalog changes | Contact rejected or activity invalid, with an alert |
| Stale telemetry | Value older than 10 s simulated | The constraint is false |
| An application restarts | Startup | Reload from PostgreSQL or Redis, continue from saved offsets, reconcile (REQ-062, REQ-705) |
| Kafka, PostgreSQL or Redis down | Readiness check | `/readyz` 503, `/healthz` stays 200; clients reconnect with backoff and jitter |
| Outbound HTTP | Timeouts: 2 s connect, 5 s total (real) | Retry only idempotent calls, with backoff and jitter |

**Known risk, deferred to v2 (BD-102).** A spacecraft is released for its next task only
when command-control reports `task.finish`. If command-control breaks its cancel guarantee
(REQ-064), every later contact of that spacecraft is held up, and passplan-executive can only
raise `contact-held-up` (REQ-028). v1 has no Ops Lead action to release commanding by hand;
it is deferred to v2.

**Known risks, deferred to v2 (platform).** Both come with running on Kubernetes:
- **No fencing of the single instance.** `replicas: 1` with `Recreate` (ADR 0006) can still
  let two passplan-executive pods overlap. v2: a Lease-based leader election, with an epoch
  carried in the outbox events and checked by command-control when it accepts
  `task.execute`.
- **Bounds pass while passplan-executive is down.** A bound that passed is applied at the
  first evaluation after a restart, so a spacecraft task can run past LOS until then. v2:
  `task.execute` carries `not_after`, and command-control cancels the execution itself when
  it passes.

---

## 9. Observability

- **Logs:** ECS JSON on stdout ([logging.md](logging.md)). Elasticsearch and Kibana are
  deferred (ADR 0009, BD-93).
- **Metrics:** Prometheus at `/metrics`: RED metrics for HTTP by route
  (`http_requests_total`, `http_request_duration_seconds`), events consumed and published by
  type, consumer lag, `log_records_dropped_total`, and domain metrics (contacts by state,
  tasks by result, start lateness, cancels by reason).
- **Tracing:** OpenTelemetry API and SDK. W3C `traceparent` goes in HTTP headers and in the
  CloudEvents extension. No exporter runs by default; an optional Compose profile can add a
  collector later.

---

## 10. Deployment

### 10.1 Compose (`deploy/compose/docker-compose.yml`)

[deployment.md](deployment.md) draws the containers, storage and mounts from
`model/deployment.sysml`; a unit test keeps that model and the Compose file in step.

| Container | Image | Host port (127.0.0.1 only) |
|---|---|---|
| passplan-ui | ours | 8100 |
| passplan-executive | ours | 8101 |
| passplan-administrator | ours | 8102 |
| sim-clock | ours | 8103 |
| mission-planning | ours | 8104 |
| command-control | ours | 8105 |
| ground | ours | 8106 |
| spacecraft | ours | 8107 |
| kafka | `apache/kafka`, single KRaft node, heap capped | 19092 (external listener) |
| kafka-init | `apache/kafka`, one-shot, creates the topics | none |
| postgres | `postgres` (slim), databases `passplan_executive` and `passplan_administrator`, one user each | 15432 |
| redis | `redis` (alpine), append-only file, one ACL user per application, limited to its own prefix | 16379 |

- Inside the network every application listens on 8080.
- The host ports are for tests and the browser, bound to `127.0.0.1` only, and chosen to
  stay clear of other local tools.
- Passwords come from a local `.env` that git ignores; `.env.example` has placeholders.
- Every container has CPU and memory limits, `depends_on` with health conditions, runs as
  non-root with a read-only root filesystem (plus a tmpfs for `/tmp`), and drops all
  capabilities.
- **Healthchecks** request `/readyz` with bash's `/dev/tcp` and pass only on 200. A Python
  process every 10 s cost about 0.3 s of CPU inside the container's quota and delayed
  spacecraft frames by up to 100 ms (#18).
- **CPU limits** are caps against a runaway container, not a budget: 1.0 core for each
  application and emulator, 1.5 for kafka, 1.0 for postgres and 0.5 for redis. REQ-701's
  4 cores apply to total use, which TC-49 measures (about 1.5 cores at 30x). Until increment 5
  the limits added up to 4 cores, with 0.1 to 0.75 per container. Small CFS quotas throttled
  bursty, multi-threaded services for about 100 ms at a time even at under 1% average use:
  ground made telemetry stale and failed TC-11 at 30x (#26), and sim-clock answered
  `GET /v1/clock` after 2 s (#27). See the build log, D-24 and D-25.
- **Mounts:** `content/` read-only into passplan-administrator, mission-planning,
  sim-clock and spacecraft (both for the scenario); `data/loads/` read-write into mission-planning and
  read-only into command-control, at the same path (ADR 0010).
- **Memory targets** (measured in TC-49): at most 128 MB per emulator and 3 GB for the
  whole demo. Total use within 4 cores and 8 GB (REQ-701).
- **Small images:** one `Dockerfile` for all eight applications, with a build argument
  naming the application. The final stage is `python:3.13-slim`, pinned by digest, and
  holds only that application's virtual environment, installed from the lockfile with uv in
  the build stage. So the base layers are stored once, and the emulators carry only the
  packages they import.
- One command brings everything up: `make up` (or `./scripts/dev.ps1 up`).
- Sizes are binary: 128 MB means 128 MiB, 3 GB means 3 GiB. sim-clock counts as an
  emulator. TC-49 checks the measured use; the sum of the limits is reported. Image sizes
  are reported; there is no target for them.
- **Shutdown** (REQ-903): on SIGTERM an application turns `/readyz` to 503 at once, keeps
  serving for a drain period (`SHUTDOWN_DRAIN_S`, default 3 s real) so that callers see it
  is going, then stops accepting connections, finishes the requests in flight and exits 0,
  all within `stop_grace_period` (20 s).

### 10.2 Kubernetes (passplan-executive only)

Kustomize base plus `dev` and `prod` overlays under `deploy/k8s/`: Deployment (replicas 1,
`Recreate`) with probes, resources and securityContext; Service; ConfigMap; Secret reference;
PodDisruptionBudget; NetworkPolicy (default deny); ServiceAccount without RBAC; standard
labels. The emulators are Compose-only. **Deferred to v2** (owner, 2026-12-22, BD-100):
the manifests and the kind check (TC-61) are not part of v1.

---

## 11. Repository layout and tooling (ADR 0004)

```
apps/<application>/     src/<package>/, tests/unit/, pyproject.toml
libs/contracts/         envelope, payload models, topic and event names
libs/simclock/          simulated time and timers
libs/service-kit/       settings, logging, metrics, tracing, health, shutdown,
                        Kafka, PostgreSQL and Redis helpers, redis_keys.py
content/                procedures/, templates/, scenarios/  (mounted)
data/loads/             load files (git-ignored)
deploy/compose/         docker-compose.yml, init scripts
deploy/k8s/             passplan-executive base and overlays
tests/acceptance/       TC-nn tests, written by the verifier
tests/tools/            the requirement coverage check
Dockerfile  .dockerignore  Makefile  scripts/dev.ps1
model/  docs/  tools/sysml/
```

- **One uv workspace** with one lockfile; Python 3.13. On this laptop uv and Python 3.13
  live in the git-ignored `.tools/` folder; nothing is installed system-wide.
- **ruff** (lint and format) and **mypy** (strict for `libs/*` and passplan-executive).
- **pytest** with pytest-asyncio. Unit tests need nothing running. Integration and
  acceptance tests run against the Compose stack.
- **Main libraries:** FastAPI, uvicorn, Pydantic v2, aiokafka, SQLAlchemy 2 (async) with
  asyncpg, Alembic, redis-py, httpx, Jinja2, ecs-logging, prometheus-client, OpenTelemetry,
  PyYAML. Playwright with the installed Edge for the UI tests (no browser download).
- **Make targets** (same in `scripts/dev.ps1`): `setup`, `lint`, `typecheck`, `test`
  (unit), `build` (images), `up`, `down`, `logs`, `acceptance`, `coverage-check`,
  `model-validate`, later `deploy-local` (kind).

---

## 12. Testing and traceability

The acceptance cases are in [test-cases.md](test-cases.md); who writes and runs them is in
[ways-of-working.md](ways-of-working.md).

| Level | What | Where |
|---|---|---|
| Unit | Domain rules; one test per state-machine transition | `apps/*/tests/unit`, `libs/*/tests` |
| Contract | Payload models against the catalog; HTTP against the OpenAPI documents | `libs/contracts/tests`, per app |
| Acceptance | TC-nn on the Compose stack, from events, APIs and the UI only | `tests/acceptance` |
| Smoke | passplan-executive on kind | `tests/acceptance` (TC-61) |

Every acceptance test is marked with its case and requirements,
`@pytest.mark.tc("TC-50")` and `@pytest.mark.req("REQ-702")`. `make coverage-check` fails if
a requirement has no test case or a test case has no test.

---

## 13. Increments

Each increment has a branch and a pull request into `development`, and ends with its test
cases and all earlier ones passing ([ways-of-working.md](ways-of-working.md)).

| # | Increment | Test cases |
|---|---|---|
| 1 | **Walking skeleton.** Workspace, `contracts`, `simclock`, `service-kit`; all eight applications with health, metrics, ECS logs, graceful shutdown and the shared clock; sim-clock's `PUT /v1/clock`; Compose with Kafka, topics, PostgreSQL, Redis with ACLs; one Dockerfile; Make targets; coverage check | TC-50, TC-53, TC-54, TC-55; TC-49 and TC-56 for what exists |
| 2 | **Reference data and planning input.** passplan-administrator: content, catalog events, dynamic lists. mission-planning: scenario, visibilities, schedules, `activity.add`, load files. Demo content. OpenAPI documents exported to `api/` | TC-08 and TC-09 for passplan-administrator's part; TC-06 for the catalog side |
| 3 | **Emulated execution.** command-control's procedure runner, spacecraft, ground and the RF path (§6.3 to §6.5); the demo procedures and Nominal template | No TC of its own: spec tests of §6.3 to §6.5 driven by `task.execute` directly (begin, advance, prompt, finish, cancel), and one Nominal contact run by a stand-in for passplan-executive |
| 4 | **passplan-executive core.** Contact building, overlap rejection, contact window, template and dynamic tasks, bounds, grading, outbox, inbox, Redis cache | TC-01 to TC-05, TC-10, TC-11 to TC-17, TC-21, TC-45, TC-48 |
| 5 | **UI and forecasts.** The four screens with live updates, read-only; forecasts, prompt publication and the watchdog in passplan-executive (§4.8, §7.1) | TC-07, TC-41, TC-42, TC-43 |
| 6 | **The rest of the behavior.** command-control's "never begins" and "never confirms a cancel" faults; prompt responses and retry, hold, manual mode, pause, approvals and roles, `spc-load` and contact requests, the remaining alerts, operator-action records, and their UI buttons | TC-06, TC-18 to TC-20, TC-22 to TC-40, TC-63, TC-64 |
| 7 | **Hardening.** Restarts and Redis, scenarios and faults, clock-speed changes, memory | TC-44, TC-46, TC-47, TC-49, TC-51, TC-52, TC-56, TC-59, TC-62 |

TC-57, TC-58 and TC-60 are deferred (BD-93, BD-94), and TC-61 with Kubernetes (BD-100).

---

## 14. Open items

- `model/verification.sysml` has one verification case per active test case; keep it in
  step with `docs/test-cases.md`.
