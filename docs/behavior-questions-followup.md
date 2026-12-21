# Behavior modeling: follow-up questions (Q17 to Q26)

These follow up on your answers to Q1 to Q15 in `docs/behavior-questions.md`. Q16 (terminology) is still parked there until these are settled.

Answer under each **Answer:** line. Where a default is given, writing "default" (or leaving the answer blank) accepts it. Where I've listed options, you can answer with a letter.

---

## Contact lifecycle

### Q17. The `requested` state

Your nominal path is `requested → scheduled → active → complete`.

- (17a) Does every contact pass through `requested`, or only ad-hoc contacts (a contact request passplan sends to Mission Planning)?
  - (i) Every contact.
  - (ii) Only ad-hoc contacts; contacts from the contact schedule start in `scheduled`.
- (17b) What moves a contact to `scheduled`? Default: the contact appears in the contact schedule published by Mission Planning.

Defaults: (17a) (ii); (17b) as stated

**Answer (17a):**

The requested contact state is managed by mission planning. This is an interaction between mission planning and the GEP provider in the event that the constellation is using shared resources for the GEP provision. This state is outside the scope of passplan. Passplan first becomes aware of a contact once it is scheduled. A scheduled event is issued by mission planning and consumed by passplan to ingest the new schedule. Every contact in passplan, starts in scheduled state.

**Answer (17b):**

The transition from requested to scheduled state occurs in mission planning as a function of GEP resource scheduling with the resource provider and is external to the data flows of concern with passplan.

### Q18. States outside the happy path

Proposed additions:
- `rejected`: passplan refused the contact, e.g. the second of an overlapping pair (Q10b). Terminal.
- `cancelled`: a replan removed the contact before it became active. Terminal.

Should either be added, renamed or dropped? Are there others (e.g. a contact Mission Planning couldn't schedule after a request)?

Default: add both

**Answer:**

Add both.

### Q19. Where `contact_executor` lives

- (a) A component inside passplan. `contact.start` and `contact.stop` are internal signals (and passplan may also publish them on Kafka for observers).
- (b) A separate service. `contact.start` and `contact.stop` are Kafka events between passplan and `contact_executor`.

Default: (a)

**Answer:**

I'm thinking of this as a kafka event issued by passplan and consumed by a separate service responsible for executing individual contacts. This may be a pod that runs on demand that's responsible for the lifecycle of an indivdiual contact. Or it may be handled within passplan itself. We're looking for a scalable simple solution.

### Q20. Timing of `contact.stop` and the gap

- (20a) Is `contact.stop` issued exactly at LOS? Default: yes.
- (20b) With a 2 min LOS→AOS gap (Q10c) and a 2 min start lead (Q1), contact #2's `contact.start` lands exactly at contact #1's LOS. Which do you want?
  - (i) Keep it: the gap is LOS→AOS. For each spacecraft, `contact.stop` for #1 is always processed before `contact.start` for #2 when they fall at the same instant.
  - (ii) Measure the gap from `contact.stop` to `contact.start` instead (effectively 4 min LOS→AOS with the defaults).
  - (iii) Other.

Defaults: (20a) yes; (20b) (i)

**Answer (20a):**

For v1, let's set configurable definitions for when a contact starts and stops relative to AOS. Make the default AOS-2m for contact start, and LOS+2m for contact stop. This setting applies globally to all contacts independent of spacecraft or template.

**Answer (20b):**

Define the no contact overlap constraint as the time of LOS of contact #1 is less than the time of AOS of contact #2. So contact execution can overlap between two contacts executing on different antennas for the same spacecraft, but their LOS/AOS times cannot.

---

## Task and procedure lifecycle

### Q21. Two state machines

Proposal:
- **Task** (owned by passplan): one template or dynamic task within one contact. States: `wait → start → active → (halted) → stop → complete`, result pass/fail.
- **Procedure run** (owned by command-telemetry): the execution of the Python procedure, reporting steps k/N, ending pass or fail. A task drives one procedure run at a time; a retry creates a new run.

Default: as proposed

**Answer:**

Yes, two states. Passplan drives procedure execution in C2 by issueing events through kafka to start a procedure. Once started in C2, the C2 procedure reports status back to passplan regarding the current execution including active, halted, complete with pass/fail status. The start event is issued by passplan, the stop event is issued by the C2 procedure with the reported results. A procedure status event is reported during the execution as steps complete. 

### Q22. What a halt blocks

- (22a) When a **template** task halts, do the remaining template tasks and the dynamic window wait until the halt is resolved? Default: yes, the contact's task sequence pauses behind it (the clock keeps running).
- (22b) Confirm the split:
  - a failed **template** task → `halted`;
  - a failed **dynamic** task → `complete` with result fail, stays on the dynamic list, and the next dynamic task may start (Q6a).

  Default: confirmed

**Answer (22a):**

For v1, halts are only issued by a procedure, if the procedure requires input/direction from the user. Nominally all procedures execute start to finish with either a pass or fail reported result and no required user direction (halt state).

**Answer (22b):**

For v2, either a template task or dynamic task can issue a halt with request/wait for direction. In the event of requiered direction, the procedure issues a message including options (e.g. a-d) to be selected by the user or automation external to passplan.

### Q23. v1 halt responses

Interactive responses supplied by the procedure itself are v2 (Q3). For v1, what fixed set of responses does passplan accept for a halted task?

Proposal:
- **retry**: start a new procedure run for the same task;
- **skip**: complete the task as fail and continue with the next task;
- **abort**: complete the task as fail and start no more tasks in this contact.

Accepted from an operator (UI) or from external automation (event or API), with the same authorization rules.

Default: as proposed

**Answer:**

as proposed

### Q24. Forced stop

- (24a) A dynamic task that overruns the dynamic window: when is it forced to stop?
  - (i) At the end of the dynamic window (e.g. LOS−60 s), so template teardown tasks can run.
  - (ii) At `contact.stop` (LOS).
- (24b) Stopping a running procedure needs a new **cancel** call on command-telemetry (e.g. `POST /v1/procedure-runs/{id}/cancel`). OK to add?

Defaults: (24a) (i); (24b) yes

**Answer (24a):**

yes, at the end of the dynamic window.

**Answer (24b):**

### Q25. How a stuck task ends

With the watchdog only raising an event (Q13a), a task that stops reporting progress can end only by:
1. an operator or automation resolving it (Q23);
2. being forced to fail at the forced-stop time (Q24);
3. the procedure eventually reporting a result.

Is that the complete list?

Default: yes

**Answer:**

Template tasks are forced stop at the end of the contact. Dynamic tasks are forced stop at the end of the dynamic window.

---

## Grading

### Q26. What counts toward contact pass/fail

- (26a) Does a failed **dynamic** task make the contact fail, given that it no longer halts the contact?
  - (i) Yes: the contact passes only if every task that ran passed.
  - (ii) No: only template tasks decide pass/fail; dynamic results are reported but don't affect the grade.
- (26b) Dynamic tasks skipped because they didn't fit the remaining window don't count. Default: agreed.
- (26c) A template task the operator skipped after a halt counts as fail. Default: agreed.

Defaults: (26a) none, please choose; (26b) agreed; (26c) agreed

**Answer (26a):**

Yes, the contact passes onl if every task that ran passed.

**Answer (26b):**

Correct, dynamic tasks skipped due to remiaining time do not contribute to the pass/fail status of a contact.

**Answer (26c):**

Correct

---

## Anything else

**Notes:**
