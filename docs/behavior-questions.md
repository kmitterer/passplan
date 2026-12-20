# Behavior modeling questions (contact and procedure execution)

Answer each question under **Answer:**. Where a default is given, writing "default" (or leaving the answer blank) accepts it. Where I've listed options, you can answer with a letter.

Status: open. Answers feed the state machines and sequence diagrams in `model/behavior.sysml`, and the CONOPS/requirements updates that follow from them.

---

## Contact execution

### Q1. What happens in `start` and `stop`?

My reading:
- `start` begins at the template's earliest offset (e.g. AOS−30 s for the GEP connectivity check) and lasts until AOS.
- `active` runs from AOS to the end of the dynamic window.
- `stop` lasts until LOS, covering teardown tasks (e.g. tx-off at LOS−30 s).
- `complete` begins at LOS.

Options:
- (a) Timed phases, as above.
- (b) `start` and `stop` are instantaneous transitions; everything from the first task to LOS is `active`.
- (c) Other (describe).

Default: (a)

**Answer:**

The contact.start event is issued by passplan and consumed by contact_executor. Upon receiving the contact.start event contact_executor transitions the contact state to active. The contact.start event is issued a configurable number of seconds prior to a contact (default 2 minutes) and provides sufficient time to complete any required prepass checks. The contact.stop event is issued by passplan and consumed by contact_executor. Upon receiving contact.stop contact executor transitions the contact state to complete. Once the contact state is complete the contact is graded as either pass or fail. The pass or fail result may be used for trending contatct success rates or in determining any required contingency/recovery plans.

The nominal state transition for an individual contact is requested -> scheduled -> active -> complete.

A contact is active between the contact.start and contact.stop times.

### Q2. Which state does `halted` belong to?

Proposal: `halted` is a substate of every state where tasks run (`start`, `active`, `stop`). The contact window keeps running while halted; if it expires, the contact goes to `complete` with result fail.

Default: as proposed

**Answer:**

Yes `halted` is a substate of an active task. The contact window keeps runing while a task is halted. The reason for this is that the contact execution is driven by the orbital geometry of the contact driven by the acquisition of signal (AOS) and loss of signal (LOS) times. While the task state is driven by the execution of the orchestrated ground to spacecraft C2 function executing within a ground contact. If left halted once the contact completes the task execution is forced to a complete state with fail result.

### Q3. What resolves a halt?

Proposal: an operator chooses one of:
- **retry**: re-run the failed task;
- **skip**: leave the task failed and continue with the next one;
- **abort**: run no more tasks; the contact still completes at LOS, as fail.

Should anything be added, removed or changed (e.g. resume from a different task, or let Mission Planning resolve)?

Default: retry / skip / abort, operator only

**Answer:**

Any halted procedure must be transitioned to another state either by operator or automation that lives outside of passplan. Some procedures may transition to halted themselves and provide a summary of the issue identified with a list of valid responses from an operator or automation. This is primarily a v2 capability we will explore in the future but our design should not preclude human to machine or machine to machine interactions to direct procedure execution interactively.

### Q4. Does a halt spread?

Proposal: a halt affects only that contact. The spacecraft's next contact starts normally, and other spacecraft are unaffected.

Default: as proposed

**Answer:**

Correct, the halt affects only that executing task within that contact for a given spacecraft. In the event that the task is a dynamic task, then a halted or failed procedure will not be removed from the list and may be retried on a future contact.

### Q5. Does the dynamic list run in strict order?

"Run the next on the list that has an estimated duration that fits" could mean:
- (a) **Strict order:** take the next item only if it fits; if it doesn't, run nothing further in that window (current CONOPS assumption #8).
- (b) **Skip-ahead:** run the first item further down the list that fits, leaving larger items for a later contact.

Default: none. Please choose.

**Answer:**

Yes, for v1 of passplan assume that all dynamic tasks may be run independent of one another and are ordered by priority. So if there isn't sufficient time remaining in the dynamic window to execute task #1, but there is sufficient time for task #2, then task #2 will be started and task #1 skipped for that contact. Task #1 may be attempted in the dynamic window of the next contact.

### Q6. What happens to a failed dynamic item?

Halt-on-failure replaces my earlier assumption that "a failed item keeps its position and later items still run."

- (6a) Does a failed dynamic task halt the contact exactly like a template task? Default: yes.
- (6b) If the operator skips a failed dynamic item, does it stay on the list (to be tried at a later contact) or get dropped? Default: it stays on the list, in the same position.

**Answer (6a):**

No, a failed dynamic task simply means that that tasks execution on the given contact is reported as failed and the task is not removed from the dynamic list. If there is remaining time in the window, then the next dynamic task may be executed on the same contact after reporting the task failure.

**Answer (6b):**

Yes, the dynamic tasks remain in the list until they either execute successfully or are removed by the operator or automation that lives outside of passplan. Note that the dynamic list can be modified by the operator or automation anytime during schedule execution. Any changes to the dynamic list do not affect, impact, or influence a currently executing dynamic task.

### Q7. What happens to a task still running at window end or LOS?

