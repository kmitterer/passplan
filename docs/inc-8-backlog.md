# Increment 8 working list

Increment 8 follows the v1 delivery (increment 7). It realigns the code with the model and
closes technical debt. This list is for scoping the increment once increment 7 is done; it
is not a commitment. Items are tracked as GitHub issues in the
[`inc-8` milestone](https://github.com/kmitterer/passplan/milestone/1).

The status values are:
- **filed:** it has an issue;
- **to file:** agreed as debt, no issue yet;
- **decision:** needs the owner's decision before it can be scoped.

"Source" names the finding in [the increment 5 MBSE review](reviews/mbse-review-inc-5.md).

## Contacts and schedules

| Item | Source | Status | Issue |
|---|---|---|---|
| Contact IDs are list positions, not identities: use `c-<16 hex>` and state the identity rule in a new requirement | D | filed | [#28](https://github.com/kmitterer/passplan/issues/28) |
| A contact rejected for an overlap is never checked again when the contact it overlapped leaves the schedule | D | filed | [#29](https://github.com/kmitterer/passplan/issues/29) |
| Replacing a cancelled or rejected contact execution deletes the old record: keep history or replace? | D | decision | |

## Code realigned with the model

| Item | Source | Status | Issue |
|---|---|---|---|
| `machines.py` tables lack the pause, hold and manual-mode guards added to `behavior.sysml` (may close in increment 6) | B | filed | [#30](https://github.com/kmitterer/passplan/issues/30) |
| `TaskExecutionStates` transitions missing from the model; adding them changes both apps' tables | E | decision | |

## Interfaces and topics

| Item | Source | Status | Issue |
|---|---|---|---|
| `passplan.activity.v1` has two producers; split `activity.remove` onto its own topic | R | decision | |
| Narrower execution-feed port for mission-planning and passplan-administrator | S (after R) | decision | |
| Event names shared by a request and its notice | T | decision | |

## Behavior gaps

| Item | Source | Status | Issue |
|---|---|---|---|
| Commanding liveness when command-control never confirms a cancel | M | decision | |
| How long an approval for a hazardous dynamic activity lasts, and what a deny does | L | decision | |
| Which source sets the active SPC load (telemetry or the upload task) | Q | decision | |

## Requirements and documentation

| Item | Source | Status | Issue |
|---|---|---|---|
| REQ-705 and ADR 0008 vs the catalog re-read at start-up and telemetry in Redis | N | decision | |
| REQ-901 to REQ-905 cover only passplan-executive; extend to every application | §5 | decision | |
| Missing sequences: UC-03 (SPC load at risk), UC-07 (approvals, after L), UC-11 (missed or short contact), restart reconciliation | §4, §5 | filed | [#31](https://github.com/kmitterer/passplan/issues/31) |
