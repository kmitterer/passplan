# Architecture and MBSE review: model, docs and sequences (increment 5)

- Date: 2026-12-22
- Branch: `mbse/review-inc-5` (from `inc-5/ui-forecasts`, `54770b5`)
- Scope: `model/*.sysml`, `docs/conops.md`, `docs/design.md`, `docs/sequences.md`,
  `docs/event-catalog.md`, `docs/test-cases.md`, `docs/behavior-decisions.md`, ADRs 0001 to 0012.
  **Not a code review.** No application code was read.
- Method: every model package was read in full. The 15 `occurrence def`s were compared message by
  message with the Mermaid diagrams. A script cross-checked OS → UC, CAP → REQ, REQ →
  verification case, and verification case → TC row. Design and ADR statements were checked
  against the model, and the model against itself. `./scripts/dev.ps1 model-validate` passes
  (6 files, OK). That run checks syntax and name resolution only: none of the findings below
  would fail it.
- **Status (2026-12-22):** A, B and J are fixed (§7). The fixes that change no behavior are
  applied (§8). The owner decided the rest (BD-101 to BD-110, §9); the work is tracked in
  issues #28 to #37.

## 1. Verdict

The architecture is sound and fits the problem:
- Event-driven choreography, with one orchestrating service that owns its aggregate.
- Single-writer state in PostgreSQL with an outbox and an inbox.
- An explicit simulated-time model.
- Clear ownership boundaries (BD-50, BD-51).

The behavioral design is unusually thorough for its size. Cancel, retry, stall and
contact-stop interactions are worked out to the level of race conditions (BD-56, BD-57, BD-59,
BD-60, BD-90), and that is where most designs of this kind fail.

The weakness is the **model as a source of truth**:
- It has drifted behind the decisions and design.md in several places. One of these is a
  behavioral bug (grading).
- Most of its rules are prose in `doc` comments. The validator therefore cannot catch
  contradictions.

CLAUDE.md and design.md both say "the model wins". At present that rule would make the wrong
artifact win in at least four places (§3.1).

**Does the design close?** Yes for the nominal and fault paths it specifies. I found no
deadlock or unreachable final state in the specified behavior: every task is bounded by its
bound or `contact.stop`, prompts never stall, and every wait has a watchdog. Four gaps remain
open (§3.2). None is fatal, but two would show up as wrong behavior if the code followed the
model literally:
- pause, hold and manual mode are not guards in the activity machines;
- the grading guard.

**Mermaid translation:** faithful. All 15 sequences match the model in participants, direction,
event type, multiplicity and order. Only cosmetic issues were found (§4).

## 2. Traceability closure

| Check | Result |
|---|---|
| OS-nn → UC | 15 of 16. OS-08 is retired with UC-08 (BD-45). Consistent |
| CAP-nn → REQ | 15 of 15 capabilities have at least one requirement |
| REQ → verification case | 59 of 60. **REQ-706** (central logs) has none. It is deferred (BD-93), but it still sits in the model as a live requirement with no marker |
| Verification case → TC row | 58 TC cases plus 3 platform cases. The REQ sets match the TC table row for row |
| TC rows with no verification case | TC-57, 58, 60 and 61, all deferred. As intended |
| REQs verified only by deferred TCs | REQ-706 |
| REQ-901 to REQ-905 | No `@ConopsTrace`, and verified only by non-TC cases (`HealthProbesTest` and others). Their subject is only `PassPlanExecutive`, but design §2.3 requires `/healthz`, `/readyz` and `/metrics` on every application. The requirement is narrower than the design |

**Structural gap:** OS → UC and CAP → REQ are two parallel chains that never join:
- No requirement is linked to a use case.
- No part `satisfy`s a requirement.
- No behavior is `exhibit`ed by, `perform`ed by or `allocate`d to a part.

So the question "which application implements REQ-028, and in which state machine" has no
model answer. Finding 3.1-F below (design.md disagreeing on who owns `TaskExecutionStates`)
is the direct consequence.

## 3. Findings

Severity: **High** means wrong behavior if built from the model, or a design that doesn't
close. **Medium** means an inconsistency that will cause rework or a wrong test. **Low** means
stale or cosmetic.

### 3.1 Model is behind, or contradicts itself

**A. High: the grading guard can pass a contact it should fail.**
- `ContactExecutionStates.gradedPass` (behavior.sysml:326-330) says "every task that ran
  passed, no task completed as cancelled, and at least one task ran".
- A template activity cancelled *without a task* creates no task. That happens with
  `dueFailsChecks` (:407), `operatorCancel` (:411) and `unresolved` at contact.stop (:414). So
  this guard grades the contact **pass**.
