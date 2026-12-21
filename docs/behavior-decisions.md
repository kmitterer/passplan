# Behavior decisions (contact and procedure execution)

- Status: Agreed (rev. 7 of the CONOPS)
- Date: 2026-12-19
- Sources: the four worksheets (`behavior-questions.md` Q1 to Q16, `behavior-questions-followup.md` Q17 to Q26, `behavior-questions-round3.md` Q27 to Q30, `behavior-questions-round4.md` Q31 to Q36) and the terminology discussion that followed.

This is the consolidated record. Each decision `BD-nn` names the questions it comes from. Where a later answer replaced an earlier one, only the final decision is listed. The CONOPS (rev. 7) and the requirements model are written from this list.

## Terminology

| ID | Decision | From |
|---|---|---|
| BD-01 | **Contact execution** replaces "pass" as a noun. **Pass** and **fail** are used only as results. | Q16 |
| BD-02 | **The passplan** is the scheduled contacts overlaid with task times and status: forecast for future contacts, actual for completed ones. The same word also names the service; how to tell them apart (and whether the passplan gets its own topic) is open (O-2). | Q16, B |
| BD-03 | A **contact template** is the JSON document that defines a contact's tasks and their relative times. One of its fields is the **contact type** (e.g. LEOP, Anomaly, Nominal). There is exactly one template per contact type. Mission Planning assigns a contact type to each contact. Contact type is independent of spacecraft mode (spacecraft modes are out of scope in v1, BD-45). | Q16, A |
| BD-04 | Naming rule: **events are verbs** (`contact.start`), **states are adjectives** (`active`, `running`). | Q16 |
| BD-05 | One control word per scope: **pause** (PassplanMode, per spacecraft, set on a selection), **manual mode** (DynamicListMode, per spacecraft, set on a selection) (BD-44), **hold** (per contact, operator takes over), **prompt** (per task, procedure asks for direction). Operator task commands: **start**, **cancel**. Contact commands: **hold**, **resume**. Prompt responses: **retry**, **cancel**. "Cancel" replaces "stop", "skip" and "abort" (BD-34). | Q16, Q28, Q33, Q34, Q35, BD-34 |
| BD-06 | The **SPC load** is the mechanism for loading a schedule onto a spacecraft. The **on-board schedule** is the schedule the spacecraft is executing. In v1, a successful SPC load activates the schedule it contains. Tracking planned vs active schedule versions is future work. How loads are generated and uploaded in v1 is BD-36. | C, BD-36 |

## Schedule

| ID | Decision | From |
|---|---|---|
| BD-07 | There is one active **constellation schedule**: on-board schedules (via SPC loads), dynamic lists and the contact schedule (all Mission Planning), plus the passplan (passplan). | Q14 |
| BD-08 | When a new schedule replaces the old one, an active contact execution finishes under the old schedule; the new one applies from the next contact. | Q15 |
| BD-09 | Contacts of the **same spacecraft** must not overlap: AOS of contact #2 − LOS of contact #1 ≥ minimum gap (configurable, default 0, so LOS₁ < AOS₂). Mission Planning plans for it; passplan enforces it by rejecting the second contact of an overlapping pair and publishing an event. Contact windows (below) may overlap. Different spacecraft may be in contact at the same time. | Q10, Q20b, Q29 |

## Contact execution

| ID | Decision | From |
|---|---|---|
| BD-10 | passplan first learns of a contact when Mission Planning publishes it as scheduled; the `requested` state belongs to Mission Planning. Contact execution states: `scheduled → active → complete`, with `held` a substate of `active`, plus the terminal states `rejected` and `cancelled`. `complete` has three substates: `pass`, `fail` and `skipped` (BD-28). | Q1, Q17, Q18, BA-03 |
| BD-11 | passplan issues **`contact.start`** at AOS − 2 min and **`contact.stop`** at LOS + 2 min (global settings, independent of spacecraft and template). The interval between them is the **contact window**. Both are Kafka events consumed by the contact executor, which may run inside passplan or as a separate service (O-3). | Q1, Q19, Q20a |
| BD-12 | **Grading.** A contact execution passes only if every task that ran passed. Dynamic activities that were never started don't count. A cancelled task counts as fail, including a template activity cancelled before it started (by an operator, or because it could no longer fit) (BD-34). If the template has tasks and none ran, the contact fails. If the template has no tasks and no dynamic activity ran, it passes. | Q9, Q26 |

