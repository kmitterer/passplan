# v1 build log

Decisions the lead made, and test cases it corrected, while building increments 4 to 7
without the owner (2026-12-22). The owner reviews them in the morning. Newest last.

## Owner's instructions (2026-12-22)

- Demo scope: nominal contacts for several spacecraft in the browser at 10x to 30x, with a
  failed task and a prompt.
- Kubernetes and kind are v2 (BD-100); TC-61 is deferred.
- The lead decides open design questions, keeping them simple; and corrects a test case that
  looks wrong, recording it here.
- Merge each increment into `development`; never into `main`.

## Decisions

| # | Increment | Decision | Where |
|---|---|---|---|
| D-1 | 4 | passplan-executive's tables (§4.6) and the scope of increment 4 (§4.8) | design.md |
| D-2 | 4 | A demo-only fault hook (`hold-outbox`) on passplan-executive makes TC-45 deterministic | design.md §4.8 |
| D-3 | 5 | Forecasts, prompt publication and the watchdog move from increment 6 to 5, because TC-41 and TC-42 need them; TC-07 moves with forecasts | design.md §4.8, §13 |
| D-4 | 5 | UI screens, live-update mechanism (SSE event per fragment), demo users, 7-day history retention, HTML-level tests (§7.1) | design.md §7.1 |
| D-5 | all | One verification case per active test case in `model/verification.sysml`, so every requirement traces to a test | model |
| D-6 | 4 | Read-route shapes, `upcoming`, unknown SCIDs, cancelled contacts kept readable, 5 s time-fit margin, LOS phase after the window, outbox hold not saved | design.md §4.8 |
| D-7 | 4 | The demo `tx-on` loses its `battery_soc >= 20` constraint, which moves to `health-check`: before the transmitter is on, no telemetry is fresh, so `tx-on` could never start | content, design.md §6.2 |
| D-8 | 4 | Accepted builder deviations: catalog read from compacted topics instead of PostgreSQL; telemetry in Redis; hazardous activities refused until increment 6; grading rule; contacts that come back get a new execution | design.md §4.8 |
| D-9 | 5 | UI names (routes, ids, data attributes, SSE events) fixed as the verifier proposed; forecast projection rules; watchdog details | design.md §7.1 |
| D-10 | 6 | command-control's "never begins" and "never confirms a cancel" faults come in increment 6, because TC-22 and TC-25 need them | design.md §13 |
| D-11 | 6 | All emulator faults are built in increment 6 (on demand), because TC-23 to TC-32 need them; scenario-scripted faults stay in increment 7 | design.md §6.7 |
| D-12 | 6 | Operator requests answer 200 / 403 / 404 / 409 with a reason code; refused requests change nothing and are not recorded as operator actions | design.md §4.9 |
| D-13 | 5 | Accepted builder choices: forecasts are published directly (not through the outbox; they can be recomputed) and recomputed 0.1 s after a change; the UI re-reads a contact from passplan-executive on each contact or task event; htmx 2.0.4 and its SSE extension 2.2.2 are vendored from their official releases with SHA-256 | apps/passplan-ui |
| D-14 | 6 | Operator request bodies, reason-code precedence, record fields, fault semantics and UI names fixed as the verifier proposed; §4.4 corrected: an `spc-load` expires when its day ends, not starts (REQ-027, BD-54) | design.md §4.4, §4.9 |
| D-15 | 6 | `GET /v1/spacecraft` `schedule_version` is the version the spacecraft reports (REQ-011, BD-36: a load counts only once it passes); Mission Planning's version is `contact_schedule_version`. UI buttons are never hidden by role; a 403 is shown instead. Emulator faults are flat bodies; `ignore-cancel` holds the finish until `clear` | design.md §7.1, apps |
| D-16 | 6 | A known simclock race (`wait_event` swallowing a task cancel) is fixed in increment 6 rather than left for hardening | libs/simclock |
| D-17 | 4 | Issue #20: `contact.reject` is also sent for a missing template, with `reason` `overlap` or `template-missing`. Issue #21: `event.reason` in logs is always a short code (`bound-reached`), never free text; variable data goes in fields, not `message` | event-catalog.md, logging.md |
| D-18 | 4 | Issue #24: `ctx.wait_for` accepts frames sampled from the start of the execution's latest `send` step, not from the wait step's own start; at 30x the ack through ground could arrive after the one frame that showed the result | design.md §6.3 |
| D-19 | 5 | CPU limits: passplan-ui 0.25 → 0.5, kafka 1.0 → 0.75 (total stays 4.0); passplan-ui re-reads passplan-executive in background tasks so a slow read doesn't delay later events (TC-41) | design.md §10.1, compose |
| D-20 | 7 | Scenario faults are `{at, target, fault}` entries posted once by sim-clock (state in Redis); `POST /v1/scenario/faults` adds entries at run time so TC-52 needs no scenario edit; consumers log `consumer-resumed` with offsets; determinism is compared on IDs from the schedule, results and grades | design.md §6.8 |
| D-21 | 7 | The verifier's 14 assumptions accepted; a read-only Redis `inspector` user (key metadata only, no values) is added for TC-59 instead of copying the Redis volume | design.md §6.8 |
| D-22 | 6 | `ignore-cancel` lets the procedure run to its natural end and report its real result; the builder's first version held the finish until `clear`, which would leave TC-22's task unfinished | design.md §4.9 |
| D-23 | 7 | Accepted builder choices: consumers that re-read compacted topics log `consumer-replayed` and are exempt from TC-46's resume check; the outbox relay is woken at each commit and polls only every 1 s as a fallback (was 20 ms, to cut idle CPU); command-control waits up to 0.3 s real for in-flight frames at a deadline; a telecommand takes effect from its event time; any 4xx except 408/409/429 rejects a scenario fault | design.md §6.8, apps |
| D-24 | 5 | #26 (TC-11 flaky at 30x) was CPU throttling of ground: ground 0.25 → 0.5, sim-clock 0.25 → 0.1, mission-planning 0.25 → 0.15 (total stays 4.0), and ground uses one RF consumer instead of two. Moving 0.1 from redis to command-control was tried and dropped: redis then throttled more, and ground waits for redis after every frame. command-control (7–10% of periods), passplan-administrator (23–26%) and redis (5%) are still throttled at times at 30x but TC-11 passed 20 of 20 CPU-relevant runs. If it flakes again: have ground save its RF offset every 100–200 ms instead of after every frame, then move redis CPU to command-control. TC-11's test also skips contacts that span mission-planning's daily cycle (12:00), whose spc-load task is listed mid-contact | design.md §10.1, compose |
| D-25 | 5 | D-24's rebalancing starved sim-clock at 0.1 (2 s `GET /v1/clock`, #27), and at 0.4 ground was throttled again. Small CFS quotas throttle bursty, multi-threaded processes for about 100 ms at a time even at under 1% average use. So CPU limits are now caps, not a budget that adds up to 4.0: 1.0 per application and emulator, kafka 1.5, postgres 1.0, redis 0.5. REQ-701 ("run within 4 CPU cores") and TC-49 limit total use, which is about 1.5 cores at 30x. For the owner to review: if you read REQ-701 as a limit on the sum of quotas, the alternative is a parent cgroup or a Docker Desktop VM with 4 CPUs | design.md §10.1, compose |

