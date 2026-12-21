# ADR 0011: passplan-ui renders HTML on the server, with HTMX

- Status: Accepted
- Date: 2026-12-21

## Context

The UI is browser based, for display and control, and should be very simple. The owner left
the choice of stack open. Changes must show within 1 s (REQ-051).

## Decision

FastAPI with Jinja2 templates, **HTMX** for updates and buttons, and server-sent events to
push changes. One plain CSS file and a few lines of JavaScript for the countdowns. HTMX is
kept in the repository, so the page needs no internet access.

Screens in v1: active contacts (with prompts, approvals and alerts), upcoming contacts,
one spacecraft's dynamic list, and history.

## Alternatives considered

- **React or similar**: better for rich interaction, but adds Node, a build step and a
  second language.

## Consequences

- passplan-ui uses the same image and tools as the other applications.
- Rich interaction, such as a draggable timeline, would need a new decision.
