# Acceptance tests

The `TC-nn` cases of [docs/test-cases.md](../../docs/test-cases.md), written by the verifier
([docs/ways-of-working.md](../../docs/ways-of-working.md)). A uv project of its own: it
imports nothing from `apps/` or `libs/`, and drives the Compose stack only from outside
(HTTP on the 127.0.0.1 host ports, Kafka on 19092, the `docker compose` CLI).

```sh
cd tests/acceptance
uv sync
uv run pytest            # the stack must be up: make up
uv run pytest -m "not destructive"   # skip the tests that stop or signal containers
uv run pytest -m "not slow"          # the quick run: skip the tests over about 3 min real
ACC_MAX_SPEED=5 uv run pytest        # never run the clock above 5x (default 10x, D-34)
```

**Speeds (D-34).** Tests run the clock at 1x to 10x only (the demo runs at 1x):
`support/config.py` `MAX_TEST_SPEED`, from `ACC_MAX_SPEED` (default 10, never above the
system's 30x, BD-99). `simtime.set_speed` lowers any running speed above it, and the
helpers that run the clock ahead (`simtime.advance_to`, `simtime.run_until`) use it. Tests
still check that `PUT /v1/clock` accepts exactly 30 (paused) and refuses more.

**`slow` (#49):** tests that take more than about 3 min real at 10x: the daily-schedule
checks (about 72 min from a fresh scenario), TC-11's changing-speed runs, TC-09's
arguments test, TC-18, TC-23, TC-31, TC-32, TC-38, TC-46, TC-51, TC-62, TC-64, TC-66, TC-67's two clean runs, and the
approval-while-held, spacecraft command-table and ground downlink-gating checks. The full
verification runs everything.

Every test is marked `req("REQ-nnn")` and either `tc("TC-nn")` or, for a supporting check
of the spec that is not a test case, `spec("design §5.3")`; collection fails if one isn't.
Supporting checks live in `test_spec_*.py` and never count as evidence for a test case.

Tests that are part of a test case but need a later increment are `xfail(strict=True)` with
the increment in the reason: they must fail until then, and passing early fails the run.

Since increment 2 the tests also use the mounted folders, found from the running containers'
bind mounts: they write temporary procedures and templates named `zz-test-*` into
`content/` (atomically, removed in teardown and at the start of the next session) and read
load files from `data/loads/`. Some tests stand in for a producer that doesn't exist yet or
whose inputs they must control (Mission Planning's `activity.add`, passplan-executive's
`activity.complete`); each says so in its docstring (`support/standins.py`).
Measured values (clock spread, memory, image sizes, shutdown times) are printed at the end.

Since increment 3 the tests drive command-control directly with `task.execute` and
`task.cancel`, standing in for passplan-executive (`support/cc.py`), with procedures of their
own (`support/procs.py`, written once per session as `zz-test-cc-*`). Contacts at chosen
times come from stand-in schedule snapshots for SCIDs of the tests' own (`zz-test-*`, never a
scenario spacecraft; each ends with an empty snapshot) or from Mission Planning's real
schedules, which the tests reach by running the clock at 10x (`support/rf.py`). Load files
are written to `data/loads/zz-test-loads-*/`. Values set on a vehicle with
`POST /v1/faults` are put back, and a transmitter turned on is turned off again.

Since increment 4 passplan-executive runs every contact it is given, so the stand-in for it
is gone: the Nominal contact is TC-11, run by passplan-executive. Its tests
(`support/executive.py`) publish stand-in snapshots for SCIDs of their own with templates of
their own (`zz-test-ex-*`, written into `content/templates/` and waited for on Kafka), use
procedures of their own (`zz-test-ex-*`, once per session: a sleep of `sleep_s` then
`GEP_CHECK`, so they pass for any SCID without the RF path), fill dynamic lists through
passplan-administrator's API, and read passplan-executive's events and read routes. A
stand-in contact's type is `zz-test-no-template` unless a test names one, so the contacts of
the ground and command-control checks are rejected (REQ-004) and nothing runs for them.
`support/executive.py` also holds the response shapes assumed for passplan-executive's read
routes, which design.md leaves open. `kafka.Ticker` stands in for a steady producer
(telemetry, TC-15) and `kafka.Echo` delivers events twice (TC-48). The tests run at 10x
unless they say otherwise, and never above `MAX_TEST_SPEED` (D-34).

Since increment 5 the tests also read passplan-ui (port 8100) as a browser would: they fetch
its pages and parse the HTML with the standard library, listen to its SSE stream (`/events`)
and poll a page every 100 ms to time a change from the moment its event reaches the host
(1 s, REQ-053). The element ids, data attributes, routes and SSE event names they rely on,
which design.md §7.1 leaves open, are all in `support/ui.py`. `support/forecast.py` reads
`passplan.forecast.v1` and checks forecasts kept apart from as-run events (REQ-056). New
procedures in `support/executive.py` pause quietly (watchdog), prompt (with or without a
failed step), fail at step 1, or run five steps. TC-43 (corrected) checks contacts completed
earlier in the run; the 7-day retention is a builder unit test. The watchdog test that stops
command-control is `destructive`.

Since increment 6 the tests also act as operators and inject faults. `support/operator.py`
holds passplan-executive's operator requests (design.md §2.3, §4.9: hold, resume, start,
cancel, respond, grant, deny, pause, resume, dynamic-list mode), the 409 reason codes, and
the request bodies and record fields the spec leaves open (its `ASSUMED`); the fixture
`selections` puts paused or manual spacecraft back. `support/faults.py` posts the emulator
faults of design.md §6.7 (`POST /v1/faults` on command-control, ground and spacecraft); the
fixture `fault_injector` clears them in teardown. `support/prompting.py` is the prompt
scenario of TC-26, TC-27 and TC-30; `support/passes.py` and `support/linkfaults.py` pick
and judge real `nominal` contacts (TC-18, TC-23, TC-31, TC-32), as TC-11 does. New
procedures in `support/executive.py` step every 10 s until cancelled, take 5 s to unwind a
cancel, are hazardous (one also constrained, TC-64), or ignore a cancel and keep running
(`ignorer`, TC-63: the cancel guarantee of REQ-064, not the `ignore-cancel` fault).

