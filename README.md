# passplan

A drop-in pass orchestrator for an event-driven satellite operations center that flies a
constellation of spacecraft (see `docs/conops.md`). Two applications make up passplan:
**passplan-administrator** (procedures, templates and dynamic lists) and
**passplan-executive** (builds contact executions from the schedule and runs them). For the
demo they run with a web UI and five emulators (sim-clock, mission-planning,
command-control, ground, spacecraft) on Apache Kafka, PostgreSQL and Redis under Docker
Compose.

The system is developed model-first: the SysML v2 model in `model/` is the source of truth,
`docs/design.md` is the architecture, and `docs/test-cases.md` lists the acceptance tests.

**Status:** v1, a proof of concept that runs as a Docker Compose demo on a laptop.
passplan-executive builds each spacecraft's contacts from the schedule and the templates,
runs their activities as tasks within their bounds, grades each contact, forecasts the
upcoming ones and recovers after a restart. Operators watch and act in the web UI: hold,
resume, start, cancel, answer prompts, approve hazardous activities, pause spacecraft and
edit the dynamic lists. Open work is in the
[v1.5 milestone](https://github.com/kmitterer/passplan/milestone/4); Kubernetes manifests
are planned for v2.

## Run the demo

You need Docker with Compose v2 (Docker Desktop on Windows), running, with about 3 GB of
memory free. Nothing else has to be installed.

On Windows, in PowerShell, from the project's folder:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/dev.ps1 up
```

Windows blocks PowerShell scripts by default; `-ExecutionPolicy Bypass` allows this one run
and changes no setting. On Linux or macOS, with `make`:

```sh
make up
```

The first start builds the images, so it takes longer. It returns once every container is
healthy. Then open <http://127.0.0.1:8100/active-beta> for the contact timeline, or
<http://127.0.0.1:8100/> for the active contacts.

- The demo starts at 2027-01-04T00:00Z (simulated) and runs at 10 times real time. Its
  contacts end after three simulated days, about 7 hours.
- **The simulated clock doesn't stop** while the demo is stopped or the computer sleeps:
  contacts missed that way are graded fail, and after 7 hours none are left. To begin
  again, run `clean`, which deletes the demo's data, and then `up`.
- `down` stops the demo and keeps its data.

## Develop

- [uv](https://docs.astral.sh/uv/) 0.14. `setup` installs Python 3.13 itself.
- A git clone. A ZIP download is enough to run the demo.
- `make`, or on Windows `scripts/dev.ps1 <target>` as above, which has the same targets.

uv keeps Python, its cache and the tools in `.tools/` of the main checkout, never in the
user profile. Set `PASSPLAN_TOOLS_DIR` to put them elsewhere.

```sh
make setup            # Python 3.13 and every dependency from uv.lock into .venv
make test             # unit and smoke tests, no Docker needed
make up               # build the images, start the demo, wait until all are healthy
curl http://127.0.0.1:8103/v1/clock
make down             # stop it (data volumes are kept; `make clean` deletes them)
```

## Targets

| Target | What it does |
|---|---|
| `setup` | Install Python 3.13 and the locked dependencies into `.venv` |
| `lint` | `ruff check` and `ruff format --check` |
| `format` | Format and auto-fix with ruff |
| `typecheck` | `mypy` (strict) over the libraries and applications |
| `test` | Unit tests and a smoke test per application (`pytest`) |
| `openapi` | Write `api/<app>.openapi.json` from the code; a test fails when they are stale |
| `diagrams` | Draw the documents generated from the model (`docs/state-machines.md` and others); a test fails when they are stale |
| `coverage-check` | Every `REQ-nnn` in the model has a test case; lists test cases without a test |
| `acceptance` | Acceptance tests in `tests/acceptance` against the running demo |
| `build` | Build the eight application images (`passplan/<app>:dev`) |
| `up` | Create `deploy/compose/.env` from the example if missing, then start and wait |
| `down` / `clean` | Stop the demo / stop it and delete its volumes |
| `logs` / `ps` | Follow the logs / show containers and health |
| `model-validate` | Validate the SysML v2 model (see `CLAUDE.md`) |

## Ports

Every port is bound to `127.0.0.1` only. Inside the Compose network every application
listens on 8080.

| Container | Host port |
|---|---|
| passplan-ui | 8100 |
| passplan-executive | 8101 |
| passplan-administrator | 8102 |
| sim-clock | 8103 |
| mission-planning | 8104 |
| command-control | 8105 |
| ground | 8106 |
| spacecraft | 8107 |
| Kafka (external listener) | 19092 |
| PostgreSQL | 15432 |
| Redis | 16379 |

## Endpoints of every application

| Endpoint | Meaning |
|---|---|
| `GET /healthz` | Liveness: 200 while the process runs; checks no dependency |
| `GET /readyz` | Readiness: 200 when its dependencies are reachable and the clock is known, else 503 problem+json with the checks; 503 at once after SIGTERM |
| `GET /metrics` | Prometheus metrics, including `http_requests_total` and `http_request_duration_seconds` by route template |
| `GET /v1/clock` | The shared simulated time: `sim_time`, `speed`, `paused`, `clock_version` |
| `PUT /v1/clock` | sim-clock only: change `speed` (0 < speed ≤ 30) and/or `paused`. Returns the new anchor, which takes effect in every application at its `wall_anchor`, 250 ms (real) later. Accepts an `Idempotency-Key` header |
| `POST /v1/scenario/faults` | sim-clock only: add a scripted fault `{at, target, fault}` (`target` `command-control`, `ground` or `spacecraft`; `fault` a design.md §6.7 body). 201 with the entry; kept in Redis. Accepts an `Idempotency-Key` header |
| `GET /v1/scenario/faults` | sim-clock only: `{"faults": [{index, source, at, target, fault, state, posted_at}]}`; `state` is `pending`, `posted` or `rejected` (the target answered 4xx) |

Each application's full HTTP contract is in `api/<app>.openapi.json`. passplan-administrator
adds (design.md §2.3):

| Endpoint | Meaning |
|---|---|
| `GET /v1/procedures`, `GET /v1/procedures/{id}`, `GET /v1/procedures/{id}/script` | The published procedures, one, and its script (`X-Procedure-Revision` header) |
| `GET /v1/templates`, `GET /v1/templates/{contact_type}` | The published templates |
| `GET /v1/spacecraft/{scid}/dynamic-list` | A spacecraft's dynamic list (empty, version 0, before its first change) |
| `POST /v1/spacecraft/{scid}/dynamic-list/activities` | Add `{procedure_id, arguments, position, reason}`; 201 with the new `activity_id`. Accepts an `Idempotency-Key` header |
| `POST .../activities/{activity_id}/move` | Move to `{position, reason}` |
| `DELETE .../activities/{activity_id}` | Remove (publishes `activity.remove`) |

The emulators add (design.md §6.3 to §6.6):

| Application | Endpoint | Meaning |
|---|---|---|
| command-control | `GET /v1/executions/{execution_id}` | One task execution: state, step k of N, result, message, prompt while prompting, `log[]` of `{time, text}`; kept 24 h once finished |
| spacecraft | `GET /v1/spacecraft`, `GET /v1/spacecraft/{scid}` | Every vehicle's (one vehicle's) telemetry values now: `{"spacecraft": [{scid, values}]}`, `{scid, values}` |
| spacecraft | `POST /v1/faults` | `set-telemetry` sets `battery_soc`, `storage_used_pct`, `temperature_c` or `safe_mode`; `reject-command`; `clear` |
| ground | `POST /v1/faults` | `no-link`, `drop-early`, `late-aos`, `clear` |
| command-control | `POST /v1/faults` | `fail-step`, `prompt`, `stall`, `overrun`, `ignore-cancel`, `clear` |
| ground | `GET /v1/links` | The links up now: `{"links": [{scid, contact_id, antenna, aos, los}]}` |

The fault bodies are in design.md §6.7.

passplan-executive (design.md §4.8, §4.9):

| Endpoint | Meaning |
|---|---|
| `GET /v1/contacts?view=active\|upcoming\|history&scid=&from=&to=` | `{"contacts": [...]}`: contact executions (upcoming = scheduled, history = complete, newest first; no view: all, rejected and cancelled too); `from`/`to` filter on AOS |
| `GET /v1/contacts/{contact_id}` | One contact execution with `dynamic_window`, `activities`, `tasks` and `refusals` |
| `GET /v1/spacecraft` | `{"spacecraft": [...]}`: modes, commanding, active `schedule_version` |
| `GET /v1/spacecraft/{scid}/forecast` | The predicted activities of its upcoming contacts |
| `POST /v1/contacts/{contact_id}/hold`, `/resume` | Hold or resume a contact |
| `POST /v1/contacts/{contact_id}/activities/{activity_id}/start`, `/cancel` | Start or cancel an activity |
| `POST /v1/prompts/{prompt_id}/respond` | Answer a procedure's prompt: `retry` or `cancel` |
| `POST /v1/approvals/{approval_id}/grant`, `/deny` | Decide on a hazardous activity (`ops-lead` only) |
| `POST /v1/selections/pause`, `/resume` | Pause or resume a selection of spacecraft (`ops-lead` only) |
| `PUT /v1/selections/dynamic-list-mode` | Set a selection of spacecraft to `automated` or `manual` |
| `POST /v1/faults` | Only with `FAULTS_ENABLED=true`: `{kind: "hold-outbox"}` or `{kind: "release-outbox"}`; other kinds 422 |

Edits and operator requests need the headers `X-Demo-User` (any non-empty name) and `X-Demo-Role` (`operator` or
`ops-lead`), else 403. Unknown or retired names give 404.

Errors are RFC 9457 `application/problem+json`. Logs are one ECS JSON object per line on
stdout (`docs/logging.md`).

## Configuration

Applications read only environment variables. The defaults suit running an application on
the host against the Compose stack's host ports.

| Variable | Default | Used by | Meaning |
|---|---|---|---|
| `HTTP_HOST` / `HTTP_PORT` | `0.0.0.0` / `8080` | all | Listen address |
| `SERVICE_VERSION` | package version | all | `service.version` in logs |
| `SERVICE_ENVIRONMENT` | `demo` | all | `service.environment` in logs |
| `LOG_LEVEL` | `info` | all | `error`, `warn`, `info` or `debug` |
| `KAFKA_BOOTSTRAP_SERVERS` | `127.0.0.1:19092` | all | Kafka brokers |
| `REDIS_HOST` / `REDIS_PORT` | `127.0.0.1` / `16379` | all | Redis |
| `REDIS_USERNAME` | the application name | all | Redis ACL user |
| `REDIS_PASSWORD` | none | all | Redis password (secret) |
| `REDIS_PASSWORD_INSPECTOR` | empty (user off) | Compose `redis` | Password of the read-only `inspector` user: `SCAN`, `TYPE`, `PTTL`, `TTL`, `EXISTS` and `DBSIZE` on every key, nothing else (tests: TC-59) |
| `POSTGRES_HOST` / `POSTGRES_PORT` | `127.0.0.1` / `15432` | executive, administrator | PostgreSQL |
| `POSTGRES_DB` / `POSTGRES_USER` | `passplan_executive` or `passplan_administrator` | executive, administrator | Own database and role |
| `POSTGRES_PASSWORD` | none | executive, administrator | Database password (secret) |
| `READINESS_INTERVAL_S` | `2` | all | How often dependencies are checked |
| `SHUTDOWN_DRAIN_S` | `3` | all | After SIGTERM, keep serving this long with `/readyz` 503 |
| `SHUTDOWN_TIMEOUT_S` | `12` | all | Then wait this long for requests in flight |
| `CONTENT_DIR` | `content` | sim-clock, administrator, mission-planning, spacecraft | Content directory (mounted read-only at `/content`) |
| `SCENARIO` | `default` | sim-clock, mission-planning, spacecraft | Scenario file `content/scenarios/<name>.yaml`. In Compose it is `PASSPLAN_SCENARIO` from `deploy/compose/.env` (default `default`); a name starting `zz-test-` is git-ignored, for tests' own scenarios |
| `LOADS_DIR` | `data/loads` | mission-planning (writes), command-control (reads) | Load files `<scid>/<date>.json`; `/data/loads` in Compose. `LOAD_SPC` only reads files inside it |
| `ADMINISTRATOR_URL` | `http://127.0.0.1:8102` | command-control, ui | passplan-administrator: procedure scripts (command-control), dynamic-list edits (ui); `http://passplan-administrator:8080` in Compose |
| `COMMAND_CONTROL_URL` | `http://127.0.0.1:8105` | executive, sim-clock | command-control: to reconcile executions at startup (executive), to post scripted faults (sim-clock); `http://command-control:8080` in Compose |
| `GROUND_URL` | `http://127.0.0.1:8106` | sim-clock | ground, to post scripted faults; `http://ground:8080` in Compose |
| `SPACECRAFT_URL` | `http://127.0.0.1:8107` | sim-clock | spacecraft, to post scripted faults; `http://spacecraft:8080` in Compose |
| `EXECUTIVE_URL` | `http://127.0.0.1:8101` | ui | passplan-executive's API: screens at start-up, history, forecasts, spacecraft modes and operator requests; `http://passplan-executive:8080` in Compose |
| `FAULTS_ENABLED` | unset | executive | `true` adds `POST /v1/faults` (`hold-outbox`, `release-outbox`, TC-45); Compose sets it |

Compose reads its secrets from `deploy/compose/.env`, which git ignores. `make up` creates
it from `deploy/compose/.env.example` (placeholders only) when it is missing; change the
values there. Never commit real credentials.

## The operator UI

Open <http://127.0.0.1:8100/> once `up` reports the stack healthy. The UI is
server-rendered; HTMX reloads a fragment when the server's event stream (`GET /events`)
names it, so changes show within a second without a page reload.

| Page | What it shows |
|---|---|
| `/` | Every active contact: antenna, AOS and LOS (scheduled and ground-reported), a LOS countdown, each task's state, step k of N, result, stalled flag and open prompt; the latest alerts below. Hold, resume, start, cancel and answer prompts here |
| `/active-beta` | The contact timeline for a wall display: completed, active and upcoming contacts in one table, with each contact's activities on a time track. The window is set in hours or contacts; no actions |
| `/upcoming` | Upcoming contacts by AOS, by default the next 24 h; `?scid=`, `?from=`, `?to=` filter |
| `/upcoming/{contact_id}` | One upcoming contact and its forecast, marked "Predicted" (dashed border; dynamic activities italic). Hazardous activities are approved or denied here, from 15 min (simulated) before the contact starts |
| `/spacecraft` | Every spacecraft with its modes; pause, resume or change the DynamicListMode of a selection |
| `/spacecraft/{scid}` | The dynamic list in order, with add, move and remove; PassplanMode, DynamicListMode, and the uploaded and active schedule versions |
| `/history`, `/history/{contact_id}` | Completed contacts newest first with their grade; one contact's task and activity results and reasons |

The header shows the simulated time, speed and pause state, the open prompt and alert counts,
and a demo user picker (`operator` or `ops-lead`) whose choice is sent to passplan-executive
as `X-Demo-User` and `X-Demo-Role`. Only the `ops-lead` role can approve, deny, pause and
resume spacecraft. htmx 2.0.4 and its SSE extension 2.2.2 are vendored in
`apps/passplan-ui/src/passplan_ui/static/` (version and SHA-256 at the top of each file).

## Content and the scenario

Content files are mounted from the repository and read while the demo runs:

- `content/procedures/<procedure_id>/procedure.yaml` and `<procedure_id>.py`, and
  `content/templates/<contact_type>.yaml`. passplan-administrator scans them every 2 s and
  publishes a new version when a file changes, and a retire when it is removed. A file that
  is not valid is logged once (`content-rejected`) and treated as absent. Names are
  lowercase letters, digits and `-`, starting with a letter.
- `content/scenarios/default.yaml`: the clock start, 12 spacecraft (`101` to `112`), two
  ground sites with three antennas each, the planning settings (schedule at `daily_at`,
  antenna turnaround) and the visibilities file. mission-planning publishes every
  spacecraft's schedule at the start, and every day at `daily_at` the schedule to the end of
  the next day, that day's load file in `data/loads/` and its `spc-load` activity.
- The scenario's `faults:` list holds scripted faults, `{at, target, fault}`: sim-clock posts
  each `fault` to the target emulator's `POST /v1/faults` once simulated time reaches `at`,
  once (posted entries are remembered in Redis), retrying with backoff until the target
  answers; a 4xx answer is logged as an error (`fault-rejected`) and not retried. The default
  scenario has none, so the demo runs clean; `POST /v1/scenario/faults` adds entries while it
  runs (design.md §6.8).
- `content/scenarios/default/visibilities.csv` is generated:
  `python tools/scenario/make_visibilities.py > content/scenarios/default/visibilities.csv`
  (fixed seed, so the same file every time; a test checks it).

## The emulators

- **command-control** runs a procedure's script for each `task.execute`
  (`passplan.task.v1`): it fetches the script from passplan-administrator, runs
  `run(ctx, args)` and reports `task.begin`, one `task.advance` per verified step, `task.prompt`
  and `task.finish` on `command-control.task.v1`. Spacecraft commands go out on
  `command-control.uplink.v1` and are verified by the acknowledgement in the telemetry;
  `GEP_CHECK` and `ARCHIVE_TELEMETRY` go to its ground-equipment mock. Every telemetry frame
  becomes a `spacecraft-state.report`. A restart finishes the executions that were running
  as `fail`, `interrupted by restart`.
- **ground** follows the latest contact schedule of each spacecraft: the link is up from
  AOS to LOS, `signal.acquire` and `signal.lose` go on `ground.contact-status.v1`, and
  uplink and downlink pass only while the link is up (otherwise dropped and counted).
- **spacecraft** keeps one vehicle per spacecraft of the scenario (transmitter, battery,
  storage, schedule version, heater, burn), applies the commands of design.md §6.4 on
  simulated time and sends a telemetry frame every 2 s while its transmitter is on.

A procedure script (`content/procedures/<id>/<id>.py`) declares `STEPS` and
`async def run(ctx, args)`. Each `await ctx.send(command, **params)` and
`await ctx.wait_for(condition, timeout_s)` is one step; `ctx.prompt(text)`, `ctx.sleep(s)`
and `ctx.log(text)` are not (design.md §6.3). The scripts run inside command-control
(ADR 0012).

To reach the daily cycle quickly, speed the clock up:
`curl -X PUT -H "Content-Type: application/json" -d '{"speed":30}' http://127.0.0.1:8103/v1/clock`.

## Layout

```
apps/<application>/   src/<package>/, tests/unit/, pyproject.toml
libs/contracts/       CloudEvents envelope, topics, event types, payloads
libs/simclock/        simulated time and timers
libs/service-kit/     settings, logging, metrics, tracing, probes, shutdown, clients
content/              procedures, templates, scenarios (mounted read-only)
api/                  OpenAPI document of every application (generated: `openapi` target)
tools/                visibility generator, OpenAPI export, SysML validator image
deploy/compose/       docker-compose.yml, init scripts, .env.example
model/                SysML v2 model (source of truth)
docs/                 CONOPS, design, ADRs, test cases, logging, Redis keys
tests/tools/          coverage check, generator and OpenAPI staleness tests
tests/acceptance/     acceptance tests (verifier)
Dockerfile            one image recipe for every application (--build-arg APP=<name>)
```

## License

Apache License 2.0, see `LICENSE`.
