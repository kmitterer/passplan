# passplan event catalog and topic allocation

> **Status: approved for the build (2026-12-21).** Derived from `model/behavior.sysml` and
> `model/structure.sysml` (BD-01 to BD-98). Every decision in §5 is settled and applied to
> the model and to `docs/design.md` §2. Field conventions are in `docs/design.md` §2.4.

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
  `passplan` topics the producer is one of its two applications. The one exception,
  `passplan.activity.v1` with `activity.complete` from passplan-executive and
  `activity.remove` from passplan-administrator, was removed by BD-103:
  `activity.remove` now has its own topic, `passplan-administrator.activity.v1`. Its
  producer role names the application, so its type is
  `passplan-administrator.activity.remove.v1` (BD-46; lead decision D-29).
- **Retention:** 12 h unless stated otherwise. Snapshot topics are compacted.

## 2. Event catalog

### 2.1 Planning and reference data

| Event | Producer | Consumers | Trigger | Payload (main fields) | Model item | Topic |
|---|---|---|---|---|---|---|
| `mission-planning.contact-schedule.update.v1` | mission-planning | passplan-executive, ground, passplan-ui | Daily schedule (BD-36), or a replan | scid, schedule_version, horizon, contacts[contact_id, antenna, aos, los, contact_type]; `contact_id` is `c-<16 lowercase hex>`, the same in every version (REQ-065) | `ContactScheduleUpdate` | `mission-planning.contact-schedule.v1` |
| `mission-planning.activity.add.v1` | mission-planning | passplan-administrator | One activity to put at the end of a list, such as the daily `spc-load` (BD-36, BD-53) | scid, activity_id (idempotency key), procedure_id, arguments{}; the envelope's `time` is when it was added | `ActivityAdd` | `mission-planning.activity.v1` |
| `passplan.activity.complete.v1` | passplan-executive | passplan-administrator, mission-planning | A dynamic activity's task passed (BD-72); sent once per activity | scid, activity_id, procedure_id, contact_id, task_id | `ActivityComplete` | `passplan.activity.v1` |
| `passplan-administrator.activity.remove.v1` | passplan-administrator | mission-planning | An operator removed an activity from a dynamic list (BD-73) | scid, activity_id, procedure_id, actor, reason | `ActivityRemove` | `passplan-administrator.activity.v1` (BD-103) |
| `passplan.dynamic-list.update.v1` | passplan-administrator | passplan-executive, passplan-ui | The list changed: an activity added by Mission Planning, an operator edit, or a completed activity dropped (BD-51) | scid, list_version, activities[activity_id, procedure_id, arguments{}, added_at (BD-54), source] in list order, which is the priority (BD-53), change{kind, activity_id}, changed_by, reason (design §5.2) | `DynamicListUpdate` | `passplan.dynamic-list.v1` |
| `passplan.procedure.update.v1` / `passplan.procedure.retire.v1` | passplan-administrator | passplan-executive, mission-planning, command-control | Procedure added, changed or retired (retire is followed by a tombstone) | update: procedure_id, version, revision, description, scope, arguments[], constraints[], expected_duration_s, hazardous; retire: procedure_id, version, revision (design §5.2) | `ProcedureUpdate`; retire: `ProcedureCatalogChange` | `passplan.procedure.v1` |
| `passplan.template.update.v1` / `passplan.template.retire.v1` | passplan-administrator | passplan-executive, mission-planning | Template added, changed or retired | update: contact_type, version, revision, description, activities[activity_id, procedure_id, arguments{}, earliest_start], dynamic_window; retire: contact_type, version, revision (design §5.2) | `TemplateUpdate`; retire: `TemplateCatalogChange` | `passplan.template.v1` |
| `command-control.spacecraft-state.report.v1` | command-control | passplan-executive, mission-planning, passplan-ui | New decoded telemetry, one per frame | scid, sampled_at, tx_state, battery_soc, storage_used_pct, schedule_version, values{} (design §6.3) | `SpacecraftState` | `command-control.spacecraft-state.v1` |
| `ground.signal.acquire.v1` / `ground.signal.lose.v1` | ground | passplan-executive (informational, BD-30), passplan-ui | Actual AOS or LOS on an antenna | scid, contact_id, antenna, time | `ContactStatus` | `ground.contact-status.v1` |
| `sim-clock.clock.set.v1` | sim-clock | all | Start, speed change, pause | sim_epoch, wall_anchor, speed, paused, clock_version | `ClockState` | `sim-clock.clock.v1` |

