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
| BD-03 | A **contact template** is the JSON document that defines a contact's tasks and their relative times. One of its fields is the **contact type** (e.g. LEOP, Anomaly, Nominal). There is exactly one template per contact type. Mission Planning assigns a contact type to each contact. Contact type is independent of spacecraft mode. | Q16, A |
| BD-04 | Naming rule: **events are verbs** (`contact.start`), **states are adjectives** (`active`, `running`). | Q16 |
| BD-05 | One control word per scope: **pause** (global), **manual mode** (per spacecraft), **hold** (per contact, operator takes over), **prompt** (per task, procedure asks for direction). Operator task commands: **start**, **cancel**, **skip**. Contact commands: **hold**, **resume**. Prompt responses: **retry**, **skip**, **abort**. "Cancel" replaces "stop". | Q16, Q28, Q33, Q34, Q35 |
| BD-06 | The **SPC load** is the mechanism for loading a schedule onto a spacecraft. The **on-board schedule** is the schedule the spacecraft is executing. In v1, a successful SPC load activates the schedule it contains. Tracking planned vs active schedule versions is future work. | C |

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
| BD-12 | **Grading.** A contact execution passes only if every task that ran passed. Dynamic tasks skipped for lack of time don't count. A template task that was skipped (by an operator, or because it could no longer fit) counts as fail. If the template has tasks and none ran, the contact fails. If the template has no tasks and no dynamic task ran, it passes. | Q9, Q26 |

## Tasks and procedure runs

| ID | Decision | From |
|---|---|---|
| BD-13 | A **task** is one use of a procedure within one contact execution: a template task or a dynamic task. Task states: `pending → starting → running → complete`, with `prompting` a substate of `running`; result pass or fail. A **procedure run** is a separate state machine owned by command-telemetry. A retry creates a new procedure run for the same task. | Q11, Q21 |
| BD-14 | Procedure metadata gains a **scope**: spacecraft or ground. Spacecraft tasks run only between AOS and LOS. Ground tasks (e.g. GEP connectivity check, antenna repositioning, telemetry archiving) run between `contact.start` and `contact.stop`. | Q30b, Q31 |
| BD-15 | Within one contact execution, tasks run one at a time. When the contact windows of two contacts of the same spacecraft overlap, contact #1's ground teardown may run at the same time as contact #2's ground setup. The blocking/parallel flag is dropped for v1. | Q8a, Q32 |
| BD-16 | A failed template task doesn't stop the contact: the remaining template tasks and the dynamic window continue, and the contact is graded fail. | Q27 |
| BD-17 | **Late start.** A template task whose start time passes while the contact is busy, prompting or held runs late if it can still finish (by `expected_duration_s`) before its bound; otherwise it is skipped and counts as fail. | Q36 |
| BD-18 | **Forced cancel.** Spacecraft template tasks are cancelled at LOS, ground tasks at `contact.stop`, and dynamic tasks at the end of the dynamic window. A cancelled task completes as fail. | Q7, Q24, Q25, Q30a |
| BD-19 | **Watchdog.** If a procedure run reports no progress for 30 s, passplan raises an event for operators or automation. It does not fail the task. There is no hard run-time limit in v1. | Q13 |
| BD-20 | **Prompt.** A procedure may prompt for direction. In v1 the responses are a fixed set: **retry** (new procedure run for the task), **skip** (task completes as fail, contact continues), **abort** (task completes as fail, no more tasks start in this contact). An operator or external automation may respond, under the same authorization rules. While a task is prompting, the contact's task sequence waits; the clock keeps running. A prompt affects only its own contact execution. | Q2, Q3, Q4, Q28, Q33 |
| BD-21 | **Hold.** An operator may hold a contact execution: automation starts nothing more in it, and a procedure already running continues. During a hold the operator can **start** a template task or a dynamic-list item (and can add procedures to the dynamic list first), **cancel** the running task (completes as fail) and **skip** a pending task. **Resume** hands the contact back to automation; pending template tasks then follow the late-start rule. The scope bounds (BD-14, BD-18) still apply. | Q28, Q34, Q35 |
| BD-22 | **Pause** (global) and **manual mode** (per spacecraft) are kept as defined. Checkpoints in the dynamic list are v2. | Q8b, Q8c, Q34 |
| BD-23 | passplan starts a procedure with a **Kafka event** to command-telemetry (replacing the HTTP call). command-telemetry reports status events with step progress k/N (N reported at start, fixed for that run), prompts, and the final result. Cancel is also a Kafka event. | Q12, Q21, Q24b |
| BD-24 | passplan runs only tasks tied to a contact. Ground-only work not tied to a contact is executed elsewhere. | Q7, Q31a |