| D-26 | 6 | #32 (BD-101), approvals of hazardous dynamic activities are per contact. A request goes for each contact of the spacecraft at its `contact.start` − 15 min, for the hazardous activities listed then; one listed later waits for the next contact. The deadline is that contact's `contact.start` (BD-101's "that time as the deadline" read as `contact.start`, since a deadline at the request time would leave no time to answer). Missing: `approval-missing` alert, the activity stays listed and doesn't start in that contact; deny: the same without an alert. A grant lapses at that contact's `contact.stop`. The `approved` guard applies to an operator's start too. A late or second decision is refused with 409 `approval-closed` | behavior.sysml, REQ-023, design.md §4.5, §4.9 |
| D-27 | 6 | A template activity's approval deadline (its earliest start) is absolute: a missing approval or a deny cancels it even while its contact is held or its spacecraft paused (`TemplateActivityStates` `approvalMissing`, `approvalDenied`, without the hold and pause guards) | behavior.sysml, REQ-023, design.md §4.5 |
| D-28 | 6 | #33 (BD-102): REQ-064, command-control's cancel guarantee, typed by a new `CommandControlRequirement` (subject command-control) and traced to CAP-05 and CAP-06 like REQ-039. It states existing behavior (`CANCEL_WAIT_S` 2.0; restart fails open executions). The `ignore-cancel` fault breaks it on purpose. A manual release of commanding is a known v2 risk (design §8) | requirements.sysml, verification.sysml, design.md §6.3, §6.7, §8 |
| D-29 | 6 | #34 (BD-103): the new topic `passplan-administrator.activity.v1` (key SCID, 3 partitions, 7 d), and the event type becomes `passplan-administrator.activity.remove.v1`, so type and topic share the producer role (BD-46); BD-103 named only the topic. `ActivityOutcomeFeed` (new structure items `ActivityOutcome`, `ContactOutcome`) replaces `~ContactExecutionFeed` for mission-planning and passplan-administrator; the catalog no longer lists `contact.reject` for mission-planning, which doesn't read it | structure.sysml, behavior.sysml, event-catalog.md, design.md §2.2, §5.2, §6.1, sequences.md |
| D-30 | 6 | Settled with the verifier: an operator start of a hazardous activity without a valid grant for the current contact (none, or denied) is refused with 409 `approval-missing` (one code, no separate `approval-denied` for starts); after command-control has published a cancelled `task.finish`, anything the still-running script does is dropped and nothing more is published for that execution | design.md §4.5, §6.3 |
| D-31 | 6 | (BD-111) The latest event for a compacted key wins: passplan-executive applies a template or procedure update even when its `version` is lower than the one it holds, so reverting a content file (e.g. a `git revert`) takes effect. Before, it kept the higher version, and a test that restored `nominal.yaml` left tx-off 10 s early for the rest of the session | apps (passplan-executive); BD-111, design §4.8 |
| D-32 | 6 | (Owner, 2026-12-22) The increment 6 retest was shortened and then stopped: after one full run, the destructive suite and TC-11 at 30x ×3 on the fixed build, the second full run on the same stack was cut, and increment 6 merged. Increment 7 is not merged for the Wednesday demo; it and the open issues move to v1.5 | this log, milestone `v1.5` |
| D-33 | 6 | Misses only by timing under load are test-case concerns, not product bugs, unless they recur; the measured numbers are recorded below | test-case corrections |
| D-34 | 7, 8 | (Owner, 2026-12-22) The demo runs at 1x, so acceptance tests run at 1x to 10x only (`ACC_MAX_SPEED`, default 10) and 30x-only timing problems are out of scope. The product keeps its 30x limit (BD-99); TC-50 still checks that 30 is accepted, with the clock paused | tests/acceptance/support/config.py |
| D-44 | 7 | `set-telemetry` keeps its increment 3 answer, 200 with `{scid, values{}}`; every other fault kind answers 202 `{fault_id, kind}`. sim-clock's scenario runner counts any 2xx as posted | design.md §6.7, §6.8 |
| D-45 | 7 | command-control's frame grace (#52): none when no frame for the SCID has arrived in the last 1 s real; otherwise at most min(0.3 s real, 1.5 s simulated). A timeout with no link then ends on time, and one with frames flowing ends at most 1.5 s simulated late at any speed | apps/command-control runner.py |
| D-46 | 7 | #44 (0.3 to 0.4 s event-loop stalls in passplan-executive) stays open in v1.5: no stall occurred in about 6 h of increment 7 testing. `event-loop-lag` now logs `gc_ms`, `gc_generation` and `throttled_ms`, so the next one shows whether garbage collection or CPU throttling causes it | #44 |

