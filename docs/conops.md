# passplan: Concept of Operations (CONOPS)

- Status: Draft for review (rev. 6)
- Date: 2026-12-13
- Structure: follows ISO/IEC/IEEE 29148 (Operational Concept), shortened

This document describes how a satellite operations center (SOC) flies a
constellation of *n* spacecraft with **passplan** as its pass orchestrator, and
the containerized demo environment in which passplan is proven. It is the source
for use cases and requirements: every operational scenario (`OS-nn`) and
capability (`CAP-nn`) has an ID so the SysML model can trace back to it.

---

## 1. Scope

### 1.1 Purpose of this work

This is a **quick prototype and proof of concept** of a pass orchestrator that
is **loosely coupled** to the other applications of an event-driven operations
system. The demo shows that passplan can execute contacts for a constellation
using only published interfaces (events and APIs) of the applications around it.
Those applications are emulated or minimal.

### 1.2 What passplan does

For every scheduled contact between a spacecraft and a ground antenna, passplan:

1. **builds the pass**: overlays the contact with its activities. These come from
   the **pass template** that Mission Planning assigned to the contact
   (procedures timed relative to AOS or LOS, or chained after one another) and the
   spacecraft's **dynamic list** (an ordered list of one-off procedures,
   independent of any particular contact);
2. **orchestrates execution**: at the right time it asks the command-telemetry
   service to run each procedure, after checking the procedure's constraints,
   hazard flag, applicable spacecraft modes and fit in the remaining time;
3. **reports**: publishes pass and activity status as it happens, keeps the
   as-executed record, and serves both to the operator UI.

The template always runs automatically. The dynamic list runs automatically or
under operator control, depending on the spacecraft's **execution mode**
(automated or manual). An operator can **pause** all passplan execution (§7.2).

### 1.3 What passplan does not do

- **Planning and scheduling.** Mission Planning computes visibilities, schedules
  contacts, assigns antennas and templates, produces SPC loads and (in automated
  mode) fills dynamic lists. passplan executes that plan and does not change it.
  It can *request* a contact from Mission Planning, but it cannot schedule one.
- **Individual commands.** passplan never builds or sends telecommands. It calls
  procedures, and the command-telemetry service runs the commands and telemetry
  checks inside them.
- **Procedure and template management.** The procedure-manager application owns
  the procedures, their metadata and the pass template definitions.
- **Ground station control**: antenna pointing, RF and modems.
- **Degraded operations** (broker or dependency outages): out of scope for the demo.

---

## 2. Current situation and motivation

Small and mid-size operators often run contacts with scripts, checklists or the
pass automation built into a monolithic mission control product. The problems are:

- **Manual execution.** Operators start each procedure by hand on every contact.
  Effort grows with constellation size *n*.
- **Tight coupling.** Pass automation is tied to one vendor's C2 and scheduling
  software, so changing either means rework.
- **Weak situational awareness.** It is hard to see what will run on upcoming
  contacts, what is running now and what actually ran, with pass/fail status.
- **Poor traceability.** "Why didn't this procedure run?" and "who approved this
  hazardous procedure?" are hard to answer afterwards.

## 3. Justification for change

A loosely coupled, event-driven pass orchestrator:
- runs routine contacts automatically, so operators manage by exception;
- checks procedure constraints, modes and timing before every call, and holds
  hazardous procedures for approval;
- gives operators one view of planned, active and as-executed passes;
- plugs into different mission planning and C2 products through a published contract.

---

## 4. Proposed system

### 4.1 Operational context

```
 Mission Planning ── contact schedule (antenna + template), SPC loads, ──▶ ┌──────────┐ ◀── operator actions ── passplan UI
       ▲              dynamic lists                                      │ passplan │ ── pass / activity status ──▶ (Operators)
       └──────────── contact requests ────────────────────────────────── └──────────┘
                                                                           │  ▲    ▲
                         procedure-manager ── procedure metadata ──────────┼──┼────┘
                                │                                          │  │
                                │ procedure scripts      procedure calls  ▼  │  procedure results, telemetry, AOS/LOS
                                └──────────────────────▶ ┌───────────────────┐
                                                         │ command-telemetry │ ── commands ──▶ ground ──▶ spacecraft (n)
                                                         │                   │ ◀── telemetry ── ground ◀── (incl. command verification)
                                                         └───────────────────┘
```