## Dynamic list

| ID | Decision | From |
|---|---|---|
| BD-25 | The dynamic list is per spacecraft, ordered by **priority**, and its tasks are independent of each other. In the dynamic window passplan starts the highest-priority task that fits the remaining window (**skip-ahead**); a task that doesn't fit waits for a later contact. | Q5 |
| BD-26 | A failed dynamic task completes as fail and stays on the list; the next dynamic task may start in the same contact. A task leaves the list only when it succeeds or when an operator or automation removes it. The list may change at any time; changes don't affect a running task. | Q4, Q6 |

## Later decisions (confirmed assumptions and review)

| ID | Decision | From |
|---|---|---|
| BD-27 | Template tasks are **ordered**, and each has an **earliest start** offset relative to AOS or LOS. With one task at a time, a task starts at its offset or when the task before it completes, whichever is later. This replaces the "after P" start rule, whose "skip dependants on failure" meaning conflicts with BD-16. | BA-02 |
| BD-28 | **Resume after pause.** A contact execution in progress at resume (current time between `contact.start` and `contact.stop`) continues: its pending template tasks follow the late-start rule (BD-17), as after a hold. A contact execution whose `contact.stop` passed while paused is **skipped**: it completes in the `skipped` substate, not pass or fail. | BA-03 |
| BD-29 | A task that fails a pre-start check (mode, constraints, time fit, approval) doesn't start. A template task is then skipped and counts as fail; a dynamic task stays on the list and doesn't count. | BA-04 |
| BD-30 | passplan times each contact execution from the **predicted** AOS and LOS in the visibility report (via the contact schedule), not from the AOS/LOS the ground station reports. Reported AOS/LOS are recorded and shown only. A missed or short contact shows up as failed or missing task results. Gating tasks on reported signal lock (constraint handling) is v2. | BA-05 |
| BD-31 | `skipped` (BD-28) applies only to a contact execution in which no task ran. If some tasks ran before the pause, the contact is graded normally (BD-12): its unrun template tasks count as skipped, so it fails. | BA-07 |
| BD-32 | **Procedure arguments** are key/value pairs. In v1 they are user defined: entered when a task is added to the dynamic list or a contact template, stored with the task and passed unchanged to command-telemetry. Typed argument definitions (int/float with min/max, enum, optional default), an exposed argument schema, argument validation and a smart argument selection UI are v2. | User, 2026-12-20 |

## Assumptions added while consolidating

These weren't asked directly. Each follows from the decisions above; correct any that are wrong. BA-02 to BA-05 and BA-07 were confirmed and are now BD-27 to BD-31.

| ID | Assumption |
|---|---|
| BA-01 | SPC loads and spacecraft state carry a `schedule_version`, so planned vs active schedules can be tracked later without a breaking change. |
| BA-02 | Confirmed as BD-27. |
| BA-03 | Confirmed, with a clarification, as BD-28. |
| BA-04 | Confirmed as BD-29. |
| BA-05 | Confirmed as BD-30. |
| BA-06 | During a hold, operator-started tasks must still pass the pre-start checks. |
| BA-07 | Confirmed as BD-31. |

## Open items

| ID | Item |
|---|---|
| O-1 | Closed: BA-02 confirmed as BD-27. |
| O-2 | "passplan" names both the service and the schedule it produces. Revisit with the event catalog and topic allocation. |
| O-3 | Where the contact executor runs (inside passplan or a separate service, e.g. one pod per contact). To be decided in an ADR. |
