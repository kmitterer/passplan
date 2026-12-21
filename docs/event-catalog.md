# passplan event catalog and topic allocation (proposal)

> **Status: proposal for review.** This catalog is derived from
> `model/behavior.sysml` and `model/structure.sysml` (BD-01 to BD-47). E-1
> is approved and applied to the model. E-2 to E-9 (§5) are still to be reviewed,
> and nothing here has been applied to `docs/design.md` §2.2 yet.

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
  The one exception is `passplan`, which publishes under its own name.
- **Version** is the topic's version, shared by every event on it. Optional
  additions keep it; a breaking change creates a new topic version.
- **Keys and ordering:** a topic about spacecraft is keyed by SCID. That keeps
  every event for one spacecraft in order on one partition: for example, a
  `task.execute` always comes before its `task.cancel`.
- **One producer per topic.** That gives clean ACLs and an obvious owner.
- **Retention:** 12 h unless stated otherwise. Snapshot topics are compacted.

## 2. Event catalog

### 2.1 Planning and reference data (into passplan)

| Event | Producer | Consumers | Trigger | Payload (main fields) | Model item | Topic |
|---|---|---|---|---|---|---|
| `mission-planning.contact-schedule.update.v1` | mission-planning | passplan, ground | Daily schedule (BD-36), or a replan | scid, schedule_version, horizon, contacts[contact_id, antenna, aos, los, contact_type] | `ContactScheduleUpdate` | `mission-planning.contact-schedule.v1` |
| `mission-planning.dynamic-list.update.v1` | mission-planning | passplan | Activities added or reordered, including the daily `spc-load` (BD-36, BD-37) | scid, list_version, activities[activity_id, procedure_id, arguments{}] in priority order | `DynamicListUpdate` | `mission-planning.dynamic-list.v1` |
| `procedure-manager.procedure.publish.v1` / `procedure-manager.procedure.retire.v1` | procedure-manager | passplan, mission-planning, command-control | Procedure added, changed or retired (retire is followed by a tombstone) | procedure_id, version, scope, constraints, expected_duration_s, hazardous | `ProcedureCatalogChange` | `procedure-manager.procedure-catalog.v1` |
| `procedure-manager.template.publish.v1` / `procedure-manager.template.retire.v1` | procedure-manager | passplan, mission-planning | Template added, changed or retired | contact_type, version, activities[procedure_id, arguments, earliest_start], dynamic_window | `TemplateCatalogChange` | `procedure-manager.template-catalog.v1` |
| `command-control.spacecraft-state.report.v1` | command-control | passplan, mission-planning | New decoded telemetry | scid, tx_state, battery, storage, schedule_version, values{} | `SpacecraftState` | `command-control.spacecraft-state.v1` |
| `ground.signal.acquire.v1` / `ground.signal.lose.v1` | ground | passplan (informational, BD-30) | Actual AOS or LOS on an antenna | scid, contact_id, antenna, time | `ContactStatus` | `ground.contact-status.v1` |
| `sim-clock.clock.set.v1` | sim-clock | all | Start, speed change, pause | sim_epoch, wall_anchor, speed, paused | `ClockState` | `sim-clock.clock.v1` |

### 2.2 Task executions (passplan and command-control)

| Event | Producer | Consumers | Trigger | Payload | Model item | Topic |
|---|---|---|---|---|---|---|
| `passplan.task.execute.v1` | passplan | command-control | A template activity is due, a dynamic activity is selected, or an operator starts one | scid, task_id, execution_id (idempotency key), procedure_id, arguments{}, activity_id, contact_execution_id | `TaskExecute` | `passplan.task-command.v1` |
| `passplan.task.cancel.v1` | passplan | command-control | Operator cancel, prompt response (retry or cancel), or forced cancel at the task's bound (BD-18) | scid, task_id, execution_id, reason | `TaskCancel` | `passplan.task-command.v1` |
| `command-control.execution.begin.v1` | command-control | passplan | Script loaded; execution starts | scid, task_id, execution_id, step_count | `ExecutionBegin` | `command-control.task-execution.v1` |
| `command-control.execution.advance.v1` | command-control | passplan | A step was verified | ..., step (k of N) | `ExecutionAdvance` | `command-control.task-execution.v1` |
| `command-control.execution.prompt.v1` | command-control | passplan | The procedure asks for direction | ..., prompt_id, text | `ExecutionPrompt` | `command-control.task-execution.v1` |
| `command-control.execution.finish.v1` | command-control | passplan | Execution ended | ..., result (pass, fail, cancelled), message | `ExecutionFinish` | `command-control.task-execution.v1` |

### 2.3 Contact execution state (published by passplan)

Consumers are the archive, external automation and any other observer. The UI
gets the same changes over server-sent events (REQ-053).

