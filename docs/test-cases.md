# Acceptance test cases

- Status: updated 2026-12-21 with the owner's changes: a maximum of 30x (BD-99, 2026-12-22; it was 60x), no full-day run, and
  no Elasticsearch or Kibana yet (BD-93, BD-94). Updated 2026-12-22: Kubernetes and TC-61
  deferred to v2 (BD-100); the lead may correct a test case during the v1 build and records
  each correction in [v1-build-log.md](v1-build-log.md) for the owner's review
- These decide whether passplan v1 is done. How they are run and who writes them is in
  [ways-of-working.md](ways-of-working.md).

## 1. Rules

- **Every requirement has at least one test case here.** A script will check this in every test run.
- **Test cases come from the requirements and the model, not from the code.** Changing or
  removing one needs your approval, even if the code can't pass it.
- **Real parts:** the cases run on the full Docker Compose stack with real Kafka,
  PostgreSQL and Redis, driven by scenario files. Results are read from events, APIs and
  the UI, never from an application's internals. TC-01 to TC-05 and TC-45 may use one
  application with real dependencies.
- **Unit tests come on top:** one per transition of every state machine in
  `model/behavior.sysml`, including the refused ones.
- **Repeatable:** fixed scenario and fixed start time. Random values are used only in TC-62,
  from a recorded seed, so a failing run can be repeated exactly. A case that passes only
  sometimes counts as failed.
- **Clock speed:** 10x unless a case says otherwise, and never above 30x. Times below are simulated, with a
  tolerance of 2 s, unless marked "real".

**Clock speed risk.** At 30x the 30 s watchdog lasts 1 s of real time, and the 10 s
telemetry staleness limit 0.33 s. Normal message delays could then cause false stalls and
failed checks. TC-62 looks for this.

**Deferred** cases aren't run in the initial development and don't count towards done.

The **Nominal contact** has the template in CONOPS §4.3: `gep-check` at AOS − 30 s; `tx-on`,
`no-operation` and `health-check` at AOS + 30 s; dynamic window AOS + 60 s to LOS − 60 s;
`tx-off` at LOS − 30 s; `archive-telemetry` at LOS.

## 2. Planning

| ID | Given and when | Then | Requirements |
|---|---|---|---|
| TC-01 | A day's schedule for 12 spacecraft arrives | One `scheduled` contact execution per contact, with every start time and dynamic window worked out from its template | REQ-001, REQ-002 |
| TC-02 | A new schedule moves one contact, leaves one out, adds one, and changes one that is active. A third schedule has the left-out contact again (changed 2026-12-22) | Moved: updated in place. Left out: cancelled, with no event published. Added: created. Active: finishes as it started. Back again: a new `scheduled` contact execution (a new `contact_execution_id`) replaces the cancelled one, and it runs | REQ-003, REQ-060 |
| TC-03 | Two contacts of one spacecraft: the second AOS is 1 s before the first LOS, then exactly at it. Then, with the second rejected again, a newer schedule leaves the first contact out (changed 2026-12-22) | 1 s before: second contact rejected, with both contact IDs in `contact.reject`. Exactly at it: both accepted. First left out: it is cancelled and the second, still ahead, gets a new `scheduled` contact execution, with no new `contact.reject`, and runs | REQ-009, REQ-003 |
| TC-67 | A copy of the default scenario that starts at 11:50 (simulated), so its first daily cycle comes at 12:00, runs at 10x past that cycle, twice from `clean`; then a stand-in schedule moves one contact (new AOS and LOS, same ID) and one carries the ID `C-101-0001` (added 2026-12-22) | Every `contact_id` in every `contact-schedule.update` matches `^c-[0-9a-f]{16}$`, is unique within the run, and is the same in every schedule version that has the contact; both runs give the same IDs. The moved contact is updated in place (same `contact_execution_id`). The schedule with `C-101-0001` is skipped with `event-rejected` and changes nothing | REQ-065, REQ-003 |
| TC-04 | A contact names a contact type that has no template | Contact rejected, alert raised, no task started | REQ-004 |
| TC-05 | A schedule with 1,000 contacts arrives | All contact executions built within 5 s (real) | REQ-008 |
| TC-06 | A template is changed and a procedure retired, while contacts are upcoming and one is active | Within 5 s (real), upcoming contacts are checked again and re-forecast, and activities using the retired procedure are marked invalid. The active contact is unchanged | REQ-007, REQ-101 |
| TC-07 | The schedule, a template, a list and a task result each change in turn | A new forecast within 5 s (real) each time, on `passplan.forecast.v1` only. No predicted value ever appears on a contact, task or activity topic | REQ-055, REQ-056 |
| TC-08 | Mission Planning adds activities A and B, and A is delivered twice | List is A, B, each once, in both DynamicListModes | REQ-005, REQ-102 |
| TC-09 | An operator adds an activity with arguments at the top, reorders the list, then removes one of Mission Planning's | Complete list published after every edit, with actor, time and reason. `activity.remove` reaches Mission Planning. Arguments reach command-control unchanged | REQ-005, REQ-103, REQ-105 |
| TC-10 | A list contains an activity whose procedure doesn't exist | Marked invalid and never started; the others run | REQ-005 |

