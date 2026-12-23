# Increment 8 working list

Increment 8 follows the v1 delivery (increment 7). It realigns the code with the model and
closes technical debt. This list is for scoping the increment once increment 7 is done; it
is not a commitment. Items are tracked as GitHub issues in the
[`inc-8` milestone](https://github.com/kmitterer/passplan/milestone/1).

Some of the review's findings are needed earlier, in increment 6 (operator actions). They are
in the [`inc-6` milestone](https://github.com/kmitterer/passplan/milestone/2) and listed at the
end, so nothing falls between the two.

"Source" names the finding in [the increment 5 MBSE review](reviews/mbse-review-inc-5.md).
"Decision" is the entry in [behavior-decisions.md](behavior-decisions.md). All the review's
decisions were made on 2026-12-22.

## Contacts and schedules

| Item | Source | Decision | Issue |
|---|---|---|---|
| Contact IDs are list positions, not identities: use `c-<16 hex>` and state the identity rule in a new requirement | D | BD-106 | [#28](https://github.com/kmitterer/passplan/issues/28) |
| A contact rejected for an overlap is never checked again when the contact it overlapped leaves the schedule. Also write the replace rule for a contact that comes back into the model | D | BD-105 | [#29](https://github.com/kmitterer/passplan/issues/29) |

## Code realigned with the model

| Item | Source | Decision | Issue |
|---|---|---|---|
| `machines.py` tables lack the pause, hold and manual-mode guards added to `behavior.sysml` (may close in increment 6) | B | | [#30](https://github.com/kmitterer/passplan/issues/30) |
| `TaskExecutionStates` lacks command-control's other paths: prompt without a failed step, early end, exception, restart | E | BD-104 | [#35](https://github.com/kmitterer/passplan/issues/35) |

## Behavior

| Item | Source | Decision | Issue |
|---|---|---|---|
| SPC load: separate uploaded (task passed) from active (telemetry) | Q | BD-107 | [#36](https://github.com/kmitterer/passplan/issues/36) |

## Requirements and documentation

| Item | Source | Decision | Issue |
|---|---|---|---|
| REQ-705 and ADR 0008 exceptions; request/notice event names; REQ-901 to REQ-905 apply to every application | N, T, §5 | BD-108, BD-109, BD-110 | [#37](https://github.com/kmitterer/passplan/issues/37) |
| Missing sequences: UC-03 (SPC load at risk), UC-11 (missed or short contact), restart reconciliation (over `ExecutionQueryApi`). UC-07 was drawn in increment 6 (`ApproveHazardousActivity`) | §4, §5 | | [#31](https://github.com/kmitterer/passplan/issues/31) |

## Needed earlier: increment 6

| Item | Source | Decision | Issue |
|---|---|---|---|
| Approvals for hazardous dynamic activities are per contact. Specified 2026-12-22 (model, REQ-023, design §4.5, TC-64, D-26, D-27); code in increment 6 | L | BD-101 | [#32](https://github.com/kmitterer/passplan/issues/32) |
| command-control's cancel guarantee as a requirement; a manual release of commanding is a v2 risk. Specified 2026-12-22 (REQ-064, TC-63, design §6.3 and §8, D-28); the code already meets it | M | BD-102 | [#33](https://github.com/kmitterer/passplan/issues/33) |
| Move `activity.remove` to `passplan-administrator.activity.v1` and narrow the outcome port (increment 8 at the latest). Specified 2026-12-22 (structure.sysml `ActivityOutcomeFeed`, event catalog E-20, D-29); code in increment 6 | R, S | BD-103 | [#34](https://github.com/kmitterer/passplan/issues/34) |
