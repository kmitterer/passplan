"""Stand-in producers. A test that uses one says so in its docstring.

- `mp_add`: `mission-planning.activity.add.v1` as Mission Planning publishes it (design.md
  §6.1, event-catalog.md §2.1): on `mission-planning.activity.v1`, key SCID, source
  `mission-planning`, data {scid, activity_id, procedure_id, arguments}; the envelope's
  `time` is when it was added (the current simulated time).
- `executive_complete`: `passplan.activity.complete.v1` as passplan-executive will publish it
  from increment 4 (event-catalog.md §2.1): on `passplan.activity.v1`, key SCID, source
  `passplan-executive`, data {scid, activity_id, procedure_id, contact_id, task_id}.

IDs the tests issue start with `zz-test-`, so they never collide with Mission Planning's
(`spc-load-…`, `act-…`, design.md §6.1).
"""

from __future__ import annotations

import uuid
from typing import Any

from support import kafka, names, planning, simtime


def mp_add(
    scid: str,
    activity_id: str,
    procedure_id: str,
    arguments: dict[str, Any] | None = None,
    *,
    event: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Publish an activity.add; pass `event` to deliver exactly that event again."""
    if event is None:
        event = kafka.cloudevent(
            names.MP_ACTIVITY_ADD,
            names.MISSION_PLANNING,
            {
                "scid": scid,
                "activity_id": activity_id,
                "procedure_id": procedure_id,
                "arguments": arguments or {},
            },
            simtime.now_text(),
            subject=scid,
        )
    kafka.publish(names.MP_ACTIVITY_TOPIC, scid, event)
    return event


def executive_complete(scid: str, activity_id: str, procedure_id: str) -> dict[str, Any]:
    event = kafka.cloudevent(
        names.ACTIVITY_COMPLETE,
        names.EXECUTIVE,
        {
            "scid": scid,
            "activity_id": activity_id,
            "procedure_id": procedure_id,
            "contact_id": planning.new_contact_id(),
            "task_id": str(uuid.uuid4()),
        },
        simtime.now_text(),
        subject=scid,
    )
    kafka.publish(names.ACTIVITY_TOPIC, scid, event)
    return event
