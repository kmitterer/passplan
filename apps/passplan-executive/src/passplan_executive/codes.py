"""The reason codes of a refused operator request (design.md §4.9, docs/logging.md §3.3).

A 409 problem's ``type`` ends with the code and its ``detail`` starts with it
(``"<code>: <text>"``); refusals in logs carry it as ``event.reason``.
"""

from __future__ import annotations

# The pre-start checks (design.md §4.4), in an operator's start and a prompt's retry.
ANOTHER_CONTACT_COMMANDING = "another-contact-commanding"
EXPIRED_LOAD = "expired-load"
APPROVAL_MISSING = "approval-missing"
APPROVAL_DENIED = "approval-denied"
DOES_NOT_FIT = "does-not-fit"
OUTSIDE_SCOPE = "outside-scope"
OUTSIDE_WINDOW = "outside-window"
CONSTRAINT_FALSE = "constraint-false"
ACTIVITY_INVALID = "activity-invalid"

# The state of what the request names.
HELD = "held"
NOT_HELD = "not-held"
NOT_ACTIVE = "not-active"
PAUSED = "paused"
TASK_RUNNING = "task-running"
CANCEL_PENDING = "cancel-pending"
NOT_RUNNING = "not-running"
NOT_STARTABLE = "not-startable"
PROMPT_CLOSED = "prompt-closed"
APPROVAL_CLOSED = "approval-closed"

ALL = (
    ANOTHER_CONTACT_COMMANDING,
    EXPIRED_LOAD,
    APPROVAL_MISSING,
    APPROVAL_DENIED,
    DOES_NOT_FIT,
    OUTSIDE_SCOPE,
    OUTSIDE_WINDOW,
    CONSTRAINT_FALSE,
    ACTIVITY_INVALID,
    HELD,
    NOT_HELD,
    NOT_ACTIVE,
    PAUSED,
    TASK_RUNNING,
    CANCEL_PENDING,
    NOT_RUNNING,
    NOT_STARTABLE,
    PROMPT_CLOSED,
    APPROVAL_CLOSED,
)
