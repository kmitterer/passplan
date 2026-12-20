# Behavior modeling: round 4 questions (Q31 to Q36)

These follow up on your answers in `docs/behavior-questions-round3.md` (Q27 to Q30). Q28 and Q30b added new behavior (procedure-issued halts and operator hold in v1; ground tasks before AOS and after LOS), and these questions pin it down. Q16 (terminology) is still parked in `docs/behavior-questions.md`.

Answer under each **Answer:** line. Where a default is given, writing "default" (or leaving the answer blank) accepts it. Where I've listed options, you can answer with a letter.

## Accepted from round 3 (for reference, no answer needed)

- **Q27:** a failed template task doesn't stop the contact; remaining template tasks and the dynamic window continue, and the contact is graded fail.
- **Q28:** v1 includes procedure-issued halts, plus an operator hold of automated contact execution with manual control (details in Q33 to Q35).
- **Q29:** minimum gap between contacts of the same spacecraft is configurable, default 0; the rule is LOS₁ < AOS₂.
- **Q30a:** tasks that command the spacecraft are force-stopped at LOS.
- **Q30b:** spacecraft-command tasks run only between AOS and LOS; ground setup and teardown tasks may run before AOS (e.g. GEP connectivity test) or after LOS (e.g. reposition antenna, archive telemetry).

---

### Q31. Spacecraft tasks vs ground tasks

Q30b has passplan running ground tasks before AOS and after LOS. Q7 said "ground only tasks will be executed by some other form of execution" in v1.

- (31a) Does passplan run ground setup and teardown tasks in v1?
  - (i) Yes, as part of the contact (Q30b supersedes Q7 for ground tasks tied to a contact).
  - (ii) No, they're run elsewhere; passplan only runs spacecraft-command tasks.

  Default: (i)

- (31b) How is a task classified as spacecraft or ground?
  - (i) A procedure metadata flag owned by procedure-manager, e.g. `commands_spacecraft: true|false`.
  - (ii) Set per task in the template.
  - (iii) Other.

  Default: (i)


- (31c) When are ground tasks bounded and force-stopped?
  - (i) By `contact.start` and `contact.stop` (e.g. a teardown still running at LOS+2m is force-stopped).
  - (ii) Other (describe).

  Default: (i)

**Answer (31a):**

default, i.

**Answer (31b):**

  Including the Ground or Spacecraft distinction in procedure metadata makes sense to me.


**Answer (31c):**

i.

### Q32. One task at a time

- (32a) Within one contact, can a ground task run at the same time as a spacecraft task (e.g. archive telemetry during the pass)?
  - (i) No: everything in a contact runs one at a time.
  - (ii) Yes: one spacecraft task and one ground task may run at the same time.

  Default: (i)

- (32b) Across two contacts of the same spacecraft, can contact #1's ground teardown (after LOS₁) run at the same time as contact #2's ground setup (before AOS₂), given they use different antennas? Spacecraft tasks can never overlap, because LOS₁ < AOS₂.
  - (i) Yes.
  - (ii) No: one task at a time per spacecraft, always.

  Default: (i)

**Answer (32a):**

i. no

**Answer (32b):**

i. yes

### Q33. Halts issued by a procedure in v1

- (33a) Who supplies the response options to a halt?
  - (i) The procedure, in the halt message (e.g. options a–d with descriptions, per Q22b); the responder picks one.
  - (ii) A fixed set: retry / skip / abort.
  - (iii) Both: the procedure's options plus the fixed set.

  Default: (i)

- (33b) While a task is halted, does the contact's task sequence wait behind it (the clock keeps running)? Default: yes.

- (33c) Who may respond to a halt? Default: an operator (UI) or external automation (event or API), with the same authorization rules.

**Answer (33a):**

ii. a fixed set (retry/skip/abort)

**Answer (33b):**

yes

**Answer (33c):**

yes, an operator or external automation with the same authorization rules.

### Q34. How the operator controls relate

There are now three controls:

| Control | Scope | Effect (as currently defined) |
|---|---|---|
| Global pause | all spacecraft | passplan starts nothing new; running procedures continue |
| Manual mode | one spacecraft | dynamic list suspended; template still runs automatically |
| Operator hold | one contact | operator takes over the contact: automation stops starting tasks; operator starts, stops and skips tasks |

Options:
- (a) Keep all three distinct.
- (b) Fold manual mode into operator hold: "manual" means the operator drives the contact (template and dynamic list both under operator control).
- (c) Keep manual mode, but make it the per-spacecraft default for operator hold (every contact of that spacecraft starts held).
- (d) Other (describe).

Default: none. Please choose. (This overlaps with Q16 terminology.)

**Answer:**

keep all three. this gets into the notion of checkpoints we can insert between tasks in the dynamic list for a given spacecraft. this allows the user to reorder and add/remove tasks from the dynamic list as part of a manual initializaiton or anomaly response execution. we can further discuss checkpointing in v2.

### Q35. What an operator can do during a hold

- (35a) Does a procedure that's already running continue when the operator takes over? Default: yes (same as global pause).

- (35b) Commands. Confirm or correct:
  - **stop**: cancel the running procedure; the task completes as fail.
  - **skip**: mark a pending task as skipped; a skipped template task counts as fail (Q26c), a skipped dynamic task stays on the list.
  - **start**: run a task now.
  - **resume**: hand the contact back to automation (see Q36).

  Default: as listed

- (35c) What can **start** run?
  - (i) Any task from the contact's template or the spacecraft's dynamic list.
  - (ii) Also any procedure in the catalog that applies to the spacecraft's current mode.

  Default: (i)

- (35d) Do the spacecraft/ground bounds (Q30, Q31c) still apply to operator-started tasks? Default: yes.

**Answer (35a):**

yes.

**Answer (35b):**

I see stop, skip, start as actions taken by the user that drive the execution of an individual procedure. While resume is an action that drives that state of passplan automation. I agree with your descriptions of the actions.

**Answer (35c):**

i. with that said, the operator can add procedures to the dynamic list, so in halted mode the operator has freedom of movement to drive the contact execution.

**Answer (35d):**

yes.

### Q36. Late starts

When a template task's start time passes while the contact is halted, held or busy with another task:

- (a) Run it late if it can still finish (by `expected_duration_s`) before its bound (LOS for spacecraft tasks, `contact.stop` for ground tasks); otherwise skip it, counted as fail.
- (b) Always skip it, counted as fail.
- (c) Always run it late, and let the force-stop at its bound end it if needed.

Default: (a). This also decides how a contact resumes after a hold: pending template tasks follow this rule, then the dynamic window.

**Answer:**

a. run it late if it can finish, allows for consistent behavior between operator issues halt/resume and long running tasks.

---

## Anything else

**Notes:**