## Tasks and task executions

| ID | Decision | From |
|---|---|---|
| BD-13 | A **task** is the run of one activity within one contact execution (BD-41). Task states: `pending → starting → running → complete`, with `prompting` a substate of `running`; result pass, fail or cancelled (BD-34). A **task execution** is one attempt by command-control to execute a task, with its own state machine there. A retry creates a new task execution of the same task (BD-35). | Q11, Q21, BD-34, BD-35 |
| BD-14 | Procedure metadata gains a **scope**: spacecraft or ground. Spacecraft tasks run only between AOS and LOS. Ground tasks (e.g. GEP connectivity check, antenna repositioning, telemetry archiving) run between `contact.start` and `contact.stop`. | Q30b, Q31 |
| BD-15 | Within one contact execution, tasks run one at a time. When the contact windows of two contacts of the same spacecraft overlap, contact #1's ground teardown may run at the same time as contact #2's ground setup. The blocking/parallel flag is dropped for v1. | Q8a, Q32 |
| BD-16 | A failed template activity doesn't stop the contact: the remaining template activities and the dynamic window continue, and the contact is graded fail. | Q27 |
| BD-17 | **Late start.** A template activity whose start time passes while the contact is busy, prompting or held runs late if it can still finish (by `expected_duration_s`) before its bound; otherwise it is cancelled before starting and counts as fail. | Q36 |
| BD-18 | **Forced cancel.** Spacecraft template activities are cancelled at LOS, ground tasks at `contact.stop`, and dynamic activities at the end of the dynamic window. The task completes as cancelled, which counts as fail. | Q7, Q24, Q25, Q30a |
| BD-19 | **Watchdog.** If a task execution reports no progress for 30 s, passplan raises an event for operators or automation. It does not fail the task. There is no hard run-time limit in v1. Refined by BD-43 (`stalled` substate, one alert and one clear). | Q13, BD-43 |
| BD-20 | **Prompt.** A procedure may prompt for direction. In v1 the responses are a fixed set: **retry** (new task execution of the same task) and **cancel** (the task completes as cancelled and passplan moves on to the next task) (BD-34). To stop automation in the contact, the operator holds it. An operator or external automation may respond, under the same authorization rules. While a task is prompting, the contact's task sequence waits; the clock keeps running. A prompt affects only its own contact execution. | Q2, Q3, Q4, Q28, Q33 |
| BD-21 | **Hold.** An operator may hold a contact execution: automation starts nothing more in it, and a task already running continues. During a hold the operator can **start** a template activity or a dynamic activity (and can add procedures to the dynamic list first) and **cancel** a running or pending task (it completes as cancelled). **Resume** hands the contact back to automation; pending template activities then follow the late-start rule. The scope bounds (BD-14, BD-18) still apply. | Q28, Q34, Q35 |
| BD-22 | **Pause** and **manual mode** are kept; both are per spacecraft and set on a selection of spacecraft (BD-44). Checkpoints in the dynamic list are v2. | Q8b, Q8c, Q34 |
| BD-23 | passplan starts a task execution with a **Kafka event** to command-control (replacing the HTTP call). command-control reports status events with step progress k/N (N reported at start, fixed for that execution), prompts, and the final result. Cancel is also a Kafka event. | Q12, Q21, Q24b |
| BD-24 | passplan runs only tasks tied to a contact. Ground-only work not tied to a contact is executed elsewhere. | Q7, Q31a |

## Dynamic list