### 2.2 Task commands and status (passplan-executive and command-control)

Each producer puts all of its task events on its own `task` topic (BD-58).
passplan-executive's other task events are in §2.3.

| Event | Producer | Consumers | Trigger | Payload | Model item | Topic |
|---|---|---|---|---|---|---|
| `passplan.task.execute.v1` | passplan-executive | command-control, passplan-ui | A template activity is due, a dynamic activity is selected, an operator starts one, or a retry starts a new execution of the same task once the old one has finished (BD-56) | scid, task_id, execution_id (idempotency key), procedure_id, arguments{}, activity_id, kind (template or dynamic, BD-79), contact_execution_id | `TaskExecute` | `passplan.task.v1` |
| `passplan.task.cancel.v1` | passplan-executive | command-control, passplan-ui | Operator cancel, prompt response (retry or cancel), or forced cancel at the task's bound (BD-18) | scid, task_id, execution_id, reason | `TaskCancel` | `passplan.task.v1` |
| `command-control.task.begin.v1` | command-control | passplan-executive, passplan-ui | Script loaded; execution starts | scid, task_id, execution_id, step_count | `TaskBegin` | `command-control.task.v1` |
| `command-control.task.advance.v1` | command-control | passplan-executive, passplan-ui | A step was verified | ..., step (k of N), step_count | `TaskAdvance` | `command-control.task.v1` |
| `command-control.task.prompt.v1` | command-control | passplan-executive | The procedure asks for direction | ..., prompt_id, failed_step (only if a step failed, BD-87), text | `TaskPrompt` | `command-control.task.v1` |
| `command-control.task.finish.v1` | command-control | passplan-executive | Execution ended | ..., result (pass, fail, cancelled), step (last verified step, 0 if none), failed_step (only if a step failed, BD-78), message | `TaskFinish` | `command-control.task.v1` |

### 2.3 Contact execution and task state (published by passplan-executive)

The v1 consumer is passplan-ui (BD-74, REQ-053). Later versions can add consumers, such
as an archive (BD-84) or external automation (BD-80), without changing the events.
mission-planning also consumes `contact.complete`, and with passplan-administrator
`activity.complete`, through the narrower `ActivityOutcomeFeed` of the model; neither reads
any other event of these topics (BD-103).
Contact events carry Mission Planning's `contact_id`, so the UI can match them to the
contacts it lists from the schedule (BD-75). These are
as-run results. Predictions never go on these topics (BD-76, §2.4).

