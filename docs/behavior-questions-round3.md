# Behavior modeling: round 3 questions (Q27 to Q30)

These follow up on your answers in `docs/behavior-questions-followup.md` (Q17 to Q26). Two of them come from answers that conflict with each other. Q16 (terminology) is still parked in `docs/behavior-questions.md`.

Answer under each **Answer:** line. Where a default is given, writing "default" (or leaving the answer blank) accepts it. Where I've listed options, you can answer with a letter.

## Accepted from round 2 (for reference, no answer needed)

- **Q17:** every contact in passplan starts in `scheduled`; `requested` belongs to Mission Planning.
- **Q18:** add `rejected` and `cancelled` (both terminal).
- **Q19:** `contact.start` and `contact.stop` are Kafka events, so the contact executor can run inside passplan or as a separate service. Where it runs will be an ADR with a recommendation.
- **Q20a:** global settings: contact start = AOS−2m, contact stop = LOS+2m.
- **Q21:** two state machines (task in passplan, procedure run in command-telemetry). passplan starts a procedure with a Kafka event (replacing the HTTP call in design.md); command-telemetry reports step status (k/N) and the final result as events.
- **Q24:** dynamic tasks are force-stopped at the end of the dynamic window; cancel is added as a Kafka event (Q24b default).
- **Q25, Q26:** a contact passes only if every task that ran passed; dynamic tasks skipped for lack of time don't count; an operator-skipped template task counts as fail.

---

### Q27. What does a failed template task do in v1?

Your first description said a failed task halts the contact until someone resolves it. Q22a now says that in v1 a halt only happens when a procedure asks for direction, and normal procedures just end in pass or fail. So when a template task fails in v1:

- (a) The remaining template tasks and the dynamic window continue; the contact is graded fail.
- (b) The remaining template tasks are skipped (and the dynamic window doesn't run); the contact is graded fail.
- (c) The remaining template tasks are skipped, but the dynamic window still runs; the contact is graded fail.
- (d) Other (describe).

Default: none. Please choose.

**Answer:**

a. the remaining template tasks and the dynamic window continue. the contact is graded as fail.

### Q28. Does v1 have a `halted` state at all?

Q3 and Q22b place procedure-issued halts in v2. If procedures can't halt in v1, then retry/skip/abort (Q23) have nothing to act on.

Proposal:
- Leave `halted` out of the v1 behavior, but keep it in the event contract (status values and a "direction requested" payload) so v2 can add it without a breaking change.
- Give operators and external automation two v1 commands for a running or stuck task:
  - **cancel task**: cancel the procedure run; the task completes as fail and the contact continues per Q27;
  - **abort contact**: cancel the running task (if any) and start no more tasks in this contact; it completes at `contact.stop` as fail.

Options:
- (a) As proposed (no `halted` in v1; cancel task + abort contact).
- (b) Include procedure-issued halts in v1, with retry/skip/abort responses (Q23).
- (c) Other (describe).

Default: (a)

**Answer:**

c. include procedure issued halts in v1 as recommended. additionally, allow an operator to halt the automated contact execution and manually select what to execute within the passplan. the allows the operator to change the state of a running procedure with skip/stop/start options.

### Q29. Is there still a minimum gap between contacts?

Q20b defines non-overlap as LOS of contact #1 < AOS of contact #2 (same spacecraft). Q10c said there must be a 2-minute gap between them.

- (a) Strictly before only: LOS₁ < AOS₂, no minimum gap.
- (b) Keep a configurable minimum gap: AOS₂ − LOS₁ ≥ gap (default 2 min).
- (c) Configurable minimum gap with default 0 (i.e. (a) by default, tunable later).

Default: (c)

**Answer:**

c.

### Q30. What runs while two contacts of the same spacecraft overlap?

With contact start = AOS−2m and contact stop = LOS+2m, contact #1 is still active from LOS₁ to LOS₁+2m, while contact #2 is already active from AOS₂−2m.

- (30a) **When are template tasks force-stopped?** Spacecraft procedures can only run while the spacecraft is visible (Q7), so anything still running after LOS will fail anyway.
  - (i) At LOS.
  - (ii) At `contact.stop` (LOS+2m).

  Default: (i)

- (30b) **How does the one-procedure-at-a-time rule apply?** v1 runs procedures one at a time per spacecraft (CONOPS assumption). While both contacts are active:
  - (i) Contact #2's tasks wait until contact #1 has no running task (one at a time per spacecraft, strictly).
  - (ii) Contact #2's tasks may run at the same time as contact #1's (one at a time per contact, since they use different antennas).
  - (iii) Contact #1 starts no new tasks after LOS₁, so in practice only a task that is still finishing can overlap; contact #2's tasks wait for it.

  Default: (iii), with (30a)(i) meaning nothing from contact #1 runs past LOS₁.

**Answer (30a):**

default, i. los

**Answer (30b):**

tasks that issue spacecraft commands are restricted to execute between AOS/LOS within a given contact. Ground configuration and teardown sequences may execute before AOS (e.g. GEP connectivity test) or after LOS (e.g. reposition the antenna, archive telemetry).

---

## Anything else

**Notes:**
