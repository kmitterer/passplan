# ADR 0001: Model passplan in SysML v2 textual notation, validated by the OMG Pilot Implementation

- Status: Accepted
- Date: 2026-12-13

## Context

We want model-based systems engineering (MBSE) artifacts that drive the
implementation and testing of passplan. The model must be:

- the source of truth for requirements, interfaces and behavior;
- reviewable in pull requests and diffable in git;
- authorable by both people and an AI coding assistant;
- checkable in CI with no GUI and no license server.

## Decision

- Write the model in **SysML v2 textual notation** (`.sysml` files) under `model/`.
- Validate it with the **OMG SysML v2 Pilot Implementation** (release `2026-10`,
  kernel `0.64.0`, EPL-2.0). We run it headless in a pinned Docker image
  (`tools/sysml/`) so nobody needs a local Java, conda or Jupyter install.
- Trace the model into code: requirement IDs (`REQ-nnn`) tag the tests that
  verify them; interface definitions drive the OpenAPI contract; state machines
  drive domain logic and transition tests.

## Alternatives considered

- **MagicDraw / Cameo**: the reference commercial tool, but proprietary and it
  stores XMI, which is hard to diff, review or generate.
- **Eclipse Papyrus**: open source, but SysML v1.6 and XMI storage.
- **Capella**: strong for large systems, but it uses the Arcadia method rather
  than SysML and is heavier than one microservice needs.
- **SysON** (graphical SysML v2): good for diagrams. We may add it later as a
  *viewer* over the textual model, not as the source of truth.

## Consequences

- The model is plain text, so it gets the same review, history and CI as the code.
- The Pilot Implementation has no official CLI. Our validator drives its
  interactive shell (`org.omg.sysml.interactive.SysMLInteractive`) over stdin
  and treats any reported error as a failure. If the Pilot changes its output
  format, the wrapper may need updating.
- There are no diagrams by default. Use SysON, or the Pilot's `%viz`
  (PlantUML), when a picture is needed.
- Upgrading the Pilot means changing the version and SHA-256 in
  `tools/sysml/Dockerfile` and re-running validation.