| Event | Trigger | Payload | Model item | Topic |
|---|---|---|---|---|
| `passplan.contact.schedule.v1` | Contact execution created in `scheduled` (OS-01) | scid, contact_execution_id, contact_id, contact_type, aos, los, window, forecast[activity_id, kind (template or dynamic), projected_start] | *new* | `passplan.contact-execution.v1` |
| `passplan.contact.forecast.v1` | Forecast changed: preceding result, new list or new schedule (BD-39, BD-40) | same as `contact.schedule` | *new* | `passplan.contact-execution.v1` |
| `passplan.contact.cancel.v1` | A newer schedule dropped the contact before it started (BD-08) | scid, contact_execution_id, schedule_version | `ContactCancel` | `passplan.contact-execution.v1` |
| `passplan.contact.reject.v1` | Overlaps the previous contact of the same spacecraft (BD-09) | scid, contact_execution_id, overlapped_contact_id | `ContactReject` | `passplan.contact-execution.v1` |
| `passplan.contact.start.v1` / `passplan.contact.stop.v1` | Contact start and stop offsets from the predicted AOS and LOS (BD-11, BD-42) | scid, contact_execution_id | `ContactStart` / `ContactStop` | `passplan.contact-execution.v1` |
| `passplan.contact.hold.v1` / `passplan.contact.resume.v1` | Operator hold or resume accepted (BD-21) | scid, contact_execution_id, actor | `ContactHold` / `ContactResume` | `passplan.contact-execution.v1` |
| `passplan.contact.complete.v1` | Graded or skipped at `contact.stop` (BD-12, BD-42) | scid, contact_execution_id, result (pass, fail, skipped), reason | *new* | `passplan.contact-execution.v1` |
| `passplan.activity.complete.v1` | Template activity resolved, including one that never ran (cancelled, reason such as "paused") | scid, contact_execution_id, activity_id, result, reason | *new* | `passplan.contact-execution.v1` |
| `passplan.task.start.v1` | Task created and `task.execute` published | scid, contact_execution_id, activity_id, kind, task_id, execution_id | *new* | `passplan.contact-execution.v1` |
| `passplan.task.prompt.v1` | `execution.prompt` received; responders answer over HTTP | scid, task_id, prompt_id, text | *new* | `passplan.contact-execution.v1` |
| `passplan.task.stall.v1` / `passplan.task.recover.v1` | Watchdog (BD-43) | scid, task_id, execution_id, since | `ExecutionStall` / `ExecutionRecover` (rename) | `passplan.contact-execution.v1` |
| `passplan.task.complete.v1` | Task finished | scid, task_id, activity_id, result, reason, executions | `TaskComplete` (now published) | `passplan.contact-execution.v1` |
| `passplan.approval.request.v1` | Hazardous task, at the approval lead time (REQ-023) | scid, contact_execution_id, activity_id, procedure_id, deadline | *new* | `passplan.contact-execution.v1` |

### 2.4 Dynamic list feedback, requests and alerts (published by passplan)

| Event | Consumers | Trigger | Payload | Model item | Topic |
|---|---|---|---|---|---|
| `passplan.dynamic-activity.complete.v1` | mission-planning | Its task passed, so it leaves the list (REQ-037) | scid, activity_id, task_id | *new* | `passplan.dynamic-activity.v1` |
| `passplan.dynamic-activity.remove.v1` | mission-planning | Removed by an operator or external automation (BD-26) | scid, activity_id, actor | *new* (`ActivityRemove` is the inbound request) | `passplan.dynamic-activity.v1` |
| `passplan.contact.request.v1` | mission-planning | Contact needed, e.g. daily load missing (REQ-045) | scid, reason, window_start, window_end | `ContactRequest` | `passplan.contact-request.v1` |
| `passplan.alert.raise.v1` | operators, automation | Contact rejected, daily load missing, others to be listed | scid, code, severity, message, refs | *new* | `passplan.alert.v1` |

### 2.5 Operator actions

Requests arrive over **HTTP** (OperatorApi), not Kafka. passplan publishes one
audit record per accepted request on `passplan.operator-action.v1`, with type
`operator-action.record` and an `action` field. That way the audit record
never shares a type with the state change it causes (`contact.hold` on
`passplan.contact-execution.v1`, for example).

| `action` | Who | Model item | Resulting state event |
|---|---|---|---|
| `contact.hold` / `contact.resume` | Operator | `ContactHold` / `ContactResume` | `contact.hold` / `contact.resume` |
| `activity.start` | Operator | `ActivityStartCommand` | `task.start` |
| `activity.cancel` | Operator | `CancelCommand` | `task.complete` (cancelled) or `activity.complete` (cancelled) |
| `activity.remove` | Operator, automation | `ActivityRemove` | `dynamic-activity.remove` |
| `dynamic-list.edit` | Operator, automation (manual mode) | (not yet modeled) | none |
| `prompt.respond` | Operator, automation | `PromptRespond` | `task.cancel`, then `task.start` on retry |
| `approval.grant` / `approval.deny` | Ops Lead | (not yet modeled) | none |
| `passplan.pause` / `passplan.resume` | Ops Lead | `PassplanPause` / `PassplanResume` | none (record only) |
| `dynamic-list-mode.set` | Operator | `DynamicListModeSet` | none (record only) |

A request for several spacecraft is **fanned out**: one record per SCID, keyed
by SCID, all sharing a `selection_id`. The `global` key goes away (BD-44).

