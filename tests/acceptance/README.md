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
uv run pytest -m "not slow"          # skip the checks that wait for simulated 12:00
```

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

Overrides: `PASSPLAN_COMPOSE_FILE`, `PASSPLAN_COMPOSE_ENV_FILE`, `PASSPLAN_COMPOSE_PROJECT`,
`PASSPLAN_HOST`, `PASSPLAN_KAFKA_BOOTSTRAP`, `PASSPLAN_CONTENT_DIR`, `PASSPLAN_LOADS_DIR`.
