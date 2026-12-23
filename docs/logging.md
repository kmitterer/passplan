# Log format and logging stack

- Status: approved. The format (§1 to §3) applies from the first application. The stack (§4)
  is deferred (BD-93); until then, read logs with `docker compose logs`
- Decision: [ADR 0009](adr/0009-elk-for-container-logs.md)

```
application → stdout (ECS JSON) → Filebeat → Elasticsearch → Kibana
```

## 1. Example

```json
{
  "@timestamp": "2026-12-21T14:03:22.418Z",
  "ecs.version": "8.11.0",
  "log.level": "warn",
  "log.logger": "passplan_executive.app.execution",
  "message": "Task cancelled before starting: pre-start check failed",
  "service.name": "passplan-executive",
  "service.version": "0.1.0",
  "service.environment": "demo",
  "trace.id": "4bf92f3577b34da6a3ce929d0e0e4736",
  "span.id": "00f067aa0ba902b7",
  "event.action": "task-cancelled",
  "event.outcome": "failure",
  "event.reason": "time-fit",
  "sim.time": "2026-12-22T03:14:10.000Z",
  "labels": { "contact_id": "c-3f9a0c71d24be856", "scid": "42", "activity_id": "A-7" }
}
```

## 2. Fields

| Field | Type | When |
|---|---|---|
| `@timestamp` | date | Always. Real time, UTC |
| `ecs.version` | keyword | Always |
| `sim.time` | date | Always, once the clock is known. Simulated time, UTC |
| `log.level`, `log.logger` | keyword | Always |
| `message` | text | Always. Constant text; the variables go in fields |
| `service.name`, `service.version`, `service.environment` | keyword | Always. `service.name` is the application, such as `command-control` |
| `trace.id`, `span.id` | keyword | Whenever there is a trace. Carried in HTTP headers and the CloudEvents `traceparent` extension |
| `event.action` | keyword | Business events: `<item>-<past verb>`, from the list in the code |
| `event.outcome` | keyword | `success`, `failure` or `unknown` |
| `event.reason` | keyword | Why, as a short code such as `time-fit`, `bound-reached` or `approval-missing` |
| `event.duration` | long | Nanoseconds, for requests, task executions and event-loop lag |
| `http.request.method`, `http.response.status_code`, `url.path` | keyword, long, keyword | HTTP requests |
| `error.type`, `error.message`, `error.stack_trace` | keyword, text, text | Exceptions. The whole stack trace is one field, so one exception is one entry |
| `user.name`, `user.roles` | keyword | Operator actions. `user.name` is the demo user, never a real name or email |
| `labels.*` | keyword | IDs only: `scid`, `contact_id`, `contact_execution_id`, `activity_id`, `task_id`, `execution_id`, `procedure_id`, `prompt_id`, `approval_id`, `cloudevent_id`, `cloudevent_type`, `topic`. Other IDs (such as `overlapped_contact_id`) go in `details` |
| `details` | flattened | Anything free-form. Never searched by default |

A new field is added here first. IDs are strings in every application, including SCID.

## 3. What to log

| Level | Use for | Examples |
|---|---|---|
| `error` | An operation failed and someone may need to act | Can't write to PostgreSQL; unhandled exception |
| `warn` | Unexpected, but handled | Task failed, stalled or cancelled at its bound; contact rejected; event ignored because its execution isn't current |
| `info` | Business events and lifecycle changes | Contact started; task passed; operator action; application started |
| `debug` | Diagnostics; off by default | Pre-start check values; forecast timings |

- **A failed procedure is a `warn`,** because passplan handles it. The operator learns of it
  from the UI, not the log.
- Log an error once, where it is handled.
- Successful `/healthz`, `/readyz` and `/metrics` requests aren't logged.
- Each step's progress is `debug`. At 30x it would drown everything else.
- `ctx.log()` text in a procedure goes to the execution's record (design §6.3), never to the
  log, so argument values stay out of it.
- A message that isn't a CloudEvent is logged at `warn` with `event-ignored`; a CloudEvent
  whose payload doesn't validate, with `event-rejected` (design §6.6).
- `LOG_LEVEL` sets the level for each application.
- **A consumer's handler** never logs at `error`: a payload that doesn't validate is
  `event-rejected` (warn); Redis or the network away for a moment is
  `dependency-unavailable` and the event is handled again with backoff; any other failure
  skips the event with `event-ignored`, `event.reason` `handler-failed` (warn, with the stack
  trace in `error.*`).