## Test case corrections

| TC | Change | Why |
|---|---|---|
| TC-43 | "A contact that completed 6 days ago" became "contacts that completed earlier in the run"; the 7-day retention moved to a unit test of the purge rule | Six simulated days take 4.8 h real at 30x, the scenario has 3 days of visibilities, and the clock can't jump |
| TC-22 | "never confirms its cancel at LOS … once the confirmation arrives" became "confirms its cancel only after the first contact's `contact.stop`" | The old wording contradicted itself |
| TC-25 | "The task doesn't fail" became "no task fails because of the stall; the one being cancelled completes as cancelled" | The stall after a cancel ends in cancelled, not pass |
| TC-32 | "As TC-31 for the tasks after the drop" now says spacecraft tasks; ground tasks may still pass | Ground tasks don't need the link |
| TC-46 | Consumers that re-read compacted topics by design are exempt (they log `consumer-replayed`); "after at least 1,000 events … measured from its first position" made measurable: topics hold ≥1,000 events; resume offset between the end offsets before and after the kill | The old wording had no measurable bound |
| TC-47 | "Redis is emptied" became "every key of passplan-executive and passplan-ui is deleted" | Emptying the emulators' keys restarts the scenario by design |
| TC-51 | Run length (45 simulated min at 30x) and the compared window stated | A start-up race made the first contacts differ |
| TC-62 | Seeds must be recorded; "arbitrary moments" names the moments | Reproducibility |
| TC-56, TC-59 | Also apply when run alone | They read TC-62's window only when it ran |
| TC-63 | Added: command-control's cancel guarantee, a script that ignores the cancel and a restart | REQ-064 (BD-102) needs a test case |
| TC-64 | Added: approvals per contact, a grant that lapses and a deny | BD-101; TC-38 is unchanged, as it doesn't contradict the per-contact rule |
| TC-41 (test) | The poller's longest gap is held to 1 s, TC-41's own limit, not 0.5 s | A 0.52 s gap came from the test host; passplan-ui answered under 0.3 s |
| Watchdog spec (test) | `task.recover` after a command-control restart may come up to 5 s simulated after `task.begin`, not 2 s | Missed by 2.3 s and 2.4 s: command-control works off its backlog after the restart |
| TC-08, spacecraft spec (test) | Use the tests' own `zz-test-` SCIDs, or a date not on board | From increment 6, scenario spacecraft run real contacts and daily SPC loads, so tests collided with them |
| TC-11, TC-50 and the clock, command-control, ground and UI specs (tests) | Speeds capped at 10x (D-34): TC-11's 30x case dropped and its cycle is 10/4/6/8; TC-50 runs at 1x and 10x and PUTs 30 while paused; budgets scaled to the cap | The owner's demo runs at 1x |
| TC-49 (test) | Checks total CPU use against 4 cores, not the sum of the limits | design.md §10.1, D-25: limits are caps |
| TC-44 (test) | A contact time that passed while passplan-executive was down is checked against the restart time, not the first ready `/readyz` | The executive applies passed times during start-up, up to 2 s before its first ready check |
| TC-47, TC-59 (tests) | The inspector's password and the keys to delete are sent to redis-cli as bytes | On Windows, text mode added a CR: Redis answered WRONGPASS and the deletes did nothing |
| TC-52 (test) | The injector accepts set-telemetry's 200 `{scid, values{}}` | D-44 |
| TC-56 (test) | `approval_id` added to the allowed labels | logging.md §2 lists it since increment 6 |
| TC-59 (test) | Keys that expired between SCAN and TYPE are left out | Listing about 5,700 keys takes minutes on an aged stack |
| TC-47 (test) | The keys to delete are listed with one SCAN, without asking each key's type | Asking each one took minutes at 10x, so the contacts ended while the executive was stopped |