- These sources all say it is **fail**:
  - REQ-047 ("every template activity completed as pass");
  - the model's own `TemplateActivityStates` doc (:388-389, "counts as fail");
  - design.md §4.8 (:342-343).

Fix: the guard should read "every template activity completed as pass, and every task that ran
passed, …".

**B. High: pause, hold and manual mode are not part of any activity guard.**
- The model doesn't have them:
  - `ActivityDue` (:121-129) and `checksPass` (:392-397) do not mention PassplanMode `paused`
    or the contact being `held`.
  - `ActivitySelect` (:130-138) does not mention DynamicListMode `manual`.
- Read literally, a template activity that falls due in a paused or held contact either starts
  (`due`) or is cancelled (`dueFailsChecks`). It never *waits*, although REQ-040, REQ-041 and
  REQ-043 require it to wait.
- The rule exists only as prose in `held` (:355), `paused` (:705) and `automated` (:350).
- design.md §4.1 (:195-198) says these machines become **table-driven code** with one test per
  transition. This gap therefore goes straight into the code and its unit tests.

Fix: give `ActivityDue` and `ActivitySelect` explicit preconditions (operating, not held, and
automated for selection), or add a `waiting` sub-state.

**C. Medium: rejecting a contact for a missing template (REQ-004) is not modelled.**
- In the model, `ContactReject` (:78-81) and `rejected` (:377-379) cover only overlap (BD-09).
- Other artifacts include the missing-template case:
  - event-catalog.md:75 has reasons `overlap` and `template-missing`;
  - design.md §4.2 (:211) rejects with an alert.

**D. Medium: a contact cannot come back after `rejected` or `cancelled`.**
- Both are terminal states with no outgoing transitions. That much is consistent with "one
  instance per contact".
- design.md §4.8 (:341-342) settles that "a rejected or cancelled contact that comes back in a
  later schedule gets **a new contact execution**".
- But the table key in §4.6 (:288) is **unique (`scid`, `contact_id`)**. A second execution
  for the same contact ID breaks that constraint unless the old row is replaced. If it is
  replaced, the as-run history required by REQ-052 and REQ-060 is lost.
- The model says neither.

Decide this, then record it in the model (state machine doc or REQ-003) and in the table key.

**E. Medium: prompting without a failed step is unreachable.**
- In `TaskExecutionStates`, the only way into `prompting` is `StepFail` when the step is not
  recoverable and a prompt is defined (:608-609).
- The model elsewhere expects other prompts:
  - `TaskPrompt.failedStep` is "absent if no step failed" (:219-222);
  - design §6.3 allows `ctx.prompt(text)` at any time.
- The model also omits other paths in §6.3:
  - a cancel for an unknown execution;
  - `run` returning without verifying step N;
  - more steps than `STEPS`;
  - a script exception;
  - a restart finishing open executions as `fail`.

**F. Medium: stale "open item O-3" in the model.**
- O-3 is closed by BD-98 (behavior-decisions.md:164, conops.md:725, design.md:32).
- The model still says the executor's location is open: structure.sysml:249,
  behavior.sysml:318 and :765-766.
- design.md also disagrees with itself on who runs `TaskExecutionStates`. §4.1 (:188, :195)
  lists it among passplan-executive's table-driven machines; the model (:575) and §6.3 put it
  in command-control. An `exhibit state` on `CommandControlEmulator` would settle this in the
  model.

**G. Medium: alerts have no structural carrier.**
- `AlertRaise` (:274-282) is the only published event that specializes no structure item.
  No port carries `passplan.alert.v1`, and the UI is not connected to it.
- Its listed causes are wrong in two ways:
  - "a missing daily load" is a different condition from design §4.5's `load-at-risk`;
  - `activity-invalid` and `approval-missing` are missing.
- The overlap rejection raises an alert in design §4.2 and §4.5, but not in the
  `OverlapRejection` sequence.

**H. Low: unbound "minimum gap".**
- `ContactReject` uses "minimum gap" (:80) but defines it nowhere in the behavior package.
- It is defined in REQ-009, with a default of 0 s.

**I. Low: stale text.**
- behavior.sysml:12 and structure.sysml:6-7 both say topic allocation is "being re-derived"
  or "decided after the catalog". The catalog is approved.
- event-catalog.md:1 still says "(proposal)".

### 3.2 Signs the design doesn't close yet

**J. High: the requirements give limits in simulated time, but the test cases measure them in
real time.**
- The requirements package says "Times are simulated time" (requirements.sysml:9).
- Three requirements set 5 s limits:
  - REQ-007: re-validate within 5 s;
  - REQ-008: build 1,000 contacts within 5 s;
  - REQ-055: re-forecast within 5 s.