- `event.reason` is a code, never free text; an error's own text goes in `details.reason`
  (passplan-ui's codes are in §3.4).

### 3.0 Shared and early actions (increments 1 and 2)

| `event.action` | Level | Application | When |
|---|---|---|---|
| `service-started`, `shutdown-requested`, `service-stopped` | info | every application | Lifecycle |
| `dependency-connected`, `dependency-available` | info | every application | Kafka, Redis or PostgreSQL reached (again); `details.dependency` |
| `dependency-unavailable` | warn the first time, then debug | every application | A dependency didn't answer; retried with backoff. `details.dependency`, `attempt`, `error` (the class) |
| `migrations-applied` | info | passplan-executive, passplan-administrator | The database schema is current |
| `outbox-published` | warn (failure), info (published again) | passplan-executive, passplan-administrator | The outbox relay couldn't publish, or could again |
| `offset-not-committed` | warn | every application with a consumer group | A commit after the handler failed; the event may be read again (handlers are idempotent) |
| `request-failed` | error (an unhandled exception in a request: 500), warn (passplan-ui: an operator request passplan-executive didn't take) | every application | passplan-ui's line has `event.reason` `status-<code>` |
| `clock-received` | info | every application but sim-clock | A new clock anchor applied |
| `clock-set`, `clock-restored` | info (warn if a change couldn't be saved) | sim-clock | The clock was changed, started from the scenario, or read back from Redis at start |
| `scenario-loaded` | info (error if the scenario can't be read) | mission-planning, spacecraft | The scenario file was read |
| `schedule-published`, `cycle-step-completed`, `load-file-written`, `activity-issued`, `activity-outcome-recorded` | info | mission-planning | The planning cycle's steps (design §6.1) |
| `procedure-updated`, `procedure-retired`, `template-updated`, `template-retired` | info | passplan-administrator | A catalog change was committed and published |
| `content-rejected` | warn | passplan-administrator | A content file didn't validate; the last good version stays |
| `catalog-sync` | warn | passplan-administrator | The catalog couldn't be published; retried |
| `activity-added`, `activity-moved`, `activity-removed` | info | passplan-administrator | A dynamic-list change was committed and published |

### 3.1 Actions of the emulators (increment 3)

| `event.action` | Level | When |
|---|---|---|
| `event-ignored` | warn | A message isn't a CloudEvent (or has a type the topic doesn't carry); it is skipped. Every application |
| `event-rejected` | warn | A CloudEvent's payload doesn't validate; it is skipped (and its offset saved). `event.reason` `invalid-payload`. Every application; never `error`, since a malformed event from outside isn't the consumer's failure (#48) |
| `event-loop-lag` | warn | The event loop woke more than 250 ms late (real) from a 100 ms sleep: something blocked it. `event.duration` is the lag; `details.gc_ms` the part spent in the garbage collector (`details.gc_generation` the oldest generation collected, -1 for none) and `details.throttled_ms` how long the container's CPU cgroup was throttled meanwhile (left out where `cpu.stat` can't be read), to tell the causes apart (#44). Every application (#27) |
| `execution-requested` | info | command-control accepted a `task.execute` |
| `execution-duplicate` | info | A `task.execute` with an `execution_id` already known is ignored (REQ-030) |
| `execution-begun` | info | The script loaded; `task.begin` published |
| `execution-prompted` | info | The procedure prompted; `task.prompt` published |
| `execution-finished` | info for pass, warn otherwise | `task.finish` published; `event.reason` gives the cause of a fail or cancel |
| `execution-interrupted` | warn | command-control restarted while the execution ran |
| `cancel-after-finish` | info | A `task.cancel` for an execution that already finished is ignored |
| `step-verified`, `step-failed` | debug | A step's result |
| `command-accepted`, `command-rejected` | info | The spacecraft received a telecommand. A rejection's `event.reason` is `unknown-command` or `bad-params`, or `command-rejected` for a `reject-command` fault, whose own text is in `details.reason` (#47) |
| `fault-injected` | info | `POST /v1/faults` changed an emulator |
| `fault-applied` | info | A fault on demand took effect (design.md §6.7): bound to an execution (command-control; `details.kind`, `details.fault_id`) or rejected a command (spacecraft) |
| `faults-cleared` | info | `POST /v1/faults` `{"kind": "clear"}` removed an emulator's pending faults (`details.dropped`); faults already bound to an execution still apply |
| `cancel-ignored` | info | command-control ignored a `task.cancel` (an `ignore-cancel` fault): the script runs to its natural end and publishes its real `task.finish` then |
| `schedule-applied` | info | ground applied a new contact schedule |
| `signal-acquired`, `signal-lost` | info | ground published `signal.acquire` or `signal.lose` |
| `uplink-dropped`, `downlink-dropped` | info | ground dropped a telecommand or frame outside a link |

### 3.2 Actions of passplan-executive (increment 4)

| `event.action` | Level | When |
|---|---|---|
| `contacts-built` | info | A schedule snapshot was applied; `details` count contacts and new contact executions |
| `contact-cancelled` | info | A scheduled contact was left out of a new schedule; `event.reason` `schedule-replaced` |
| `contact-started` | info | `contact.start` published at AOS − 2 min |
| `contact-completed` | info for pass, warn for fail | `contact.complete` published with the grade |
| `alert-raised` | warn | `alert.raise` published; `event.reason` is the alert code (`contact-rejected`, `template-missing`, `activity-invalid`), the IDs are in `labels` and `details.alert_id`, the alert's text is on the event only |
| `task-started` | info | `task.execute` published for a new task |
| `task-cancelled` | info | `task.cancel` published; `event.reason` is a code (`bound-reached`, `contact-stopped`, …), `details.reason` the task's reason as in the events and the API |
| `task-completed` | info for pass, warn otherwise | `task.complete` published; for a fail or cancel `event.reason` is a code and `details.reason` the text |
| `activity-completed` | info | A dynamic activity passed; `activity.complete` published |
| `activity-refused` | info | A template activity was not started (it completes cancelled), or a dynamic one stays listed; `event.reason` says why |
| `prompt-received` | info | command-control prompted; `task.prompt` is published and the task waits for a response (increment 6) or its bound |
| `task-stalled` | warn | The watchdog found no `task.begin`, progress or cancel confirmation for 30 s simulated; `task.stall` published; `event.reason` says what it waits for |
| `task-recovered` | info | A stalled task progressed; `task.recover` published |
| `contact-deleted` | info | A contact execution finished 7 simulated days ago was deleted (REQ-052) |
| `forecast-published` | debug | A spacecraft's forecast was published on `passplan.forecast.v1`; `details.contacts` counts its contacts |
| `forecast-not-published` | warn | Kafka refused a forecast; it is computed and tried again 1 s later |
| `transition-refused` | debug | An event the task's state machine refuses in its state (e.g. a late `task.begin`) |
| `event-duplicate` | info | An event already in the inbox is skipped (TC-48) |
| `event-ignored` | warn | A task event for an unknown execution, or one that isn't current (BD-56) |
| `state-loaded` | info | State read from PostgreSQL and the catalog topics at startup |
| `state-not-saved` | warn | A transaction failed; the spacecraft is reloaded and the change tried again |
| `execution-reconciled` | info (warn if command-control can't tell) | Startup asked command-control about an unfinished execution |
| `cache-not-written` | warn | A Redis write failed; PostgreSQL still has the change |
| `fault-injected` | warn | `POST /v1/faults` held or released the outbox relay (`details.effect`: `outbox-held`, `outbox-released`) |

`event.reason` codes of passplan-executive: `bound-reached`, `contact-stopped`, `no-longer-fits`,
`constraint-false`, `approval-missing`, `schedule-replaced`, `not-started`, the alert codes,
`unknown-execution`, `not-current`, `no-answer`; from increment 6 `paused`, `approval-denied`,
`cancelled-by-operator`, `retry-by-operator`, `retry-refused`, and the 409 codes of §3.3 on
`operator-refused`; for a failed task the code of command-control's message (`not-verified`, `condition-not-met`, `script-error`,
`script-unavailable`, `step-failed`), else that message's first words joined by `-`.

### 3.3 Actions of increment 6 (operator requests, approvals, loads)

| `event.action` | Level | Application | When |
|---|---|---|---|
| `operator-action` | info | passplan-executive | An operator request was carried out; `passplan.operator-action.record` published (REQ-063). `user.name`, `user.roles`; `details.action` (`contact.hold`, `activity.start`, `prompt.respond`, `approval.grant`, `passplan.pause`, …) and `details.reason`; `labels` carry the scid and the IDs named |
| `operator-refused` | info | passplan-executive | A request was refused with a 409; `event.reason` is the reason code below, `details.text` the explanation. Nothing changed and no record is published |
| `approval-requested` | info | passplan-executive | `approval.request` published at contact.start − 15 min (§4.5): for each hazardous template activity (deadline its earliest start), and once per contact for each hazardous dynamic activity then listed (deadline contact.start, BD-101) |
| `approval-lapsed` | info | passplan-executive | At contact.stop, a dynamic activity's grant for that contact lapsed because the activity didn't run in it (BD-101) |
| `contact-requested` | info | passplan-executive | `contact.request` published for an `spc-load` at risk (REQ-045), once per load |
| `alert-raised` | warn | passplan-executive | New `event.reason` codes: `approval-missing` (a hazardous template activity reached its earliest start, or a hazardous dynamic activity its contact's contact.start, undecided), `load-at-risk` (critical), `contact-held-up` (BD-90) |
| `contact-request-received` | warn | mission-planning | A `contact.request` arrived; the demo plans from its scenario files and adds no contact. `event.reason` `not-planned`; the request's own reason (free text) is in `details.reason`, its window in `details.window_start` and `details.window_end` |

**409 reason codes.** A refused request answers `409 application/problem+json` with
`type` `urn:passplan:problem:<code>`, `detail` `"<code>: <text>"` and `code` (design.md §4.9).

| Code | Meaning |
|---|---|
| `another-contact-commanding` | Another contact's execution holds the spacecraft's command authority (REQ-028) |
| `expired-load` | The `spc-load` named is for a day that has ended (REQ-027, §4.4) |
| `approval-missing` | A hazardous activity has no valid grant for the current contact: none came, or it was denied (REQ-023, D-30). `approval-denied` stays an `event.reason` and an activity's reason, not a 409 code |
| `does-not-fit` | The procedure's expected duration doesn't fit before its bound |
| `outside-scope` | A spacecraft task outside AOS to LOS, or a ground task outside the contact |
| `outside-window` | A dynamic activity started outside the template's dynamic window |
| `constraint-false` | One of the procedure's constraints is false on the current telemetry |
| `activity-invalid` | The activity's procedure is unknown or its arguments don't validate |
| `held` / `not-held` | Hold of a held contact, or resume of one that isn't |
| `not-active` | The contact isn't active (not started yet, or complete) |
| `paused` | An operator start while the spacecraft's passplan is paused |
| `task-running` | Another task of the contact is open |
| `cancel-pending` | A task of the contact waits for its cancel confirmation (start, or a second cancel) |
| `not-running` | Cancel of an activity with nothing to cancel |
| `not-startable` | Start of an activity that is complete or already started |
| `prompt-closed` | Response to a prompt that is no longer open |
| `approval-closed` | Grant or deny of an approval that isn't pending: already decided, missed, lapsed, or after its deadline (a template activity's earliest start, a dynamic activity's contact.start) |

Other answers: 403 `forbidden` (no allowed `X-Demo-Role`, no `X-Demo-User`, or not the Ops
Lead for pause, resume, grant and deny), 404 `<kind>-not-found`, 422 for a bad body.

### 3.4 Actions of passplan-ui (increment 5)

| `event.action` | Level | When |
|---|---|---|
| `state-loaded` | info | The UI's Redis cache was filled from passplan-executive's API at start-up |
| `view-not-loaded` | warn | A screen couldn't be rendered (passplan-executive or Redis unreachable; the page says so), the start-up load failed (retried every 1 to 2 s), or an event couldn't be applied because passplan-executive didn't answer or Redis failed (two messages: `Event not applied: passplan-executive didn't answer`, `Event not applied: Redis error`) |
| `apply-lagging` | warn | An event, or the re-read it asked for, was applied more than 1 s (real) after it reached Kafka (its record's timestamp; events older than the start-up load count from the load). At most one line per 10 s: `event.duration` the longest lag since the last line, `details.late` how many were late, `details.applied` the last one's event type or re-read key, `details.jobs` the re-reads pending (#45) |

`event.reason` codes of passplan-ui (on `view-not-loaded` and `request-failed`), with the
error's own text in `details.reason`: `redis-error` (Redis failed, or no pool connection
came free within 5 s), `executive-unavailable` (passplan-executive didn't answer or answered
with an error), `not-found`, `upstream-unavailable` (an application answered 5xx or didn't
answer), `upstream-refused` (4xx), `connection-failed` and `answer-invalid` (an answer that
couldn't be applied).

Requests are logged as `request-handled` by the shared middleware; `/events` streams are
logged once, when they end. Events the UI can't read are logged by the shared consumer as
`event-ignored` (`invalid-envelope` or `handler-failed`).

### 3.5 Actions of increment 7 (restarts, scenario faults)

| `event.action` | Level | Application | When |
|---|---|---|---|
| `consumer-resumed` | info | every application but sim-clock | A consumer's partitions were assigned (at start, and again after a rebalance). One line per consumer: `details.consumer` (the consumer's name) and `details.offsets`, an object mapping `"<topic>:<partition>"` to the next offset the consumer reads there. `event.outcome` `unknown` (warn) if a group consumer couldn't read its positions within 5 s |
| `consumer-replayed` | info | every application but sim-clock | Same fields as `consumer-resumed`, for a consumer with no saved position by design: it reads a compacted topic from the beginning at every start to rebuild what it keeps in memory (each application's clock follower; passplan-executive's catalog consumer of procedures and templates) |
| `fault-posted` | info | sim-clock | The scenario runner posted a scripted fault and the target answered 2xx. `details`: `index`, `target`, `kind`, `at`, `posted_at` (simulated) and the target's `fault_id` |
| `fault-not-posted` | warn the first time, then debug | sim-clock | A post failed (no answer, 5xx, 408, 409 or 429); it is retried with backoff. `event.reason` `no-answer` or `status-<code>`; `details` as above plus `attempt` and `error` |
| `fault-rejected` | error | sim-clock | The target refused the fault with another 4xx (422: a bad body; 404: an unknown vehicle). Not retried; the entry is `rejected`. `event.reason` `status-<code>` |
| `clock-recovered` | warn | sim-clock | Redis had no anchor at start, so sim-clock took the latest one from the compacted clock topic (design.md §6.8) |

`details` is ECS `flattened`: values are strings, numbers, booleans, or objects and lists of
them (`details.offsets`).

### 3.6 Actions of increment 8

| `event.action` | Level | Application | When |
|---|---|---|---|
| `load-uploaded` | info | passplan-executive | An `spc-load` task passed: the load is recorded as uploaded (REQ-011, BD-107). `labels` carry the contact and `activity_id`, `task_id`; `details.schedule_version` and `details.load_date`. A load whose arguments have no integer `schedule_version` is logged at `warn` with `event.reason` `no-schedule-version` and not recorded |
| `alert-raised` | warn | passplan-executive | `load-at-risk` (critical) also when the spacecraft reports an older `schedule_version` than the uploaded load more than 2 s after the upload, once per load; `labels` carry `activity_id`, `schedule_version` and `reported_schedule_version` |
| `contacts-built` | info | passplan-executive | Also `Contact accepted again: its overlap is gone` with `event.reason` `overlap-gone`: a contact rejected for an overlap got a new scheduled contact execution (REQ-009, BD-105); `labels` carry `scid` and `contact_id`. Nothing is published for it |
| `execution-interrupted` | warn | command-control | Now also `details.transition`: `interruptedRequested` or `interruptedRunning` (`ExecutorRestart`, BD-104) |

**Never logged:** passwords, tokens, connection strings, request or event bodies, and the
values of procedure arguments (their names are fine). The shared logger accepts only the
fields in §2 and drops the rest.

**Logging never blocks an application.** Lines go through a queue of 10,000. If it fills,
new lines are dropped and counted in `log_records_dropped_total`.

## 4. The stack (deferred)

| Part | Setting |
|---|---|
| **Shared logger** | `libs/service-kit`, on Python's `logging` with Elastic's `ecs-logging` formatter. Web server logs use it too |
| **Filebeat** | Reads the Docker log files, mounted read-only, and has no access to the Docker socket. Keeps only lines whose `service.name` is one of our eight applications, so logs of other containers on the laptop are discarded, not sent |
| **Data stream** | `logs-passplan-demo` |
| **Index template** | The fields in §2, with `dynamic: false`: an unknown field is stored but not indexed. `labels.*` is keyword. No replicas, because there is one node |
| **Retention** | New index each day or at 1 GB; deleted after 7 days. Real time, not simulated |
| **Kibana** | One data view, and saved searches for one contact, one trace, and warnings and errors |
| **Security** | Elasticsearch security on. Passwords come from a local `.env` that is never committed; `.env.example` has placeholders. Ports open only on `127.0.0.1`. Filebeat can only write; the Kibana demo user can only read |

Kafka, PostgreSQL, Redis and the stack's own logs aren't collected in v1. Use
`docker compose logs`.

**Watching the pipeline:** the time between `@timestamp` and arrival, rejected documents
and disk use. TC-57 and TC-58 check the stack; TC-56 checks the
format.
