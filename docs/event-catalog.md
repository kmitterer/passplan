# passplan event catalog and topic allocation (proposal)

> **Status: proposal for review.** This catalog is derived from
> `model/behavior.sysml` and `model/structure.sysml` (BD-01 to BD-73). Decisions
> in §5 marked approved are applied to the model. The others are still to be
> reviewed, and nothing here has been applied to `docs/design.md` §2.2 yet.

## 1. Conventions

- **Envelope:** CloudEvents 1.0 (ADR 0003). `type` is the event name below.
  `time` is **simulated** time from sim-clock. `subject` is the SCID when the
  event concerns one spacecraft.
- **Event types** (BD-46): `producer.item.verb.version`, for example
  `mission-planning.contact-schedule.update.v1`. Events are verbs; states are
  adjectives (BD-04). Text and the model use the short form `item.verb`.
- **Topics** (BD-46): the same without the verb, `producer.stream.version`, for
  example `mission-planning.contact-schedule.v1`. Related events share a topic
  so that they stay in order.
- **Producer** is a generic role, never the name of the deployed application.
  Our own applications, `passplan-executive` and `passplan-administrator`, both
  publish as `passplan` (BD-70). The tables name the application that issues each
  event, and the CloudEvents `source` attribute carries it.
- **Version** is the topic's version, shared by every event on it. Optional
  additions keep it; a breaking change creates a new topic version.
- **Keys and ordering:** a topic about spacecraft is keyed by SCID. That keeps
  every event for one spacecraft in order on one partition: for example, a
  `task.execute` always comes before its `task.cancel`.
- **One producer per topic.** That gives clean ACLs and an obvious owner. For
  `passplan` topics the producer is one of its two applications, except
  `passplan.activity.v1`: passplan-executive issues `activity.complete` and
  passplan-administrator `activity.remove` (BD-73).
- **Retention:** 12 h unless stated otherwise. Snapshot topics are compacted.

## 2. Event catalog

### 2.1 Planning and reference data

| Event | Producer | Consumers | Trigger | Payload (main fields) | Model item | Topic |
|---|---|---|---|---|---|---|
| `mission-planning.contact-schedule.update.v1` | mission-planning | passplan-executive, ground | Daily schedule (BD-36), or a replan | scid, schedule_version, horizon, contacts[contact_id, antenna, aos, los, contact_type] | `ContactScheduleUpdate` | `mission-planning.contact-schedule.v1` |
| `mission-planning.activity.add.v1` | mission-planning | passplan-administrator | One activity to put at the end of a list, such as the daily `spc-load` (BD-36, BD-53) | scid, activity_id (idempotency key), procedure_id, arguments{}; the envelope's `time` is when it was added | `ActivityAdd` | `mission-planning.activity.v1` |
| `passplan.activity.complete.v1` | passplan-executive | passplan-administrator, mission-planning | A dynamic activity's task passed (BD-72); sent once per activity | scid, activity_id, procedure_id, contact_id, task_id | `ActivityComplete` | `passplan.activity.v1` |
| `passplan.activity.remove.v1` | passplan-administrator | mission-planning, archive | An operator or external automation removed an activity from a dynamic list (BD-73) | scid, activity_id, procedure_id, actor, reason | `ActivityRemove` | `passplan.activity.v1` |
| `passplan.dynamic-list.update.v1` | passplan-administrator | passplan-executive | The list changed: an activity added by Mission Planning, an operator edit, or a completed activity dropped (BD-51) | scid, list_version, activities[activity_id, procedure_id, arguments{}, added_at (BD-54)] in list order, which is the priority (BD-53), changed_by, reason | `DynamicListUpdate` | `passplan.dynamic-list.v1` |
| `passplan.procedure.update.v1` / `passplan.procedure.retire.v1` | passplan-administrator | passplan-executive, mission-planning, command-control | Procedure added, changed or retired (retire is followed by a tombstone) | procedure_id, version, scope, constraints, expected_duration_s, hazardous | `ProcedureUpdate`; retire: `ProcedureCatalogChange` | `passplan.procedure.v1` |
| `passplan.template.update.v1` / `passplan.template.retire.v1` | passplan-administrator | passplan-executive, mission-planning | Template added, changed or retired | contact_type, version, activities[procedure_id, arguments, earliest_start], dynamic_window | `TemplateUpdate`; retire: `TemplateCatalogChange` | `passplan.template.v1` |
| `command-control.spacecraft-state.report.v1` | command-control | passplan-executive, mission-planning | New decoded telemetry | scid, tx_state, battery, storage, schedule_version, values{} | `SpacecraftState` | `command-control.spacecraft-state.v1` |
| `ground.signal.acquire.v1` / `ground.signal.lose.v1` | ground | passplan-executive (informational, BD-30) | Actual AOS or LOS on an antenna | scid, contact_id, antenna, time | `ContactStatus` | `ground.contact-status.v1` |
| `sim-clock.clock.set.v1` | sim-clock | all | Start, speed change, pause | sim_epoch, wall_anchor, speed, paused | `ClockState` | `sim-clock.clock.v1` |