- TC-05, TC-06 and TC-07 measure "5 s (**real**)".
- The difference is large:
  - At the default 10x, the requirement allows 50 s and the test allows 5 s.
  - At 30x, read as written, REQ-008 demands about 170 ms of real time for 1,000 contacts.
- REQ-053 is the only requirement that says "wall clock".

This is the one place where the model, read literally, describes a target the design would
likely miss. Fix: say "(real)" in REQ-007, REQ-008 and REQ-055, as design §3 (:165-167)
already does for protective timeouts.

**K. Medium: the operational timeouts are fragile at 30x.**
- Design §3 makes the 30 s watchdog, the 10 s telemetry staleness limit and the 30 s command
  verification simulated time. That is correct for the concept.
- At 30x they become 1 s, 0.33 s and 1 s real.
- design.md §10.1 (:1006-1011) and build log D-24 already record CFS throttling of about
  100 ms that made telemetry stale and failed TC-11.
- TC-62 (random speed changes, "no false stall") will exercise exactly this margin.

This is not a design error, but the margin is thin. Record a speed limit or headroom budget,
for example "real-time slack per hop ≤ 1/3 of the smallest simulated timeout ÷ max speed", so
the next CPU-limit change can be checked against it.

**L. Medium: approvals for dynamic activities are under-specified.**
- REQ-023 requests approval before "the spacecraft's next contact" for a dynamic activity.
- design §4.5 (:254-256) sets the deadline to "the activity's earliest start". A dynamic
  activity has none.
- Three questions are not answered anywhere:
  - What is the deadline for a dynamic activity?
  - Does a grant carry over if the activity doesn't run in that contact, because of priority
    or because it no longer fits?
  - Does a new task in a later contact need a new approval? BD-85 covers only a retry of the
    same task.
- The model has no `ApprovalDecision` transition in either activity machine. So a deny cannot
  "cancel it at once" (design :256) until the activity falls due.
- `ApprovalRequest` says "at least 15 min before" where design says "at −15 min".
- There is no sequence for UC-07.

**M. Medium: SpacecraftCommanding depends entirely on command-control for liveness.**
- `commanded` is released only by the matching `task.finish` (:693-694).
- Liveness then rests on command-control: it publishes `cancelled` within 2 s of a cancel, and
  a restart fails every open execution (§6.3).
- Neither guarantee is stated in the model or in a requirement. passplan-executive has no
  override: if command-control misbehaves, every later contact of that spacecraft is held up,
  and the only response is the `contact-held-up` alert.
- For a critical-ops system:
  - make command-control's cancel guarantee a requirement on command-control;
  - or give the Ops Lead an explicit, recorded "release commanding" action.

**N. Medium: the design contradicts REQ-705 and ADR 0008.**
- design §4.8 (:337-340, settled with the builder) has passplan-executive re-read the compacted
  catalog topics **from the start on every start-up**. It also keeps telemetry in **Redis and
  memory**, not PostgreSQL.
- REQ-705 says no application reads "earlier events again".
- ADR 0008 (:19) says "No start, cancel or grading decision reads Redis". Constraint
  evaluation, which decides starts, reads telemetry.
- Both settlements are reasonable: compacted reference topics are cheap to re-read, and
  telemetry goes stale in 10 s anyway. But REQ-705 and ADR 0008 should carve them out
  explicitly, or the acceptance tests and the ADR will keep disagreeing.
- §4.6 still lists `spacecraft.telemetry` and catalog-copy tables, which §4.8 then drops.

