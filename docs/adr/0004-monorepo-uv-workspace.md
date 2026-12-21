# ADR 0004: One repository with a uv workspace for all demo applications

- Status: Accepted
- Date: 2026-12-13

## Context

The demo has eight Python applications plus shared code (event contracts,
simulated time, service plumbing). They are developed together and deployed
together with Docker Compose. passplan itself must stay loosely coupled to the
other applications.

## Decision

- Keep every application in this repository under `apps/`, and the shared code under `libs/`.
- Manage them as one **uv workspace** with a single lockfile.
- Shared libraries hold only **contracts and plumbing** (`contracts`, `simclock`,
  `service-kit`), never another application's domain logic. The passplan
  applications import nothing from any emulator.

## Alternatives considered

- **One repository per application**: closer to production ownership, but
  slower to change contracts during a prototype, and the demo needs everything
  in step.
- **Copy-paste shared code**: no coupling through a library, but contracts drift.

## Consequences

- A contract change, its producers and its consumers land in one commit and are tested together.
- One lockfile gives every app the same dependency versions. Each image installs only its own app and the libs it uses.
- The rule that apps never import each other is enforced by a lint check (import boundaries) in CI.
- Moving passplan to its own repository later means publishing `contracts` as a package.