### 2.2 Task commands and status (passplan-executive and command-control)

Each producer puts all of its task events on its own `task` topic (BD-58).
passplan-executive's other task events are in §2.3.

| Event | Producer | Consumers | Trigger | Payload | Model item | Topic |
|---|---|---|---|---|---|---|
| `passplan.task.execute.v1` | passplan-executive | command-control | A template activity is due, a dynamic activity is selected, or an operator starts one | scid, task_id, execution_id (idempotency key), procedure_id, arguments{}, activity_id, contact_execution_id | `TaskExecute` | `passplan.task.v1` |
| `passplan.task.cancel.v1` | passplan-executive | command-control | Operator cancel, prompt response (retry or cancel), or forced cancel at the task's bound (BD-18) | scid, task_id, execution_id, reason | `TaskCancel` | `passplan.task.v1` |
| `command-control.task.begin.v1` | command-control | passplan-executive | Script loaded; execution starts | scid, task_id, execution_id, step_count | `TaskBegin` | `command-control.task.v1` |
| `command-control.task.advance.v1` | command-control | passplan-executive | A step was verified | ..., step (k of N) | `TaskAdvance` | `command-control.task.v1` |
| `command-control.task.prompt.v1` | command-control | passplan-executive | The procedure asks for direction | ..., prompt_id, text | `TaskPrompt` | `command-control.task.v1` |
| `command-control.task.finish.v1` | command-control | passplan-executive | Execution ended | ..., result (pass, fail, cancelled), message | `TaskFinish` | `command-control.task.v1` |

### 2.3 Contact execution and task state (published by passplan-executive)

Consumers are the archive, external automation and any other observer.
mission-planning also consumes `contact.complete` and `contact.reject`. The UI gets the same changes over server-sent events (REQ-053).