**O. Low: REQ-062 cites ADR 0008.** passplan-executive's restart rests on ADR 0006
(PostgreSQL, outbox and inbox). ADR 0008 covers it only partly ("continues from its committed
Kafka position").

**P. Low: the LOS-phase start rule lives only in design.md.**
- §4.8 (:331) settles "LOS-phase template activities start no earlier than the end of the
  dynamic window".
- That changes REQ-033's timing, but neither REQ-033 nor `ActivityDue` (:124) says it.

**Q. Low: two sources for "SPC load active".**
- REQ-011 marks the load active "only when the task passes", but shows `schedule_version`
  "from spacecraft state".
- Say which one wins when they disagree (for example: the task passed, but telemetry still
  shows the old version).

### 3.3 Event and structure inconsistencies

**R. Medium: two producers write `passplan.activity.v1`.**
- passplan-executive writes `complete` and passplan-administrator writes `remove`
  (event-catalog.md:173).
- This is the only topic with two writers. It breaks the one-owner-per-topic rule the rest of
  the catalog follows. Per-key ordering across the two producers means nothing.
- The `passplan.` prefix no longer identifies the producer.
- In the model, `ActivityComplete` sits on `ContactExecutionFeed` and `ActivityRemove` on
  `ActivityRemovalFeed`, so ports and topics don't line up either.
- Recommendation: give `activity.remove` its own topic, `passplan-administrator.activity.v1`.

**S. Low: the structure connects more than the catalog says.**
- mission-planning and passplan-administrator are connected to all of `ContactExecutionFeed`
  (structure.sysml:412-413), including task events.
- The catalog says they read no task events (event-catalog.md:211).
- A narrower port (an `ActivityOutcomeFeed`) would make the model say what the catalog says.

**T. Low: one event name for two events.**
- `contact.hold` and `contact.resume` name both the operator request (`ContactHold`) and
  passplan-executive's notice (`ContactHoldNotice`).
- `task.prompt` names both command-control's event and passplan-executive's re-publication.
- The topics differ, so this works. But logs and tests will be ambiguous.

**U. Low: payload drift between design.md and the catalog.**
- `task.advance.step_count` and `task.finish.step` are in design §6.3 (:610, :612) but not in
  event-catalog.md (:60, :62).
- The `task.execute` trigger in the catalog (:57) leaves out retries.

**V. Low: modelling oddities.**
- `ContactCancel :> ContactSchedule` (:95) makes an internal event a kind of schedule.
- `SimClock` has no `in` port for `PUT /v1/clock` or the scenario runner's fault calls.
  `DemoOperator` is connected to nothing.
- mission-planning's `FaultControl` (design §2.3) is not in the structure.

## 4. Mermaid vs SysML (sequences.md)

All 15 sequences are present on both sides with the same names, and NominalContact has its
three views. They were compared message by message, and I spot-checked OverlapRejection myself.
There are no wrong participants, directions, events or missing messages, and nothing is
invented. The issues:

1. **NominalContact:**
   - The model (`first openContact then forecastForUi`, :873) and both opt blocks
     (sequences.md:140-144, :185-189) draw the forecast as published *because* the operator
     opened the contact. BD-76 and REQ-055 say it is published in the background.
   - The UI's actual read path is described three ways:
     - the topic (event-catalog.md:131);
     - the HTTP API (redis-keys.md:70);
     - the Redis copy.
   - Neither the model nor the diagram shows an HTTP read.
2. **NominalContact:** the model doc says the operator may open the contact "before or during
   the contact". Both diagrams show it only before `contact.start`.
3. **ManualDynamicList:** the model leaves the list edit and the mode change unordered
   (:1124-1125). The diagram draws them in sequence (sequences.md:471-477), against its own
   legend, which uses `par` for unordered branches (:16).
4. **OperatorHold:** an operator-started *dynamic* activity that passes must publish
   `activity.complete` (REQ-037). The model's `finish` (:979) has no such message, and the
   diagram hedges with "if dynamic" (sequences.md:313-314).
5. The index numbers PauseAndResume 10 and RemoveActivity 11 (sequences.md:40-41); the model
   defines them in the opposite order. Cosmetic.
6. **Missing sequences** for interactions that have deadlines or cross-service recovery:
   - UC-03, the at-risk load: alert, `contact.request`, new schedule;
   - UC-07, approval: request, grant or deny, deadline;
   - UC-11, missed or early LOS;
   - REQ-062, restart reconciliation with `GET /v1/executions/{id}`.

   These are the hardest to get right, and the only ones not drawn.

## 5. Independent assessment

### 5.1 System architecture

Strengths:
- **Bounded contexts are clean.** passplan-administrator owns content and lists,
  passplan-executive owns execution, command-control owns task executions. No database is
  shared, and BD-50 and BD-51 are enforced in the structure (read-only catalog ports, a single
  source for lists).
- **The communication split is right.** Facts go over Kafka, and HTTP carries only queries and
  human requests. No inter-service command goes over HTTP: `task.execute` and `task.cancel`
  are events with an idempotency key.
- **Consistency is handled properly.**
  - Outbox and inbox give effectively-once processing.
  - Execution IDs as idempotency keys, with stale-ID rejection (BD-56), protect against
    duplicates and late replies.
  - Keying by SCID gives per-spacecraft ordering.
  - Forecasts are kept off the as-run topics (REQ-056). That separation is the kind real ops
    systems learn the hard way.
- **Time is designed, not assumed.** There is an anchor-based clock, switching 250 ms ahead,
  and a stated split between real and simulated timeouts. Few systems write this down.
- **The ADRs are short and honest about consequences**, for example Redis TTLs being real
  time and the single instance.

Risks for a critical-infrastructure target (beyond the demo):
- **Single active instance with no fencing.** `replicas: 1` with `Recreate` (ADR 0006) does
  not guarantee at most one instance: a partitioned node, or a pod stuck terminating, can
  overlap the new one. Both would then run timers and send `task.execute`.
  - Command-control's execution-ID idempotency doesn't help, because each instance makes new
    IDs.
  - For v2, use a Lease-based leader election with a fencing epoch in the outbox, or in
    command-control's acceptance of `task.execute`.
- **Bounds are missed while passplan-executive is down.** Times that passed are "applied at
  the first evaluation". A spacecraft task running at LOS keeps running until
  passplan-executive is back to cancel it.
  - Command-control has the execution and could enforce the bound itself, if `task.execute`
    carried a `not_after`.
  - For an RF-commanding system, that defense in depth is worth adding to the model.
- **Liveness depends on command-control** (finding M).
- **Demo-grade authentication** (`X-Demo-Role` headers) is correctly labelled as such
  (design §2.3).

### 5.2 Detailed design (behavior)

- The state machines are the best part of the work. Task, cancel, retry and stall handling,
  the cancel-confirmed-by-finish rule, "pass despite cancel" (BD-60) and `contact.stop` ending
  every wait together form a closed set. Every non-final state has an exit, bounded by a
  watchdog, a bound or `contact.stop`.
- What is missing is mainly **cross-machine coupling**:
  - Pause, hold and mode act on the activity machines through prose only (finding B).
  - Approvals act on nothing (finding L).
  - SpacecraftCommanding is coupled only through prose in `ActivityDue`.
- The design resolves these couplings in design.md and in "settled with the verifier"
  bullets. The model does not.
- The **settled bullets in design §4.8 and §4.9** have become a second specification. They
  hold more than 30 binding rules, among them grading, LOS-phase timing, reappearing contacts,
  catalog re-read, Redis telemetry, error-code precedence and approval timing. Some reach the
  model and some don't (findings D, N, P). That is the main way drift happens. Each settled
  rule that changes behavior should go back into the model (or a BD) in the same increment.

### 5.3 Model quality (as SysML v2)

- **Good:**
  - one package per concern, with `private import`;
  - IDs in short names (`<'REQ-028'>`);
  - `doc` everywhere;
  - events typed by specializing the structure items that carry them, a neat way to derive the
    catalog;
  - conjugated ports used consistently from the provider's view;
  - the model validates clean against a pinned Pilot.
- **Limits:**
  - **Rules are text, not model.**
    - Guards are Boolean attributes whose meaning is in a `doc`, such as `checksPass` and
      `gradedPass`.
    - Thresholds (5 s, 30 s, 1,000 contacts, 15 min, 2 min offsets) appear only in
      requirement prose.
    - There are no `constraint def`s, `calc def`s or typed quantity attributes. As a result,
      the validator could not catch finding A or finding J.
  - **No allocation:**
    - no `exhibit state`, `perform` or `satisfy`;
    - sequences don't reference ports (`message … from a.port to b.port`), so the model can't
      check that a message flows over a connected interface (finding G);
    - no use case is refined into a sequence or a requirement.
  - **No machine-to-machine coupling:** there are no events between state machines
    (`ActivityDue` and `TaskComplete` are shared by name only) and no composite system state.
    Exhibiting the machines in a `PassPlanExecutive` part, with `send` and `accept` between
    them, would make finding B visible.

  None of this is unusual for a textual SysML v2 model at this stage. It does mean "the model
  wins" is a governance rule, not a property the tools can check. So the drift findings above
  will recur unless someone reviews for drift at each increment.

## 6. Recommended actions (in order)

1. Fix `gradedPass` (A). Make pause, hold and manual mode explicit preconditions of
   `ActivityDue` and `ActivitySelect` (B). Both before the code's tables are regenerated.
2. Mark REQ-007, REQ-008 and REQ-055 limits as real time (J).
3. Decide the reappearing-contact rule and the table key (D). Add REQ-004 rejection to the
   contact machine (C).
4. Specify approvals for dynamic activities, add the deny transition and draw the UC-07
   sequence (L).
5. Reconcile REQ-705 and ADR 0008 with the catalog re-read and Redis telemetry (N). Fix
   REQ-062's ADR citation (O).
6. Close O-3 in the model, and add `exhibit state` for command-control's execution machine (F).
7. Give `activity.remove` its own topic, and narrow MP and admin's execution-feed port (R, S).
   Add an alert feed to the structure (G).
8. Process: after each increment, move every behavior-changing "settled" bullet into the model
   or a BD. Extend `coverage-check` to flag deferred requirements and REQ-9xx subjects.
9. v2 (platform): leader election with fencing, `not_after` on `task.execute`, and a stated
   command-control cancel guarantee (5.1, M).

## 7. Fixes applied on this branch

- **A (fixed):** the `gradedPass` doc in `ContactExecutionStates` now requires every template
  activity to complete as pass, as REQ-047 and design §4.8 do. The guards that use it are
  unchanged.
- **B (fixed):**
  - `TemplateActivityStates` has two new guard attributes, `spacecraftOperating` (PassplanMode,
    REQ-040) and `contactAutomated` (not held, REQ-043).
  - `due` and `dueFailsChecks` require both. `operatorStart` requires `spacecraftOperating`.
    An `ActivityDue` that arrives while paused or held matches no transition: the activity
    stays `planned`, and `ActivityDue` is raised again when the pause or hold ends.
  - `DynamicActivityStates` has the same two guard attributes plus `listAutomated`
    (DynamicListMode, REQ-038). `select` requires all three, and `operatorStart` requires
    `spacecraftOperating`.
  - The docs of `ActivityDue` and `ActivitySelect` and the machines' requirement lists say the
    same.
  - No transition was added or removed.
- **J (fixed):** REQ-007, REQ-008 and REQ-055 now say "5 s (wall clock)". The package doc says
  processing-latency limits are wall clock. design §4.2 now says "(real)". TC-05, TC-06 and
  TC-07 already measure real time and are unchanged.
- **Code follow-up (builder):** the tables in
  `apps/passplan-executive/src/passplan_executive/machines.py` and
  `tests/unit/test_machines.py` don't have the new guards yet.
  - The engine already gates DynamicListMode before `ActivitySelect`.
  - Gating for pause and hold comes with increment 6.
  - When it lands, the tables should carry `spacecraftOperating`, `contactAutomated` and
    `listAutomated`, with refused-transition tests for paused and held.
  - The grading code already uses the corrected rule (design §4.8).

## 8. Second pass: fixes that change no behavior

Applied to the model, the Mermaid diagrams and the docs. No application code or test case
changed. The model validates, `coverage-check` passes and 563 unit tests pass.

| Finding | Fix |
|---|---|
| C | `ContactReject` carries reason `overlap` or `template-missing`. The `rejected` state and the requirement list of ContactExecutionStates include REQ-004 |
| F | O-3 is closed in structure.sysml and behavior.sysml (BD-98). `TaskExecutionStates` and design §4.1 say command-control runs the machine and passplan-executive keeps a copy of each execution's state |
| G | New structure item `Alert`, port `AlertFeed` (passplan-executive provides, passplan-ui consumes) and connection. `AlertRaise :> Alert`, with design §4.5's six codes. OverlapRejection now raises the alert in the model and the diagram |
| H | `ContactReject` defines the overlap through REQ-009's minimum gap |
| I | Removed the stale "topics being re-derived" notes and the catalog's "(proposal)". Corrected design §4.8's note on state names |
| O | REQ-062 cites ADR 0006 |
| P | REQ-033 and `ActivityDue` say LOS-phase activities start no earlier than the end of the dynamic window |
| U | Catalog payloads match design §6.3 and `libs/contracts`: `task.advance` has `step_count`, `task.finish` has `step`. The `task.execute` trigger includes retries |
| V | `ContactCancel` no longer specializes `ContactSchedule`. SimClock has a `ClockControlApi` port and a `scenarioFaults` port connected to every emulator's `FaultControl`, and mission-planning has `FaultControl`. `DemoOperator` names the ports it uses |
| K | design §3 states the real-time headroom budget at 30x (about 265 ms real for the telemetry path) |
| Sequences 1 to 5 | NominalContact: the forecast is published in the background and the contact may be opened before or during the contact (model and both views). ManualDynamicList: list changes and the mode change are a `par`. OperatorHold: optional `activity.complete` and shorter list (model and diagram). The index explains its numbering |

**Still open: needs the owner's decision**
- D: a contact that reappears after rejection or cancellation, against the unique key.
- L: how long approvals for dynamic activities last, and what a deny does.
- M: commanding liveness when command-control never confirms a cancel.
- N: carving out the catalog re-read at start-up and Redis telemetry from REQ-705 and ADR 0008.
- Q: which source sets the active SPC load.
- R: the topic with two producers.
- T: event names shared by a request and its notice.
- REQ-901 to REQ-905: scope them to every application.

**Still open: needs a code change (builder)**
- B: the new guards in `machines.py`.
- E: new `TaskExecutionStates` transitions. The model would no longer match the tables in
  passplan-executive and command-control, and their model-comparison unit test would fail.
- S: a narrower execution-feed port. It depends on R.

**Not done:** the missing sequences for UC-03, UC-07, UC-11 and restart reconciliation. They
are new work, not fixes, and UC-07 depends on L.

## 9. Owner's decisions on the open findings

Decided 2026-12-22 and recorded in `docs/behavior-decisions.md`. The working list is
`docs/inc-8-backlog.md`.

| Finding | Decision | Issue | Milestone |
|---|---|---|---|
| D (contact identity) | BD-106: contact IDs `c-<16 hex>`, identity rule as a requirement | #28 | inc-8 |
| D (overlap re-check) | Check overlap rejections again on every schedule change | #29 | inc-8 |
| D (history) | BD-105: a contact that comes back replaces its old execution. This corrects §3.1 D: replacing doesn't break REQ-052 (complete contacts only) or REQ-060 (the events are already published) | #29 | inc-8 |
| B (code) | `machines.py` gets the new guards | #30 | inc-8 |
| L | BD-101: approvals per contact. Specified 2026-12-22 (REQ-023, TC-64) | #32 | inc-6 |
| M | BD-102: command-control's cancel guarantee as a requirement; manual release is a v2 risk. Specified 2026-12-22 (REQ-064, TC-63, design §8) | #33 | inc-6 |
| R, S | BD-103: `activity.remove` gets its own topic; narrower outcome port. Specified 2026-12-22 (`ActivityOutcomeFeed`, E-20) | #34 | inc-6 |
| E | BD-104: the model catches up with command-control; `ctx.prompt` stays | #35 | inc-8 |
| Q | BD-107: uploaded vs active | #36 | inc-8 |
| N, T, REQ-9xx | BD-108 to BD-110 | #37 | inc-8 |
| Missing sequences | UC-03, UC-07, UC-11, restart | #31 | inc-8 |

## 10. Reassessment on `inc-6/spec` (`667185a`)

- Date: 2026-12-22
- Scope: every finding above, checked against the model and docs as they stand after the
  increment 6 spec (`62359df`, `5d45147`, `0e78ab1`) and the generated views (`397198b`,
  `17898fb`, `667185a`). Not a code review. `model-validate` passes (9 files).

### 10.1 Verdict

The architecture is still sound, and increment 6 made it stronger:
- Every topic has one producer again (BD-103).
- Commanding liveness is now a stated contract on command-control (REQ-064), not an
  assumption.
- Approvals close: they have deadlines, deny transitions, and a rule for when a grant lapses
  (BD-101).

The model is a better source of truth than at the review. Six documents are now generated from
it, and tests fail when the docs drift, when the code's tables drift, or when the model and the
Compose file disagree. So "the model wins" is now partly checked by tools (§5.3).

The weakness §5.2 named is still the main one: rules settled during a build reach the build log
before they reach the model (finding W).

### 10.2 Status of the findings

| Finding | Status |
|---|---|
| A, B, J | Fixed in the model and still in place. B's code is #30 (inc-8) |
| C, F, G, H, I, K, O, P, U, V, sequences 1 to 5 | Fixed (§8) and still in place |
| L | Specified for inc-6: REQ-023, `ApprovalDeadline`, `approvalMissing` and `approvalDenied` on `TemplateActivityStates`, guard `approved` on `DynamicActivityStates`, TC-64, D-26, D-27, D-30. Code in inc-6 (#32) |
| M | Specified: REQ-064 on a new `CommandControlRequirement` (subject command-control), TC-63. The manual release is a recorded v2 risk (design §8) |
| R, S | Specified: `passplan-administrator.activity.v1`, `ActivityOutcomeFeed`, E-20. Code in inc-6 (#34) |
| D, E, N, Q, T, REQ-901 to REQ-905 | Open, decided (BD-104 to BD-110), inc-8 |
| REQ-706 | Open, low: deferred in its doc only. It still has no verification case and no marker the coverage check reads |
| Missing sequences | Open (#31, inc-8). UC-07 is now more urgent (finding Y) |
| §5.3 no allocation | Partly addressed. `deployment.sysml` allocates the eight `demoSystem` parts to containers, and `components.sysml` breaks passplan-executive into components. There is still no `exhibit`, `perform` or `satisfy` (finding Z) |
| §5.1 fencing, `not_after` | Not tracked anywhere (finding X) |

### 10.3 New findings

**W. Medium: build log D-31 changes behavior, but only the build log says so.**
- passplan-executive now applies a template or procedure update even when its `version` is
  lower than the one it holds ("the latest event for a compacted key wins").
- The model, design.md, event-catalog.md and the behavior decisions don't say this.
  `UpdateTemplate` and REQ-007 still read as if version order decides.
- This is the drift pattern of §5.2, one increment later.
- Fix: a BD, a sentence in REQ-007 or the `UpdateTemplate` doc, and design §4.8. It changes
  no behavior, because the code already does it.
- Process: recommended action 8 (every settled bullet goes back to the model in the same
  increment) is still a manual step. A check that every build-log row names a model element,
  BD or design section would make it visible.

**X. Medium (v2): the two platform risks of §5.1 are not recorded.**
- Single active instance without fencing, and bounds missed while passplan-executive is down
  (`not_after` on `task.execute`).
- Neither appears in ADR 0006, design §8, the backlog or an issue. Only BD-102's manual
  release is recorded as a v2 risk.
- ADR 0006 still presents `replicas: 1` with `Recreate` as enough for at most one instance.
- Fix: add both to ADR 0006's consequences and design §8's v2 risks, with an issue in a v2
  milestone. No v1 change.

**Y. Medium: approvals are specified and coded in inc-6, but their sequence waits for inc-8.**
- Approvals are now the most coupled behavior in the system. They involve:
  - a deadline per contact;
  - a deadline that holds even through a hold or a pause (D-27);
  - a deny that acts at once on template activities and only for one contact on dynamic ones;
  - a 409 refusal of operator starts (D-30);
  - an alert.
- They touch both activity machines, the UI, the Ops Lead and the outbox. No sequence shows
  them together, and design §4.5 is the only place they are assembled.
- Fix: move the UC-07 sequence from #31 into increment 6, so the verifier and builder work
  from one picture.

**Z. Low: the new component model is the natural place for allocation.**
- `passplanExecutiveComponents.stateMachines` could `exhibit` the five passplan-executive
  machines.
- `contactBuilder` could `perform` `ApplyScheduledContact` and `CheckOverlap`,
  `contactExecutor` could perform `StartTask`, and `grading` could perform `GradeContact`.
- That answers §2's question ("which part implements REQ-028, in which machine") for
  passplan-executive. It is a small model-only step and is checked by the validator.

**AA. Medium: the structure doesn't show command-control's query API.**
- `TaskExecutionService` says "Events" only. But passplan-executive calls
  `GET /v1/executions/{id}` on restart (REQ-062, design §2.3 and §4.8).
- `components.sysml` has to model that call as `commandControlLookup` serving the event port.
- Fix: add an `ExecutionQueryApi` port def on `CommandControlEmulator` and connect it to
  passplan-executive in `demoSystem`. This is part of #31's restart sequence.

**AB. Low: design §10.1 is stale.**
- It lists `content/` as mounted into three applications, but Compose also mounts it into
  spacecraft. The generated deployment view and its Compose test show the right set.
- Its CPU limits (1.0 per application) come from `inc-5/builder` (`89e1fa8`). This branch's
  Compose file still has 0.25 to 0.5. This resolves when the builder branch merges, but the
  design and Compose on one branch should agree.

**AC. Low: the two activity machines guard approvals differently.**
- `DynamicActivityStates` has an explicit guard `approved` on `select` and `operatorStart`.
- `TemplateActivityStates` folds the approval into the `checksPass` prose, and the D-30 refusal
  (409 `approval-missing`) is not visible there.
- Both are correct. A guard `approved` on the template machine's `due` and `operatorStart`
  would make the two machines read the same, and would put the approval check into the code's
  tables (#30).

### 10.4 Recommended next steps

1. Fixes that change no behavior: W (documentation part), AA, AB and AC. They only bring the
   artifacts in line with what the code and the decisions already say.
2. Record X in ADR 0006 and design §8, and file a v2 issue.
3. Move the UC-07 sequence (Y) into increment 6.
4. Z, when §5.3's allocation work is next picked up.

### 10.5 Applied on `inc-6/spec`

- **W:** BD-111 records the rule. It is now in REQ-007, the docs of `TemplateUpdate` and
  `ProcedureUpdate`, design §4.8 and the build log row D-31.
- **AA:** new item `TaskExecutionRecord` and port def `ExecutionQueryApi` (command-control
  provides it, passplan-executive consumes it), connected in `demoSystem`. The
  `commandControlLookup` component now carries this port, not the event port.
- **AB:** design §10.1 lists `content/` as mounted into spacecraft too. The CPU limits are left
  as they are, because they resolve when `inc-5/builder` merges.
- **AC:** `TemplateActivityStates` has a guard `approved`, and `checksPass` no longer covers
  the approval. The guards are equivalent, and no transition was added or renamed.
- **X:** both risks are in ADR 0006's consequences and in design §8. They are tracked in #39,
  milestone v2.
- **Y:** new sequence `ApproveHazardousActivity` (16) in the model and in `sequences.md`.
  UC-07 is no longer part of #31.
- **Z:** in `components.sysml`, `stateMachines` exhibits passplan-executive's seven machines,
  `contactBuilder` performs `ApplyScheduledContact` and `CheckOverlap`, `contactExecutor`
  performs `StartTask`, and `grading` performs `GradeContact`. `components.md` shows these
  in a new Realizes column, and a test checks that each machine and activity is allocated
  once.