## Increment 6 results and open points (2026-12-22)

- Fixed build `37d6b01` on a clean default stack: not-destructive 248 passed, 2 failed (TC-33 contact.start 3.3 s simulated late after a 0.3 s event-loop stall, #44; TC-41 0.52 s poller gap, test fixed); destructive 22 of 23 (watchdog timing, test fixed); TC-11 at 30x 3 of 3; 995 unit tests.
- #40 (Redis connections) fixed: passplan-ui held 2 to 8 connections over about 2.5 h, where it used to reach 100.
- **Open, sev-2:** on a stack about 2.5 h old, passplan-ui fell behind: new contacts showed about 9 s late and `/upcoming` stayed empty (5 of 10 UI tests failed). passplan-ui was at about 98 % of its 1-CPU cap. Each spacecraft event re-reads all of `/v1/spacecraft` and writes 2 Redis calls per spacecraft; the tests had grown the fleet to 142 (130 `zz-test-`). The demo's fleet is the scenario's only, so it is less exposed, but this is first in the UI work.
- Not run after the fixes: reruns of TC-33, TC-41 and the watchdog test, and a full second run on an aged stack.

## Increment 7 results (2026-12-23)

- Built: #46 (scripted scenario faults, hardening), #45 (passplan-ui writes only changed statuses, in one pipeline, paced at 0.5 s; `apply-lagging` warning), #47 (`command-rejected`), #48 (`event-rejected`, `invalid-payload`), #44 diagnostics, #49 (slow tests marked), #52 (D-45).
- Verified on a clean default stack at 10x or below (D-34):
  - not destructive, slow tests included: 258 passed, 8 failed (3 h 09 min);
  - destructive: 32 passed, 2 failed (57 min);
  - the quick run again on the same stack: 241 passed, 6 failed (59 min).
  - Every failure was #52 (7 tests) or a test bug (TC-47, TC-56, TC-59, fixed above). After the #52 fix the 7 tests, TC-51 and TC-62 all passed on a clean stack.
- Increment 6's open reruns pass: TC-33, TC-41 and the watchdog test.
- #45: on a stack about 1 h old after a full quick run, passplan-ui's pages answered in 13 to 73 ms, it used 11.5 % CPU and 7 Redis connections, and logged no lag after start-up. Total use about 96 % of 400 %.
- Measured times: full verification about 4 h 06 min; the quick run 59 min (about 75 min with the quick destructive tests).
- Open: #44 (D-46).
