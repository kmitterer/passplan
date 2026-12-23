"""The contact timeline, "Active (beta)" (REQ-066, BD-112).

One table of the contacts around now: the completed ones, then the active ones, then a line
that marks now, then the upcoming ones, each group in AOS order. A contact keeps its row from
scheduled to complete. The window is set either side in hours or in contacts; every active
contact is shown whatever the window.

Where the data comes from:

- the contacts in the window: passplan-executive's ``GET /v1/contacts`` (one call);
- an active contact: the UI's cache, kept current from the events (step progress comes from
  command-control); passplan-executive if it isn't cached;
- a completed contact: the cache (a finished contact stays 1 h), else passplan-executive,
  whose answer is then cached;
- the activities of an upcoming contact, and those still to come in an active one: the
  spacecraft's forecast, cached for 5 min and replaced as forecasts arrive (BD-112 amends
  BD-75 for this view).

:func:`build_rows` is pure: the page and the tests give it what was read.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from contracts import parse_time
from service_kit import actions

from passplan_ui.executive import Executive, ExecutiveError
from passplan_ui.failures import failure
from passplan_ui.store import UiStore

log = logging.getLogger(__name__)

Unit = Literal["h", "n"]
DEFAULT_BEFORE = 1
DEFAULT_AFTER = 1
MAX_HOURS = 24
MAX_CONTACTS = 50
LONGEST_CONTACT = timedelta(hours=2)
"""Read contacts whose AOS is this much before the window: they may still end inside it."""
COUNT_SPAN = timedelta(hours=12)
"""With the window set in contacts, how far either side contacts are looked for."""
PAST = ("complete", "cancelled")
UPCOMING = ("scheduled", "rejected")
RUN = ("running", "pass", "fail")


@dataclass(frozen=True)
class Window:
    """How far the timeline reaches either side of now."""

    before: int = DEFAULT_BEFORE
    before_unit: Unit = "h"
    after: int = DEFAULT_AFTER
    after_unit: Unit = "h"

    @classmethod
    def of(cls, query: Mapping[str, str]) -> Window:
        """From the page's query; a value that isn't valid falls back to the default."""

        def number(name: str, default: int, unit: Unit) -> int:
            try:
                value = int(query.get(name, ""))
            except ValueError:
                return default
            top = MAX_HOURS if unit == "h" else MAX_CONTACTS
            return value if 0 <= value <= top else default

        def unit(name: str) -> Unit:
            return "n" if query.get(name) == "n" else "h"

        before_unit, after_unit = unit("before_unit"), unit("after_unit")
        return cls(
            before=number("before", DEFAULT_BEFORE, before_unit),
            before_unit=before_unit,
            after=number("after", DEFAULT_AFTER, after_unit),
            after_unit=after_unit,
        )

    def query_span(self, now: datetime) -> tuple[datetime, datetime]:
        """The AOS range to ask passplan-executive for."""
        if self.before_unit == "h":
            low = now - timedelta(hours=self.before) - LONGEST_CONTACT
        else:
            low = now - COUNT_SPAN
        high = now + (timedelta(hours=self.after) if self.after_unit == "h" else COUNT_SPAN)
        return low, high


def _ended(contact: Mapping[str, Any]) -> datetime:
    return parse_time(contact.get("cancelled_at") or contact["stop_at"])


def _order(contact: Mapping[str, Any]) -> tuple[str, str, str]:
    return (contact["aos"], contact["scid"], contact["contact_id"])


# ---------------------------------------------------------------------------- reads


@dataclass
class Reads:
    """What :func:`build_rows` needs, as read from passplan-executive and the cache."""

    items: list[dict[str, Any]]
    details: dict[str, dict[str, Any]]
    forecasts: dict[str, dict[str, Any]]
    paused: set[str]


def select(items: list[dict[str, Any]], window: Window, now: datetime) -> list[dict[str, Any]]:
    """The contacts the window shows: the completed ones that ended within ``before``,
    every active one, then the upcoming ones with AOS within ``after``; each group in AOS
    order."""
    past = sorted(
        (c for c in items if c["state"] in PAST and _ended(c) <= now),
        key=_ended,
    )
    if window.before_unit == "h":
        past = [c for c in past if _ended(c) >= now - timedelta(hours=window.before)]
    else:
        past = past[len(past) - window.before :] if window.before else []
    active = [c for c in items if c["state"] == "active"]
    upcoming = sorted((c for c in items if c["state"] in UPCOMING), key=_order)
    if window.after_unit == "h":
        until = now + timedelta(hours=window.after)
        upcoming = [c for c in upcoming if parse_time(c["aos"]) < until]
    else:
        upcoming = upcoming[: window.after]
    return sorted(past, key=_order) + sorted(active, key=_order) + upcoming


async def read(
    store: UiStore,
    executive: Executive,
    window: Window,
    now: datetime,
    user: Mapping[str, str],
) -> Reads:
    """Read what the timeline shows. A contact or forecast that can't be read is left out
    of ``details`` or ``forecasts``: its row shows without activities."""
    low, high = window.query_span(now)
    items = await executive.contacts(from_=low, to=high, user=user)
    items = [c for c in items if low <= parse_time(c["aos"]) < high]
    shown = select(items, window, now)

    async def detail(item: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        contact_id = item["contact_id"]
        cached = await store.contact(contact_id)
        if cached is not None and cached.get("state") == item["state"] and "activities" in cached:
            return contact_id, cached
        try:
            found = await executive.contact(contact_id, user=user)
        except ExecutiveError as exc:
            _not_read("contact", exc)
            return contact_id, None
        if found.get("state") in PAST:
            await store.put_contact(found)
        return contact_id, found

    async def forecast(scid: str) -> tuple[str, dict[str, Any] | None]:
        cached = await store.forecast(scid)
        if cached is not None:
            return scid, cached
        try:
            found = await executive.forecast(scid, user=user)
        except ExecutiveError as exc:
            _not_read("forecast", exc)
            return scid, None
        await store.put_forecast(scid, found, only_cached=False)
        return scid, found

    needs_detail = [c for c in shown if c["state"] not in UPCOMING]
    scids = sorted({c["scid"] for c in shown if c["state"] in (*UPCOMING, "active")})
    details = await asyncio.gather(*(detail(c) for c in needs_detail))
    forecasts = await asyncio.gather(*(forecast(scid) for scid in scids))
    paused = {
        s["scid"]
        for s in await store.statuses()
        if s.get("paused") or s.get("passplan_mode") == "paused"
    }
    return Reads(
        items=shown,
        details={k: v for k, v in details if v is not None},
        forecasts={k: v for k, v in forecasts if v is not None},
        paused=paused,
    )


def _not_read(what: str, exc: Exception) -> None:
    log.warning(
        "Timeline: %s not read; its row shows without activities",
        what,
        extra={"event.action": actions.VIEW_NOT_LOADED, **failure(exc, view="timeline")},
    )


# ---------------------------------------------------------------------------- rows


def build_rows(reads: Reads, now: datetime) -> dict[str, Any]:
    """The rows of the table and where the now line goes (``now_index``: the number of rows
    above it, the completed and active ones)."""
    rows = [_row(item, reads, now) for item in reads.items]
    above = sum(1 for r in rows if r["group"] != "upcoming")
    return {
        "rows": rows,
        "now": now,
        "now_index": above,
        "counts": {
            group: sum(1 for r in rows if r["group"] == group)
            for group in ("past", "active", "upcoming")
        },
        "failed": sum(1 for r in rows if r["result"] == "fail"),
    }


def _row(item: dict[str, Any], reads: Reads, now: datetime) -> dict[str, Any]:
    detail = reads.details.get(item["contact_id"])
    contact = {**item, **(detail or {})}
    state: str = contact["state"]
    group = "past" if state in PAST else "active" if state == "active" else "upcoming"
    planned = _planned(contact, reads.forecasts.get(contact["scid"]))
    marks = _marks(contact, planned, detail is not None or group == "upcoming")
    start, stop = parse_time(contact["start_at"]), parse_time(contact["stop_at"])
    for mark in marks:
        mark["pos"] = _pos(mark["at"], start, stop)
    running = next((m for m in marks if m["state"] == "running"), None)
    following = next((m for m in marks if m["state"] == "forecast"), None)
    paused = group == "active" and (bool(contact.get("held")) or contact["scid"] in reads.paused)
    label = {"past": "complete", "upcoming": state}.get(group, "paused" if paused else "active")
    result = _result(contact) if group == "past" else None
    return {
        **contact,
        "group": group,
        "label": label,
        "marks": marks,
        "known": detail is not None or (group == "upcoming" and bool(marks)),
        "ran": sum(1 for m in marks if m["state"] in RUN or m.get("cut")),
        "total": len(marks),
        "running": running,
        "next": following,
        "result": result,
        "reason": _reason(contact, marks, result),
        "track": {
            "start": start,
            "stop": stop,
            "aos": _pos(parse_time(contact["aos"]), start, stop),
            "los": _pos(parse_time(contact["los"]), start, stop),
            "now": _pos(now, start, stop) if group == "active" else None,
        },
    }


def _planned(contact: dict[str, Any], forecast: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The contact's activities in the forecast: projected start, procedure, kind."""
    if forecast is None:
        return []
    mine = next(
        (c for c in forecast.get("contacts", []) if c.get("contact_id") == contact["contact_id"]),
        None,
    )
    return list((mine or {}).get("activities") or [])


