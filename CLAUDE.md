# passplan

A drop-in pass orchestrator for an event-driven satellite operations center that flies a constellation of n spacecraft (see `docs/conops.md`). It has two applications: `passplan-administrator` (administers templates, procedures and dynamic lists) and `passplan-executive` (runtime execution); "passplan" alone means the system, and "the passplan" the schedule (BD-55). It runs as microservices on Kubernetes, and locally with emulators under Docker Compose. It is developed model-first. The SysML v2 model
in `model/` is the source of truth. Code, API contracts and tests are derived
from it. Status: CONOPS, model, architecture (`docs/design.md`) and increment 1 (walking skeleton): the uv workspace, `libs/` (contracts, simclock, service-kit), eight applications with the standard endpoints and the shared clock, and the Compose demo; increment 2 (reference data and planning input): passplan-administrator's content catalog and dynamic lists, mission-planning's scenario, schedules and daily `spc-load`, demo content, and OpenAPI documents in `api/`; increment 3 (emulated execution): command-control runs procedure scripts in process (ADR 0012), spacecraft and ground emulate telemetry, commands and RF links, clock changes take effect 250 ms after they are made, and the maximum speed is 30x (BD-99); increment 4 (passplan-executive core): it builds and runs contacts from the schedule and templates, runs dynamic activities, grades contacts, keeps its state in PostgreSQL with a transactional outbox, and recovers after a restart; increment 5 (UI and forecasts): passplan-ui shows active contacts, upcoming contacts with forecasts, history and spacecraft pages, updated live over SSE; passplan-executive forecasts upcoming contacts and runs the task watchdog and prompts; CPU limits are per-container caps (total use is what REQ-701 limits); increment 6 (operator actions): hold, resume, start, cancel, prompt responses and retry, manual mode and pause, approvals per contact for hazardous activities, contact requests, the remaining alerts and the emulators' on-demand faults (`POST /v1/faults`), with command-control's cancel guarantee (REQ-064). increment 7 (scripted scenario faults and hardening): sim-clock posts a scenario's faults to the emulators at their times, Redis has a read-only `inspector` user, rejected commands and events are logged, passplan-ui keeps up with a large fleet, and acceptance tests run at 1x to 10x (D-34). increment 8 (model alignment and robustness): contact IDs derived from the visibility (`c-<16 hex>`, REQ-065), a contact rejected for an overlap is accepted again when the overlap goes, uploaded and active SPC loads are shown apart with `load-at-risk`, the pause, hold and manual-mode guards and command-control's other execution endings, and the model and docs aligned (three more key sequences, an abstract `Application`). The remaining open work is planned for v1.5 (GitHub milestone `v1.5`). Kubernetes manifests and kind are deferred to v2 (BD-100). Decisions made during the v1 build are in `docs/v1-build-log.md`.

Stack (ADRs 0002 to 0012): every app is Python 3.13 + FastAPI, containerized, in one uv workspace; events use a CloudEvents envelope on Apache Kafka (single KRaft node in the demo); passplan-executive stores state in PostgreSQL with a transactional outbox; all components use the shared simulated clock (never `datetime.now()` for sim time); contracts are Pydantic models in `libs/contracts`; Redis holds restart state; the UI is server-rendered HTML with HTMX; content files are mounted from the repository; procedure scripts run inside command-control. Elasticsearch and Kibana are deferred, but logs already use their format.

## Commands

On Windows without `make`, run `./scripts/dev.ps1 <target>`. It has the same targets.