Options:
- (a) passplan lets it finish, and its result counts toward the contact.
- (b) passplan stops it, and it counts as failed.
- (c) Other.

Default: (a)

**Answer:**

b. Spacecraft procedures may only execute during a contact. Nominally, only spacecraft procedures are executed by passplan. Ground only tasks will be executed by some other form of execution, at least in passplan v1.

### Q8. Do the existing modifiers still apply?

- (8a) **Blocking/parallel flag** on template procedures: "one by one" suggests dropping it for v1. Default: drop it.
- (8b) **Global pause** (suspends all new starts by passplan; running procedures continue). Default: keep it.
- (8c) **Manual mode** per spacecraft (suspends the dynamic list only; the template still runs). Default: keep it.

**Answer (8a):**

drop it for v1. we can revisit for v2.

**Answer (8b):**

keep it

**Answer (8c):**

keep it

### Q9. What does an empty or missed contact count as?

- (9a) If no tasks ran (e.g. the GEP check never passed and no one acted), is the contact fail? Default: fail.
- (9b) Is a contact whose template has zero tasks (and no dynamic items ran) a trivial pass? Default: pass.

**Answer (9a):**

fail

**Answer (9b):**

pass

---

## Contact separation

### Q10. Who enforces non-overlap, and what's the minimum gap?

Proposal: no two contacts *of the same spacecraft* overlap; different spacecraft can be in contact at the same time on different antennas.

- (10a) Is non-overlap per spacecraft (as proposed) or across the whole constellation?
- (10b) Who enforces the minimum gap?
  - (i) Mission Planning guarantees it in the contact schedule; passplan rejects or flags a schedule that violates it.
  - (ii) passplan forces it by ending contact #1 early.
  - (iii) Both: Mission Planning plans it, and passplan enforces it as a safety net.
- (10c) Default minimum gap?

Defaults: (10a) per spacecraft; (10b) (iii); (10c) 60 s

**Answer (10a):**

per spacecraft. 

**Answer (10b):**

both. mission planning plans it and passplan enforces it. In the event passplan receives a schedule with overlapping contacts, it issues an event and rejects the second in the pair of overlapping contacts.

**Answer (10c):**

2 minute gap between LOS of contact #1 and AOS of contact #2.

---

## Procedure execution

### Q11. What do `start` and `stop` mean for a procedure?

Proposal:
- `wait`: scheduled, not yet requested.
- `start`: start request sent and accepted by command-telemetry, not yet running.
- `active`: running, reporting steps (k/N).
- `stop`: final step done (or error), result being reported.
- `complete`: result is pass or fail.

Default: as proposed

**Answer:**

As proposed

### Q12. Is the total step count known in advance?

- (a) N is fixed and declared in the procedure metadata.
- (b) N is reported by the procedure when it starts, and fixed for that run.
- (c) N can change during a run.

Default: (b)

**Answer:**

b

### Q13. Does passplan still enforce a timeout?

REQ-031 currently says passplan marks a run failed if command-telemetry sends no status within 30 s.

Proposal: keep it as a watchdog: if a run reports no progress for X s, passplan marks it fail and halts the contact. Optionally also a hard limit, e.g. a multiple of `expected_duration_s`.

- (13a) Keep the no-progress watchdog? Default: yes, 30 s.
- (13b) Add a hard limit based on `expected_duration_s`? Default: no, not for v1.

**Answer (13a):**

Keep the non-progress watchdog but make it issue and event to the operator or system automation and not proactively mark the task as failed.

**Answer (13b):**

No, not for v1.

---

## Schedule model

### Q14. Who owns each part of the constellation schedule?

Proposal:

| Schedule | Owner | Notes |
|---|---|---|
| On-board spacecraft schedule (SPC load) | Mission Planning | Uploaded by passplan |
| Ground activity schedule (dynamic list) | Mission Planning (operator in manual mode) | passplan removes succeeded items |
| Contact schedule | Mission Planning | |
| Pass schedule (past results + forecast) | passplan | Forecast recomputed when the contact schedule, a template, the dynamic list or an actual result changes |
| Constellation schedule | nobody (a view) | Join of the four above, e.g. in the UI |

Default: as proposed

**Answer:**

as proposed.

### Q15. What happens to an in-flight contact when a new schedule replaces the old one?

Options:
- (a) The active contact finishes under the old schedule; the new schedule applies from the next contact.
- (b) The new schedule applies immediately, including changes to the active contact's remaining tasks or end time.
- (c) Other.

Default: (a)

**Answer:**

a.

### Q16. Terminology

You now say *contact type* = template, and *pass schedule* for the per-contact task view. The CONOPS currently uses "pass" for one executed contact.

Proposal: rename "pass" to **contact execution** throughout. Keep "pass" only for the pass/fail result and the term "pass schedule". "Template" and "contact type" are synonyms, and "template" is the name used in the model.

Default: as proposed

**Answer:**

Terminology is important. Let's square away questions 1-15 first, then we we will focus on naming things with an eye on simple definitions that reduce overlap and overloading context.

---

## Anything else

Add any other assumptions, constraints or corrections here.

**Notes:**