Events on **Kafka** carry schedules, SPC loads, dynamic lists, procedure and template catalog
changes, telemetry, spacecraft mode changes, contact status, pass status and operator actions. Procedure execution is
started by an **API call to command-telemetry** and completes asynchronously
(§10). Operators use the passplan UI, which calls passplan's HTTP API.

### 4.2 Actors

| ID | Actor | Role |
|---|---|---|
| A-01 | **Flight Director / Ops Lead** | Owns operations; approves hazardous procedures; may pause and resume passplan |
| A-02 | **Spacecraft Operator** | Watches passes in the UI; switches a spacecraft between automated and manual; manages and starts dynamic-list activities in manual mode; handles failures |
| A-03 | **Mission Planning** (system) | Computes visibilities; schedules contacts and maps each to an antenna; assigns the pass template for each contact (e.g. blind-acquisition for ad-hoc contacts); builds per-spacecraft SPC loads; fills dynamic lists in automated mode; answers contact requests |
| A-04 | **Command-telemetry service** (system) | Runs procedures on request: steps through each procedure's commands and telemetry checks against the target spacecraft; sends commands; receives and decodes telemetry; reports results and spacecraft state |
| A-05 | **Ground Station Network** (system) | Sites with antennas; provides the link during a contact; reports AOS and LOS |
| A-06 | **Spacecraft** (system, *n*) | Executes commands and its SPC load; produces telemetry, including SOH and command verification (whether each command was accepted and executed), while its transmitter is on |
| A-07 | **Demo Operator** (demo only) | Starts and resets the demo, sets the scenario and clock speed, injects faults |
| A-08 | **Procedure Manager** (system) | Maintains the catalog of operations procedures (scripts and metadata) and pass template definitions; serves metadata and templates to passplan and Mission Planning and scripts to command-telemetry; publishes catalog changes |

### 4.3 Key concepts