## 3. Running a contact

| ID | Given and when | Then | Requirements |
|---|---|---|---|
| TC-11 | A Nominal contact with two dynamic activities, no faults | `contact.start` at AOS − 2 min and `contact.stop` at LOS + 2 min. Tasks run in the three phases, in order, one at a time, at their times. Both dynamic activities leave the list with one `activity.complete` each. Grade pass, listing every template activity | REQ-026, REQ-030, REQ-032, REQ-033, REQ-035, REQ-036, REQ-037, REQ-047, REQ-104 |
| TC-12 | `tx-on` runs 20 s longer than expected | The next activity starts late, as soon as `tx-on` completes; grade pass | REQ-033 |
| TC-13 | An activity overruns until `tx-off` can no longer finish before LOS | `tx-off` completes as cancelled ("no longer fits") with no `task.execute`. `archive-telemetry` still runs. Grade fail | REQ-022, REQ-024, REQ-033, REQ-047 |
| TC-14 | The first dynamic activity is too long for the window; the second fits | The second runs; the first stays on the list; grade pass | REQ-022, REQ-035, REQ-047 |
| TC-15 | A constraint is false, then one is true but its telemetry is 11 s old | Neither task starts; the reason names the constraint and the value seen. Template: cancelled. Dynamic: stays on the list | REQ-021, REQ-024 |
| TC-16 | Tasks are still running at LOS, at the end of the dynamic window and at `contact.stop` | Each is sent `task.cancel` at its own bound, and completes as cancelled ("bound reached") | REQ-032, REQ-039 |
| TC-17 | An execution reports pass just after `task.cancel` was sent | Task completes as pass | REQ-032 |
| TC-18 | The daily `spc-load` runs, once failing and once passing (changed 2026-12-22) | After the fail: not uploaded, and the active `schedule_version` is unchanged. After the pass: uploaded (its `schedule_version` and time), and active once telemetry reports it; `GET /v1/spacecraft` and the UI's spacecraft page show the uploaded and the active `schedule_version` as separate values, equal here, and no `load-at-risk` alert is raised | REQ-011 |
| TC-66 | An `spc-load` passes; then `set-telemetry` sets the spacecraft's `schedule_version` back to the older value (added 2026-12-22) | Within 2 s of the first state report with the older value, one `load-at-risk` alert whose refs carry the activity ID, the uploaded `schedule_version` and the reported one; no second alert for later reports. The spacecraft page shows the load uploaded but not active. The contact's grade is unchanged | REQ-011 |
| TC-19 | An `spc-load` is still listed after its day has ended | Never starts in automated, manual or held; shown as expired; not in the forecast | REQ-027 |
| TC-20 | An `spc-load` is listed and no contact is left before its day starts | One alert and one contact request, with SCID, reason and time window | REQ-012, REQ-045 |
| TC-21 | Two contacts of one spacecraft on different antennas, 60 s apart | The first's teardown and the second's setup run at the same time, and neither is delayed | REQ-032 |
| TC-22 | As TC-21, but the first contact's spacecraft task confirms its cancel only after the first contact's `contact.stop` (corrected 2026-12-22) | The second contact's ground tasks run. Its spacecraft tasks don't start, an operator's start is refused, and an alert is raised. Once the confirmation arrives they start late if they still fit | REQ-028 |