- `make model-validate`: build the validator image (first run only) and check every `model/**/*.sysml`. Run it after any model change. Problems are printed as `file:line:col: ERROR: message`. Exit codes: 1 = model errors, 2 = no model files, 3 = the Pilot crashed.
- `make model-validate-verbose`: same check, but prints the Pilot's full output (element tree, warnings).
- `make setup`: install Python 3.13 and the locked dependencies into `.venv` with uv (state in the main checkout's `.tools/`, or `PASSPLAN_TOOLS_DIR`).
- `make lint`, `make typecheck`, `make test`: ruff, strict mypy, pytest (unit and per-app smoke tests; no Docker needed).
- `make diagrams`: write `docs/state-machines.md`, `docs/structure.md`, `docs/activities.md`, `docs/use-cases.md`, `docs/components.md` and `docs/deployment.md` from the model. Run it after any change to a state machine, `demoSystem`, an activity, a use case, a component or the deployment; a unit test fails while they are stale, and another while `deployment.sysml` and the Compose file disagree.
- `make coverage-check`: every `REQ-nnn` of the model must appear in a TC row of `docs/test-cases.md`; lists TCs without a `@pytest.mark.tc` test.
- `make up` / `make down` / `make clean`: start the Compose demo and wait until all containers are healthy (creates `deploy/compose/.env` from `.env.example` if missing) / stop it / stop it and delete its volumes. `make logs`, `make ps`, `make build`.
- `make acceptance`: run `tests/acceptance` (the verifier's) against the running demo.
- `make help`: list targets.

Docker must be running. No local Java or Jupyter is needed. Host ports (127.0.0.1 only): apps 8100 to 8107, Kafka 19092, PostgreSQL 15432, Redis 16379 (see `README.md`).

## Layout

- `model/`: SysML v2 textual model. Each file is one top-level package.
  - `structure.sysml` (`PassPlanStructure`): applications, items exchanged, port defs (interfaces), `demoSystem` and `k8sContext`
  - `usecases.sysml` (`PassPlanUseCases`): use cases `<'UC-nn'>`, each traced to CONOPS `OS-nn`
  - `behavior.sysml` (`PassPlanBehavior`): events (items that specialize the structure items carrying them), state machines (contact execution, template activity, dynamic activity, task, task execution, SpacecraftCommanding, PassplanMode, DynamicListMode) and key sequences (`occurrence def` with `message`s between applications). Source for the event catalog
  - `requirements.sysml` (`PassPlanRequirements`): requirements `<'REQ-nnn'>`, each traced to CONOPS `CAP-nn`
  - `activities.sysml` (`PassPlanActivities`): activities (`action def`) for the decision flows inside passplan-executive: applying a scheduled contact, the overlap check, the pre-start checks and grading. Written in the style its package doc describes, so they can be drawn
  - `components.sysml` (`PassPlanComponents`): passplan-executive's components in the ports and adapters layers, which ports each adapter carries, and which component calls which
  - `deployment.sysml` (`PassPlanDeployment`): the Compose deployment: containers, images, host ports, storage, what each container uses and mounts, and which application runs in each. Limits stay in the Compose file
  - `traceability.sysml` (`PassPlanTraceability`): `ConopsTrace` metadata, used as `@ConopsTrace { refs = "CAP-04"; }`
  - `verification.sysml` (`PassPlanVerification`): verification cases that `verify` requirements
- `tools/sysml/`: validator image (OMG Pilot Implementation 2026-10 / kernel 0.64.0, pinned by SHA-256) and `validate.sh`.
- `docs/conops.md`: Concept of Operations. Scenarios `OS-nn` and capabilities `CAP-nn` are the root of traceability: use cases trace to OS IDs, requirements to CAP IDs.
- `docs/sequences.md`: the nineteen key sequences of `behavior.sysml` drawn in Mermaid; NominalContact has three views (automation, operator, combined). Update it when a sequence in the model changes.
- `docs/state-machines.md`, `docs/structure.md`, `docs/activities.md`, `docs/use-cases.md`, `docs/components.md` and `docs/deployment.md`: the state machines, `demoSystem`'s connections, the activities, the use cases, passplan-executive's components and the Compose deployment drawn in Mermaid. Generated by `tools/diagrams/model_diagrams.py` (`make diagrams`); never edit them by hand.
- `docs/design.md`: architecture and design (topics, APIs, simulated time, passplan-executive internals, emulators, failure modes, build order).
- `docs/test-cases.md`: acceptance test cases `TC-nn`, each traced to requirements. Changing one needs the owner's approval.
- `docs/ways-of-working.md`: builder and verifier roles, the loop, branches and issues. Increments merge into `development`; `main` needs the owner's explicit approval.
- `docs/redis-keys.md`: Redis key catalog. `docs/logging.md`: log fields and the logging stack.
- `docs/adr/`: architecture decision records (`NNNN-title.md`).

## Conventions

- **Model first.** Change the model before the code. A requirement, interface or behavior change starts as a `.sysml` edit that passes `model-validate`.
- **Requirement IDs.** Short names are `REQ-nnn` and never reused. `REQ-0xx` passplan-executive functional, `REQ-1xx` passplan-administrator functional, `REQ-7xx` demo environment, `REQ-9xx` platform (Kubernetes readiness). Every requirement needs a verification case, and the test implementing it is tagged with the same ID (e.g. test name or marker `REQ-902`).
- **Traceability.** Ports and interface defs map to the OpenAPI contract in `api/`. State machines map to domain logic plus one test per transition.
- **Model style.** Put a `doc` comment on every def and requirement. Avoid SysML keywords as feature names (`state`, `action`, `view`, …). Use `private import` between packages. Use `def` for kinds and usages for concrete instances.
- **Validator files** (`*.sh`, `*.sysml`, `Dockerfile`, `Makefile`) use LF line endings, enforced by `.gitattributes`.
- **Upgrading the Pilot.** Bump the tag, version and SHA-256 together in `tools/sysml/Dockerfile` (the digest is on the GitHub release asset), the image tag in the `Makefile` and `scripts/dev.ps1`, and the version noted here. Then re-validate.
- Never commit secrets. Record significant decisions as ADRs.
