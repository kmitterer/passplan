# v1 build log

Decisions the lead made, and test cases it corrected, while building increments 4 to 7
without the owner (2026-12-22). The owner reviews them in the morning. Newest last.

## Owner's instructions (2026-12-22)

- Demo scope: nominal contacts for several spacecraft in the browser at 10x to 30x, with a
  failed task and a prompt.
- Kubernetes and kind are v2 (BD-100); TC-61 is deferred.
- The lead decides open design questions, keeping them simple; and corrects a test case that
  looks wrong, recording it here.
- Merge each increment into `development`; never into `main`.

## Decisions

| # | Increment | Decision | Where |
|---|---|---|---|
| D-1 | 4 | passplan-executive's tables (§4.6) and the scope of increment 4 (§4.8) | design.md |
| D-2 | 4 | A demo-only fault hook (`hold-outbox`) on passplan-executive makes TC-45 deterministic | design.md §4.8 |
| D-3 | 5 | Forecasts, prompt publication and the watchdog move from increment 6 to 5, because TC-41 and TC-42 need them; TC-07 moves with forecasts | design.md §4.8, §13 |
| D-4 | 5 | UI screens, live-update mechanism (SSE event per fragment), demo users, 7-day history retention, HTML-level tests (§7.1) | design.md §7.1 |
| D-5 | all | One verification case per active test case in `model/verification.sysml`, so every requirement traces to a test | model |

## Test case corrections

None yet.
