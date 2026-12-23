"""TC-31 and TC-32: a real `nominal` contact with a ground link fault (design.md §6.7
`no-link`, `drop-early`), and what passplan-executive must make of it (REQ-036, REQ-047,
REQ-704).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from support import executive as ex
from support import kafka, names, passes, rf

HEATER = {"state": "on"}


def signals(tap: kafka.Tap, c: rf.Contact) -> list[kafka.Record]:
    recs = tap.records(
        lambda r: (
            r.topic == names.CONTACT_STATUS_TOPIC
            and r.key == c.scid
            and r.type in (names.SIGNAL_ACQUIRE, names.SIGNAL_LOSE)
            and r.data.get("contact_id") == c.contact_id
        )
    )
    return sorted(recs, key=lambda r: (r.partition, r.offset))


def tasks(seen: ex.Seen, ce_id: str) -> list[dict[str, Any]]:
    """Every task of the contact execution: its execute, completes and scope."""
    out = []
    for exe in seen.executes(ce_id):
        tid = str(exe.data.get("task_id"))
        out.append(
            {
                "activity_id": str(exe.data.get("activity_id")),
                "kind": exe.data.get("kind"),
                "execute": exe,
                "completes": seen.completes_of(tid),
                "scope": passes.scope_of(str(exe.data.get("procedure_id"))),
            }
        )
    return out


def unhappy_problems(task: dict[str, Any], what: str) -> list[str]:
    """A spacecraft task after the link was lost: fail or cancelled, with a reason."""
    done = task["completes"]
    if len(done) != 1:
        return [f"{what}: {len(done)} task.complete"]
    d = done[0].data
    p = []
    if d.get("result") not in ("fail", "cancelled"):
        p.append(f"{what}: completed {d.get('result')!r}, expected fail or cancelled")
    if not isinstance(d.get("reason"), str) or not d.get("reason"):
        p.append(f"{what}: {d.get('result')} without a reason")
    return p


def started_after(task: dict[str, Any], t: datetime) -> bool:
    return ex.at(task["execute"]) >= t
