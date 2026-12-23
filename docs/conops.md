# passplan: Concept of Operations (CONOPS)

- Status: Draft for review (rev. 8)
- Date: 2026-12-22
- Structure: follows ISO/IEC/IEEE 29148 (Operational Concept), shortened

This document describes how a satellite operations center (SOC) flies a
constellation of *n* spacecraft with **passplan** as its contact orchestrator,
and the containerized demo environment in which passplan is proven. It is the
source for use cases and requirements: every operational scenario (`OS-nn`) and
capability (`CAP-nn`) has an ID so the SysML model can trace back to it.

Rev. 7 applied the behavior decisions recorded in `docs/behavior-decisions.md`
(`BD-nn`, assumptions `BA-nn`). Rev. 8 brings it in line with the decisions since
(BD-99 to BD-111) and with the SysML model, and draws its figures in Mermaid. Terms in **bold** are defined in the glossary (§12).

---

## 1. Scope

### 1.1 Purpose of this work

This is a **quick prototype and proof of concept** of a contact orchestrator
that is **loosely coupled** to the other applications of an event-driven
operations system. The demo shows that passplan can execute contacts for a
constellation using only published interfaces (events and APIs) of the
applications around it. Those applications are emulated or minimal.

### 1.2 What passplan does

passplan is the system: it administers the plan for each contact and executes
it. The work is split between two applications (BD-55):

| Application | Phase | Responsible for |
|---|---|---|
| **passplan-administrator** | Administration | The core components of passplan: creating, updating and deleting contact templates and procedures, and adding, removing and reordering activities on the dynamic lists |
| **passplan-executive** | Execution | Running contacts, following the rules and activities that passplan-administrator prescribes |

Operators work with both through the **passplan UI**.

passplan-executive is, at its heart, a state machine that executes the schedule one
contact at a time. For every scheduled contact between a spacecraft and a
ground antenna, it:

1. **builds the contact execution**: overlays the contact with its tasks. These
   come from the **contact template** for the contact type Mission Planning
   assigned (tasks timed relative to AOS or LOS) and the **dynamic list**
   passplan allocates to the spacecraft (an ordered list of one-off tasks,
   independent of any particular contact). The result, across all contacts, is **the passplan**:
   forecast task times for future contacts (template activities, plus dynamic
   activities projected into the dynamic windows, BD-39) and actual results for past
   ones. Everything in the forecast may change with the performance of
   preceding contacts;
2. **orchestrates execution**: issues `contact.start` and `contact.stop`, and
   during the contact window asks command-control to run each task's
   procedure, after checking the procedure's constraints, hazard flag, scope
   and fit in the remaining time;
3. **reports**: publishes contact execution and task status as it happens,
   grades each completed contact pass or fail, keeps the as-executed record and
   serves all of it to the operator UI.

Template activities always run automatically. The dynamic list runs automatically or
under operator control, depending on the spacecraft's **DynamicListMode**
(automated or manual). An operator can **hold** one contact execution and drive
it by hand, and the Ops Lead can **pause** passplan for a selection of
spacecraft, up to all of them (**PassplanMode**, §7.2). A procedure can **prompt** for direction,
which an operator answers.

### 1.3 What passplan does not do

- **Anything on board.** passplan is a flight hardware and configuration
  management tool executed entirely on the ground. In v1 nothing on board a
  spacecraft knows of passplan, its lists or its modes: a spacecraft only
  receives commands and loads during contacts (BD-52).
- **Orbit and visibility computation.** Flight Dynamics computes the
  visibilities, with their predicted AOS and LOS.
- **Planning and scheduling.** Mission Planning requests and schedules contacts
  from the available visibilities (including with shared GEP providers), assigns
  antennas and contact types, produces SPC loads and adds
  activities to the dynamic lists in passplan-administrator. passplan executes that plan and does not change it. It can
  *request* a contact from Mission Planning, but it cannot schedule one.
- **Individual commands.** passplan never builds or sends telecommands. It calls
  procedures, and the command-control service runs the commands and telemetry
  checks inside them.
- **Ground-only work not tied to a contact** (BD-24), and ground station
  control beyond the ground tasks of a contact: antenna pointing, RF and modems.
- **Degraded operations** (broker or dependency outages): out of scope for the demo.

---

## 2. Current situation and motivation

Small and mid-size operators often run contacts with scripts, checklists or the
pass automation built into a monolithic mission control product. The problems are:

- **Manual execution.** Operators start each procedure by hand on every contact.
  Effort grows with constellation size *n*.
- **Tight coupling.** Contact automation is tied to one vendor's C2 and
  scheduling software, so changing either means rework.
- **Weak situational awareness.** It is hard to see what will run on upcoming
  contacts, what is running now and what actually ran, with pass/fail results.
- **Poor traceability.** "Why didn't this procedure run?" and "who approved this
  hazardous procedure?" are hard to answer afterwards.

## 3. Justification for change

A loosely coupled, event-driven contact orchestrator:
- runs routine contacts automatically, so operators manage by exception;
- checks procedure constraints, scope and timing before every start, and
  holds hazardous procedures for approval;
- gives operators one view of the passplan: upcoming, active and as-executed
  contacts;
- plugs into different mission planning and C2 products through a published contract.

---

## 4. Proposed system

### 4.1 Operational context

Solid arrows are events; dashed arrows are people using the UI, and the UI's HTTP
requests. The demo's shared clock is left out.

```mermaid
flowchart TB
    OL(["Ops Lead"])
    OP(["Spacecraft Operator"])
    subgraph passplan["passplan"]
        UI["passplan UI"]
        ADM["passplan-administrator"]
        PE["passplan-executive"]
    end
    MP["Mission Planning"]
    CC["command-control"]
    GR["ground"]
    SC["spacecraft (n)"]

    OL -.->|"approvals, pause and resume"| UI
    OP -.->|"holds, starts, cancels, prompt answers, list edits"| UI
    UI -.->|"dynamic list edits"| ADM
    UI -.->|"actions, responses"| PE
    ADM -->|"dynamic lists"| UI
    PE -->|"contact and task status, forecasts, approval requests, alerts"| UI
    ADM -->|"catalog, dynamic lists"| PE
    PE -->|"completed activities"| ADM
    MP -->|"dynamic activities"| ADM
    ADM -->|"catalog, removals"| MP
    MP -->|"contact schedule"| PE
    PE -->|"contact requests, completed activities, contact grades"| MP
    ADM -->|"procedure scripts"| CC
    PE -->|"task execute, cancel"| CC
    CC -->|"task execution status, spacecraft state"| PE
    CC <-->|"commands, telemetry"| GR
    GR <-->|"commands, telemetry"| SC
    GR -->|"AOS, LOS"| PE
```

Not drawn, to keep the figure readable: the passplan UI also follows the contact schedule
from Mission Planning, step progress and spacecraft state from command-control, and AOS
and LOS from ground (BD-74).

Events on **Kafka** carry schedules, dynamic activities and lists, procedure and
template catalog changes, task execute and cancel requests, task execution status,
spacecraft state, contact status, contact execution and task
status, prompts and operator actions. Operators use the passplan UI, which consumes
these events to show what is happening (including step progress from
command-control), and sends the operator's requests to the HTTP APIs of both
passplan applications (BD-74). The topics are listed in `docs/event-catalog.md`, and
[structure.md](structure.md) shows every interface between the applications, drawn
from the model.

### 4.2 Actors

