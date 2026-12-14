# passplan

A drop-in pass orchestrator for an event-driven satellite operations center that flies a constellation of n spacecraft (see `docs/conops.md`). It runs as a microservice on Kubernetes, and locally with emulators under Docker Compose. It is developed model-first. The SysML v2 model
in `model/` is the source of truth. Code, API contracts and tests are derived
from it. Status: CONOPS, model and toolchain only, no service code yet.

Stack (ADRs 0002, 0003): every app is Python + FastAPI, containerized; events use a CloudEvents envelope on Apache Kafka (single KRaft node in the demo).

## Commands

On Windows without `make`, run `./scripts/dev.ps1 <target>`. It has the same targets.

- `make model-validate`: build the validator image (first run only) and check every `model/**/*.sysml`. Run it after any model change. Problems are printed as `file:line:col: ERROR: message`. Exit codes: 1 = model errors, 2 = no model files, 3 = the Pilot crashed.
- `make model-validate-verbose`: same check, but prints the Pilot's full output (element tree, warnings).
- `make help`: list targets.

Docker must be running. No local Java or Jupyter is needed.

## Layout

- `model/`: SysML v2 textual model. Each file is one top-level package.
  - `structure.sysml` (`PassPlanStructure`): parts, ports, operational context
  - `requirements.sysml` (`PassPlanRequirements`): requirements with short names `<'REQ-nnn'>`
  - `verification.sysml` (`PassPlanVerification`): verification cases that `verify` requirements
- `tools/sysml/`: validator image (OMG Pilot Implementation 2026-10 / kernel 0.64.0, pinned by SHA-256) and `validate.sh`.
- `docs/conops.md`: Concept of Operations. Scenarios `OS-nn` and capabilities `CAP-nn` are the root of traceability: use cases trace to OS IDs, requirements to CAP IDs.
- `docs/adr/`: architecture decision records (`NNNN-title.md`). ADR 0001 explains the MBSE choice.

## Conventions

- **Model first.** Change the model before the code. A requirement, interface or behavior change starts as a `.sysml` edit that passes `model-validate`.
- **Requirement IDs.** Short names are `REQ-nnn` and never reused. `REQ-9xx` is reserved for platform (Kubernetes readiness) requirements. Every requirement needs a verification case, and the test implementing it is tagged with the same ID (e.g. test name or marker `REQ-902`).
- **Traceability.** Ports and interface defs map to the OpenAPI contract in `api/`. State machines map to domain logic plus one test per transition.
- **Model style.** Put a `doc` comment on every def and requirement. Use `private import` between packages. Use `def` for kinds and usages for concrete instances.
- **Validator files** (`*.sh`, `*.sysml`, `Dockerfile`, `Makefile`) use LF line endings, enforced by `.gitattributes`.
- **Upgrading the Pilot.** Bump the tag, version and SHA-256 together in `tools/sysml/Dockerfile` (the digest is on the GitHub release asset), the image tag in the `Makefile` and `scripts/dev.ps1`, and the version noted here. Then re-validate.
- Never commit secrets. Record significant decisions as ADRs.
