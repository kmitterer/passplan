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

**Status:** increment 1, the walking skeleton. All eight applications run with health,
readiness, metrics, JSON logs, graceful shutdown and the shared simulated clock; no domain
behaviour yet.

## Prerequisites

- Docker with Compose v2 (Docker Desktop on Windows), about 3 GB of memory free for the demo.
- [uv](https://docs.astral.sh/uv/) 0.14. `setup` installs Python 3.13 itself.
- `make`, or on Windows `./scripts/dev.ps1 <target>`, which has the same targets.

uv keeps Python, its cache and the tools in `.tools/` of the main checkout, never in the
user profile. Set `PASSPLAN_TOOLS_DIR` to put them elsewhere.

## Quick start

```sh
make setup            # Python 3.13 and every dependency from uv.lock into .venv
make test             # unit and smoke tests, no Docker needed
make up               # build the images, start the demo, wait until all are healthy
curl http://127.0.0.1:8103/v1/clock
make down             # stop it (data volumes are kept; `make clean` deletes them)
```

On Windows: `./scripts/dev.ps1 setup`, `./scripts/dev.ps1 up`, and so on.

## Targets

| Target | What it does |
|---|---|
| `setup` | Install Python 3.13 and the locked dependencies into `.venv` |
| `lint` | `ruff check` and `ruff format --check` |
| `format` | Format and auto-fix with ruff |
| `typecheck` | `mypy` (strict) over the libraries and applications |
| `test` | Unit tests and a smoke test per application (`pytest`) |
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
| `PUT /v1/clock` | sim-clock only: change `speed` (0 < speed ≤ 60) and/or `paused`. Accepts an `Idempotency-Key` header |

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
| `POSTGRES_HOST` / `POSTGRES_PORT` | `127.0.0.1` / `15432` | executive, administrator | PostgreSQL |
| `POSTGRES_DB` / `POSTGRES_USER` | `passplan_executive` or `passplan_administrator` | executive, administrator | Own database and role |
| `POSTGRES_PASSWORD` | none | executive, administrator | Database password (secret) |
| `READINESS_INTERVAL_S` | `2` | all | How often dependencies are checked |
| `SHUTDOWN_DRAIN_S` | `3` | all | After SIGTERM, keep serving this long with `/readyz` 503 |
| `SHUTDOWN_TIMEOUT_S` | `12` | all | Then wait this long for requests in flight |
| `CONTENT_DIR` | `content` | sim-clock | Content directory (mounted read-only at `/content`) |
| `SCENARIO` | `default` | sim-clock | Scenario file `content/scenarios/<name>.yaml` |

Compose reads its secrets from `deploy/compose/.env`, which git ignores. `make up` creates
it from `deploy/compose/.env.example` (placeholders only) when it is missing; change the
values there. Never commit real credentials.

## Layout

```
apps/<application>/   src/<package>/, tests/unit/, pyproject.toml
libs/contracts/       CloudEvents envelope, topics, event types, payloads
libs/simclock/        simulated time and timers
libs/service-kit/     settings, logging, metrics, tracing, probes, shutdown, clients
content/              scenarios (mounted read-only)
deploy/compose/       docker-compose.yml, init scripts, .env.example
model/                SysML v2 model (source of truth)
docs/                 CONOPS, design, ADRs, test cases, logging, Redis keys
tests/tools/          coverage check
tests/acceptance/     acceptance tests (verifier)
Dockerfile            one image recipe for every application (--build-arg APP=<name>)
```

## License

See `LICENSE`.