| ID | Actor | Role |
|---|---|---|
| A-01 | **Flight Director / Ops Lead** | Owns operations; approves hazardous procedures; pauses and resumes passplan for a selection of spacecraft |
| A-02 | **Spacecraft Operator** | Watches contact executions in the UI; switches a selection of spacecraft between automated and manual DynamicListMode; adds, removes and reorders activities on the dynamic lists (in passplan-administrator), and so sets their priority; holds a contact execution and starts or cancels or skips its tasks; answers prompts |
| A-03 | **Mission Planning** (system) | Requests contacts from GEP providers over the visibilities computed by Flight Dynamics, and schedules them; maps each to an antenna; assigns each a contact type; builds per-spacecraft SPC loads; adds activities to the end of the dynamic lists in passplan-administrator (BD-53), and learns by activity ID when each is complete or removed (BD-72, BD-73), ignoring activities it didn't add (BD-83); answers contact requests |
| A-04 | **Command-control service** (system) | Runs procedures on request: steps through each procedure's commands and telemetry checks against the target spacecraft; reports step progress, prompts and results; finishes every execution it is told to cancel within 2 s, so that a cancel never holds a spacecraft up (BD-102); sends commands; receives and decodes telemetry; reports spacecraft state |
| A-05 | **Ground Station Network** (system) | Sites with antennas (GEPs); provides the link during a contact; reports AOS and LOS |
| A-06 | **Spacecraft** (system, *n*) | Executes commands and its on-board schedule; produces telemetry, including SOH and command verification (whether each command was accepted and executed), while its transmitter is on |
| A-07 | **Demo Operator** (demo only) | Starts and resets the demo, sets the scenario and clock speed, injects faults |
| A-08 | **passplan-administrator** (system) | Has sole responsibility for the catalog of procedures (scripts and metadata) and contact templates (BD-50), and for the content of the dynamic lists (BD-51); serves them to passplan-executive, Mission Planning and command-control; publishes catalog changes; reports activities an operator removed to Mission Planning (BD-73) |
| A-09 | **External automation** (system; v2 or later, BD-80) | Software outside passplan that could respond to failures and prompts, or manage dynamic lists, on the operator's behalf. Not supported in v1 |

### 4.3 Key concepts

**Schedules.** There is one active **constellation schedule** at a time (BD-07).
It is made of four parts:

| Part | What it is | Owner |
|---|---|---|
| **On-board schedule** | The schedule each spacecraft is executing, loaded by an **SPC load** | Mission Planning (uploaded by passplan-executive) |
| **Dynamic list** | The ordered one-off dynamic activities for one spacecraft. passplan allocates one list to each spacecraft; the spacecraft doesn't own it (BD-52) | passplan-administrator. Mission Planning adds activities at the end; operators add, remove and reorder them; an activity is removed when its task passes (BD-51, BD-53) |
| **Contact schedule** | The list of contacts: spacecraft, antenna, AOS, LOS, contact type | Mission Planning |
| **The passplan** | Scheduled contacts overlaid with task times and status: forecast for future contacts (template activities and projected dynamic activities, from expected durations), actual for completed ones | passplan-executive |

**Contacts and windows.**
- **Visibility**: a period when a spacecraft is above an antenna's horizon mask. Geometry only.
- **Contact**: Mission Planning's booking of one antenna for one spacecraft over a
  visibility, with AOS, LOS and a contact type. passplan-executive first learns of a
  contact when it is scheduled (BD-10).
- **Contact window**: from `contact.start` (AOS − 2 min) to `contact.stop`
  (LOS + 2 min). Both offsets are global settings (BD-11).
- **Dynamic window**: the part of the contact when dynamic activities may run, from
  AOS + 60 s to LOS − 60 s by default, set per template.
- **Non-overlap** (BD-09): contacts of the same spacecraft must not overlap
  (AOS₂ − LOS₁ ≥ minimum gap, default 0, so one can start at the exact moment the previous one
  ends). passplan-executive rejects the second contact of
  an overlapping pair. Contact windows may overlap, and different spacecraft
  may be in contact at the same time.

The sketches in this section show the operational concept: states and the events that
move between them, without guards. The exact state machines, with every transition and
guard, are in [state-machines.md](state-machines.md), drawn from the model.

**Contact execution** (BD-10, BD-12): passplan-executive's run of one contact.

```mermaid
stateDiagram-v2
    [*] --> scheduled
    scheduled --> active : contact.start
    scheduled --> rejected : overlap, or no template for its contact type
    scheduled --> cancelled : removed by a replan
    state active {
        [*] --> automated
        automated --> held : hold
        held --> automated : resume
    }
    active --> complete : contact.stop (pass, fail or skipped)
    complete --> [*]
    rejected --> [*]
    cancelled --> [*]
```

A complete contact execution **passes** only if every template activity
completed as pass and every task that ran passed. A template activity that never
ran completes as cancelled and counts as fail; dynamic activities that never
started don't count (BD-34, BD-41). A contact whose template has activities,
none of which ran, fails.
A contact execution whose contact window ended while its spacecraft was paused,
with no task run, is **skipped**: neither pass nor fail. This is decided at
`contact.stop`, which (like `contact.start`) fires even while the spacecraft is paused;
its planned template activities complete as cancelled with reason "paused"
(BD-28, BD-31, BD-42).

**Activity** (BD-41): a planned procedure call: the procedure name, its
arguments, execution constraints and timing. A **template activity** comes from
the contact template and belongs to one contact execution; a **dynamic
activity** comes from the dynamic list allocated to the spacecraft and carries over between
contacts until its task passes. An activity becomes a task only when passplan-executive
starts it.

**Contact execution as a sequencer** (BD-41): one task at a time, passplan-executive takes
the next activity from the current phase. A contact runs in **three phases, in
order** (BD-48):
1. **AOS phase:** the template activities timed from AOS, in template order.
2. **Dynamic phase:** dynamic activities in list order, from the opening of the
   dynamic window (or when the last AOS-phase activity completes, if later) until
   the window closes.
3. **LOS phase:** the template activities timed from LOS, in template order.

Pre-start checks, fit and late start apply to the activity before its task
starts.

**Template activity** states:

```mermaid
stateDiagram-v2
    state "complete (pass, fail or cancelled)" as done
    state "complete (cancelled)" as cancelled
    [*] --> planned
    planned --> executing : due, checks pass, approved if hazardous
    planned --> cancelled : checks fail or it no longer fits
    planned --> cancelled : approval denied or missing
    planned --> cancelled : operator cancel, or contact.stop
    executing --> done : task completes
    note right of planned
        While its spacecraft is paused or its contact held,
        a due activity waits here instead of starting
    end note
```

**Task** (BD-13, BD-35, BD-41): the run of one activity in one contact
execution.

```mermaid
stateDiagram-v2
    state "complete (pass, fail or cancelled)" as complete
    [*] --> starting
    starting --> executing : execution begins
    starting --> complete : execution ends without beginning (fail)
    executing --> prompting : prompt
    executing --> complete : execution finishes (pass or fail)
    prompting --> retrying : retry
    retrying --> starting : old execution finished (new execution)
    retrying --> complete : old execution finished, no longer fits (cancelled)
    starting --> cancelling : cancel
    executing --> cancelling : cancel
    prompting --> cancelling : cancel
    retrying --> cancelling : cancel
    cancelling --> complete : execution finished (cancelled, or pass if it passed first)
    complete --> [*]
```

`executing` and `prompting` are substates of `running`. `contact.stop` ends a task in any of
these states as cancelled (BD-18, BD-59).

**Watchdog** (BD-43): a task with no progress for 30 s (or no
`task.begin` within 30 s of starting, or no confirmation of a cancel
within 30 s) becomes `stalled`, and passplan-executive
publishes `task.stall` once, saying what the task is waiting for (BD-89). When progress resumes, it returns to
`executing` and passplan-executive publishes `task.recover`. A stalled task doesn't
fail, and cancel, prompts and forced cancels still apply.