## 4. Failures and prompts

| ID | Given and when | Then | Requirements |
|---|---|---|---|
| TC-23 | `health-check` fails at step 3 | `task.complete` carries fail, step 3 and the message; the UI shows it. The next activity starts. Grade fail | REQ-031, REQ-033, REQ-047 |
| TC-24 | A dynamic activity fails | Not started again automatically in this contact; the next one runs; it is tried in the next contact. An operator can start it by hand in this one | REQ-035, REQ-037 |
| TC-25 | command-control goes quiet for 31 s: before `task.begin`, between steps, and after `task.cancel` | One `task.stall` each, with `waiting_for` begin, advance and finish. When it carries on, one `task.recover`. No task fails because of the stall; the one being cancelled completes as cancelled (corrected 2026-12-22) | REQ-031 |
| TC-26 | A procedure prompts and the operator answers retry | The old execution is cancelled. Only after its `task.finish` does a new one start, with a new execution ID. Nothing else starts meanwhile | REQ-042 |
| TC-27 | As TC-26, answered cancel | Task completes as cancelled and the next activity starts | REQ-042 |
| TC-28 | A retry that can't finish in time; then one that runs out of time while the old execution is being cancelled | First: refused with the reason, and the prompt stays open. Second: the task completes as cancelled | REQ-042 |
| TC-29 | A prompt is never answered | No stall. The task is cancelled at its bound | REQ-031, REQ-039, REQ-042 |
| TC-30 | A result arrives for an execution that has been replaced by a retry | Ignored; the current execution isn't affected | REQ-031 |
| TC-31 | The ground link never comes up | Contact times don't move. Spacecraft tasks fail or are cancelled with reasons. Grade fail. Unfinished dynamic activities stay on the list | REQ-036, REQ-047, REQ-704 |
| TC-32 | The link drops 2 minutes before LOS | As TC-31 for the spacecraft tasks after the drop (ground tasks may still pass); earlier passes are kept (corrected 2026-12-22) | REQ-036, REQ-047, REQ-704 |
| TC-63 | A procedure script ignores `task.cancel` and keeps running, and its task is cancelled at its bound; later, command-control is restarted while another execution of the spacecraft runs (not the `ignore-cancel` fault, which breaks this on purpose) (added 2026-12-22) | The cancelled execution's `task.finish` is `cancelled`, within 2 s (real) of the `task.cancel`, and the spacecraft's next task starts. After the restart, the open execution finishes as `fail` ("interrupted by restart") and the spacecraft's next task can start | REQ-064 |

## 5. Operator control