| Event | Trigger | Payload | Model item | Topic |
|---|---|---|---|---|
| `passplan.contact.reject.v1` | Overlaps the previous contact of the same spacecraft (BD-09), or its contact type has no template | scid, contact_execution_id, contact_id, reason (`overlap` or `template-missing`), overlapped_contact_id (overlap only) | `ContactReject` | `passplan.contact.v1` |
| `passplan.contact.start.v1` / `passplan.contact.stop.v1` | Contact start and stop offsets from the predicted AOS and LOS (BD-11, BD-42) | scid, contact_execution_id, contact_id | `ContactStart` / `ContactStop` | `passplan.contact.v1` |
| `passplan.contact.hold.v1` / `passplan.contact.resume.v1` | Operator hold or resume accepted (BD-21) | scid, contact_execution_id, contact_id, actor | `ContactHoldNotice` / `ContactResumeNotice` | `passplan.contact.v1` |
| `passplan.contact.complete.v1` | Graded or skipped at `contact.stop` (BD-12, BD-42) | scid, contact_execution_id, contact_id, result (pass, fail, skipped), reason, activities[activity_id, result, reason] for every template activity, including those that never started (BD-71) | `ContactComplete` | `passplan.contact.v1` |
| `passplan.task.prompt.v1` | `command-control.task.prompt` received; responders answer over HTTP | scid, task_id, execution_id, prompt_id, failed_step (only if a step failed, BD-87), text | `TaskPromptNotice` | `passplan.task.v1` |
| `passplan.task.stall.v1` / `passplan.task.recover.v1` | Watchdog (BD-43): no begin, progress or cancel confirmation for 30 s / the task goes on. If it completes instead, `task.complete` ends the stall | scid, task_id, execution_id, since; stall also waiting_for (begin, advance, finish, BD-89) | `TaskStall` / `TaskRecover` | `passplan.task.v1` |
| `passplan.task.complete.v1` | Task finished | scid, task_id, activity_id, kind, contact_id, result, failed_step (only if a step failed, BD-78), reason, executions (count of executions, BD-56) | `TaskComplete` | `passplan.task.v1` |
| `passplan.approval.request.v1` | Hazardous activity, once per contact, at the approval lead time before that contact's `contact.start` (REQ-023, BD-101) | scid, contact_execution_id, contact_id, approval_id, activity_id, procedure_id, deadline (template: the activity's earliest start; dynamic: the contact's `contact.start`) | `ApprovalRequest` | `passplan.contact.v1` |

### 2.4 Requests, alerts and forecasts (published by passplan-executive)

