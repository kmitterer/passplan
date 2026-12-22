# ADR 0012: Procedure scripts run inside command-control's process

- Status: Accepted
- Date: 2026-12-21

## Context

Contacts run inside the command-control emulator, which executes the Python procedures
(BD-97). The owner asked for a demo that can be mocked to a large degree. A script must be
started, followed step by step, and cancelled within a couple of seconds, on a laptop with
little memory. The scripts come from `content/` in the reviewed repository (ADR 0010); nobody
can upload one while the demo runs.

## Decision

command-control loads each script from passplan-administrator's API, compiles it as a module
and runs its `async def run(ctx, args)` as an asyncio task in its own process. A cancel
cancels that task. The script reaches the outside only through `ctx` by convention; nothing
enforces it.

## Alternatives

- **A subprocess per execution:** isolation, and a hard kill on cancel, but about 30 MB and
  a start-up delay per execution, and a protocol between the processes.
- **RestrictedPython or a similar sandbox:** restricts the language without making it safe,
  and adds a dependency.
- **A container or Kubernetes Job per execution:** the production shape, far too heavy for
  the demo.

## Consequences

- Small and fast; cancelling is immediate.
- **A script is trusted code.** It has command-control's access (its Redis user and Kafka).
  Acceptable because content comes only from the repository.
- A script that blocks the event loop (a busy loop, `time.sleep`) stalls every execution.
  The demo scripts only await `ctx`.
- Production must isolate executions (a worker process or pod per execution, with its own
  limits) and check that content is signed or reviewed before it runs.