| Event | Trigger | Payload | Model item | Topic |
|---|---|---|---|---|
| `passplan.contact.schedule.v1` | Contact execution created in `scheduled` (OS-01) | scid, contact_execution_id, contact_id, contact_type, aos, los, window, forecast[activity_id, kind (template or dynamic), projected_start] | *new* | `passplan.contact.v1` |
| `passplan.contact.forecast.v1` | Forecast changed: preceding result, new list or new schedule (BD-39, BD-40) | same as `contact.schedule` | *new* | `passplan.contact.v1` |
| `passplan.contact.cancel.v1` | A newer schedule dropped the contact before it started (BD-08) | scid, contact_execution_id, schedule_version | `ContactCancel` | `passplan.contact.v1` |
| `passplan.contact.reject.v1` | Overlaps the previous contact of the same spacecraft (BD-09) | scid, contact_execution_id, overlapped_contact_id | `ContactReject` | `passplan.contact.v1` |
| `passplan.contact.start.v1` / `passplan.contact.stop.v1` | Contact start and stop offsets from the predicted AOS and LOS (BD-11, BD-42) | scid, contact_execution_id | `ContactStart` / `ContactStop` | `passplan.contact.v1` |
| `passplan.contact.hold.v1` / `passplan.contact.resume.v1` | Operator hold or resume accepted (BD-21) | scid, contact_execution_id, actor | `ContactHold` / `ContactResume` | `passplan.contact.v1` |
| `passplan.contact.complete.v1` | Graded or skipped at `contact.stop` (BD-12, BD-42) | scid, contact_execution_id, contact_id, result (pass, fail, skipped), reason, activities[activity_id, result, reason] for every template activity, including those that never started (BD-71) | `ContactComplete` | `passplan.contact.v1` |
| `passplan.task.start.v1` | Task created and `task.execute` published | scid, contact_execution_id, activity_id, kind, task_id, execution_id | *new* | `passplan.task.v1` |
| `passplan.task.prompt.v1` | `command-control.task.prompt` received; responders answer over HTTP | scid, task_id, prompt_id, text | `TaskPromptNotice` | `passplan.task.v1` |
| `passplan.task.stall.v1` / `passplan.task.recover.v1` | Watchdog (BD-43) | scid, task_id, execution_id, since | `ExecutionStall` / `ExecutionRecover` (rename) | `passplan.task.v1` |
| `passplan.task.complete.v1` | Task finished | scid, task_id, activity_id, kind, contact_id, result, reason, executions | `TaskComplete` | `passplan.task.v1` |
| `passplan.approval.request.v1` | Hazardous task, at the approval lead time (REQ-023) | scid, contact_execution_id, activity_id, procedure_id, deadline | *new* | `passplan.contact.v1` |

### 2.4 Requests and alerts (published by passplan-executive)

| Event | Consumers | Trigger | Payload | Model item | Topic |
|---|---|---|---|---|---|
| `passplan.contact.request.v1` | mission-planning | Contact needed, e.g. daily load missing (REQ-045) | scid, reason, window_start, window_end | `ContactRequest` | `passplan.contact-request.v1` |
| `passplan.alert.raise.v1` | operators, automation | Contact rejected, daily load missing, others to be listed | scid, code, severity, message, refs | *new* | `passplan.alert.v1` |

### 2.5 Operator actions

Requests arrive over **HTTP** (OperatorApi), not Kafka. passplan-executive publishes one
audit record per accepted request on `passplan.operator-action.v1`, with type
`operator-action.record` and an `action` field. That way the audit record
never shares a type with the state change it causes (`contact.hold` on
`passplan.contact.v1`, for example).

| `action` | Who | Model item | Resulting state event |
|---|---|---|---|
| `contact.hold` / `contact.resume` | Operator | `ContactHold` / `ContactResume` | `contact.hold` / `contact.resume` |
| `activity.start` | Operator | `ActivityStartCommand` | `task.start` |
| `activity.cancel` | Operator | `CancelCommand` | For a task: `task.cancel`, then `task.complete` once its execution's `task.finish` arrives (BD-57): cancelled, or pass if the execution passed first (BD-60). For a planned template activity: none; its result is in `contact.complete` (BD-71) |
| `prompt.respond` | Operator, automation | `PromptRespond` | `task.cancel`; once the cancelled execution's `task.finish` arrives, `task.start` (retry, BD-56) or `task.complete` (cancel, BD-57) |
| `approval.grant` / `approval.deny` | Ops Lead | (not yet modeled) | none |
| `passplan.pause` / `passplan.resume` | Ops Lead | `PassplanPause` / `PassplanResume` | none (record only) |
| `dynamic-list-mode.set` | Operator | `DynamicListModeSet` | none (record only) |

A request for several spacecraft is **fanned out**: one record per SCID, keyed
by SCID, all sharing a `selection_id`. The `global` key goes away (BD-44).

**Dynamic list edits** go to passplan-administrator over HTTP, not to passplan-executive
(BD-51). Each edit is recorded in the `dynamic-list.update` it causes, with
`changed_by` and `reason`.

### 2.6 Internal, never published

