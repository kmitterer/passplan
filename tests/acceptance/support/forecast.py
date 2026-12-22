"""passplan-executive's forecasts (REQ-055, REQ-056; design.md §4.8; event-catalog.md §2.4).

`passplan.forecast.update.v1` on `passplan.forecast.v1` (compacted, key SCID): scid,
computed_at, schedule_version, list_version, contacts[contact_id, activities[activity_id,
kind (template or dynamic), projected_start, projected_end, or why it won't fit; hazardous,
approval]]. Each event is the spacecraft's whole forecast.

Assumed where the catalog leaves it open (reported to the lead):
- why an activity won't fit is in `reason`, and then `projected_start`/`projected_end` are
  left out (design.md §2.4: optional fields are left out);
- `computed_at` is simulated time (design.md §2.4: times are simulated unless the field
  name starts with `wall_`);
- `GET /v1/spacecraft/{scid}/forecast` returns the same object as the latest event's `data`.
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any

import httpx

from support import config, kafka, names, simtime

WITHIN_S = 5.0  # REQ-055, TC-07: recomputed within 5 s (real)
WONT_FIT = "reason"  # [assumed]
KINDS = {"template", "dynamic"}
# Field names that would mean a prediction (REQ-056): none may appear on a topic that
# carries as-run contact, task or activity events.
PREDICTED_KEYS = {
    "projected_start",
    "projected_end",
    "predicted",
    "forecast",
    "forecasts",
    "projection",
    "computed_at",
}
AS_RUN_TOPICS = (names.CONTACT_TOPIC, names.TASK_TOPIC, names.ACTIVITY_TOPIC)


def get(scid: str) -> httpx.Response:
    with httpx.Client(base_url=config.base_url(names.EXECUTIVE), timeout=5.0) as c:
        return c.get(f"/v1/spacecraft/{scid}/forecast")


def of(tap: kafka.Tap, scid: str) -> list[kafka.Record]:
    """The forecasts of one spacecraft a tap has seen, in the order they were published."""
    recs = tap.records(
        lambda r: r.topic == names.FORECAST_TOPIC and r.key == scid and not r.tombstone
    )
    return sorted(recs, key=lambda r: (r.partition, r.offset))


def first_after(
    tap: kafka.Tap, scid: str, after_mono: float, ok: Any = None, timeout_s: float = WITHIN_S
) -> kafka.Record | None:
    """The first forecast of `scid` that arrived at or after `after_mono` (host time) and that
    `ok(record)` accepts, waiting until `after_mono + timeout_s` at most (+ 1 s for the test's
    own consumer)."""
    found = tap.wait_for(
        lambda r: (
            r.topic == names.FORECAST_TOPIC
            and r.key == scid
            and not r.tombstone
            and r.received_mono >= after_mono
            and (ok is None or ok(r))
        ),
        max(after_mono + timeout_s + 1.0 - time.monotonic(), 0.0),
    )
    return found[0] if found else None


def contact(data: dict[str, Any], contact_id: str) -> dict[str, Any] | None:
    for c in data.get("contacts") or []:
        if isinstance(c, dict) and c.get("contact_id") == contact_id:
            return c
    return None


def activity(c: dict[str, Any] | None, activity_id: str) -> dict[str, Any] | None:
    if c is None:
        return None
    for a in c.get("activities") or []:
        if isinstance(a, dict) and a.get("activity_id") == activity_id:
            return a
    return None


def start(a: dict[str, Any] | None) -> datetime | None:
    return _time(a, "projected_start")


def end(a: dict[str, Any] | None) -> datetime | None:
    return _time(a, "projected_end")


def _time(a: dict[str, Any] | None, key: str) -> datetime | None:
    if a is None or not a.get(key):
        return None
    try:
        return simtime.parse(str(a[key]))
    except ValueError:
        return None


def payload_problems(rec: kafka.Record, scid: str) -> list[str]:
    """The envelope (design.md §2.1) and the payload's fields (event-catalog.md §2.4)."""
    p = kafka.envelope_problems(
        rec, type_=names.FORECAST_UPDATE, source=names.EXECUTIVE, key=scid, subject=scid
    )
    d = rec.data
    where = rec.describe()
    if d.get("scid") != scid:
        p.append(f"{where}: scid {d.get('scid')!r}")
    try:
        simtime.parse(str(d.get("computed_at")))
    except ValueError:
        p.append(f"{where}: computed_at {d.get('computed_at')!r} is not a time")
    if not isinstance(d.get("schedule_version"), int):
        p.append(f"{where}: schedule_version {d.get('schedule_version')!r} is not an integer")
    if "list_version" in d and not isinstance(d.get("list_version"), int):
        p.append(f"{where}: list_version {d.get('list_version')!r} is not an integer")
    contacts = d.get("contacts")
    if not isinstance(contacts, list):
        return [*p, f"{where}: contacts is not a list"]
    for c in contacts:
        if not isinstance(c, dict) or not c.get("contact_id"):
            p.append(f"{where}: a contact without contact_id: {c!r}")
            continue
        for a in c.get("activities") or []:
            p += _activity_problems(a, f"{where} {c['contact_id']}")
    return p


def _activity_problems(a: Any, where: str) -> list[str]:
    if not isinstance(a, dict) or not a.get("activity_id"):
        return [f"{where}: an activity without activity_id: {a!r}"]
    w = f"{where}/{a['activity_id']}"
    p: list[str] = []
    if a.get("kind") not in KINDS:
        p.append(f"{w}: kind {a.get('kind')!r}")
    s, e = start(a), end(a)
    if (s is None or e is None) and not a.get(WONT_FIT):
        p.append(f"{w}: neither projected_start and projected_end nor {WONT_FIT}")
    if s is not None and e is not None and e < s:
        p.append(f"{w}: projected_end before projected_start")
    if "hazardous" in a and not isinstance(a["hazardous"], bool):
        p.append(f"{w}: hazardous {a['hazardous']!r} is not a boolean")
    return p


def predicted_keys(obj: Any, path: str = "data") -> list[str]:
    """Paths of fields in `obj` whose name means a prediction."""
    out: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() in PREDICTED_KEYS:
                out.append(f"{path}.{k}")
            out += predicted_keys(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out += predicted_keys(v, f"{path}[{i}]")
    return out


def separation_problems(tap: kafka.Tap) -> list[str]:
    """REQ-056, TC-07: forecasts only on `passplan.forecast.v1`, nothing else there, and no
    predicted value on a topic of as-run contact, task or activity events."""
    p: list[str] = []
    for r in tap.records():
        if r.tombstone:
            continue
        if r.topic == names.FORECAST_TOPIC:
            if r.type != names.FORECAST_UPDATE:
                p.append(f"{r.describe()}: not a forecast on the forecast topic")
            continue
        if r.type is not None and "forecast" in r.type:
            p.append(f"{r.describe()}: a forecast event outside {names.FORECAST_TOPIC}")
        if r.topic in AS_RUN_TOPICS:
            p += [f"{r.describe()}: predicted value {k}" for k in predicted_keys(r.data)]
    return p