- **Visibility**: a potential contact, computed from orbital geometry and antenna location.
- **Contact**: a visibility selected for use. It is either **scheduled** (on Mission
  Planning's contact schedule, with an antenna and a pass template assigned) or
  **requested** (asked for, e.g. by passplan or an operator, and not yet scheduled).
- **Pass**: a contact overlaid with the activities planned for execution during
  it, run through command-telemetry and orchestrated by passplan. Its lifecycle is
  `Planned → Ready → Active → Completed | Partial | Failed | Missed`
  (or `Cancelled` if the contact is removed from the schedule).
- **Activity**: one procedure call within a pass, with a start rule and an
  execution status (`Pending → Waiting-approval → Running → Succeeded | Failed | Skipped`).
- **Operations procedure**: a Python script with a **sequence of commands and
  telemetry checks**. The command-telemetry service runs it step by step: it sends
  a command, waits for the spacecraft's telemetry to confirm it, and moves to the
  next step or fails.
  - **Spacecraft-agnostic:** the same procedure runs against any spacecraft.
    passplan calls it with the **procedure ID, procedure arguments and the target
    spacecraft's SCID**.
  - The **procedure-manager** owns the procedures and their metadata.
  - The minimum metadata (to be decomposed further) is:
    - `constraints`: telemetry conditions that must all be true before it may start (e.g. `battery_soc >= 40`);
    - `expected_duration_s`: expected run time in seconds;
    - `hazardous`: true/false; hazardous procedures need approval;
    - `modes`: spacecraft modes it applies to (LEOP, Nominal, Contingency).
- **Pass template**: the standard activities for a pass. **procedure-manager
  maintains the template definitions; Mission Planning assigns a template to each
  contact** by name, typically by spacecraft mode and kind of contact. A template
  has two parts:
  1. **Template procedures**, each with its procedure ID, arguments and:
     - a **start rule**:
       - `AOS + t`: start *t* seconds after AOS;
       - `LOS − t`: start *t* seconds before LOS;
       - `after P`: start when procedure *P* in the same pass succeeds;
     - a **blocking flag**:
       - **blocking**: the dynamic list waits while this procedure is due or running;
       - **parallel**: dynamic items may run at the same time.

       **First version:** passplan runs **all procedures for a spacecraft
       sequentially**, one at a time, and treats every procedure as blocking. The
       flag is kept in templates so parallel execution can be added later;
       command-telemetry already supports it.
  2. **The dynamic window**: when the dynamic list may run, from `AOS + a` to
     `LOS − b`. The defaults are **AOS + 60 s** and **LOS − 60 s**; both can be
     set per template.

  Template procedures **always run automatically**, whatever the execution mode.

  Example, Nominal template:

  | Procedure | Start rule | Blocking | Purpose |
  |---|---|---|---|
  | `tx-on.py` | AOS + 30 s | blocking | Turn on the transmitter; real-time SOH telemetry starts |
  | `no-operation.py` | after `tx-on.py` | blocking | Confirm the command path |
  | `health-check.py` | after `no-operation.py` | blocking | Check SOH |
  | `spc-load.py` | after `health-check.py` | parallel (sequential in v1) | Upload the latest SPC load (skipped if none is waiting) |
  | *dynamic window* | AOS + 60 s to LOS − 60 s | — | Dynamic list runs here once the blocking chain is done |
  | `tx-off.py` | LOS − 30 s | blocking | Turn off the transmitter |

  **Transmitter control (decided):** the SPC load's timed transmitter on/off
  and the template's `tx-on.py`/`tx-off.py` are both kept for now. They are
  redundant, so each backs up the other on scheduled contacts. Planned change:
  remove `tx-on.py`/`tx-off.py` from the Nominal template, rely on the SPC load
  for scheduled contacts, and move them to a **blind-acquisition template**.
- **Blind-acquisition template** (planned): used for **ad-hoc contacts**, i.e.
  contacts outside the spacecraft's on-board schedule, where the SPC load won't
  turn the transmitter on. It starts with `tx-on.py` and ends with `tx-off.py`.
  Mission Planning assigns it to ad-hoc contacts. passplan does not inspect SPC
  load contents.
- **Dynamic list**: an ordered list of one-off procedures for **one spacecraft**,
  independent of any contact.
  - In **automated** mode, Mission Planning provides it and passplan runs it in order.
  - In **manual** mode, the operator manages it and starts each item.

  Items run sequentially in the dynamic window of the spacecraft's contacts,
  whenever there is enough time left in the window. An item starts only when the
  window is open, no blocking template procedure is due or running, and it can
  finish (expected duration plus margin) before the window ends.

  **Once an item succeeds, it is removed from the list.** Items that haven't run
  or that failed stay in the list for the next window.
- **SPC load**: the stored program command load for one spacecraft, built by
  Mission Planning from the contact schedule. It defines that spacecraft's
  timeline, including transmitter on/off times for its contacts. passplan uploads
  it with `spc-load.py`.

---

## 5. Operational scenarios

### OS-01 Receive a contact schedule and build passes
- **Trigger:** Mission Planning publishes a new contact schedule for a spacecraft (the complete schedule for that spacecraft over the horizon).
- **Flow:**
  1. passplan stores the schedule: contacts per spacecraft, with antenna, AOS, LOS and assigned template.
  2. For each upcoming contact it builds a pass from the assigned template, and resolves each start rule and the dynamic window to planned times.
  3. It flags template procedures that are invalid for the spacecraft's current mode or can't fit the contact, and records why.
  4. It cancels passes whose contacts are no longer in the schedule, unless they are already `Active`.
- **Outcome:** every upcoming scheduled contact has a pass, visible in the UI.
- **Events:** `contact-schedule.published`, `pass.planned|updated|cancelled`.

### OS-02 Receive or edit a dynamic list
- **Trigger:** Mission Planning publishes a spacecraft's dynamic list (automated spacecraft), or an operator edits it (manual spacecraft).
- **Flow:** passplan replaces the spacecraft's list and validates each item against the procedure-manager catalog: the procedure exists and applies to the spacecraft's mode. For a spacecraft in manual mode it keeps the operator's list and records, but doesn't apply, lists from Mission Planning. When an item later succeeds, passplan removes it and publishes the completion, so Mission Planning leaves it out of its next list.
- **Outcome:** the UI shows each spacecraft's current dynamic list, with a validity mark on each item.
- **Events:** `dynamic-list.published|edited`, `dynamic-item.completed`.

### OS-03 Upload an SPC load
- **Trigger:** Mission Planning publishes a new SPC load for spacecraft *s*.
- **Flow:**
  1. passplan marks the load as waiting for *s*, replacing any older load still waiting.
  2. In the next pass, the template's `spc-load.py` uploads it, and command-telemetry confirms the load is on board from spacecraft telemetry.
  3. If the upload fails or the pass is missed, it is retried in the next pass. If no pass comes before the load's first timed action, passplan raises an alert and requests a contact from Mission Planning.
- **Outcome:** the spacecraft runs the latest SPC load.
- **Events:** `spc-load.published`, `spc-load.uploaded|upload-failed`, `contact.requested`.

### OS-04 Execute a pass (spacecraft in automated mode)
- **Trigger:** a pass reaches `Ready` (configurable lead time before AOS).
- **Flow:**
  1. On AOS from the ground station, the pass becomes `Active`.
  2. passplan starts each template procedure when its start rule fires. In the Nominal example:
     - `tx-on` at AOS + 30 s;
     - then `no-operation`;
     - then `health-check`;
     - then `spc-load`.
  3. When the dynamic window is open and no template procedure is due or running, it runs the spacecraft's dynamic list in order while the next item fits the time left in the window. Items that succeed are removed from the list. In the example (first version, sequential) that means after `spc-load`.
  4. It runs `tx-off` at LOS − 30 s. In the first version only one procedure runs at a time, so a timed template procedure that falls due while another procedure is running starts as soon as that one finishes. If it no longer fits before LOS, it is skipped.
  5. Before every start, passplan checks:
     - the spacecraft's mode is in the procedure's `modes`;
     - every constraint holds against the latest telemetry;
     - the expected duration fits (before the window end for dynamic items, before LOS for template procedures);
     - if `hazardous`, an approval exists.

     If a check fails, the activity is skipped and the reason recorded.
  6. If an `after P` predecessor fails, its dependants are skipped. The timed procedures (e.g. `tx-off`) still run.
  7. At LOS the pass closes as `Completed`, `Partial` or `Failed`.
- **Outcome:** routine passes run without operator action, and every activity has a final status and reason.
- **Events:** `contact.aos|los`, `activity.started|succeeded|failed|skipped`, `pass.active|completed|partial|failed`.

### OS-05 Execute a pass (spacecraft in manual mode)
- **Trigger:** a pass becomes `Active` for a spacecraft in manual mode.
- **Flow:** template procedures run automatically, as in OS-04. Automated execution of the dynamic list is suspended. The operator reorders, adds or removes dynamic items and starts each one from the UI. passplan enforces the same checks, blocking rules and window.
- **Outcome:** the operator controls the one-off work while the routine template still runs.
- **Events:** as OS-04, plus `activity.started` carrying the operator's identity.

### OS-06 Procedure fails, or its constraints are not met
- **Trigger:** command-telemetry reports a procedure failure (e.g. a command not verified in telemetry), or a constraint check fails before start.
- **Flow:**
  1. passplan records the failure and its reason: the failed step from command-telemetry, or the failing constraint and its telemetry value.
  2. Dependent template procedures are skipped. Independent ones and the dynamic list continue.
  3. Failed dynamic items stay in the list and are tried again in a later window.
- **Outcome:** failures are visible right away in the UI and in the as-executed record.
- **Events:** `activity.failed|skipped`, `pass.partial|failed`.

### OS-07 Hazardous procedure approval
- **Trigger:** a pass contains a hazardous procedure (template or dynamic list).
- **Flow:** passplan requests approval from the Ops Lead ahead of the pass (configurable lead time). The procedure starts only with an approval, in both automated and manual modes. Without one, a template procedure is skipped and a dynamic item stays in the list.
- **Events:** `approval.requested|granted|denied|expired`.

### OS-08 Spacecraft mode changes
- **Trigger:** telemetry reports a mode change (e.g. Nominal → Contingency, or LEOP → Nominal).
- **Flow:**
  1. passplan re-checks upcoming passes for that spacecraft and flags activities whose procedures don't apply in the new mode. Those are skipped if still invalid when due.
  2. It does not interrupt a procedure already running.
  3. Changing templates is Mission Planning's job: it republishes affected contacts with a template for the new mode, handled as in OS-10.
  4. On entry to Contingency, passplan alerts the operator and may request extra contacts.
- **Events:** `spacecraft.mode.changed`, `pass.updated`, `contact.requested`.

### OS-09 Pause and resume passplan (corner case)
- **Trigger:** the Ops Lead pauses passplan, e.g. to recover from a bad schedule distribution. This is expected in well under 10% of operations.
- **Flow:**
  1. While paused, passplan starts **no** procedures of any kind (template or dynamic, including `tx-off`) for any spacecraft.
  2. Procedures already running are not touched in this iteration. They run to completion in command-telemetry, and passplan records their results.
  3. On resume, passplan re-checks every active and upcoming pass. Template activities whose start time has passed are skipped and recorded; dynamic items stay in the list. Execution continues from the current time.
- **Outcome:** operators can stop all passplan automation at once and restart it cleanly. The SPC load's timed transmitter off still applies on board.
- **Events:** `passplan.paused|resumed`, `activity.skipped`.

### OS-10 Schedule changes or a contact is requested
- **Trigger:** Mission Planning publishes a revised schedule (e.g. after a contact request, an antenna change or a template change).
- **Flow:** as OS-01. Passes are updated in place where the contact still exists; passes for removed contacts are cancelled. Dynamic lists are unaffected, since they belong to the spacecraft. If a replan withdraws an SPC load, Mission Planning retracts it and passplan drops it if it is still waiting.
- **Events:** `contact-schedule.published`, `pass.updated|cancelled`.

### OS-11 Missed or short contact
- **Trigger:** no AOS within tolerance of the scheduled time, or LOS before the scheduled end.
- **Flow:** passplan marks the pass `Missed`, or closes it early as `Partial`. Dynamic items that didn't run stay in the list for the next pass. An SPC load that wasn't uploaded falls under OS-03.
- **Outcome:** no activity is silently lost.
- **Events:** `pass.missed|partial`.

### OS-12 Operator situational awareness
- **Trigger:** an operator opens the passplan UI.
- **Flow:** the UI provides three views:
  - **Upcoming contacts:** for each, the spacecraft, antenna, AOS/LOS, template and template procedures (with hazardous markers, pending approvals and feasibility), and the spacecraft's current dynamic list.
  - **Active pass:** live for each pass in progress, showing:
    - start and stop time
    - the activity list with each activity's status
    - the activity currently running
    - remaining contact time in seconds, counting down
  - **As-executed history:** previous contacts with the activities that ran, each activity's pass/fail status and reason, and the pass result.

  The UI also shows each spacecraft's mode and execution mode (automated or manual), and a prominent banner when passplan is paused.
- **Outcome:** one place to see what will happen, what is happening and what happened.

### OS-13 Maintain the procedure and template catalog
- **Trigger:** a procedure, its metadata or a pass template is added or changed in procedure-manager.
- **Flow:**
  1. procedure-manager publishes the change.
  2. passplan updates its copy and re-validates upcoming passes that use the procedure (modes, duration fit, hazard flag) or the template (rebuilding those passes).
  3. Mission Planning uses the catalog to choose templates and build dynamic lists.
- **Events:** `procedure.published|updated|retired`, `template.published|updated|retired`, `pass.updated`.

### OS-14 Run the demo (demo only)
- **Trigger:** the Demo Operator runs `docker compose up` with a scenario.
- **Flow:**
  1. The containers start and the simulation clock begins.
  2. procedure-manager loads the procedure and template catalog.
  3. Mission Planning publishes the contact schedule, SPC loads and dynamic lists.
  4. passplan executes passes through command-telemetry.
  5. The spacecraft emulator answers with telemetry.
  6. Scripted events (procedure failures, mode changes, schedule changes, missed contacts) fire at set simulated times.
- **Outcome:** a repeatable demo that runs faster than real time and doubles as a system test.

---

## 6. Demo environment

### 6.1 Deployment

All applications are **containerized**, written in **Python with FastAPI**, and
deployed on **one laptop with Docker Compose**. One command brings up the whole
system, and nothing outside the laptop is needed.

| Container | Role |
|---|---|
| **passplan** | The orchestrator, the system under demonstration. Built Kubernetes-ready (health, metrics, graceful shutdown), but run under Compose for the demo |
| **passplan-ui** | Operator web UI (OS-12), served to the laptop's browser |
| **procedure-manager** | Procedure and template catalog: spacecraft-agnostic Python procedures, their metadata, and pass template definitions. Serves them by API and publishes catalog changes |
| **mission-planning** (emulator) | Computes visibilities (SGP4 propagation from TLEs) for every spacecraft–antenna pair; schedules contacts with antenna and template assignment; builds SPC loads and dynamic lists; answers contact requests |
| **command-telemetry** (emulator) | Combined commanding and telemetry. Runs procedures from procedure-manager (sequences of commands and telemetry checks) via its API, given procedure ID, arguments and SCID; can run several in parallel; sends commands through ground; decodes telemetry; publishes spacecraft state and mode; can inject procedure failures |
| **spacecraft** (emulator) | *n* vehicles. Each one executes commands and its SPC load, models its mode, battery, storage and transmitter, and generates telemetry: SOH and **command verification** (whether each command was accepted and executed). Can inject faults (command rejection, mode change to Contingency) |
| **ground** (emulator) | Ground sites and antennas. Raises AOS/LOS for scheduled contacts; carries commands and telemetry only while a contact is up and the transmitter is on; can inject a missed contact or an early LOS |
| **sim-clock** | Shared simulated time; adjustable speed; pause. Every container reads time from it |
| **kafka** | Apache Kafka event broker, as a single node in KRaft mode (no ZooKeeper) for the laptop |

### 6.2 Default scenario

| Parameter | Default | Configurable |
|---|---|---|
| Spacecraft *n* | 12, LEO sun-synchronous (~550 km), 2 planes | yes |
| Ground sites | **Svalbard** (~78.2° N, 15.4° E) and **Alaska** (Fairbanks area, ~64.8° N, 147.7° W) | yes |
| Antennas per site | **3** | yes, per site |
| Clock speed | 60x | yes, also pause |
| Schedule horizon | 24 h | yes |
| Execution mode at start | automated, for every spacecraft | yes, per spacecraft |
| Dynamic window | AOS + 60 s to LOS − 60 s | yes, per template |

High-latitude sites see polar-orbiting spacecraft on most orbits, so the default
gives frequent, overlapping contacts across six antennas. That means several
passes are active at the same time, which is what the orchestrator needs to
demonstrate.

### 6.3 Demo constraints

- It runs within a typical laptop budget (target ≤ 4 CPU cores and ≤ 8 GB RAM for all containers).
- Scenarios are files, so the same demo gives the same results every time.
- No real RF, hardware, CCSDS framing or flight software.

---

## 7. Modes

### 7.1 Spacecraft modes (supported mission phases)

| Mode | Description | Typical template (assigned by Mission Planning) |
|---|---|---|
| **LEOP** | Launch and early orbit operations: initial acquisition, checkout, commissioning | LEOP template; only procedures that list LEOP |
| **Nominal** | Routine mission operations | Nominal template (tx-on, no-op, health check, SPC load, dynamic window, tx-off) |
| **Contingency** | Contingency operations after an anomaly or safe mode | Contingency template (recovery procedures, often hazardous); passplan alerts the operator and may request extra contacts |

Telemetry reports the spacecraft's mode. Procedures declare which modes they
apply to, and passplan never runs a procedure outside its modes, whatever
template it came from.

### 7.2 passplan execution control

Execution mode is set **per spacecraft**:

| Mode | Template procedures | Dynamic list |
|---|---|---|
| **Automated** | Run automatically | Provided by Mission Planning; runs automatically in order |
| **Manual** | Run automatically | Automated execution suspended; the operator manages the list and starts each item |

An operator can switch a spacecraft's mode at any time. The switch applies from
the next dynamic-list item; a running procedure is never interrupted.

**Pause** is separate, global and rare (OS-09). It halts **all** passplan
execution, of every procedure type and for every spacecraft, until an Ops Lead
resumes it. Procedures already running in command-telemetry are not affected.

---

## 8. Policies and constraints

- **Safety:** passplan never sends individual commands. It calls procedures only after checking their modes, constraints, timing and (if hazardous) approval.
- **Authority:**
  - Mission Planning owns the contact schedule, template assignment, SPC loads and automated dynamic lists.
  - procedure-manager owns procedures, their metadata and pass template definitions.
  - passplan executes, and may only request changes.
- **Timing:**
  - A template procedure starts only if it can finish before LOS.
  - A dynamic item starts only if it can finish before the dynamic window ends.
  - "Can finish" means `expected_duration_s` plus a configurable margin.
- **Concurrency per spacecraft:** in the first version passplan runs one procedure at a time per spacecraft (template and dynamic alike). Different spacecraft run in parallel. Honoring the parallel flag is a later increment.
- **Auditability:** every pass, activity, approval, mode switch and pause/resume is recorded as an event with time, actor and reason.
- **Loose coupling:** all integration uses versioned event schemas (CloudEvents envelope on Kafka) and versioned APIs. passplan holds no direct knowledge of the other applications' internals.
- **State:** restarting passplan must not lose planned or as-executed passes, or the paused state.
- **Security (demo level):** simple role-based access in the UI (Ops Lead, Operator). Real identity integration is out of scope.

---

## 9. Capabilities needed (bridge to requirements)

| ID | Capability | Scenarios |
|---|---|---|
| CAP-01 | Ingest contact schedules (with template assignment), SPC loads and dynamic lists from Mission Planning | OS-01, OS-02, OS-03, OS-10 |
| CAP-02 | Build passes from contacts and assigned templates (start rules, blocking flags, dynamic window); maintain per-spacecraft dynamic lists | OS-01, OS-02, OS-10 |
| CAP-03 | Upload SPC loads through the template and track them to confirmation | OS-03 |
| CAP-04 | Check procedure modes, constraints, time fit and approvals before every start | OS-04, OS-05, OS-06, OS-07, OS-08 |
| CAP-05 | Call command-telemetry procedures for a target spacecraft and track them to completion | OS-04, OS-05 |
| CAP-06 | Drive the pass lifecycle from AOS/LOS and activity results | OS-04, OS-06, OS-11 |
| CAP-07 | Per-spacecraft automated and manual execution of the dynamic list | OS-05, §7.2 |
| CAP-08 | Global pause and resume of all execution | OS-09 |
| CAP-09 | Request contacts from Mission Planning | OS-03, OS-08 |
| CAP-10 | Provide operator situational awareness: upcoming, active and as-executed passes | OS-12 |
| CAP-11 | Record and publish pass and activity status and history | all |
| CAP-12 | Consume the procedure and template catalog and re-validate passes when it changes | OS-01, OS-02, OS-13 |
| CAP-13 | Run repeatable demo scenarios in containers on a simulated clock | OS-14 |

---

## 10. Assumptions

1. Mission Planning (emulated) also does the flight dynamics work for the demo: SGP4 propagation and visibility computation. There is no separate Flight Dynamics application.
2. Each antenna serves one spacecraft at a time, and each spacecraft is in contact with one antenna at a time.
3. Mission Planning assigns templates by name. procedure-manager holds the template definitions (procedures, arguments, start rules, blocking flags, dynamic window).
4. command-telemetry can run several procedures in parallel, including for the same spacecraft. passplan's first version uses this only across spacecraft: per spacecraft it runs procedures sequentially.
5. passplan checks start constraints against the latest telemetry before every call. command-telemetry runs the in-procedure telemetry checks.
6. Procedure calls are asynchronous jobs: start by API, then get completion by event (or polling).
7. command-telemetry fetches the procedure script from procedure-manager when it runs it. passplan sends only the procedure ID, the procedure arguments and the SCID.
8. Dynamic items run in strict order: if the next item doesn't fit the time left in the window, no later item runs in that window. A failed item keeps its position, and the items after it can still run.

## 11. Open questions

None at present. Decided in rev. 6:
- The dynamic list belongs to the spacecraft, not to a contact. Items that succeed are removed.
- The contact schedule is published per spacecraft.
- Replans can retract SPC loads, and procedures and templates can be retired.
- Topic decisions are recorded in `docs/design.md` §2.2.

Decided in rev. 5:
- procedure-manager owns pass templates as well as procedures.
- The dynamic window defaults to AOS + 60 s through LOS − 60 s.
- passplan runs procedures sequentially per spacecraft in the first version.
- A procedure call carries the procedure ID, arguments and SCID.

## 12. Glossary

| Term | Meaning |
|---|---|
| **Activity** | One procedure call within a pass, with a start rule and an execution status |
| **Ad-hoc contact** | A scheduled contact outside the spacecraft's on-board SPC schedule; Mission Planning assigns it the blind-acquisition template |
| **AOS / LOS** | Acquisition / loss of signal: the start and end of a contact |
| **Blind acquisition** | Contacting a spacecraft outside its on-board scheduled contacts by commanding its transmitter on from the ground; uses the blind-acquisition template |
| **Blocking procedure** | A template procedure that holds the dynamic list while it is due or running; the opposite is a **parallel** procedure. In the first version passplan treats all procedures as blocking |
| **C2** | Command and control. In the demo, the command-telemetry service |
| **Command verification** | Spacecraft telemetry confirming a command was accepted and executed |
| **Contact** | A visibility selected for use, either *scheduled* (on the contact schedule, antenna and template assigned) or *requested* |
| **Contact schedule** | Mission Planning's list of scheduled contacts, each mapped to an antenna and a pass template |
| **Dynamic list** | An ordered list of one-off procedures for one spacecraft, independent of contacts, from Mission Planning (automated) or the operator (manual); items that succeed are removed |
| **Dynamic window** | The part of a contact when the dynamic list may run: AOS + a to LOS − b (default AOS + 60 s to LOS − 60 s) |
| **Execution mode** | Per spacecraft: automated or manual execution of the dynamic list |
| **LEOP** | Launch and early orbit operations |
| **Operations procedure** | A spacecraft-agnostic Python script of commands and telemetry checks, maintained by procedure-manager and run by command-telemetry, with metadata: constraints, expected duration, hazardous flag, applicable modes |
| **Pass** | A contact overlaid with the activities planned for execution during it, run through command-telemetry and orchestrated by passplan |
| **Pass template** | Procedures with arguments, start rules (AOS + t, LOS − t, after P) and blocking flags, plus a dynamic window; maintained by procedure-manager, assigned to each contact by Mission Planning; always runs automatically |
| **Pause** | Global operator action that stops passplan starting any procedure until resumed; running procedures are not affected |
| **Procedure catalog** | The procedures, their metadata and the pass templates maintained by procedure-manager |
| **SCID** | Spacecraft identifier: the target of a procedure call |
| **SGP4** | Standard orbit propagator for two-line element sets |
| **SOH** | State of health: real-time housekeeping telemetry |
| **SPC load** | Stored program command load: one spacecraft's timed command schedule, including transmitter on/off times, built by Mission Planning and uploaded by passplan |
| **TLE** | Two-line element set: a compact orbit description |
| **Visibility** | A potential contact, based on orbital geometry and antenna location |