A **task execution** (BD-35) is one attempt by command-control (C2) to execute
a task. It reports **step progress** k/N (N is reported when the execution
begins and is fixed for that execution), any prompt, and a final pass, fail or
cancelled. A task has several task executions if it is retried; the as-run
record is each task's execution history. A retry waits until command-control
reports that the cancelled execution finished before it starts the new one, so a
task never has two executions running; events of any execution but the current
one are ignored (BD-56).

A task ends early with **cancel** (BD-34), whether an operator cancels it,
a prompt is answered with cancel, its bound is reached, or it can't start
(it no longer fits or fails a pre-start check). It completes as `cancelled`
with the reason recorded, and passplan-executive moves on to the next task. If
its execution was already requested, even if it never began, the task first waits
in `cancelling` until command-control reports that the execution finished, so the
next task never overlaps it (BD-57). `contact.stop` ends the wait (BD-59). If the
execution passed before the cancel took effect, the task completes as pass
(BD-60). A cancelled task counts as fail.

**Procedure** (BD-35): a static, spacecraft-agnostic Python script with a sequence of commands
and telemetry checks. command-control runs it step by step: it sends a
command, waits for the spacecraft's telemetry to confirm it, and moves to the
next step. If a step goes wrong the procedure tries to recover itself; if it
can't, it fails with a descriptive message (or, if written to, prompts for
direction). passplan-executive starts it with the **procedure ID, arguments and the
target spacecraft's SCID**. passplan-administrator owns procedures and their
metadata. The minimum metadata is:
- `scope`: **spacecraft** (sends commands; runs only between AOS and LOS) or
  **ground** (e.g. GEP connectivity check, antenna repositioning, telemetry
  archiving; runs anywhere in the contact window) (BD-14);
- `constraints`: telemetry conditions that must all be true before it may start (e.g. `battery_soc >= 40`);
- `expected_duration_s`: expected run time in seconds;
- `hazardous`: true/false; hazardous procedures need approval.

**Procedure arguments** (BD-32). A procedure is called with its arguments as
key/value pairs (e.g. `state: enable`). In v1 the arguments are **user
defined**: when an operator adds a task to the dynamic
list, or a task to a contact template, they enter the key/value pairs
directly. passplan-executive stores them with the task and passes them unchanged to
command-control; it does not check them against the procedure. A wrong
argument shows up as a failed task execution.

*v2:* each procedure publishes **argument definitions** in its metadata: a key,
a datatype and an optional default per argument. Datatypes are **number**
(`int` or `float`, with optional `min` and `max`) and **enum** (discrete; the
value must match one of a prescribed list of strings, e.g. `state` is `enable`
or `disable`). The exposed definitions allow argument validation and a smart
argument selection UI (pick lists for enums, bounded inputs for numbers,
defaults filled in). Example:

```json
"arguments": [
  { "key": "state",      "type": "enum",  "values": ["enable", "disable"], "default": "enable" },
  { "key": "setpoint_c", "type": "float", "min": -10.0, "max": 40.0,       "default": 20.0 },
  { "key": "retries",    "type": "int",   "min": 0,     "max": 5 }
]
```

**Contact template** (BD-03): a JSON document maintained by passplan-administrator
that defines a contact's tasks and their relative times. Its **contact type**
field (e.g. LEOP, Nominal, Anomaly, Blind acquisition) identifies it: there is
exactly one template per contact type, and Mission Planning assigns a contact
type to each contact. Spacecraft modes are out of scope in v1 (BD-45). A
template has two parts:
1. **Template activities**, in order. Each names a procedure and its arguments and
   has an **earliest start** relative to AOS or LOS (`AOS ± t`, `LOS ± t`), which
   also puts it in the AOS phase or the LOS phase (BD-48).
   Tasks run one at a time: a task starts at its earliest start or when the task
   before it completes, whichever is later (BD-27).
2. **The dynamic window**, `AOS + a` to `LOS − b` (default AOS + 60 s and LOS − 60 s).

Template activities **always run automatically**, unless the contact is held.

Example, Nominal contact type:

| # | Procedure | Scope | Earliest start | Purpose |
|---|---|---|---|---|
| 1 | `gep-check.py` | ground | AOS − 30 s | Check connectivity to the GEP antenna |
| 2 | `tx-on.py` | spacecraft | AOS + 30 s | Turn on the transmitter; real-time SOH telemetry starts |
| 3 | `no-operation.py` | spacecraft | AOS + 30 s | Confirm the command path |
| 4 | `health-check.py` | spacecraft | AOS + 30 s | Check SOH |
| — | *dynamic window* | — | AOS + 60 s to LOS − 60 s | Dynamic activities run here, once activities 1 to 4 are complete |
| 5 | `tx-off.py` | spacecraft | LOS − 30 s | Turn off the transmitter |
| 6 | `archive-telemetry.py` | ground | LOS | Archive the contact's telemetry |

SPC loads are not uploaded by a template activity; they arrive as `spc-load` activities
on the dynamic list (BD-36).