`activity.due`, `activity.select`, `activity.delist`, and the command-control internals
`ScriptLoad`, `ScriptFail`, `StepVerify` and `StepFail`.

## 3. Topic allocation

Every name gains its producer's role (BD-46). The last column lists other changes.

| Topic | Producer | Consumers | Key | Retention | Change from design §2.2 |
|---|---|---|---|---|---|
| `mission-planning.contact-schedule.v1` | mission-planning | passplan-executive, ground | SCID | compacted | none |
| `mission-planning.activity.v1` | mission-planning | passplan-administrator | SCID | **7 d** | **new**: replaces `dynamic-list.v1`. Not compacted, because every addition counts (BD-53) |
| `passplan.activity.v1` | passplan-executive (`complete`), passplan-administrator (`remove`) | passplan-administrator, mission-planning, archive | SCID | **7 d** | **new**: what became of each dynamic activity (BD-72, BD-73) |
| `passplan.dynamic-list.v1` | passplan-administrator | passplan-executive | SCID | compacted | **new**: passplan-executive's only source of dynamic lists (BD-51) |
| `passplan.procedure.v1` | passplan-administrator | passplan-executive, mission-planning, command-control | procedure ID | compacted | was `procedure-catalog.v1` (BD-62) |
| `passplan.template.v1` | passplan-administrator | passplan-executive, mission-planning | contact type | compacted | was `template-catalog.v1` (BD-62); key was template name (BD-03: one template per type) |
| `command-control.spacecraft-state.v1` | command-control | passplan-executive, mission-planning | SCID | compacted | none |
| `ground.contact-status.v1` | ground | passplan-executive | SCID | 12 h | none |
| `sim-clock.clock.v1` | sim-clock | all | `clock` | compacted | none |
| `passplan.task.v1` | passplan-executive | command-control, archive, automation, observers | SCID | 12 h | **new**: all of passplan-executive's task events: the requests half of `procedure-run.v1`, and the task states from `pass.v1` (BD-58) |
| `command-control.task.v1` | command-control | passplan-executive | SCID | 12 h | **new**: replaces `procedure-run.v1` |
| `passplan.contact.v1` | passplan-executive | mission-planning, archive, automation, observers | SCID | 12 h | **new** (BD-63): contact and approval events; with `passplan.task.v1`, replaces `pass.v1` |
| `passplan.contact-request.v1` | passplan-executive | mission-planning | SCID | 12 h | none |
| `passplan.operator-action.v1` | passplan-executive | archive, observers | SCID | 12 h | `global` key removed; per-SCID fan-out |
| `passplan.alert.v1` | passplan-executive | operators, automation | SCID | 12 h | none |
| ~~`spc-load.v1`~~ | | | | | **retired**: the load is a file path argument (BD-37) |
| ~~`spacecraft-mode.v1`~~ | | | | | **retired**: spacecraft modes are out of scope (BD-45) |
| ~~`procedure-run.v1`~~ | | | | | **retired**: split into `passplan.task.v1` and `command-control.task.v1` |
| ~~`pass.v1`~~ | | | | | **retired**: split into `passplan.contact.v1` and `passplan.task.v1` |

The emulated RF topics (`command-control.uplink.v1`, `ground.space-uplink.v1`, `spacecraft.space-downlink.v1`,
`ground.downlink.v1`) change only by gaining the prefix.

## 4. Why this allocation

- **Each producer has one `task` topic** (BD-58). `passplan.task.v1` holds
  every task event passplan-executive publishes, and `command-control.task.v1` every
  one command-control publishes. Each `task` topic has one producer, and
  command-control never reads its own output.
- **command-control acts only on `task.execute` and `task.cancel`** and ignores
  the other event types on `passplan.task.v1`.
- **Contact and task events are in separate streams.** Kafka keeps order within a
  topic, not across topics, so the archive or automation rebuilds the as-run by
  joining them on `contact_execution_id`, which `task.execute` carries, and
  the events' times.
- **One source for dynamic lists.** passplan-executive reads only passplan-administrator's list,
  so it never has to merge Mission Planning's additions with operator edits.