| ID | Given and when | Then | Requirements |
|---|---|---|---|
| TC-33 | An operator holds a contact during a task, then resumes it | The running task finishes; nothing else starts while held; after resume, late activities start if they still fit | REQ-043 |
| TC-34 | During a hold: start a template activity, start a dynamic one, start one that fails a check, cancel a running task, cancel a planned activity | Started, started, refused with the reason, cancelled once confirmed, cancelled without a task | REQ-044 |
| TC-35 | A selection of spacecraft is switched to manual, then back | From the next dynamic activity on, none starts by itself, and an operator can start one. Template activities still run. Lists can still be edited | REQ-038 |
| TC-36 | A spacecraft is paused for a whole contact | `contact.start` and `contact.stop` still fire; no task runs; grade skipped; template activities cancelled ("paused") | REQ-040, REQ-041 |
| TC-37 | A spacecraft is paused during a task and resumed before LOS | The task finishes and is recorded; late activities then start if they fit. Other spacecraft aren't affected | REQ-040, REQ-041 |
| TC-38 | A hazardous activity is approved, denied, and left unanswered | Approval requested at least 15 min before `contact.start`. It runs only if approved | REQ-023, REQ-024 |
| TC-64 | A hazardous dynamic activity is listed through three contacts of its spacecraft. Contact 1: approved, but a constraint is false (`set-telemetry`), so it doesn't run. Contact 2: denied. Contact 3: approved (added 2026-12-22) | One `approval.request` per contact, at its `contact.start` − 15 min, `deadline` its `contact.start`. Contact 1: not run; the grant doesn't carry over. Contact 2: a new request; after the deny the activity stays on the list and is neither selected nor startable by an operator, and no `approval-missing` alert is raised. Contact 3: a new request; after the grant it is selected and runs | REQ-023, REQ-035 |
| TC-65 | A task prompts (`prompt` fault) and the Ops Lead pauses the spacecraft; an operator answers retry. Then, in a second contact, a task prompts with a `stall` fault on its `finish` (20 s simulated), an operator answers retry, and the spacecraft is paused before the old execution's `task.finish` arrives (added 2026-12-22, changed 2026-12-22) | First: 409 `paused`, nothing changes, the prompt stays open and a cancel answer is accepted. Second: when the old execution finishes, the task completes as `cancelled` ("retry refused: … paused"), and no new `task.execute` is published | REQ-040, REQ-042 |
| TC-39 | The Operator role tries to approve and to pause; then the Ops Lead does | Operator refused (403), nothing changes. Ops Lead succeeds | REQ-054 |
| TC-40 | Each kind of operator action is taken once | One `operator-action.record` each, per spacecraft, with actor, time and reason | REQ-063 |

## 6. Operator UI

| ID | Given and when | Then | Requirements |
|---|---|---|---|
| TC-68 | The contact timeline (`/active-beta`) is open over the default scenario at 10x for at least one contact from scheduled to complete, with one task failed (`fail` fault) and one contact held; then it is opened with a window of 2 contacts before and 3 after (added 2026-12-23) | With the default window (1 h either side), every contact passplan-executive lists that ended within the hour before now, every active one, and every upcoming one with AOS within the hour after now is shown, grouped as completed, then active, then the now line, then upcoming, each group in AOS order. A contact keeps its row, under the same contact ID, from scheduled through active to complete. Each row's state, k/N, marks and running step match passplan-executive's contact (and its forecast while upcoming); the failed task's mark is a cross and its result is boxed with the failed step; the held contact shows paused. With the counts set, the 2 contacts that completed last (fewer if fewer have completed), every active contact, and at most 3 upcoming contacts are shown | REQ-066 |
| TC-41 | Three contacts are active, one with a prompt and one with a stall | All three are shown without any selection, with task states, step k of N, prompt, stall and a countdown to LOS. Changes show within 1 s (real) | REQ-051, REQ-053 |
| TC-42 | The operator opens an upcoming contact | Forecast shown, clearly marked as predicted. Dynamic activities look different from template ones. No forecast is loaded before it is opened | REQ-050, REQ-056 |
| TC-43 | Contacts that completed earlier in the run, after they have left the active view (corrected 2026-12-22, see v1-build-log.md) | In the history, newest first, with grade, results and reasons. The 7-day retention is checked by a unit test of the purge rule | REQ-052 |

## 7. Restarts and Redis