**Transmitter control (decided):** the SPC load's timed transmitter on/off and
the template's `tx-on.py`/`tx-off.py` are both kept for now; each backs up the
other on scheduled contacts. Planned change: remove `tx-on.py`/`tx-off.py` from
the Nominal template, rely on the on-board schedule, and keep them in the
**Blind acquisition** contact type, used for **ad-hoc contacts** (contacts
outside the spacecraft's on-board schedule). passplan-executive does not inspect SPC load
contents.

**Dynamic list** (BD-25, BD-26, BD-39, BD-41, BD-51 to BD-53): an ordered list of
independent one-off **dynamic activities**, independent of any contact. passplan
allocates one list to each spacecraft. The list is a ground construct: it
governs the spacecraft's configuration and schedule, and the spacecraft neither
owns it nor knows of it.

*Managing the list (passplan-administrator):*
- **passplan-administrator owns its content** and sends passplan-executive the complete list after
  every change (BD-51).
- **Mission Planning only adds**, first in, first out: each new activity goes at
  the end of the list.
- **Operators set the priority.** They can add, remove and reorder activities at
  any time. The order of the list is its priority order.
- Management works the same in either DynamicListMode.

*Running the list (passplan-executive):*
- **DynamicListMode** decides only who starts the activities: passplan-executive
  (**automated**) or the operator (**manual**).
- In the dynamic phase (BD-48), whenever no task is running, passplan-executive selects the
  **first activity in the list that fits** the remaining window (skip-ahead) and
  starts a task for it. An activity that doesn't fit waits for a later contact.
- When its task **passes, the activity is removed** from the list. When its task
  fails or is cancelled, the activity stays on the list, and the next activity
  may start in the same contact. passplan-executive tries the failed or cancelled activity
  again only in a later contact; an operator may start it sooner (BD-77). Each dynamic activity builds a history of tasks
  across contacts.
- The list may change at any time. Changes don't affect a running task; an
  activity removed while its task runs leaves the list when the task completes.
- The forecast passplan shows the dynamic activities projected into future
  dynamic windows, visually distinct from template activities (BD-40). Forecasts are
  published apart from as-run results (BD-76).

```mermaid
stateDiagram-v2
    [*] --> listed
    listed --> executing : selected by automation, or started by an operator
    executing --> removed : task passes
    executing --> listed : task fails or is cancelled
    executing --> removed : task ends after an operator removed the activity
    listed --> removed : removed by an operator
    removed --> [*]
```

Automation selects an activity only when the spacecraft's DynamicListMode is automated, its
passplan isn't paused, the contact isn't held and, if the activity is hazardous, it is
approved for this contact.

**SPC load** (BD-06, BD-36, BD-37): the mechanism for loading a schedule onto one
spacecraft. In v1 Mission Planning generates the schedule **once per day**, and
each on-board schedule runs for 24 h, **00:00:00Z to 23:59:59Z**. When a
spacecraft's load is available for upload, Mission Planning adds an
**`spc-load` activity to the dynamic list allocated to that spacecraft**, scheduling the upload as
an activity, with the **absolute path of the loadfile** as an argument (BD-37).
passplan-executive runs it like any other dynamic activity and never handles load contents.
When its task passes, the load is **uploaded**. It is **active**, the spacecraft's
**on-board schedule**, once the spacecraft reports its `schedule_version` in telemetry.
passplan keeps the two facts apart (BD-107). Load files are in a folder
mounted into the containers that need them (BD-95).

---

## 5. Operational scenarios

### OS-01 Receive a contact schedule and build contact executions
- **Trigger:** Mission Planning publishes a new contact schedule for a spacecraft (the complete schedule for that spacecraft over the horizon).
- **Flow:**
  1. passplan-executive stores the schedule: contacts per spacecraft, with antenna, AOS, LOS and contact type.
  2. It checks non-overlap per spacecraft. For each overlapping pair it rejects the second contact (`rejected`) and publishes an event.
  3. For each upcoming contact it creates a `scheduled` contact execution from the contact type's template and forecasts its task times in the passplan. If there is no template for the contact type, it rejects the contact instead and raises an alert (REQ-004).
  4. It flags template activities that can't fit the contact, or whose procedure is missing from the catalog, and records why.
  5. It cancels contact executions whose contacts are no longer in the schedule, unless they are already `active` (BD-08). Leaving a contact out is how Mission Planning cancels it, so no separate event is published (BD-82).
- **Outcome:** every upcoming scheduled contact has a contact execution in the passplan. The UI lists the contacts from the same schedule, and shows a contact's forecast when an operator opens it (BD-75, BD-76).
- **Events (indicative):** `contact-schedule.update`, `contact.reject`, `alert.raise`.

### OS-02 Add to or edit a dynamic list
- **Trigger:** Mission Planning adds an activity for a spacecraft, or an operator adds, removes or reorders activities on a dynamic list. Both happen in passplan-administrator, whatever the spacecraft's DynamicListMode.
- **Flow** (BD-51 to BD-53):
  1. passplan-administrator updates the dynamic list allocated to the spacecraft. An activity from Mission Planning goes at the end (first in, first out); the operator then orders the list by priority.
  2. It publishes the complete list to passplan-executive, which validates each activity against the catalog: the procedure exists.
  3. When a dynamic activity's task later passes, passplan-executive publishes `activity.complete` with the activity ID (BD-72). passplan-administrator drops the activity and publishes the shorter list; Mission Planning learns that the activity is done. A task that doesn't pass sends nothing, and the activity stays on the list.
  4. When an operator removes an activity, passplan-administrator publishes `activity.remove`, and Mission Planning logs it (BD-73).
- **Outcome:** the UI shows the current dynamic list allocated to each spacecraft, with a validity mark on each activity and expired SPC loads marked (BD-54).

### OS-03 Upload an SPC load
- **Trigger:** Mission Planning finishes the daily schedule and adds an `spc-load` activity to the dynamic list allocated to spacecraft *s* (BD-36).
- **Flow:**
  1. passplan-administrator puts the activity at the end of the list and sends the list to passplan-executive (OS-02). The operator moves it up if it should run before other activities (BD-53).
  2. In the dynamic window of the next contact, passplan-executive starts `spc-load` when it is the first activity in the list that fits (in manual mode, the operator starts it). When the task passes, it leaves the list and the load is uploaded; the load is active once the spacecraft reports its `schedule_version` (BD-107). passplan-executive's `activity.complete` tells Mission Planning, which uses it to track the on-board schedule (BD-72).
  3. If the upload fails or doesn't run, the task stays on the list for the next contact. If it is still on the list and no contact remains before 00:00:00Z of the day the load covers, passplan-executive raises an alert and requests a contact from Mission Planning.
  4. Once the day the load covers has ended, the load is **expired**: passplan-executive refuses to start it, in either DynamicListMode, and marks it expired on the list until the operator removes it (BD-54).
- **Outcome:** the spacecraft runs the latest schedule, and the active `schedule_version` is visible in spacecraft state.

### OS-04 Execute a contact (spacecraft in automated mode)
- **Trigger:** `contact.start` at AOS − 2 min.
- **Flow:**
  1. The contact execution becomes `active`.
  2. **AOS phase:** passplan-executive starts each template activity timed from AOS, one at a time, at its earliest start or when the previous task completes. In the Nominal example: `gep-check` at AOS − 30 s; `tx-on`, `no-operation` and `health-check` from AOS + 30 s.
  3. **Dynamic phase:** once every AOS-phase activity is complete and the dynamic window is open, it repeatedly starts the first dynamic activity in the list that fits the remaining window. A dynamic activity whose task passes is removed from the list.
  4. **LOS phase:** it starts each template activity timed from LOS, one at a time. In the Nominal example: `tx-off` at LOS − 30 s and `archive-telemetry` at LOS.
  5. Before every start, passplan-executive checks:
     - every constraint holds against the latest telemetry;
     - the task fits: spacecraft template activities before LOS, ground tasks before `contact.stop`, dynamic activities before the end of the dynamic window;
     - if `hazardous`, an approval exists;
     - an `spc-load` has not expired (BD-54);
     - for a spacecraft task, no earlier task may still be commanding the spacecraft, even one from the previous contact (BD-90).

     If a check fails, the task doesn't start: a template activity is cancelled (counts as fail); a dynamic activity stays on the list (BD-29). The last check is different: a template activity waits for the earlier task instead, as in step 6.
  6. A template activity whose start time passes while another task runs, or while an earlier task may still be commanding the spacecraft, starts late if it still fits; otherwise it is cancelled (BD-17).
  7. Tasks still running at their bound are cancelled (BD-18).
  8. At `contact.stop` (LOS + 2 min) the contact execution becomes `complete` and is graded pass or fail. passplan-executive reports the grade to Mission Planning, with the result of every template activity, including those that never started (BD-71).
- **Outcome:** routine contacts run without operator action, and every task has a result and reason.

### OS-05 Execute a contact (spacecraft in manual mode)
- **Trigger:** `contact.start` for a spacecraft in manual mode.
- **Flow:** template activities run automatically, as in OS-04. Automated execution of the dynamic list is suspended, and the operator starts each dynamic activity in passplan-executive. Managing the list works as in automated mode (OS-02, BD-52). passplan-executive enforces the same checks and bounds.
- **Outcome:** the operator controls the one-off work while the routine template still runs.

### OS-06 A task fails
- **Trigger:** command-control reports a task execution failed (e.g. a command not verified in telemetry), or a pre-start check fails.
- **Flow:**
  1. passplan-executive records the failure and its reason: the failed step and message from command-control, or the failing check and its value.
  2. The contact continues: remaining template activities and the dynamic window run (BD-16).
  3. A failed dynamic activity stays on the list. Automation moves on to the next activity, and tries the failed one again in a later contact; an operator may start it sooner (BD-77).
  4. If a task execution reports no progress for 30 s, or doesn't begin within 30 s, the task becomes `stalled` and passplan-executive raises one watchdog event for operators, and a clearing event when progress resumes. The task doesn't fail (BD-19, BD-43).
- **Outcome:** failures are visible at once in the UI and the as-executed record; the contact will be graded fail.

### OS-07 Hazardous procedure approval
- **Trigger:** a contact may run a hazardous activity: a template activity, or an activity on the spacecraft's dynamic list.
- **Flow** (BD-101):
  1. Approvals are per contact. At the approval lead time (default 15 min) before the contact's `contact.start`, or at once if the contact execution is built later, passplan-executive asks the Ops Lead to approve each hazardous activity that may run in that contact.
  2. The Ops Lead grants or denies each request in the UI before its deadline: a template activity's earliest start, or for a dynamic activity the contact's `contact.start`. A decision after the deadline, or a second decision, is refused.
  3. A granted activity may start in that contact, by automation or by an operator, in either DynamicListMode and during a hold. The grant lapses at the contact's `contact.stop`. A retry of the same task needs no new approval (BD-85).
  4. Without a grant by the deadline, passplan-executive raises an `approval-missing` alert. A template activity that isn't granted, or is denied, is cancelled, even while its contact is held or its spacecraft paused. A dynamic activity stays on the list and doesn't start in that contact; its next contact gets a new request.
- **Outcome:** no hazardous procedure runs without an Ops Lead's recorded approval for that contact. Sequence 16 in [sequences.md](sequences.md) shows a grant and a missed deadline.

### OS-08 Spacecraft mode changes (retired)
Retired in rev. 7: spacecraft modes are out of scope for v1 (BD-45). The ID is not reused.

### OS-09 Pause and resume passplan (corner case)
- **Trigger:** the Ops Lead pauses passplan for a selection of spacecraft (one, several or all), e.g. to recover from a bad schedule distribution. This is expected in well under 10% of operations (BD-44).
- **Flow:**
  1. For a paused spacecraft, passplan-executive starts **no** tasks of any kind. `contact.start` and `contact.stop` still fire at their predicted times (BD-42).
  2. Procedures already running are not touched. They run to completion in command-control, and passplan-executive records their results. Forced cancels at task bounds still apply.
  3. On resume, contact executions in progress (between `contact.start` and `contact.stop`) continue: planned template activities follow the late-start rule; dynamic activities stay on the list. Contact executions whose `contact.stop` came while paused, with no task run, completed as **skipped** at that moment, their template activities cancelled with reason "paused" (BD-28, BD-42).
- **Outcome:** operators can stop passplan automation for some or all spacecraft at once and restart it cleanly. The on-board schedule's timed transmitter off still applies.

### OS-10 Schedule changes or a contact is requested
- **Trigger:** Mission Planning publishes a revised schedule (e.g. after a contact request, an antenna change or a contact type change).
- **Flow:** as OS-01. Contact executions are updated in place where the contact still exists; those for removed contacts are `cancelled`. An `active` contact execution finishes under the old schedule (BD-08). A contact keeps its ID in every schedule version (BD-106). A rejected or cancelled contact that comes back in a later schedule gets a new contact execution in place of the old one (BD-105). Dynamic lists are unaffected. If a replan withdraws an SPC load whose `spc-load` activity is still listed, an operator removes that activity in passplan-administrator, since Mission Planning only adds in v1 (BD-53).

### OS-11 Missed or short contact
- **Trigger:** the ground link doesn't come up (e.g. the GEP check fails and no spacecraft task succeeds), or it drops before LOS.
- **Flow:** passplan-executive keeps to the predicted times from the visibility report (BD-30). Tasks fail or are cancelled at their bounds and are recorded with their reasons; the ground's AOS/LOS reports are recorded and shown. The contact is graded fail (if no task ran at all, it also fails). Dynamic activities that didn't run or failed stay on the list; an SPC load that wasn't uploaded falls under OS-03.
- **Outcome:** no task is silently lost.

### OS-12 Operator situational awareness
- **Trigger:** an operator opens the passplan UI.
- **Flow:** the UI presents the passplan in three views:
  - **Upcoming contacts:** for each, the spacecraft, antenna, AOS/LOS and contact type, as Mission Planning scheduled them. When the operator opens a contact, the UI also shows its forecast (BD-75), marked as a prediction so that it can't be mistaken for as-run results (BD-76): the forecast template activities (with scope, hazardous markers, pending approvals and feasibility), and the dynamic activities projected into its dynamic window, shown visually distinct from template activities (BD-39). The forecast is provisional: it changes with the performance of preceding contacts. The current dynamic list allocated to the spacecraft is also shown.
  - **Active contacts:** live and by default for every active contact execution, with detail building up as events arrive, not from a forecast (BD-75):
    - contact window, AOS and LOS
    - the task list with each task's state, result and step progress (k/N)
    - the task currently running, any open prompt, and whether the contact is held
    - remaining time to LOS in seconds, counting down
  - **As-executed history:** completed contact executions with the tasks that ran, each task's result and reason, and the contact's grade.
  - **Contact timeline ("Active (beta)"):** for a wall display in the control center, one table of the contacts around now, by default the last hour's completed ones, every active one and the next hour's upcoming ones (BD-112). A contact keeps its row as it goes from scheduled to active to complete, with a line marking now, so the picture doesn't jump as contacts start and end. Each row shows the contact's state, how many of its activities have run, its activities as marks on a small time track (forecast, running, pass, fail, not run), the running procedure and its step, and its result. Non-pass results stand out by shape as well as colour. In v1 a held contact and a contact of a paused spacecraft both show as paused (#55). It is a beta: it offers no actions, and Active stays the start page until it replaces it.

  - **Alerts and approvals:** alerts for what passplan handled or can't handle (a rejected contact, a missing template, an invalid activity, a daily load at risk, a contact held up, a missing approval), and the approvals the Ops Lead has to give, with their deadlines.

  The UI also shows each spacecraft's PassplanMode, DynamicListMode and active `schedule_version`, with a prominent marker on paused spacecraft.
  The v1 UI is basic. It will be extended through UX design and testing focused on operator needs (BD-75).
- **Outcome:** one place to see what will happen, what is happening and what happened.

### OS-13 Maintain the procedure and template catalog
- **Trigger:** a procedure, its metadata or a contact template is added, changed or retired in passplan-administrator.
- **Flow:**
  1. passplan-administrator publishes the change.
  2. passplan-executive updates its copy and re-validates upcoming contact executions that use the procedure (scope, duration fit, hazard flag) or the template (re-forecasting them).
  3. Mission Planning uses the catalog to choose contact types and the procedures of dynamic activities.

### OS-14 Run the demo (demo only)
- **Trigger:** the Demo Operator runs `docker compose up` with a scenario.
- **Flow:**
  1. The containers start and the simulation clock begins.
  2. passplan-administrator loads the procedure and template catalog.
  3. Mission Planning publishes the contact schedule and adds dynamic activities, including the daily `spc-load` for each spacecraft.
  4. passplan-executive executes contacts through command-control.
  5. The spacecraft emulator answers with telemetry.
  6. Scripted events (procedure failures and prompts, schedule changes, missed contacts) fire at set simulated times.
- **Outcome:** a repeatable demo that runs faster than real time and doubles as a system test.

### OS-15 Respond to a procedure prompt
- **Trigger:** a running procedure prompts for direction (BD-20).
- **Flow:**
  1. The task becomes `prompting`. passplan-executive publishes it as `task.prompt`, which the UI shows to the operator (BD-69, BD-74); the contact's task sequence waits, and the clock keeps running.
  2. An operator responds:
     - **retry**: passplan-executive cancels the prompting execution, waits until command-control reports it finished, then starts a new task execution of the same task (BD-56). It refuses a retry that fails the pre-start checks, such as one that can't finish before the task's bound; the prompt stays open and the operator can still cancel (BD-85);
     - **cancel**: passplan-executive cancels the execution; once command-control reports it finished, the task completes as cancelled and passplan-executive moves on to the next task (BD-34, BD-57).

     To stop automation in the contact, the operator holds it (OS-16).
  3. If no response arrives before the task's bound, the task is cancelled (BD-18).
- **Outcome:** a procedure can ask for help without stalling other contacts; the prompt affects only its own contact execution.

### OS-16 Hold a contact execution
- **Trigger:** an operator holds an active contact execution, e.g. for an anomaly response (BD-21).
- **Flow:**
  1. The contact execution becomes `held`. Automation starts nothing more in it; a task already running continues.
  2. The operator drives the contact: **start** a template activity or a dynamic activity (first adding it to the dynamic list in passplan-administrator if needed), or **cancel** the running task (it completes as cancelled once its execution has finished, and only then can the next one start, BD-57) or a planned template activity (it completes as cancelled). Pre-start checks and scope bounds still apply (BA-06).
  3. The operator **resumes**: the contact execution returns to `active`, planned template activities follow the late-start rule, then the dynamic window continues.
  4. If the contact window ends while held, the contact execution completes and is graded as usual.
- **Outcome:** an operator can take over one contact without pausing the rest of the constellation.

---

## 6. Demo environment

### 6.1 Deployment

All applications are **containerized**, written in **Python with FastAPI**, and
deployed on **one laptop with Docker Compose**. One command brings up the whole
system, and nothing outside the laptop is needed.

| Container | Role |
|---|---|
| **passplan-executive** | The orchestrator, the system under demonstration. Built Kubernetes-ready (health, metrics, graceful shutdown), but run under Compose for the demo |
| **passplan-ui** | Operator web UI (OS-12), served to the laptop's browser. Consumes events to keep the view current, and sends the operator's requests to passplan-executive and passplan-administrator (BD-74) |
| **passplan-administrator** | Procedure and template catalog: spacecraft-agnostic Python procedures, their metadata, and contact templates. Serves them by API and publishes catalog changes. Also manages the dynamic lists: takes activities from Mission Planning and operator edits, and publishes the complete list to passplan-executive (BD-51). Reports activities an operator removed to Mission Planning (BD-73) |
| **mission-planning** (emulator) | Reads the scenario's **visibility files** (predicted AOS and LOS for each spacecraft–antenna pair) in place of Flight Dynamics (BD-33); schedules non-overlapping contacts with antenna and contact type, leaving turnaround time on each antenna (BD-91); builds the daily SPC load per spacecraft and adds an `spc-load` activity to the dynamic list allocated to it (BD-36); adds other dynamic activities; answers contact requests |
| **command-control** (emulator) | Combined commanding and telemetry. Runs procedures from passplan-administrator (sequences of commands and telemetry checks) on request events, given task and execution IDs, procedure ID, arguments and SCID; reports step progress, prompts and results for each task execution; accepts cancel; can run several in parallel; sends commands through ground; decodes telemetry; publishes spacecraft state; can inject procedure failures and prompts |
| **spacecraft** (emulator) | *n* vehicles. Each one executes commands and its on-board schedule, models its battery, storage and transmitter, and generates telemetry: SOH and **command verification**. Can inject faults (command rejection) |
| **ground** (emulator) | Ground sites and antennas. Raises AOS/LOS for scheduled contacts; carries commands and telemetry only while a contact is up and the transmitter is on; can inject a missed contact or an early LOS |
| **sim-clock** | Shared simulated time; adjustable speed; pause. Every container reads time from it |
| **kafka** | Apache Kafka event broker, as a single node in KRaft mode (no ZooKeeper) for the laptop. A one-shot **kafka-init** container creates the topics at start-up |
| **postgres** | PostgreSQL: passplan-executive's state and outbox (ADR 0006), and passplan-administrator's dynamic lists (BD-95) |
| **redis** | Redis: state that speeds up a restart (ADR 0008) |

[deployment.md](deployment.md) shows the containers, their storage and what each uses,
drawn from the model.

### 6.2 Default scenario

| Parameter | Default | Configurable |
|---|---|---|
| Spacecraft *n* | 12, LEO sun-synchronous (~550 km), 2 planes | yes |
| Ground sites | **Svalbard** (~78.2° N, 15.4° E) and **Alaska** (Fairbanks area, ~64.8° N, 147.7° W) | yes |
| Antennas per site | **3** | yes, per site |
| Clock speed | 10x | yes, from 1x to 30x (BD-99), also pause |
| Schedule horizon | 24 h | yes |
| On-board schedule | generated and loaded once per day; runs 00:00:00Z to 23:59:59Z (BD-36) | no |
| DynamicListMode at start | automated for every spacecraft | yes, per spacecraft |
| PassplanMode at start | operating for every spacecraft | yes, per spacecraft |
| Contact window | AOS − 2 min to LOS + 2 min | yes, global |
| Minimum gap between contacts of one spacecraft | 0 | yes, global |
| Dynamic window | AOS + 60 s to LOS − 60 s | yes, per template |
| Watchdog (no progress, no begin, or cancel not confirmed) | 30 s | yes, global (per-procedure override in v2) |

High-latitude sites see polar-orbiting spacecraft on most orbits, so the default
gives frequent contacts across six antennas. Several contact executions are
active at the same time, which is what the orchestrator needs to demonstrate.

### 6.3 Demo constraints

- It runs within a typical laptop budget (target ≤ 4 CPU cores and ≤ 8 GB RAM for all containers).
- Scenarios are files, so the same demo gives the same results every time.
- No real RF, hardware, CCSDS framing or flight software.

---

## 7. Modes and controls

### 7.1 Spacecraft modes

Out of scope for v1 (BD-45). passplan and the demo focus entirely on the ground
and ignore spacecraft modes (safe mode, mission mode, orbit maneuver or orbit
raising, calibration, ACS modes such as LVLH or sun point). Spacecraft-mode
awareness is v2 (§9.1).

### 7.2 passplan execution controls

One control per scope (BD-05). PassplanMode and DynamicListMode are kept per
spacecraft and set on a selection of spacecraft: one, several or all (BD-44).

| Control | Scope | Who | Effect |
|---|---|---|---|
| **PassplanMode**: operating / paused | selected spacecraft | Ops Lead | passplan-executive starts no tasks for the paused spacecraft; running tasks continue (OS-09) |
| **DynamicListMode**: automated / manual | selected spacecraft | Operator | In manual, automated execution of the dynamic list is suspended; the operator starts each dynamic activity in passplan-executive. It has no effect on managing the list (BD-52). Template activities still run automatically (OS-05) |
| **Hold / resume** | one contact execution | Operator | Automation starts nothing in that contact; the operator starts and cancels its tasks (OS-16) |
| **Prompt response** | one task | Operator | Answers a procedure's prompt with retry or cancel (OS-15) |

Switching DynamicListMode applies from the next dynamic activity. No control interrupts
a running task except **cancel** (a task command during a hold, or a prompt response) and the
forced cancel at a task's bound.

---

## 8. Policies and constraints

- **Safety:** passplan-executive never sends individual commands. It starts procedures only after checking their constraints, scope, timing and (if hazardous) approval.
- **Authority:**
  - Mission Planning owns the contact schedule, contact type assignment, and SPC loads. It adds activities to the dynamic lists but doesn't order or remove them (BD-53).
  - passplan-administrator has sole responsibility for the list and content of procedures (scripts and metadata) and contact templates; every other application only reads them (BD-50). It also owns the content of the dynamic lists (BD-51).
  - Operators set the priority of dynamic activities by ordering the lists (BD-53).
  - passplan-executive owns the passplan, executes, and may only request changes.
- **Timing** (scope bounds, BD-14, BD-18):
  - A spacecraft task runs only between AOS and LOS, and is cancelled at LOS.
  - A ground task runs only within the contact window, and is cancelled at `contact.stop`.
  - The task of a dynamic activity runs only within the dynamic window, and is cancelled at its end.
  - A task starts only if it can finish (`expected_duration_s` plus a configurable margin) before its bound.
- **Concurrency:** one task at a time per contact execution. At most one spacecraft task commands a spacecraft at a time, across all its contacts, until command-control confirms that it finished (BD-90); ground tasks of two contacts whose windows overlap may run at the same time. Different spacecraft run in parallel. passplan-executive relies on command-control to finish a cancelled execution within 2 s (BD-102).
- **Auditability:** every contact execution and task transition, approval, prompt and response, hold, resume, task command, DynamicListMode and PassplanMode change is recorded as an event with time, actor and reason.
- **Loose coupling:** all integration uses versioned event schemas (CloudEvents envelope on Kafka) and versioned APIs. passplan holds no direct knowledge of the other applications' internals.
- **State:** restarting passplan-executive must not lose the passplan (planned and as-executed contact executions), holds, open prompts, approvals, or each spacecraft's DynamicListMode and PassplanMode.
- **Security (demo level):** simple role-based access in the UI (Ops Lead, Operator). Real identity integration is out of scope.

---

## 9. Capabilities needed (bridge to requirements)

| ID | Capability | Scenarios |
|---|---|---|
| CAP-01 | Ingest contact schedules (with contact types) from Mission Planning and dynamic lists from passplan-administrator, and enforce non-overlap per spacecraft | OS-01, OS-02, OS-03, OS-10 |
| CAP-02 | Build contact executions from contacts and contact templates (ordered tasks, earliest starts, dynamic window) and forecast them, with the dynamic activities, in the passplan | OS-01, OS-02, OS-10 |
| CAP-03 | Upload the daily SPC load through the dynamic list and track it to activation | OS-03 |
| CAP-04 | Check procedure constraints, scope, time fit and approvals before every start | OS-04, OS-05, OS-06, OS-07 |
| CAP-05 | Start, track and cancel task executions in command-control for a target spacecraft | OS-04, OS-05, OS-06 |
| CAP-06 | Drive the contact execution and task lifecycles from `contact.start`/`contact.stop`, task bounds and procedure results, and grade each contact | OS-04, OS-06, OS-11 |
| CAP-07 | Per-spacecraft automated and manual execution of the dynamic list | OS-05, §7.2 |
| CAP-08 | Pause and resume execution for a selection of spacecraft (PassplanMode) | OS-09 |
| CAP-09 | Request contacts from Mission Planning | OS-03 |
| CAP-10 | Provide operator situational awareness over the passplan: upcoming, active and as-executed contacts | OS-12 |
| CAP-11 | Record and publish contact execution, task and operator events and history | all |
| CAP-12 | Consume the procedure and template catalog and re-validate contact executions when it changes | OS-01, OS-02, OS-13 |
| CAP-13 | Run repeatable demo scenarios in containers on a simulated clock | OS-14 |
| CAP-14 | Let operators intervene: answer procedure prompts, hold and resume a contact execution, and start or cancel its tasks | OS-15, OS-16 |
| CAP-15 | Manage procedures, contact templates and dynamic lists in passplan-administrator | OS-02, OS-10, OS-13, OS-16 |

### 9.1 Deferred to v2

These capabilities are decided as out of scope for v1. They get CAP IDs and requirements when v2 is planned.

| Capability | v1 behavior | Source |
|---|---|---|
| Procedure argument definitions (datatype, min/max, enum values, defaults) exposed as a schema; argument validation; smart argument selection UI | Arguments are user-defined key/value pairs, passed through unchecked | BD-32 |
| Gate tasks on reported signal lock and other constraint handling | Timing from predicted AOS/LOS only | BD-30 |
| Checkpoints in the dynamic list | None | BD-22 |
| Extensions to prioritize and groom the dynamic list | Mission Planning adds at the end; operators order the list | BD-53 |
| Mission Planning acting on an activity an operator removed, e.g. replanning | Mission Planning only logs it | BD-73 |
| Automatically retrying a failed dynamic activity in the same contact | Tried again in a later contact | BD-77 |
| External automation that responds to failures and prompts, or manages dynamic lists, with its own authorization | Operators do it through the UI; the topics such automation needs are already published | BD-80 |
| A manual mode for list management functions | Management works the same in either DynamicListMode | BD-52 |
| Spacecraft-mode awareness (mode in telemetry, procedure `modes`, mode pre-start check, mode-change handling) | Spacecraft modes ignored | BD-45 |
| Per-procedure watchdog timeout in the procedure metadata | One global watchdog timeout (default 30 s) | BD-43 |
| A limit on the wait for an unconfirmed cancel, so later activities such as `tx-off` can still run | The contact waits until `contact.stop` | BD-59 |
| Flight Dynamics as a separate set of services (orbit determination, propagation, visibility computation) | Scenario visibility files read by the Mission Planning emulator | BD-33 |
| Continuous planning and scheduling, with the latest load generated at a fixed offset before every contact | Schedule generated and loaded once per day; runs 00:00:00Z to 23:59:59Z; uploaded by an `spc-load` dynamic activity | BD-36 |
| Operators overriding any restriction automation applies, such as starting or retrying a task that fails a pre-start check | Pre-start checks apply to everything an operator starts or retries | BD-86 |
| passplan-executive checking that contact windows on one antenna don't overlap | Mission Planning leaves the turnaround time | BD-91 |
| An archive application that keeps the event record of every contact | passplan-executive keeps the as-executed history for at least 7 days (REQ-052) | BD-84 |
| Track planned vs active schedule versions | A load is uploaded when its task passes, and active when the spacecraft reports its `schedule_version` (BD-107) | BD-06 |
| An Ops Lead action to release a spacecraft for commanding when command-control never confirms a cancel | The spacecraft's later contacts are held up, and passplan-executive raises `contact-held-up` | BD-102 |
| Kubernetes deployment, with a local kind cluster | Docker Compose on one laptop; the applications are built Kubernetes-ready | BD-100 |
| Central log collection and search (Elasticsearch and Kibana) | Logs on stdout, already in their format | BD-93 |
| Running passplan-executive safely with more than one instance (leader election with fencing), and command-control enforcing a task's bound itself | One instance under Compose | #39 |

---

## 10. Assumptions

1. The v1 demo has no Flight Dynamics service. The scenario provides visibility files (predicted AOS and LOS per spacecraft–antenna pair), and the Mission Planning emulator builds the contact schedule from them directly (BD-33). The visibility files therefore fix the spacecraft and antennas a scenario can use.
2. Each antenna serves one spacecraft at a time. Contacts of one spacecraft don't overlap (BD-09). Mission Planning leaves enough turnaround time that contact windows on the same antenna don't overlap either: at least 4 minutes from LOS to the next AOS with the default window. passplan-executive doesn't check this in v1 (BD-91).
3. Mission Planning assigns contact types; passplan-administrator holds the templates, one per contact type.
4. command-control can run several procedures in parallel, including for the same spacecraft. passplan-executive's first version runs one task at a time per contact execution.
5. passplan-executive checks start constraints against the latest telemetry before every start. command-control runs the in-procedure telemetry checks.
6. Task executions are asynchronous: passplan-executive requests an execution or a cancel by event, and command-control reports progress, prompts and results by event (BD-23).
7. command-control fetches the procedure script from passplan-administrator when it runs it. passplan-executive sends only the task and execution IDs, the procedure ID, the arguments and the SCID.
8. SPC loads and spacecraft state carry a `schedule_version` (BA-01).

The full list of decisions and assumptions is in `docs/behavior-decisions.md`.

## 11. Open questions

- **O-3** Closed: the contact executor runs inside passplan-executive, and the procedures in command-control (BD-98).
- **O-4** Closed: a local folder mounted into the containers (BD-95).
- **O-5** Closed: dynamic lists are in passplan-administrator's own database (BD-95).

Decided in rev. 8: BD-99 to BD-111, among them clock speeds up to 30x, approvals per
contact, command-control's cancel guarantee, one producer per topic, contact identity,
contacts that come back, and uploaded vs active SPC loads.

Decided in rev. 7: everything in `docs/behavior-decisions.md` (BD-01 to BD-98),
including the contact execution and task lifecycles, contact windows,
non-overlap, scope, prompts, holds, forced cancels, grading, skip-ahead
dynamic lists, ordered template activities (former O-1), predicted AOS/LOS timing,
the `skipped` contact result and the new terminology.

Decided in rev. 6:
- The dynamic list is allocated per spacecraft, not per contact (wording corrected by BD-52). Tasks that succeed are removed.
- The contact schedule is published per spacecraft.
- Replans can retract SPC loads (superseded by BD-53), and procedures and templates can be retired.

Decided in rev. 5:
- passplan-administrator owns contact templates as well as procedures.
- The dynamic window defaults to AOS + 60 s through LOS − 60 s.
- A procedure start carries the procedure ID, arguments and SCID.

## 12. Glossary

| Term | Meaning |
|---|---|
| **Activity** | A planned procedure call (procedure name, arguments, constraints, timing); a template activity or a dynamic activity. It becomes a task when passplan-executive starts it (BD-41) |
| **Alert** | A message to operators about something passplan handled or can't handle, such as a rejected contact or a missing approval; one of a fixed list of codes |
| **Approval** | An Ops Lead's grant for one hazardous activity in one contact; it lapses at that contact's `contact.stop` (BD-101) |
| **Ad-hoc contact** | A scheduled contact outside the spacecraft's on-board schedule; uses the Blind acquisition contact type |
| **AOS / LOS** | Acquisition / loss of signal: when the spacecraft comes into and goes out of view of the antenna |
| **Blind acquisition** | Contacting a spacecraft outside its on-board scheduled contacts by commanding its transmitter on from the ground; a contact type |
| **C2** | Command and control. In the demo, the command-control service |
| **Cancel** | The one word for ending a task early: operator command, prompt response, forced cancel at the task's bound, or a task that can't start. The task completes as cancelled (counts as fail), once any execution of it has finished, and passplan-executive moves on (BD-34, BD-57). If the execution passed before the cancel took effect, the task completes as pass (BD-60) |
| **Command verification** | Spacecraft telemetry confirming a command was accepted and executed |
| **Constellation schedule** | The one active schedule: on-board schedules, dynamic lists, the contact schedule and the passplan |
| **Contact** | Mission Planning's booking of one antenna for one spacecraft over a visibility, with AOS, LOS and a contact type |
| **Contact execution** | passplan-executive's run of one contact: `scheduled → active (held) → complete`, or `rejected` / `cancelled`; graded pass, fail or skipped |
| **Contact schedule** | Mission Planning's list of contacts, each with antenna, AOS, LOS and contact type |
| **Contact template** | JSON document defining a contact's ordered tasks, their earliest starts and the dynamic window; identified by its contact type |
| **Contact type** | Field of a contact template (e.g. LEOP, Nominal, Anomaly, Blind acquisition); one template per type; assigned to each contact by Mission Planning; independent of spacecraft mode (out of scope in v1) |
| **Contact window** | `contact.start` (AOS − 2 min) to `contact.stop` (LOS + 2 min) |
| **Contact phases** | The three parts of a contact execution, in order: AOS phase (template activities timed from AOS), dynamic phase (dynamic activities), LOS phase (template activities timed from LOS) |
| **Dynamic list** | The ordered list of independent dynamic activities that passplan allocates to one spacecraft. A ground construct that governs the spacecraft's configuration and schedule (BD-52). Managed by passplan-administrator; its order is its priority; an activity is removed when its task passes |
| **Dynamic activity** | An activity on the dynamic list allocated to a spacecraft; carries over between contacts until its task passes |
| **Dynamic window** | The part of a contact when dynamic activities may run: AOS + a to LOS − b (default AOS + 60 s to LOS − 60 s) |
| **External automation** | Software outside passplan that could answer prompts or manage dynamic lists on the operator's behalf; v2 or later (BD-80) |
| **GEP** | Ground entry point: the ground station antenna through which a contact is made |
| **Ground task** | A task whose procedure has scope ground; runs within the contact window |
| **Hold** | Operator takes over one contact execution; automation starts nothing in it until **resume** |
| **LEOP** | Launch and early orbit operations |
| **DynamicListMode** | Per spacecraft, set on a selection: automated (passplan-executive starts dynamic activities) or manual (the operator starts them). Governs execution only, not list management (BD-52) |
| **Manual mode** | DynamicListMode manual |
| **On-board schedule** | The schedule a spacecraft is executing, loaded by an SPC load |
| **Pass / fail** | The result of a task or a complete contact execution. A task can also complete as **cancelled** |
| **Skipped (contact)** | A contact execution whose contact window ended while its spacecraft was paused, with no task run; neither pass nor fail |
| **The passplan** | Scheduled contacts overlaid with task times and status: forecast for future contacts (template activities and projected dynamic activities, subject to change), actual for completed ones |
| **passplan** | The system: passplan-administrator, passplan-executive and the passplan UI. Not to be confused with **the passplan**, the schedule (BD-55) |
| **passplan-administrator** | The application that administers passplan's core components: creates, updates and deletes contact templates and procedures, and adds, removes and reorders activities on the dynamic lists |
| **passplan-executive** | The application that executes passplan at run time, given the rules and activities passplan-administrator prescribes |
| **PassplanMode** | Per spacecraft, set on a selection: operating, or paused (passplan-executive starts no task for that spacecraft until the Ops Lead resumes; running tasks are not affected) |
| **Pause** | Setting PassplanMode to paused for a selection of spacecraft |
| **Procedure** | A static, spacecraft-agnostic Python script of commands and telemetry checks, maintained by passplan-administrator and run by command-control, with metadata: scope, constraints, expected duration, hazardous flag |
| **Procedure argument** | A key/value pair passed to a procedure; user defined in v1, typed by argument definitions in v2 (§9.1) |
| **Procedure catalog** | The procedures, their metadata and the contact templates maintained by passplan-administrator |
| **Prompt** | A procedure asking for direction during a task execution; answered with retry or cancel |
| **Retry** | Prompt response: cancel the prompting execution and, once it has finished, start a new task execution of the same task |
| **SCID** | Spacecraft identifier: the target of a task execution |
| **SOH** | State of health: real-time housekeeping telemetry |
| **Spacecraft task** | A task whose procedure has scope spacecraft; runs only between AOS and LOS |
| **SPC load** | Stored program command load: the mechanism for loading a schedule onto one spacecraft. In v1 generated once per day for 00:00:00Z to 23:59:59Z and uploaded by an `spc-load` activity on the dynamic list. Uploaded when that task passes, active when the spacecraft reports its `schedule_version` (BD-107) |
| **Task** | The run of one activity in one contact execution: `starting → running (prompting) → complete (pass, fail, cancelled)`; a retry goes through `retrying` back to `starting`, and a cancel through `cancelling` to `complete` |
| **Task execution** | One attempt by command-control to execute a task, reporting step progress k/N and a final result; a retry is a new task execution |
| **Template activity** | An activity defined by the contact template; belongs to one contact execution and counts as fail if it doesn't run |
| **Visibility** | A period when a spacecraft is above an antenna's horizon mask; geometry only |
| **Visibility file** | Demo input listing predicted visibilities (spacecraft, antenna, AOS, LOS); read by the Mission Planning emulator in place of Flight Dynamics (v1) |
| **Watchdog** | Marks a task `stalled` and raises one event when its execution reports no progress (or doesn't begin, or doesn't confirm a cancel) for 30 s; clears when progress resumes; doesn't fail the task |