### 2.6 Internal, never published

`activity.due`, `activity.select`, and the command-control internals
`ScriptLoad`, `ScriptFail`, `StepVerify` and `StepFail`.

## 3. Topic allocation

Every name gains its producer's role (BD-46). The last column lists other changes.

| Topic | Producer | Consumers | Key | Retention | Change from design §2.2 |
|---|---|---|---|---|---|
| `mission-planning.contact-schedule.v1` | mission-planning | passplan, ground | SCID | compacted | none |
| `mission-planning.dynamic-list.v1` | mission-planning | passplan | SCID | compacted | none |
| `procedure-manager.procedure-catalog.v1` | procedure-manager | passplan, mission-planning, command-control | procedure ID | compacted | none |
| `procedure-manager.template-catalog.v1` | procedure-manager | passplan, mission-planning | contact type | compacted | key was template name (BD-03: one template per type) |
| `command-control.spacecraft-state.v1` | command-control | passplan, mission-planning | SCID | compacted | none |
| `ground.contact-status.v1` | ground | passplan | SCID | 12 h | none |
| `sim-clock.clock.v1` | sim-clock | all | `clock` | compacted | none |
| `passplan.task-command.v1` | passplan | command-control | SCID | 12 h | **new**: requests half of `procedure-run.v1` |
| `command-control.task-execution.v1` | command-control | passplan | SCID | 12 h | **new**: replaces `procedure-run.v1` |
| `passplan.contact-execution.v1` | passplan | archive, automation, observers | SCID | 12 h | **new**: replaces `pass.v1` |
| `passplan.dynamic-activity.v1` | passplan | mission-planning | SCID | **7 d** | **new**: completions move off `pass.v1` |
| `passplan.contact-request.v1` | passplan | mission-planning | SCID | 12 h | none |
| `passplan.operator-action.v1` | passplan | archive, observers | SCID | 12 h | `global` key removed; per-SCID fan-out |
| `passplan.alert.v1` | passplan | operators, automation | SCID | 12 h | none |
| ~~`spc-load.v1`~~ | | | | | **retired**: the load is a file path argument (BD-37) |
| ~~`spacecraft-mode.v1`~~ | | | | | **retired**: spacecraft modes are out of scope (BD-45) |
| ~~`procedure-run.v1`~~ | | | | | **retired**: split into `passplan.task-command.v1` and `command-control.task-execution.v1` |
| ~~`pass.v1`~~ | | | | | **retired**: split into `passplan.contact-execution.v1` and `passplan.dynamic-activity.v1` |

The emulated RF topics (`command-control.uplink.v1`, `ground.space-uplink.v1`, `spacecraft.space-downlink.v1`,
`ground.downlink.v1`) change only by gaining the prefix.

## 4. Why this allocation

- **Commands and status are split** (`task-command` and `task-execution`), so
  each topic has one producer. command-control also never reads its own
  output.
- **One topic for contact execution state.** Contact, activity and task events
  for a spacecraft stay in one ordered stream. The archive or automation can
  rebuild the as-run from it alone.
- **Dynamic list feedback is separate.** Mission Planning reads only what it
  needs. The 7-day retention means a Mission Planning outage longer than the
  daily cycle can't cause a completed activity, such as a load, to be listed
  again.
- **SCID keys everywhere** except reference data. Ordering matters per
  spacecraft, and partitions scale with the constellation.

## 5. Decisions to review

| # | Proposal | Affects |
|---|---|---|
| E-1 | **Approved (BD-46), and applied here and in behavior.sysml.** Event types `producer.item.verb.version`, topics without the verb; `schedule.receive` is now `contact-schedule.update` and `dynamiclist.receive` is now `dynamic-list.update` | behavior.sysml, design §2.2 |
| E-2 | Watchdog events passplan publishes become `task.stall` / `task.recover`; the `execution.*` names stay command-control's | behavior.sysml, BD-43, REQ-031, CONOPS |
| E-3 | Operator commands are `activity.start` and `activity.cancel`; `task.cancel` is only passplan to command-control. This resolves the `CancelCommand` vs `task.cancel` naming | behavior.sysml |
| E-4 | Split `procedure-run.v1` into `passplan.task-command.v1` and `command-control.task-execution.v1` | design §2.2 |
| E-5 | Replace `pass.v1` with `passplan.contact-execution.v1` and `passplan.dynamic-activity.v1` (7 d retention) | design §2.2 |
| E-6 | Operator actions over HTTP only; audit records typed `operator-action.record`; selections fanned out per SCID | design §2.2, §2.3 |
| E-7 | Retire `spc-load.v1` and `spacecraft-mode.v1` | design §2.2, §2.2 retraction notes |
| E-8 | `procedure-manager.template-catalog.v1` keyed by contact type | design §2.2 |
| E-9 | Add model items for the events marked *new* | behavior.sysml |

Once these are approved: update `docs/design.md` §2.2 and §2.3 (and drop its
out-of-date banner for those sections), the event items in `behavior.sysml`,
the indicative event names in the CONOPS (OS-01 still says
`contact-execution.schedule|update|cancel`), and validate.