| ID | Decision | From |
|---|---|---|
| BD-25 | The dynamic list is per spacecraft, ordered by **priority**, and its activities are independent of each other. In the dynamic window passplan starts the highest-priority activity that fits the remaining window (**skip-ahead**); an activity that doesn't fit waits for a later contact. | Q5 |
| BD-26 | A dynamic activity whose task fails stays on the list; the next dynamic activity may start in the same contact. An activity leaves the list only when its task succeeds or when an operator or automation removes it. The list may change at any time; changes don't affect a running task. | Q4, Q6 |

## Later decisions (confirmed assumptions and review)

| ID | Decision | From |
|---|---|---|
| BD-27 | Template activities are **ordered**, and each has an **earliest start** offset relative to AOS or LOS. With one task at a time, a task starts at its offset or when the task before it completes, whichever is later. This replaces the "after P" start rule, whose "skip dependants on failure" meaning conflicts with BD-16. | BA-02 |
| BD-28 | **Resume after pause.** A contact execution in progress at resume (current time between `contact.start` and `contact.stop`) continues: its planned template activities follow the late-start rule (BD-17), as after a hold. A contact execution whose `contact.stop` passed while paused is **skipped**: it completes in the `skipped` substate, not pass or fail. | BA-03 |
| BD-29 | A task that fails a pre-start check (constraints, time fit, approval; no mode check in v1, BD-45) doesn't start. A template activity is then cancelled and counts as fail; a dynamic activity stays on the list and doesn't count. | BA-04 |
| BD-30 | passplan times each contact execution from the **predicted** AOS and LOS in the visibility report (via the contact schedule), not from the AOS/LOS the ground station reports. Reported AOS/LOS are recorded and shown only. A missed or short contact shows up as failed or missing task results. Gating tasks on reported signal lock (constraint handling) is v2. | BA-05 |
| BD-31 | `skipped` (BD-28) applies only to a contact execution in which no task ran. If some tasks ran before the pause, the contact is graded normally (BD-12): its unrun template activities are cancelled, so it fails. | BA-07 |
| BD-32 | **Procedure arguments** are key/value pairs. In v1 they are user defined: entered when a task is added to the dynamic list or a contact template, stored with the task and passed unchanged to command-control. Typed argument definitions (int/float with min/max, enum, optional default), an exposed argument schema, argument validation and a smart argument selection UI are v2. | User, 2026-12-20 |
| BD-33 | **Flight Dynamics in the demo.** v1 has no Flight Dynamics service: the scenario provides visibility files (predicted AOS and LOS per spacecraft–antenna pair) and the Mission Planning emulator builds the contact schedule from them directly. Flight Dynamics as a separate set of services is v2. In the operational concept Flight Dynamics still owns visibilities. | User, 2026-12-20 |
| BD-34 | **One word: cancel.** Cancel, skip and abort had no practical difference: in each case the task ends and passplan moves on to the next task. They are merged into **cancel**. Prompt responses are **retry** and **cancel**; operator task commands are **start** and **cancel**. A task ended this way, or never started because it didn't fit or failed a pre-start check, completes as **cancelled** (a third result beside pass and fail; counts as fail in grading), with the reason recorded. The contact-level effect of abort is dropped: to switch a contact out of automated task execution the operator uses **hold**. | User, 2026-12-20 |
| BD-35 | **Procedure, task, task execution.** A **procedure** is the executable script that command-control (C2) runs; it is static. A **task** is an instance of a procedure call: procedure name, arguments, execution constraints and timing (refined by BD-41: the planned call is an **activity**, and a task is its run). A **task execution** is one attempt by C2 to execute a task; a retry is a new task execution. The as-run record is each task's execution history. "Procedure run" is retired. Events: passplan sends `task.execute` and `task.cancel`; C2 reports `execution.begin` (with N), `execution.advance` (k/N), `execution.prompt` and `execution.finish` (pass, fail or cancelled). | User, 2026-12-20 |
| BD-36 | **Daily SPC load through the dynamic list.** In v1 Mission Planning generates the schedule once per day. Each on-board schedule runs for 24 h, 00:00:00Z to 23:59:59Z. When a spacecraft's load is available for upload, Mission Planning adds an `spc-load` task to that spacecraft's dynamic list; passplan runs it like any other dynamic activity (priority, skip-ahead, removed on success, stays on the list on failure, started by the operator in manual mode). `spc-load` is not a template activity. If the task is still on the list and no contact remains before the start of the day the load covers, passplan raises an alert and requests a contact. Continuous planning with a load generated at a fixed offset before every contact is a v2 option. | User, 2026-12-20 |
| BD-37 | **The spc-load activity.** Mission Planning schedules the SPC load as an activity by adding the `spc-load` task to the spacecraft's dynamic list, with the **absolute path of the loadfile** as an argument. Where load files are hosted is decided in the detailed design (O-4). | User, 2026-12-20 |
| BD-38 | **Day a load covers.** A daily load covers the first UTC day (00:00:00Z to 23:59:59Z) that starts after Mission Planning adds its `spc-load` task. passplan uses that 00:00:00Z as the deadline for the at-risk alert and contact request (BD-36), since the task's only argument is the loadfile path. | BA-10 |
| BD-39 | **Dynamic activities and tasks.** A dynamic activity becomes a task only when passplan selects it to start in a dynamic window; until then it is an activity on the spacecraft's list, tied to no contact. A dynamic activity whose task fails or is cancelled stays on the list; it leaves the list when its task passes or when an operator, automation or a new Mission Planning list removes it. Each dynamic activity builds a history of tasks across contacts. The forecast passplan nonetheless **includes the dynamic activities**, projected into future contacts' dynamic windows and shown visually distinct from template activities. Everything in the forecast is subject to change with the performance of preceding contacts. | User, 2026-12-20 |
| BD-40 | **Forecast projection.** The forecast projects dynamic activities with the same rules passplan uses at run time (priority, skip-ahead, fit by `expected_duration_s`), assuming every earlier task and projected activity passes, so a projected activity leaves the list after its projected contact. | BA-11 |
| BD-41 | **Activity.** Template entries and dynamic-list entries are the same kind of thing: an **activity**, a planned procedure call (procedure, arguments, constraints, timing). An activity becomes a **task** only when passplan starts it; a task is the run of one activity in one contact execution, and a task execution is one attempt by C2 at a task. Contact execution is a sequencer: one task at a time, it takes the next activity from the source the template calls out: the next due **template activity**, otherwise in the dynamic window the best-fitting **dynamic activity**. Pre-start checks, fit and late start apply to activities. The two kinds differ only in scope: a template activity belongs to one contact execution and must be resolved by contact.stop (one that didn't run completes as cancelled and counts as fail); a dynamic activity belongs to the spacecraft's list and carries over between contacts (one that didn't run doesn't count). The task state machine starts at `starting`; `pending` moves to the template activity. Operator commands stay start and cancel: start an activity, cancel a pending template activity or the running task. Renames: "template task" → template activity, "dynamic task" and dynamic-list "item" → dynamic activity. Amends BD-13, BD-35 and BD-39. | User, 2026-12-20 |
| BD-42 | **Pause and the contact window.** `contact.start` and `contact.stop` always fire at their predicted times, even while passplan is paused; pause only stops task starts. Whether a contact is skipped is decided at `contact.stop`: if passplan is paused then and no task ran in the contact, it completes as `skipped` (BD-28, BD-31); otherwise it is graded. Template activities still planned in a skipped contact complete as cancelled with reason "paused". | User, 2026-12-20 |
| BD-43 | **Watchdog with a `stalled` substate.** If a task execution reports no progress for 30 s, its task moves from `executing` to `stalled` and passplan publishes `execution.stall` once. The next progress report (or a prompt) returns it to `executing` (or `prompting`) and passplan publishes `execution.recover`. The watchdog also covers `starting`: no `execution.begin` within 30 s raises the same stall, cleared when the execution begins. A stalled task doesn't fail; cancel, prompt responses and forced cancels work as usual. The 30 s timeout is one global setting in v1; per-procedure overrides in the procedure metadata are v2. Amends BD-19. | User, 2026-12-20 |
| BD-44 | **PassplanMode and DynamicListMode, per spacecraft.** Each spacecraft has a **PassplanMode** (`operating` or `paused`) and a **DynamicListMode** (`automated` or `manual`). Both are set on a selection of spacecraft (one, several or all); pausing all spacecraft is the former global pause. In a paused spacecraft passplan starts no task; `contact.start` and `contact.stop` still fire, and a contact whose `contact.stop` comes while its spacecraft is paused, with no task run, is skipped. In manual DynamicListMode the operator starts that spacecraft's dynamic activities; template activities run automatically in both. Pause stays an Ops Lead action and DynamicListMode an Operator action. Amends BD-05, BD-22, BD-28 and BD-42. | User, 2026-12-20 |
| BD-45 | **Spacecraft modes are out of scope for v1.** passplan and the demo ignore spacecraft modes (safe mode, mission mode, orbit maneuver, calibration, ACS modes) and focus entirely on the ground: no mode in the spacecraft state passplan uses, no `modes` in procedure metadata, no mode pre-start check, no mode-change scenario. Retired: OS-08, UC-08, REQ-020 and REQ-046. Contact type remains Mission Planning's choice (BD-03). Spacecraft-mode awareness is v2. | User, 2026-12-20 |
| BD-46 | **Event and topic names carry the producer's role.** Event type: `producer.item.verb.version`, e.g. `mission-planning.contact-schedule.update.v1`. Topic: the same without the verb, `producer.stream.version`, e.g. `mission-planning.contact-schedule.v1`; related events share a topic so they stay in order. The producer is a generic **role** (`mission-planning`, `flight-dynamics`), never the name of the deployed application, so names stay loosely coupled to the COTS and MUS applications in the system. The one exception is `passplan`, which publishes under its own name so the originator is clear. The version is the topic's version, and every event on the topic carries the same one: optional additions keep it, and a breaking change creates a new topic version, published alongside the old one until all consumers have moved. Names are lowercase, with hyphens inside multi-word parts. Models and documents may use the short form `item.verb`. Reverses the no-prefix rule in design §2.2. | User, 2026-12-20 |
| BD-47 | **The C2 role is `command-control`.** It was called `command-telemetry` before; the role, its events and its topics use the new name everywhere (e.g. `command-control.task-execution.v1`). It still covers both commanding and telemetry. The answered question worksheets keep the old name. | User, 2026-12-20 |

## Assumptions added while consolidating

These weren't asked directly. Each follows from the decisions above; correct any that are wrong. BA-02 to BA-05 and BA-07 were confirmed as BD-27 to BD-31, BA-10 as BD-38, and BA-11 as BD-40.

| ID | Assumption |
|---|---|
| BA-01 | SPC loads and spacecraft state carry a `schedule_version`, so planned vs active schedules can be tracked later without a breaking change. |
| BA-02 | Confirmed as BD-27. |
| BA-03 | Confirmed, with a clarification, as BD-28. |
| BA-04 | Confirmed as BD-29. |
| BA-05 | Confirmed as BD-30. |
| BA-06 | During a hold, operator-started tasks must still pass the pre-start checks. |
| BA-07 | Confirmed as BD-31. |
| BA-08 | Withdrawn: spc-load is no longer a template activity (BD-36). |
| BA-09 | Withdrawn: replaced by BD-37. |
| BA-10 | Confirmed as BD-38. |
| BA-11 | Confirmed as BD-40. |

## Open items

| ID | Item |
|---|---|
| O-1 | Closed: BA-02 confirmed as BD-27. |
| O-2 | "passplan" names both the service and the schedule it produces. Revisit with the event catalog and topic allocation. |
| O-3 | Where the contact executor runs (inside passplan or a separate service, e.g. one pod per contact). To be decided in an ADR. |
| O-4 | Where load files are hosted. Recommended: for the demo, an object store running in Docker that every container can reach; in production, AWS S3. To be decided in the detailed design (ADR). |