| Event | Consumers | Trigger | Payload | Model item | Topic |
|---|---|---|---|---|---|
| `passplan.contact.request.v1` | mission-planning | Contact needed, e.g. daily load missing (REQ-045) | scid, reason, window_start, window_end | `ContactRequest` | `passplan.contact-request.v1` |
| `passplan.alert.raise.v1` | passplan-ui | One of the codes in `docs/design.md` §4.5: contact rejected, template missing, activity invalid, daily load at risk (no contact left before its day, or uploaded but not active, BD-107), contact held up (BD-90), approval missing | scid, alert_id, code, severity, message, refs{contact_id, activity_id, ...} | `AlertRaise` | `passplan.alert.v1` |
| `passplan.forecast.update.v1` | passplan-ui (on request) | Forecast recomputed in the background after a new schedule, template, dynamic list or task result (REQ-055, BD-76) | scid, computed_at, schedule_version, list_version, contacts[contact_id, activities[activity_id, kind (template or dynamic), projected_start, projected_end, or why it won't fit; hazardous, approval]] | `ForecastUpdate` | `passplan.forecast.v1` |

### 2.5 Operator actions

Requests arrive over **HTTP** (OperatorApi), not Kafka. passplan-executive publishes one
audit record per accepted request on `passplan.operator-action.v1`, with type
`operator-action.record` and an `action` field. That way the audit record
never shares a type with the state change it causes (`contact.hold` on
`passplan.contact.v1`, for example).

| `action` | Who | Model item | Resulting state event |
|---|---|---|---|
| `contact.hold` / `contact.resume` | Operator | `ContactHold` / `ContactResume` | `contact.hold` / `contact.resume` |
| `activity.start` | Operator | `ActivityStartCommand` | `task.execute` |
| `activity.cancel` | Operator | `CancelCommand` | For a task: `task.cancel`, then `task.complete` once its execution's `task.finish` arrives (BD-57): cancelled, or pass if the execution passed first (BD-60). For a planned template activity: none; its result is in `contact.complete` (BD-71) |
| `prompt.respond` | Operator | `PromptRespond` | `task.cancel`; once the cancelled execution's `task.finish` arrives, `task.execute` (retry, BD-56) or `task.complete` (cancel, BD-57). A retry that fails the pre-start checks is refused (BD-85) |
| `approval.grant` / `approval.deny` | Ops Lead | `ApprovalDecision` | none; a denied template activity is cancelled, a denied dynamic activity stays on the list but doesn't start in that contact (design §4.5, BD-101) |
| `passplan.pause` / `passplan.resume` | Ops Lead | `PassplanPause` / `PassplanResume` | none (record only) |
| `dynamic-list-mode.set` | Operator | `DynamicListModeSet` | none (record only) |

A request for several spacecraft is **fanned out**: one record per SCID, keyed
by SCID, all sharing a `selection_id`. The `global` key goes away (BD-44).

**Request/notice pairs (BD-109).** A request and the notice that it was applied may share
an event name; the producer and the topic tell them apart, and nothing is renamed:

| Name | Request (asks for it) | Notice (it happened) | Model items |
|---|---|---|---|
| `contact.hold` | Operator action `contact.hold` (HTTP, recorded on `passplan.operator-action.v1`) | `passplan.contact.hold.v1` on `passplan.contact.v1` | `ContactHold` / `ContactHoldNotice` |
| `contact.resume` | Operator action `contact.resume` (HTTP, recorded on `passplan.operator-action.v1`) | `passplan.contact.resume.v1` on `passplan.contact.v1` | `ContactResume` / `ContactResumeNotice` |
| `task.prompt` | `command-control.task.prompt.v1` on `command-control.task.v1`: the procedure asks for direction | `passplan.task.prompt.v1` on `passplan.task.v1`: passplan-executive accepted it for the current execution and operators may answer | `TaskPrompt` / `TaskPromptNotice` |

A consumer subscribes by topic, so it never mistakes one for the other. Only the notice is
for passplan-ui and other observers; only the request is acted on.

**Dynamic list edits** go to passplan-administrator over HTTP, not to passplan-executive
(BD-51). Each edit is recorded in the `dynamic-list.update` it causes, with
`changed_by` and `reason`.

### 2.6 Internal, never published

`contact.cancel` (derived from a newer schedule, BD-82), `activity.due`, `activity.select`,
`activity.delist`, `approval.deadline` (BD-101), and the command-control internals
`ScriptLoad`, `ScriptFail`, `StepVerify` and `StepFail`.

### 2.7 What passplan-ui consumes

passplan-ui reads events directly from Kafka to keep the operator's view current, and
sends the operator's requests over HTTP (BD-74). It gets details only when they are
wanted (BD-75):
- **Contacts in progress:** loaded once over HTTP when the UI opens, so that it can join a contact
  midway, then kept current from events. This is their current state, not a forecast.
- **As-executed history:** loaded over HTTP when the operator asks for it.
- **Forecast:** read from its own topic when the operator opens a contact (BD-76).

The last column names a diagram in `docs/sequences.md` that shows the events.

| The operator sees | Events | Diagram |
|---|---|---|
| Upcoming contacts (antenna, AOS, LOS, contact type), and rejected ones | `mission-planning.contact-schedule.update`, `passplan.contact.reject` | UpdateSchedule, OverlapRejection |
| Forecast activities of a contact the operator opens, marked as predicted | `passplan.forecast.update` | NominalContact |
| Contacts in progress, held and graded | `passplan.contact.start`, `stop`, `hold`, `resume`, `complete` | NominalContact, OperatorHold |
| Tasks: started, being cancelled, result and reason | `passplan.task.execute`, `cancel`, `complete` | NominalContact, PromptRetry |
| Prompts to answer | `passplan.task.prompt` | PromptRetry |
| Stalled tasks | `passplan.task.stall`, `recover` | StalledTask |
| Execution begun and step progress (k of N) | `command-control.task.begin`, `advance` | NominalContact |
| Dynamic list of each spacecraft | `passplan.dynamic-list.update` | AddActivity, NominalContact |
| PassplanMode, DynamicListMode, and who did what | `passplan.operator-action.record` | ManualDynamicList, PauseAndResume |
| Approvals to give, alerts | `passplan.approval.request`, `passplan.alert.raise` | ApproveHazardousActivity, OverlapRejection (alert) |
| Active `schedule_version`, ground AOS and LOS | `command-control.spacecraft-state.report`, `ground.signal.acquire`, `lose` | none |
| Simulated time and countdowns | `sim-clock.clock.set` | none |

- **Results come from passplan-executive.** The UI doesn't act on
  `command-control.task.finish` or `command-control.task.prompt`: `passplan.task.complete` and
  `passplan.task.prompt` say the same after passplan-executive has applied its rules, such as
  ignoring a superseded execution (BD-56).
- **Progress comes from command-control.** passplan-executive doesn't republish each step.
  The UI shows only the progress of the execution ID in the latest `task.execute`.
- **Every active contact shows by default** (BD-75): its execution status, prompts, stalls,
  rejections and alerts, for every spacecraft.
- **Status comes from the events, as they are consumed.** It is never derived from a
  forecast.
- **Predictions look different from results.** Which topic an event came from tells the UI
  which it is, so the visual cue never depends on a flag in the event (BD-76).
- **An action's record is drawn only where nothing else shows its effect** (mode changes,
  pause, resume). The UI consumes the others too.

## 3. Topic allocation

Every name gains its producer's role (BD-46). The last column lists other changes.

| Topic | Producer | Consumers | Key | Retention | Change from design §2.2 |
|---|---|---|---|---|---|
| `mission-planning.contact-schedule.v1` | mission-planning | passplan-executive, ground, passplan-ui | SCID | compacted | none |
| `mission-planning.activity.v1` | mission-planning | passplan-administrator | SCID | **7 d** | **new**: replaces `dynamic-list.v1`. Not compacted, because every addition counts (BD-53) |
| `passplan.activity.v1` | passplan-executive | passplan-administrator, mission-planning | SCID | **7 d** | **new**: dynamic activities that passplan-executive completed (BD-72); `activity.remove` moved out (BD-103) |
| `passplan-administrator.activity.v1` | passplan-administrator | mission-planning | SCID | **7 d** | **new** (BD-103): activities an operator removed (BD-73); 3 partitions like every topic |
| `passplan.dynamic-list.v1` | passplan-administrator | passplan-executive, passplan-ui | SCID | compacted | **new**: passplan-executive's only source of dynamic lists (BD-51) |
| `passplan.procedure.v1` | passplan-administrator | passplan-executive, mission-planning, command-control | procedure ID | compacted | was `procedure-catalog.v1` (BD-62) |
| `passplan.template.v1` | passplan-administrator | passplan-executive, mission-planning | contact type | compacted | was `template-catalog.v1` (BD-62); key was template name (BD-03: one template per type) |
| `command-control.spacecraft-state.v1` | command-control | passplan-executive, mission-planning, passplan-ui | SCID | compacted | none |
| `ground.contact-status.v1` | ground | passplan-executive, passplan-ui | SCID | 12 h | none |
| `sim-clock.clock.v1` | sim-clock | all | `clock` | compacted | none |
| `passplan.task.v1` | passplan-executive | command-control, passplan-ui | SCID | 12 h | **new**: all of passplan-executive's task events: the requests half of `procedure-run.v1`, and the task states from `pass.v1` (BD-58) |
| `command-control.task.v1` | command-control | passplan-executive, passplan-ui | SCID | 12 h | **new**: replaces `procedure-run.v1` |
| `passplan.contact.v1` | passplan-executive | mission-planning, passplan-ui | SCID | 12 h | **new** (BD-63): contact and approval events; with `passplan.task.v1`, replaces `pass.v1` |
| `passplan.contact-request.v1` | passplan-executive | mission-planning | SCID | 12 h | none |
| `passplan.operator-action.v1` | passplan-executive | passplan-ui | SCID | 12 h | `global` key removed; per-SCID fan-out |
| `passplan.alert.v1` | passplan-executive | passplan-ui | SCID | 12 h | none |
| `passplan.forecast.v1` | passplan-executive | passplan-ui | SCID | compacted | **new**: forecasts, apart from as-run results (BD-76). Each event is the spacecraft's whole forecast, so only the latest matters |
| ~~`spc-load.v1`~~ | | | | | **retired**: the load is a file path argument (BD-37) |
| ~~`spacecraft-mode.v1`~~ | | | | | **retired**: spacecraft modes are out of scope (BD-45) |
| ~~`procedure-run.v1`~~ | | | | | **retired**: split into `passplan.task.v1` and `command-control.task.v1` |
| ~~`pass.v1`~~ | | | | | **retired**: split into `passplan.contact.v1` and `passplan.task.v1` |

The emulated RF topics (`command-control.uplink.v1`, `ground.space-uplink.v1`, `spacecraft.space-downlink.v1`,
`ground.downlink.v1`) change only by gaining the prefix. Each carries one event type:
`command-control.uplink.send.v1`, `ground.space-uplink.send.v1`,
`spacecraft.space-downlink.send.v1` and `ground.downlink.send.v1` (design.md §6.6).

## 4. Why this allocation

- **Each producer has one `task` topic** (BD-58). `passplan.task.v1` holds
  every task event passplan-executive publishes, and `command-control.task.v1` every
  one command-control publishes. Each `task` topic has one producer, and
  command-control never reads its own output.
- **command-control acts only on `task.execute` and `task.cancel`** and ignores
  the other event types on `passplan.task.v1`.
- **Contact and task events are in separate streams.** Kafka keeps order within a
  topic, not across topics, so a later archive would rebuild the as-run by
  joining them on `contact_execution_id`, which `task.execute` carries, and
  the events' times.
- **One source for dynamic lists.** passplan-executive reads only passplan-administrator's list,
  so it never has to merge Mission Planning's additions with operator edits.
- **passplan-administrator and Mission Planning read no task events.** Only
  passplan-executive knows which task ran which activity, so it reports a completed
  dynamic activity to both, by activity ID (BD-72).
- **One topic per producer for what became of an activity** (BD-103).
  `activity.complete` is on `passplan.activity.v1` and `activity.remove` on
  `passplan-administrator.activity.v1`; Mission Planning reads both. They aren't ordered
  with each other, which they weren't on one topic either: if an operator removes an
  activity whose task is running, a `complete` can follow the `remove`, and the pass
  still counts.
- **Mission Planning ignores activity IDs it didn't issue** (BD-83). Both events are sent
  for every dynamic activity, including those an operator added.
- **7-day retention** of additions, completions and removals means an outage longer
  than the daily cycle can't lose one, or leave a completed activity, such as a
  load, on the list.
- **Predictions and results never share a topic** (BD-76). A consumer of
  `passplan.contact.v1`, `passplan.task.v1`, `passplan.activity.v1` or
  `passplan-administrator.activity.v1` can treat every event
  as something that happened. If simulations are added, their results get a topic of
  their own too.
- **SCID keys everywhere** except reference data. Ordering matters per
  spacecraft, and partitions scale with the constellation.

## 5. Decisions to review

| # | Proposal | Affects |
|---|---|---|
| E-1 | **Approved (BD-46), and applied here and in behavior.sysml.** Event types `producer.item.verb.version`, topics without the verb; `schedule.receive` is now `contact-schedule.update` and `dynamiclist.receive` is now `dynamic-list.update` | behavior.sysml, design §2.2 |
| E-2 | **Approved (BD-88), and applied here and in behavior.sysml.** Watchdog events passplan-executive publishes are `task.stall` and `task.recover`, like every other task event (BD-58) | behavior.sysml, BD-43, REQ-031, CONOPS |
| E-3 | **Approved (BD-92), and applied here and in behavior.sysml.** Operator commands are `activity.start` and `activity.cancel`; `task.cancel` is only passplan-executive to command-control. This resolves the `CancelCommand` vs `task.cancel` naming | behavior.sysml |
| E-4 | **Approved (BD-58), and applied here and in behavior.sysml.** `procedure-run.v1` becomes `passplan.task.v1`, for every task event passplan-executive publishes, and `command-control.task.v1`, for every one command-control publishes | behavior.sysml, design §2.2 |
| E-5 | **Settled by the lead (2026-12-21).** Replace the rest of `pass.v1` with `passplan.contact.v1` (contact and approval events; topic name approved, BD-63). Task events go to `passplan.task.v1` (E-4) | design §2.2 |
| E-6 | **Settled.** Operator actions over HTTP only; audit records typed `operator-action.record`; selections fanned out per SCID | design §2.2, §2.3 |
| E-7 | **Settled.** Retire `spc-load.v1` and `spacecraft-mode.v1` | design §2.2, §2.2 retraction notes |
| E-8 | **Settled.** `passplan.template.v1` keyed by contact type | design §2.2 |
| E-9 | **Settled.** Model items added: `ApprovalRequest`, `ApprovalDecision`, `AlertRaise` | behavior.sysml |
| E-10 | **Approved as `activity.add` (BD-64), and applied here and in behavior.sysml.** One activity per event, on `mission-planning.activity.v1` (7 d, not compacted). It replaces `dynamic-list.update`, whose complete list no longer fits a first in, first out list (BD-53) | behavior.sysml (applied), design §2.2 |
| E-11 | **Approved (BD-79), and applied here and in behavior.sysml.** Drop `passplan.task.start.v1`, which said the same as `task.execute` on the same topic | §2.2, §2.3 |
| E-12 | **Replaced by BD-72.** passplan-executive issues `passplan.activity.complete.v1` to passplan-administrator and Mission Planning; there is no relay | behavior.sysml (applied) |
| E-13 | **Reversed by BD-72.** `activity.complete` is sent for dynamic activities, and only for them | behavior.sysml, REQ-037, REQ-104 |
| E-14 | **Approved (BD-71), and applied here and in behavior.sysml.** No `activity.complete` for template activities; list every template activity's result in `contact.complete` | behavior.sysml, §2.3, §3 |
| E-15 | **Approved (BD-73), and applied here and in behavior.sysml.** The event for an activity an operator removed is named `passplan.activity.remove.v1`. passplan-executive's internal trigger of that name is now `activity.delist` | behavior.sysml (applied) |
| E-16 | **Approved (BD-92), and applied here and in behavior.sysml.** Names of the events that BD-74 brings into the diagrams: `passplan.contact.hold.v1`, `passplan.contact.resume.v1` and `passplan.operator-action.record.v1` | behavior.sysml (applied), design §2.2 |
| E-17 | **Approved (BD-74), and applied here and in behavior.sysml.** passplan-ui reads step progress straight from `command-control.task.v1`. The alternative, passplan-executive republishing each step, would keep the UI off command-control's topic but double the step events | behavior.sysml (applied), §2.7 |
| E-18 | **Approved (BD-75), and applied here and in behavior.sysml.** Drop `passplan.contact.schedule.v1` and `passplan.contact.forecast.v1`: the UI lists contacts from Mission Planning's schedule and loads a contact's forecast on request. A forecast event on a topic of its own came back with BD-76 (E-19) | behavior.sysml (applied), §2.3, §2.7 |
| E-19 | **Approved (BD-76), and applied here and in behavior.sysml.** The forecast event is named `passplan.forecast.update.v1`, on its own topic, `passplan.forecast.v1` | behavior.sysml (applied), §2.4, §3 |
| E-20 | **Approved (BD-103), and applied here, in design §2.2 and in structure.sysml.** `activity.remove` moves to its own topic, `passplan-administrator.activity.v1` (key SCID, 7 d), with type `passplan-administrator.activity.remove.v1` (lead decision D-29), so every topic has one producer. Mission Planning and passplan-administrator use the model's `ActivityOutcomeFeed` (`activity.complete`, `contact.complete`) instead of `ContactExecutionFeed` | §1, §2.1, §2.3, §3, §4; structure.sysml |
