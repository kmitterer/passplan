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
```

Every test is marked `tc("TC-nn")` and `req("REQ-nnn")`; collection fails if one isn't.
Measured values (clock spread, memory, image sizes, shutdown times) are printed at the end.

Overrides: `PASSPLAN_COMPOSE_FILE`, `PASSPLAN_COMPOSE_ENV_FILE`, `PASSPLAN_COMPOSE_PROJECT`,
`PASSPLAN_HOST`, `PASSPLAN_KAFKA_BOOTSTRAP`.