def _marks(
    contact: dict[str, Any], planned: list[dict[str, Any]], known: bool
) -> list[dict[str, Any]]:
    """One mark per activity, in the order of its time on the track."""
    if not known:
        return []
    projected = {a["activity_id"]: a for a in planned}
    marks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for activity in contact.get("activities") or []:
        activity_id = activity["activity_id"]
        seen.add(activity_id)
        tasks = [t for t in contact.get("tasks") or [] if t["activity_id"] == activity_id]
        task = max(tasks, key=lambda t: t.get("started_at") or "", default=None)
        plan = projected.get(activity_id, {})
        at = _time(
            (task or {}).get("started_at")
            or plan.get("projected_start")
            or activity.get("earliest_start")
        )
        mark: dict[str, Any] = {
            "activity_id": activity_id,
            "procedure": activity["procedure_id"],
            "kind": activity.get("kind", "template"),
            "at": at,
        }
        if task is None:
            ended = activity.get("state") == "complete"
            mark["state"] = "notrun" if ended else "forecast"
        elif task["state"] != "complete":
            mark |= {"state": "running", "step": task.get("step"), "steps": task.get("step_count")}
        else:
            result = task.get("result") or "pass"
            mark |= {
                "state": "notrun" if result == "cancelled" else result,
                "cut": result == "cancelled",
                "step": task.get("failed_step") or task.get("step"),
                "steps": task.get("step_count"),
            }
        marks.append(mark)
    if contact["state"] not in PAST:
        for plan in planned:
            if plan["activity_id"] in seen:
                continue
            marks.append(
                {
                    "activity_id": plan["activity_id"],
                    "procedure": plan["procedure_id"],
                    "kind": plan.get("kind", "template"),
                    "at": _time(plan.get("projected_start")),
                    "state": "forecast",
                }
            )
    start = parse_time(contact["start_at"])
    marks.sort(key=lambda m: m["at"] or start)
    return marks


def _result(contact: dict[str, Any]) -> str:
    if contact["state"] == "cancelled":
        return "cancelled"
    return str(contact.get("result") or "pass")


def _reason(contact: dict[str, Any], marks: list[dict[str, Any]], result: str | None) -> str:
    """Why a contact didn't pass (or was rejected): the failed step where one failed."""
    if result == "fail":
        failed = next((m for m in marks if m["state"] == "fail"), None)
        if failed is not None and failed.get("step") and failed.get("steps"):
            return f"{failed['procedure']} failed at step {failed['step']}/{failed['steps']}"
        if failed is not None:
            return f"{failed['procedure']} failed"
    if result in ("fail", "cancelled", "skipped") or contact["state"] == "rejected":
        return str(contact.get("reason") or "")
    return ""


def _time(value: object) -> datetime | None:
    if not value:
        return None
    return value if isinstance(value, datetime) else parse_time(str(value))


def _pos(at: datetime | None, start: datetime, stop: datetime) -> float:
    """Where a time falls on the track, in percent of the contact window."""
    span = (stop - start).total_seconds()
    if at is None or span <= 0:
        return 0.0
    return round(min(100.0, max(0.0, (at - start).total_seconds() / span * 100)), 2)