Since increment 7 the tests harden the stack (design.md §6.8). `support/hardening.py` holds
the routes, fields and log codes for it, and what the spec leaves open (its `ASSUMED`):
sim-clock's scenario faults (`POST`/`GET /v1/scenario/faults`; the fixture
`scenario_faults` waits until none of a test's entries is pending, then clears the
emulators), the `consumer-resumed` offsets (`consumer-replayed` is exempt), Kafka end
offsets, listing every Redis key as the read-only `inspector` user (its password read from
the compose .env file and passed on stdin; an older .env needs `REDIS_PASSWORD_INSPECTOR`
from .env.example), redis-keys.md read as patterns, the compared
`(contact_id, activity_id, procedure_id, result, grade)` tuples, peak memory, clean
restarts of the stack, and seeded speed plans. TC-44, TC-46 and TC-47 kill, stop or restart
applications and TC-51 removes the stack's volumes twice (`destructive`; TC-51 is also
`slow`, about 14 to 18 minutes). TC-62 runs five seeds of speed changes (1x to 10x) against
a steady 10x run (14 to 17 minutes, `slow`); the TC-56 and TC-59 checks that read what TC-62 left behind are in the
same file, after it. A new procedure steps every 10 s until cancelled and takes 5 s to
unwind (`tickc`).

Increment 8 adds TC-65 (a retry while paused: 409 `paused`, and a retry accepted before a
pause completes cancelled; the second part uses the `stall` fault of phase `finish`, not
`ignore-cancel`, see the file), TC-66 (an uploaded load that isn't active: one
`load-at-risk`; `slow`), the changed TC-02 (a contact that comes back gets a new execution),
TC-03 (a rejected contact is accepted when the overlap goes) and TC-18 (uploaded and active
`schedule_version` shown apart), the guards of #30 (`test_spec_activity_guards.py`) and the
failure endings of #35 seen from passplan-executive (`test_spec_execution_endings.py`; three
new procedures `early`, `over`, `boom`). Settled names in their `ASSUMED`: 409 `paused`
(support/operator.py), `uploaded_load` on `GET /v1/spacecraft`, `data-load-state` and
`data-uploaded-schedule-version` on the spacecraft's element (support/ui.py), and
`set-telemetry` of `schedule_version` (support/rf.py).

TC-68 (`test_tc68_contact_timeline.py`, REQ-066) reads the contact timeline `/active-beta`
(design.md §7.1; its names are in `support/ui.py`) over the running default scenario, which
must already run at 10x (the test doesn't change the clock): a real `nominal` contact with
`health-check` failed at step 3 (`fail-step`) and another held for 90 s and resumed, compared
about once a second with passplan-executive's contacts and forecasts; then the window of 2
contacts before and 3 after. The cross and the box are found in the CSS by a heuristic.

Contact IDs (#28, BD-106): Mission Planning's IDs are checked in the form
`support/planning.py` selects, `PASSPLAN_CONTACT_IDS=identity` (`c-<16 hex>`, the default)
or `numbered` (the old `C-<scid>-<nnnn>`, if #28 is cut); stand-ins always use a random
`c-<16 hex>`, which both contracts accept. TC-67 (`test_tc67_contact_ids.py`, the only file
that needs #28) runs its own git-ignored copy of the default scenario (`zz-test-tc67-<hex>`,
started with `PASSPLAN_SCENARIO`) from 11:50 twice from clean
(`destructive`, `slow`) and checks a moved contact and an old-form ID on a stand-in.

Overrides: `PASSPLAN_COMPOSE_FILE`, `PASSPLAN_COMPOSE_ENV_FILE`, `PASSPLAN_COMPOSE_PROJECT`,
`PASSPLAN_HOST`, `PASSPLAN_KAFKA_BOOTSTRAP`, `PASSPLAN_CONTENT_DIR`, `PASSPLAN_LOADS_DIR`.
