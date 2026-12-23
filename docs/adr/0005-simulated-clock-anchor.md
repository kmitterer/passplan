# ADR 0005: Simulated time by broadcasting a clock anchor

- Status: Accepted
- Date: 2026-12-13

## Context

The demo runs faster than real time (at most 30x since BD-99; it was 60x under BD-94) and can be paused.
Every component (pass timing, AOS/LOS, SPC timed actions, battery models, UI
countdowns) must agree on the simulated time.

## Decision

sim-clock publishes a **clock anchor** (`sim_epoch`, `wall_anchor`, `speed`,
`paused`) to a compacted Kafka topic, and serves it over HTTP. Each service
computes `sim_now` locally from the anchor with the shared `simclock` library,
which also provides timers in simulated time. A new anchor (speed change, pause
or resume) re-arms all timers.

## Alternatives considered

- **Tick events** (e.g. one per simulated second): simple, but adds a lot of
  traffic at high speed, its accuracy depends on delivery latency, and every
  consumer must process every tick.
- **Shared library with a fixed speed and no broker**: no runtime speed changes
  or pause.
- **libfaketime / OS clock manipulation**: affects whole containers in ways that
  are hard to control, including Kafka and PostgreSQL.

## Consequences

- No per-tick traffic, and accuracy is limited only by host clock skew, which is negligible on one laptop.
- Code must never call `datetime.now()` directly for simulated time. A lint rule bans it outside `simclock`.
- The domain logic takes `now` as a parameter, which also makes it deterministic in tests.
- Very high speeds shrink the wall time available for each step. 30x is the tested maximum (BD-99).