| ID | Given and when | Then | Requirements |
|---|---|---|---|
| TC-44 | passplan-executive is killed during a task, a hold and an open prompt, and starts again after 20 s (real) | Everything is as it was. The running task is matched to its execution, not started twice. Contact times that passed meanwhile are applied | REQ-062 |
| TC-45 | passplan-executive is killed after saving a change and before publishing its event | The event is published once it is back; none is lost | REQ-061 |
| TC-46 | Each application in turn is killed and restarted mid-contact, after the stack's topics hold at least 1,000 events | Same state as before. For each partition it consumes from a saved position (consumers that re-read a compacted topic by design log `consumer-replayed` and are exempt), it resumes at or after the end offset before the kill and no later than the end offset after it (corrected 2026-12-22) | REQ-705 |
| TC-47 | Every key of passplan-executive and passplan-ui is deleted while both are stopped (the emulators' keys stay; losing them restarts the scenario, `redis-keys.md`) (corrected 2026-12-22) | Both rebuild. No contact, task, hold, prompt or list is lost | REQ-062, REQ-705 |
| TC-48 | Every event is delivered twice | Same results as once; no task runs twice | REQ-030, REQ-037 |
| TC-59 | After TC-62 (or alone), every key in Redis is listed | Each matches one pattern in `redis-keys.md`, with the right type and expiry. An application is refused another's prefix | REQ-705 |

## 8. Demo, logs and platform

| ID | Given and when | Then | Requirements |
|---|---|---|---|
| TC-49 | One `docker compose up` on a clean laptop | All containers healthy, contacts running. Total use stays within 4 cores and 8 GB. Memory and image size of each container are reported against the targets in `design.md` §10.1 | REQ-701 |
| TC-50 | The clock is set to 1x, 10x and 30x, then paused | Every application agrees on the simulated time to within 50 ms (real). Nothing starts while the clock is paused | REQ-702 |
| TC-51 | The same scenario is run twice from `clean`, 45 simulated minutes each at 30x, compared on contacts that begin at least 2 minutes after both runs are ready (corrected 2026-12-22) | Same contacts, tasks, results and grades | REQ-703 |
| TC-52 | Each fault is injected from a scenario and on demand | Each has the effect described in TC-22 to TC-32 | REQ-704 |
| TC-53 | Kafka, then PostgreSQL, is stopped and started | `/healthz` stays 200. `/readyz` turns 503, then 200 again | REQ-901, REQ-902 |
| TC-54 | SIGTERM during a request | Request completes, `/readyz` turns 503, exit code 0 within the time limit | REQ-903 |
| TC-55 | A few good and bad requests | `/metrics` shows rate, errors and duration for each route | REQ-904 |
| TC-56 | All log lines from TC-62 (or all lines so far, when run alone) are checked | Every line is one JSON object with only the fields in `logging.md`, and the right types. No secret, argument value or event body | REQ-905 |
| TC-57 | **Deferred.** Search Elasticsearch for one contact ID, then for one of its trace IDs | The contact's story in order; and one task followed through passplan-executive and command-control | REQ-706 |
| TC-58 | **Deferred.** Elasticsearch is stopped for 5 min (real) during contacts | Contact results unchanged. The missing log lines arrive afterwards | REQ-706 |
| TC-60 | **Deferred.** The default scenario runs a full day at 30x (48 min real), without faults | Every contact is graded pass. No stall, no `error` log line, no restart, and memory doesn't keep growing | REQ-701, REQ-702, REQ-703 |
| TC-61 | **Deferred.** v2 (BD-100). passplan-executive is deployed to a local kind cluster | Runs as non-root with a read-only file system; probes pass; one API call works | REQ-901, REQ-902, REQ-904 |
| TC-62 | Three contacts without faults, while the clock speed changes between 1x and 30x at random moments, including during tasks, within a few seconds of AOS and LOS, and while a cancel is pending. Run with at least five recorded seeds (corrected 2026-12-22) | Same results and grades as at a steady 10x. No false stall, no task started or cancelled at the wrong simulated time, no `error` log line, no restart | REQ-702, REQ-703, REQ-031 |