- **passplan-administrator and Mission Planning read no task events.** Only
  passplan-executive knows which task ran which activity, so it reports a completed
  dynamic activity to both, by activity ID (BD-72).
- **One topic for what became of an activity.** `activity.complete` and
  `activity.remove` share `passplan.activity.v1`, so Mission Planning reads one topic.
  Their two issuers aren't ordered with each other: if an operator removes an
  activity whose task is running, a `complete` can follow the `remove`, and the pass
  still counts.
- **7-day retention** of additions, completions and removals means an outage longer
  than the daily cycle can't lose one, or leave a completed activity, such as a
  load, on the list.
- **SCID keys everywhere** except reference data. Ordering matters per
  spacecraft, and partitions scale with the constellation.

## 5. Decisions to review

| # | Proposal | Affects |
|---|---|---|
| E-1 | **Approved (BD-46), and applied here and in behavior.sysml.** Event types `producer.item.verb.version`, topics without the verb; `schedule.receive` is now `contact-schedule.update` and `dynamiclist.receive` is now `dynamic-list.update` | behavior.sysml, design §2.2 |
| E-2 | Watchdog events passplan-executive publishes become `task.stall` / `task.recover`; every other task event is already `task.*` (BD-58), so these would be the only `execution.*` names left | behavior.sysml, BD-43, REQ-031, CONOPS |
| E-3 | Operator commands are `activity.start` and `activity.cancel`; `task.cancel` is only passplan-executive to command-control. This resolves the `CancelCommand` vs `task.cancel` naming | behavior.sysml |
| E-4 | **Approved (BD-58), and applied here and in behavior.sysml.** `procedure-run.v1` becomes `passplan.task.v1`, for every task event passplan-executive publishes, and `command-control.task.v1`, for every one command-control publishes | behavior.sysml, design §2.2 |
| E-5 | Replace the rest of `pass.v1` with `passplan.contact.v1` (contact and approval events; topic name approved, BD-63). Task events go to `passplan.task.v1` (E-4) | design §2.2 |
| E-6 | Operator actions over HTTP only; audit records typed `operator-action.record`; selections fanned out per SCID | design §2.2, §2.3 |
| E-7 | Retire `spc-load.v1` and `spacecraft-mode.v1` | design §2.2, §2.2 retraction notes |
| E-8 | `passplan.template.v1` keyed by contact type | design §2.2 |
| E-9 | Add model items for the events marked *new* | behavior.sysml |
| E-10 | **Approved as `activity.add` (BD-64), and applied here and in behavior.sysml.** One activity per event, on `mission-planning.activity.v1` (7 d, not compacted). It replaces `dynamic-list.update`, whose complete list no longer fits a first in, first out list (BD-53) | behavior.sysml (applied), design §2.2 |
| E-11 | Drop `passplan.task.start.v1`: it is published together with `task.execute`, now on the same topic, with nearly the same content (BD-58) | behavior.sysml |
| E-12 | **Replaced by BD-72.** passplan-executive issues `passplan.activity.complete.v1` to passplan-administrator and Mission Planning; there is no relay | behavior.sysml (applied) |
| E-13 | **Reversed by BD-72.** `activity.complete` is sent for dynamic activities, and only for them | behavior.sysml, REQ-037, REQ-104 |
| E-14 | **Approved (BD-71), and applied here and in behavior.sysml.** No `activity.complete` for template activities; list every template activity's result in `contact.complete` | behavior.sysml, §2.3, §3 |
| E-15 | **Approved (BD-73), and applied here and in behavior.sysml.** The event for an activity an operator removed is named `passplan.activity.remove.v1`. passplan-executive's internal trigger of that name is now `activity.delist` | behavior.sysml (applied) |

Once these are approved: update `docs/design.md` §2.2 and §2.3 (and drop its
out-of-date banner for those sections), the event items in `behavior.sysml`,
the indicative event names in the CONOPS (OS-01 still says
`contact-execution.schedule|update|cancel`), and validate.
