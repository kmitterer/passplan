"""passplan-ui: the store, the updater, the SSE hub and the screens with the element ids,
``data-`` attributes and SSE names settled with the verifier (design.md §7.1)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from typing import Any

import pytest
from contracts import CloudEvent, events, format_time
from fastapi import FastAPI
from fastapi.testclient import TestClient
from passplan_ui.executive import ExecutiveError, NotFoundError
from passplan_ui.hub import Hub
from passplan_ui.main import SERVICE, create_app
from passplan_ui.store import UiStore
from passplan_ui.timeline import Reads, Window, build_rows, select
from passplan_ui.updater import CLOCK_SETTLE_S, READS_AT_ONCE, Updater
from passplan_ui.upstream import UpstreamError, problem_error
from redis.exceptions import ConnectionError as RedisConnectionError
from service_kit.fakes import FakeRedis
from service_kit.testing import offline_settings
from simclock import Anchor, ManualWallClock, SimClock

T0 = datetime(2030, 1, 1, tzinfo=UTC)


def at(seconds: float) -> str:
    return format_time(T0 + timedelta(seconds=seconds))


def task(task_id: str, activity_id: str, **extra: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "task_id": task_id,
        "activity_id": activity_id,
        "kind": "template",
        "procedure_id": f"proc-{activity_id}",
        "state": "running",
        "execution_id": f"{task_id}-x1",
        "executions": 1,
        "step": 0,
        "bound": at(600),
        "stalled": False,
    }
    values.update(extra)
    return values


def contact(
    contact_id: str, scid: str = "SC-1", state: str = "active", **extra: Any
) -> dict[str, Any]:
    values: dict[str, Any] = {
        "scid": scid,
        "contact_id": contact_id,
        "contact_execution_id": f"ce-{contact_id}",
        "contact_type": "nominal",
        "antenna": "ANT-1",
        "aos": at(100),
        "los": at(700),
        "start_at": at(40),
        "stop_at": at(760),
        "state": state,
        "held": False,
        "activities": [],
        "tasks": [],
    }
    values.update(extra)
    return values


def status(scid: str) -> dict[str, Any]:
    return {
        "scid": scid,
        "passplan_mode": "automated",
        "dynamic_list_mode": "automated",
        "paused": False,
        "schedule_version": 3,
        "commanding": "idle",
    }


class FakeExecutive:
    """passplan-executive's API, from dictionaries; records the calls."""

    def __init__(self) -> None:
        self.details: dict[str, dict[str, Any]] = {}
        self.fleet: list[dict[str, Any]] = []
        self.forecasts: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, Any]] = []

    def add(self, detail: dict[str, Any]) -> None:
        self.details[detail["contact_id"]] = detail

    async def contacts(
        self,
        *,
        view: str | None = None,
        scid: str | None = None,
        from_: datetime | None = None,
        to: datetime | None = None,
        user: Mapping[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        self.calls.append(("contacts", (view, scid, dict(user or {}))))
        states = {"active": ("active",), "upcoming": ("scheduled",), "history": ("complete",)}
        found = [
            {k: v for k, v in d.items() if k not in ("tasks", "activities")}
            for d in self.details.values()
            if (view is None or d["state"] in states[view]) and (scid is None or d["scid"] == scid)
        ]
        found.sort(key=lambda d: d["aos"], reverse=view == "history")
        return found

    async def contact(
        self, contact_id: str, *, user: Mapping[str, str] | None = None
    ) -> dict[str, Any]:
        self.calls.append(("contact", contact_id))
        if contact_id not in self.details:
            raise NotFoundError(f"no contact {contact_id}")
        return self.details[contact_id]

    async def spacecraft(self) -> list[dict[str, Any]]:
        self.calls.append(("spacecraft", None))
        return self.fleet

    async def forecast(self, scid: str, *, user: Mapping[str, str] | None = None) -> dict[str, Any]:
        self.calls.append(("forecast", scid))
        if scid not in self.forecasts:
            raise NotFoundError(f"no spacecraft {scid}")
        return self.forecasts[scid]


# ---------------------------------------------------------------------------- fixtures


def event(type_: str, data: dict[str, Any], seconds: float = 0) -> CloudEvent:
    return CloudEvent(source="test", type=type_, time=T0 + timedelta(seconds=seconds), data=data)


def clock(seconds: float = 0, speed: float = 1.0, paused: bool = False) -> SimClock:
    wall = ManualWallClock(datetime(2026, 1, 1, tzinfo=UTC))
    sim = SimClock(wall)
    sim.set_anchor(
        Anchor(
            sim_epoch=T0 + timedelta(seconds=seconds),
            wall_anchor=wall.now(),
            speed=speed,
            paused=paused,
            clock_version=1,
        )
    )
    return sim


class Rig:
    def __init__(self) -> None:
        self.redis = FakeRedis()
        self.store = UiStore(self.redis)
        self.executive = FakeExecutive()
        self.hub = Hub()
        self.clock = clock()
        self.updater = Updater(self.store, self.executive, self.hub, self.clock)
        self.updater.statuses_every_s = 0.0
        self.sent: list[str] = []
        self.hub.send = self._send  # type: ignore[method-assign]

    def _send(self, *names: str) -> None:
        self.sent.extend(names)


@pytest.fixture
def rig() -> Rig:
    return Rig()


# ---------------------------------------------------------------------------- the store


async def test_an_active_contact_is_stored_with_its_tasks_and_prompts(rig: Rig) -> None:
    detail = contact(
        "c-00000000000000c1",
        tasks=[
            task("T1", "a1", state="complete", result="pass"),
            task("T2", "a2", prompt={"prompt_id": "P1", "text": "Go?", "failed_step": 2}),
        ],
    )
    assert await rig.store.put_contact(detail) == (False, True)
    stored = await rig.store.contact("c-00000000000000c1")
    assert stored is not None
    assert [t["task_id"] for t in stored["tasks"]] == ["T1", "T2"]
    assert stored["tasks"][1]["prompt"]["text"] == "Go?"
    assert await rig.store.prompt_count() == 1
    assert await rig.store.contact_of_task("T2") == "c-00000000000000c1"
    assert [c["contact_id"] for c in await rig.store.active()] == ["c-00000000000000c1"]

    detail["state"] = "complete"
    detail["tasks"] = [task("T1", "a1", state="complete"), task("T2", "a2", state="complete")]
    assert await rig.store.put_contact(detail) == (True, False)
    assert await rig.store.active() == []
    assert await rig.store.prompt_count() == 0


async def test_progress_moves_the_step_and_a_reread_does_not_go_back(rig: Rig) -> None:
    await rig.store.put_contact(
        contact("c-00000000000000c1", tasks=[task("T1", "a1", state="starting")])
    )
    assert await rig.store.progress("SC-1", "T1-x1", None, 4) == "c-00000000000000c1"
    assert await rig.store.progress("SC-1", "T1-x1", 2, 4) == "c-00000000000000c1"
    assert await rig.store.progress("SC-1", "other", 1, 4) is None
    # passplan-executive hasn't seen the advance yet
    await rig.store.put_contact(
        contact("c-00000000000000c1", tasks=[task("T1", "a1", state="starting", step=0)])
    )
    stored = await rig.store.contact("c-00000000000000c1")
    assert stored is not None
    assert (stored["tasks"][0]["state"], stored["tasks"][0]["step"]) == ("running", 2)
    assert stored["tasks"][0]["step_count"] == 4


async def test_upcoming_contacts_are_listed_by_aos_within_the_range(rig: Rig) -> None:
    items = [
        contact("c-00000000000000c2", state="scheduled", aos=at(2000), los=at(2600)),
        contact("c-00000000000000c1", state="scheduled", aos=at(1000), los=at(1600)),
        contact("c-00000000000000c0", state="complete"),
    ]
    await rig.store.put_upcoming("SC-1", items)
    await rig.store.put_upcoming(
        "SC-2", [contact("c-00000000000000c3", "SC-2", "rejected", aos=at(1500))]
    )
    everything = await rig.store.upcoming(None, None, None)
    assert [c["contact_id"] for c in everything] == [
        "c-00000000000000c1",
        "c-00000000000000c3",
        "c-00000000000000c2",
    ]
    window = await rig.store.upcoming("SC-1", T0 + timedelta(seconds=1500), None)
    assert [c["contact_id"] for c in window] == ["c-00000000000000c2"]
    assert await rig.store.scids() == {"SC-1", "SC-2"}


async def test_a_rejected_contact_expires_once_it_leaves_the_upcoming_list(rig: Rig) -> None:
    """TC-59: no passplan-ui contact key is kept for ever."""
    rejected = contact("C3", state="rejected", aos=at(1500))
    await rig.store.put_upcoming("SC-1", [rejected, contact("C4", state="scheduled")])
    assert "passplan-ui:contact:C3" not in rig.redis.ttls
    await rig.store.put_upcoming("SC-1", [contact("C4", state="scheduled")])
    assert rig.redis.ttls["passplan-ui:contact:C3"] == 3600
    assert "passplan-ui:contact:C4" not in rig.redis.ttls


async def test_a_forecast_is_replaced_only_once_cached(rig: Rig) -> None:
    """TC-42: a forecast is loaded when a contact is opened, not before."""
    assert not await rig.store.put_forecast("SC-1", {"v": 1}, only_cached=True)
    assert await rig.store.forecast("SC-1") is None
    assert await rig.store.put_forecast("SC-1", {"v": 1}, only_cached=False)
    assert await rig.store.put_forecast("SC-1", {"v": 2}, only_cached=True)
    assert await rig.store.forecast("SC-1") == {"v": 2}


async def test_alerts_are_kept_newest_first(rig: Rig) -> None:
    for n in range(3):
        await rig.store.add_alert({"alert_id": f"A{n}"})
    assert [a["alert_id"] for a in await rig.store.alerts()] == ["A2", "A1", "A0"]


# ---------------------------------------------------------------------------- the updater


async def test_load_fills_the_store_from_the_executive(rig: Rig) -> None:
    rig.executive.fleet = [status("SC-1")]
    rig.executive.add(contact("c-00000000000000c1", tasks=[task("T1", "a1")]))
    rig.executive.add(contact("c-00000000000000c2", state="scheduled", aos=at(5000), los=at(5600)))
    await rig.updater.load()
    assert await rig.updater.check()
    assert [c["contact_id"] for c in await rig.store.active()] == ["c-00000000000000c1"]
    assert [c["contact_id"] for c in await rig.store.upcoming("SC-1", None, None)] == [
        "c-00000000000000c2"
    ]
    assert (await rig.store.status("SC-1") or {})["schedule_version"] == 3
    assert "contacts-active" in rig.sent


async def test_a_contact_event_rereads_the_contact_and_names_its_fragment(rig: Rig) -> None:
    await rig.updater.load()
    rig.executive.add(contact("c-00000000000000c1"))
    ref = {
        "scid": "SC-1",
        "contact_execution_id": "ce-c-00000000000000c1",
        "contact_id": "c-00000000000000c1",
    }
    await rig.updater.handle(event(events.CONTACT_START, ref), None)
    await rig.updater.settle()
    assert {"contact-c-00000000000000c1", "contacts-active", "header"} <= set(rig.sent)
    rig.sent.clear()
    rig.executive.add(contact("c-00000000000000c1", held=True))
    await rig.updater.handle(event(events.CONTACT_HOLD, ref), None)
    await rig.updater.settle()
    assert "contact-c-00000000000000c1" in rig.sent
    assert "contacts-active" not in rig.sent
    assert (await rig.store.contact("c-00000000000000c1") or {})["held"] is True


async def test_task_events_find_their_contact(rig: Rig) -> None:
    await rig.updater.load()
    rig.executive.add(contact("c-00000000000000c1"))
    ref = {
        "scid": "SC-1",
        "contact_execution_id": "ce-c-00000000000000c1",
        "contact_id": "c-00000000000000c1",
    }
    await rig.updater.handle(event(events.CONTACT_START, ref), None)
    await rig.updater.settle()
    rig.executive.add(contact("c-00000000000000c1", tasks=[task("T1", "a1", state="starting")]))
    execute = {
        "scid": "SC-1",
        "task_id": "T1",
        "execution_id": "T1-x1",
        "contact_execution_id": "ce-c-00000000000000c1",
        "procedure_id": "proc-a1",
        "activity_id": "a1",
        "kind": "template",
    }
    rig.sent.clear()
    await rig.updater.handle(event(events.TASK_EXECUTE, execute), None)
    await rig.updater.settle()
    assert "contact-c-00000000000000c1" in rig.sent

    rig.sent.clear()
    begin = {"scid": "SC-1", "task_id": "T1", "execution_id": "T1-x1", "step_count": 3}
    await rig.updater.handle(event(events.TASK_BEGIN, begin), None)
    await rig.updater.settle()
    assert rig.sent == ["contact-c-00000000000000c1"]
    advance = {**begin, "step": 1}
    await rig.updater.handle(event(events.TASK_ADVANCE, advance), None)
    await rig.updater.settle()
    stored = await rig.store.contact("c-00000000000000c1")
    assert stored is not None
    assert (stored["tasks"][0]["step"], stored["tasks"][0]["step_count"]) == (1, 3)

    rig.executive.add(
        contact("c-00000000000000c1", tasks=[task("T1", "a1", stalled=True, waiting_for="advance")])
    )
    rig.sent.clear()
    stall = {
        "scid": "SC-1",
        "task_id": "T1",
        "execution_id": "T1-x1",
        "since": at(150),
        "waiting_for": "advance",
    }
    await rig.updater.handle(event(events.TASK_STALL, stall), None)
    await rig.updater.settle()
    assert "contact-c-00000000000000c1" in rig.sent
    assert (await rig.store.contact("c-00000000000000c1") or {})["tasks"][0]["stalled"] is True


@pytest.mark.req("REQ-053")
@pytest.mark.tc("TC-41")
async def test_reads_run_beside_the_consumer_and_coalesce(rig: Rig) -> None:
    """A slow passplan-executive doesn't hold up the events behind a re-read, and a burst
    of events about one contact reads it at most twice."""
    await rig.updater.load()
    rig.executive.add(contact("c-00000000000000c1"))
    gate = asyncio.Event()
    reads = 0
    real = rig.executive.contact

    async def slow(contact_id: str, *, user: Mapping[str, str] | None = None) -> dict[str, Any]:
        nonlocal reads
        reads += 1
        await gate.wait()
        return await real(contact_id, user=user)

    rig.executive.contact = slow  # type: ignore[method-assign]
    ref = {
        "scid": "SC-1",
        "contact_execution_id": "ce-c-00000000000000c1",
        "contact_id": "c-00000000000000c1",
    }
    for kind in (events.CONTACT_START, events.CONTACT_HOLD, events.CONTACT_RESUME):
        await asyncio.wait_for(rig.updater.handle(event(kind, ref), None), 0.1)
    alert = {
        "scid": "SC-1",
        "alert_id": "A9",
        "code": "contact-rejected",
        "severity": "info",
        "message": "m",
    }
    await asyncio.wait_for(rig.updater.handle(event(events.ALERT_RAISE, alert), None), 0.1)
    assert "alerts" in rig.sent
    gate.set()
    await rig.updater.settle()
    assert 1 <= reads <= 2
    assert "contact-c-00000000000000c1" in rig.sent


@pytest.mark.req("REQ-053")
async def test_reads_coalesce_per_contact_and_stay_bounded(rig: Rig) -> None:
    """Issue #40: a burst of events about many contacts starts at most one pending re-read
    per contact, and at most READS_AT_ONCE of them read at once (each may hold a Redis
    connection); the others wait their turn."""
    await rig.updater.load()
    ids = [f"c-{n:016x}" for n in range(20)]
    for contact_id in ids:
        rig.executive.add(contact(contact_id))
    gate = asyncio.Event()
    running = peak = 0
    reads: dict[str, int] = {}
    real = rig.executive.contact

    async def slow(contact_id: str, *, user: Mapping[str, str] | None = None) -> dict[str, Any]:
        nonlocal running, peak
        reads[contact_id] = reads.get(contact_id, 0) + 1
        running += 1
        peak = max(peak, running)
        try:
            await gate.wait()
            return await real(contact_id, user=user)
        finally:
            running -= 1

    rig.executive.contact = slow  # type: ignore[method-assign]
    for _ in range(5):
        for contact_id in ids:
            ref = {"scid": "SC-1", "contact_execution_id": f"ce-{contact_id}"}
            ref["contact_id"] = contact_id
            await asyncio.wait_for(rig.updater.handle(event(events.CONTACT_HOLD, ref), None), 0.1)
    for _ in range(10):
        await asyncio.sleep(0)
    assert len(rig.updater._jobs) == len(ids)  # one job per contact, whatever the burst
    assert running == peak == READS_AT_ONCE
    gate.set()
    await rig.updater.settle()
    assert peak == READS_AT_ONCE
    assert all(1 <= reads[contact_id] <= 2 for contact_id in ids)
    assert rig.updater._jobs == {}
    assert {f"contact-{contact_id}" for contact_id in ids} <= set(rig.sent)


async def test_a_redis_error_in_a_read_is_logged_as_one(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    """Issues #40 and #41: a Redis error is logged as a Redis error, and ``event.reason`` is
    a code; the error's text is in ``details.reason``."""
    await rig.updater.load()
    rig.executive.add(contact("c-00000000000000c1"))

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise RedisConnectionError("No connection available.")

    rig.store.put_contact = broken  # type: ignore[method-assign]
    ref = {
        "scid": "SC-1",
        "contact_execution_id": "ce-c-00000000000000c1",
        "contact_id": "c-00000000000000c1",
    }
    with caplog.at_level("WARNING"):
        await rig.updater.handle(event(events.CONTACT_HOLD, ref), None)
        await rig.updater.settle()
    logged = [r for r in caplog.records if r.message.startswith("Event not applied")]
    assert [r.message for r in logged] == ["Event not applied: Redis error"]
    assert getattr(logged[0], "event.reason") == "redis-error"
    assert logged[0].details == {"reason": "No connection available."}


async def test_an_unanswered_read_logs_a_code_not_the_error_text(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    """Issue #41: ``event.reason`` is a short code; the upstream error text goes in
    ``details.reason``."""
    await rig.updater.load()

    async def down(contact_id: str, *, user: Mapping[str, str] | None = None) -> dict[str, Any]:
        raise ExecutiveError("passplan-executive answered 503: Service Unavailable")

    rig.executive.contact = down  # type: ignore[method-assign]
    ref = {
        "scid": "SC-1",
        "contact_execution_id": "ce-c-00000000000000c1",
        "contact_id": "c-00000000000000c1",
    }
    with caplog.at_level("WARNING"):
        await rig.updater.handle(event(events.CONTACT_HOLD, ref), None)
        await rig.updater.settle()
    logged = [r for r in caplog.records if r.message.startswith("Event not applied")]
    assert [getattr(r, "event.reason") for r in logged] == ["executive-unavailable"]
    assert logged[0].details["reason"].startswith("passplan-executive answered 503")


async def test_progress_before_the_execute_reaches_the_ui(rig: Rig) -> None:
    await rig.updater.load()
    rig.executive.add(contact("c-00000000000000c1", tasks=[task("T1", "a1", state="starting")]))
    begin = {"scid": "SC-1", "task_id": "T1", "execution_id": "T1-x1", "step_count": 3}
    await rig.updater.handle(event(events.TASK_BEGIN, begin), None)
    await rig.updater.settle()
    stored = await rig.store.contact("c-00000000000000c1")
    assert stored is not None
    assert stored["tasks"][0]["step_count"] == 3


async def test_an_alert_is_kept_and_named(rig: Rig) -> None:
    await rig.updater.load()
    alert = {
        "scid": "SC-1",
        "alert_id": "A1",
        "code": "contact-rejected",
        "severity": "warning",
        "message": "rejected",
    }
    await rig.updater.handle(event(events.ALERT_RAISE, alert, 30), None)
    await rig.updater.settle()
    stored = await rig.store.alerts()
    assert stored[0]["alert_id"] == "A1"
    assert stored[0]["raised_at"] == at(30)
    assert {"alerts", "header"} <= set(rig.sent)


async def test_a_forecast_event_updates_only_a_cached_forecast(rig: Rig) -> None:
    await rig.updater.load()
    body = {"scid": "SC-1", "computed_at": at(0), "contacts": []}
    await rig.updater.handle(event(events.FORECAST_UPDATE, body), None)
    await rig.updater.settle()
    assert await rig.store.forecast("SC-1") is None
    assert "forecast-SC-1" not in rig.sent
    await rig.store.put_forecast("SC-1", body, only_cached=False)
    await rig.updater.handle(event(events.FORECAST_UPDATE, {**body, "computed_at": at(9)}), None)
    await rig.updater.settle()
    assert (await rig.store.forecast("SC-1") or {})["computed_at"] == at(9)
    assert "forecast-SC-1" in rig.sent


async def test_a_ground_signal_and_a_dynamic_list_are_stored(rig: Rig) -> None:
    await rig.updater.load()
    await rig.store.put_contact(contact("c-00000000000000c1"))
    signal = {
        "scid": "SC-1",
        "contact_id": "c-00000000000000c1",
        "antenna": "ANT-1",
        "time": at(101),
    }
    await rig.updater.handle(event(events.SIGNAL_ACQUIRE, signal), None)
    await rig.updater.settle()
    assert (await rig.store.contact("c-00000000000000c1") or {})["ground_aos"] == at(101)
    listed = {
        "scid": "SC-9",
        "list_version": 4,
        "activities": [
            {
                "activity_id": "d1",
                "procedure_id": "p1",
                "arguments": {},
                "added_at": at(0),
                "source": "operator",
            },
        ],
    }
    await rig.updater.handle(event(events.DYNAMIC_LIST_UPDATE, listed), None)
    await rig.updater.settle()
    assert (await rig.store.dynamic_list("SC-9") or {})["list_version"] == 4
    assert "spacecraft-SC-9" in rig.sent


async def test_offsets_are_saved_after_each_event(rig: Rig) -> None:
    await rig.updater.load()

    class Record:
        topic, partition, offset = "passplan.alert.v1", 0, 41

    await rig.updater.handle(event("unknown.v1", {}), Record())
    assert rig.redis.strings["passplan-ui:offset:passplan.alert.v1:0"] == "41"


async def test_a_malformed_event_is_skipped_at_warn_and_its_offset_saved(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    """#48, TC-62: a task.execute without procedure_id is someone else's error."""
    await rig.updater.load()

    class Record:
        topic, partition, offset = "passplan.task.v1", 0, 7

    data = {"scid": "SC-1", "task_id": "T1", "execution_id": "x1", "activity_id": "a1"}
    await rig.updater.handle(event(events.TASK_EXECUTE, data), Record())
    assert rig.redis.strings["passplan-ui:offset:passplan.task.v1:0"] == "7"
    rejected = [r for r in caplog.records if getattr(r, "event.action", "") == "event-rejected"]
    assert [(r.levelname, getattr(r, "event.reason")) for r in rejected] == [
        ("WARNING", "invalid-payload")
    ]
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_a_clock_change_is_named_once_it_takes_effect(rig: Rig) -> None:
    anchor = rig.clock.anchor
    assert anchor is not None
    rig.clock.set_anchor(
        Anchor(
            sim_epoch=T0,
            wall_anchor=rig.clock.wall.now(),
            speed=10,
            paused=False,
            clock_version=2,
        )
    )
    await asyncio.sleep(CLOCK_SETTLE_S + 0.05)
    assert "clock" in rig.sent


# ---------------------------------------------------------------------------- the hub


async def test_the_hub_streams_event_names_until_it_stops() -> None:
    hub = Hub()
    stream = hub.stream(lambda: False, poll_s=0.01)
    assert await anext(stream) == "retry: 1000\n: connected\n\n"
    waiting = asyncio.ensure_future(anext(stream))
    await asyncio.sleep(0.02)
    hub.send("contact-c-00000000000000c1")
    assert (
        await waiting == "event: contact-c-00000000000000c1\ndata: contact-c-00000000000000c1\n\n"
    )
    await hub.stop()
    with pytest.raises(StopAsyncIteration):
        await anext(stream)
    assert hub.streams == 0


async def test_a_stream_ends_when_the_application_shuts_down() -> None:
    hub = Hub()
    stopping = False
    stream = hub.stream(lambda: stopping, poll_s=0.01)
    await anext(stream)
    stopping = True
    with pytest.raises(StopAsyncIteration):
        await anext(stream)


# ---------------------------------------------------------------------------- the screens


class Elements(HTMLParser):
    """Every element with an id: its tag and attributes; and the text inside each."""

    def __init__(self) -> None:
        super().__init__()
        self.by_id: dict[str, dict[str, str]] = {}
        self.links: list[str] = []
        self.scripts: list[str] = []
        self.order: list[str] = []
        self.text: dict[str, str] = {}
        self._open: list[tuple[str, str | None]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {k: v or "" for k, v in attrs}
        if "id" in values:
            self.by_id[values["id"]] = {"tag": tag, **values}
            self.order.append(values["id"])
            self.text[values["id"]] = ""
        if tag == "a" and "href" in values:
            self.links.append(values["href"])
        if tag == "script" and "src" in values:
            self.scripts.append(values["src"])
        if tag not in ("meta", "link", "input", "br", "img"):
            self._open.append((tag, values.get("id")))

    def handle_endtag(self, tag: str) -> None:
        while self._open:
            if self._open.pop()[0] == tag:
                break

    def handle_data(self, data: str) -> None:
        for _, element_id in self._open:
            if element_id:
                self.text[element_id] += data


def parse(html: str) -> Elements:
    doc = Elements()
    doc.feed(html)
    return doc


class FakeUpstream:
    """passplan-executive's or passplan-administrator's write API: canned answers by method
    and path (an :class:`UpstreamError` is raised); records the calls."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.answers: dict[tuple[str, str], Any] = {}
        self.calls: list[dict[str, Any]] = []

    async def call(
        self,
        method: str,
        path: str,
        *,
        headers: Mapping[str, str],
        body: Mapping[str, Any] | None = None,
        query: Mapping[str, str] | None = None,
    ) -> Any:
        self.calls.append(
            {"method": method, "path": path, "headers": dict(headers), "body": body, "query": query}
        )
        answer = self.answers.get((method, path))
        if isinstance(answer, UpstreamError):
            raise answer
        return answer


class Ui:
    def __init__(self) -> None:
        self.app: FastAPI = create_app(offline_settings(SERVICE))
        self.store = UiStore(FakeRedis())
        self.executive = FakeExecutive()
        self.executive_api = FakeUpstream("passplan-executive")
        self.administrator_api = FakeUpstream("passplan-administrator")
        self.app.state.store = self.store
        self.app.state.executive = self.executive
        self.app.state.executive_api = self.executive_api
        self.app.state.administrator_api = self.administrator_api
        clock = self.app.state.runtime.clock
        self.app.state.updater = Updater(self.store, self.executive, self.app.state.hub, clock)
        self.sent: list[str] = []
        self.app.state.hub.send = self._send
        clock.set_anchor(
            Anchor(
                sim_epoch=datetime(2030, 1, 1, tzinfo=UTC),
                wall_anchor=clock.wall.now(),
                speed=10,
                paused=False,
                clock_version=1,
            )
        )
        self.client = TestClient(self.app)

    def _send(self, *names: str) -> None:
        self.sent.extend(names)

    def put(self, coro: Any) -> Any:
        return asyncio.run(coro)

    def post(self, path: str, form: str = "", **cookies: str) -> Any:
        self.client.cookies.update(cookies)
        return self.client.post(
            path, content=form, headers={"Content-Type": "application/x-www-form-urlencoded"}
        )

    def page(self, path: str, **params: str) -> Elements:
        resp = self.client.get(path, params=params)
        assert resp.status_code == 200, resp.text
        assert resp.headers["content-type"].startswith("text/html")
        return parse(resp.text)


@pytest.fixture
def ui() -> Ui:
    return Ui()


def test_the_header_is_on_every_page(ui: Ui) -> None:
    doc = ui.page("/")
    assert {"/", "/upcoming", "/history"} <= set(doc.links)
    assert any(link.startswith("/spacecraft") for link in doc.links)
    clock = doc.by_id["sim-time"]
    assert clock["data-sim-time"].startswith("2030-01-01T00:00:")
    assert clock["data-sim-time"].endswith("Z")
    assert float(clock["data-speed"]) == 10
    assert clock["data-paused"] == "false"
    assert "operator" in doc.text["demo-user"]
    assert "ops-lead" in doc.text["demo-user"]
    assert doc.by_id["open-prompts"]["data-count"] == "0"
    assert doc.by_id["open-alerts"]["data-count"] == "0"
    for src in doc.scripts:
        assert ui.client.get(src).status_code == 200
    assert ui.client.get("/static/app.css").status_code == 200
    html = ui.client.get("/").text
    assert 'sse-connect="/events"' in html


@pytest.mark.req("REQ-051")
@pytest.mark.req("REQ-053")
def test_an_active_contact_panel_shows_its_tasks(ui: Ui) -> None:
    detail = contact(
        "c-00000000000000c1",
        ground_aos=at(101),
        tasks=[
            task("T1", "a1", state="complete", result="fail", failed_step=2, reason="bad"),
            task(
                "T2",
                "d1",
                kind="dynamic",
                step=1,
                step_count=3,
                stalled=True,
                waiting_for="advance",
                prompt={"prompt_id": "P1", "text": "Continue the pass?"},
            ),
        ],
    )
    ui.put(ui.store.put_contact(detail))
    ui.put(
        ui.store.add_alert(
            {
                "alert_id": "A1",
                "code": "contact-rejected",
                "severity": "warning",
                "scid": "SC-1",
                "message": "m",
            }
        )
    )
    doc = ui.page("/")
    panel = doc.by_id["contact-c-00000000000000c1"]
    assert panel["data-scid"] == "SC-1"
    assert panel["data-contact-id"] == "c-00000000000000c1"
    assert panel["data-antenna"] == "ANT-1"
    assert panel["data-aos"] == at(100)
    assert panel["data-los"] == at(700)
    assert panel["data-ground-aos"] == at(101)
    assert "data-ground-los" not in panel
    assert panel["data-held"] == "false"
    assert doc.by_id["countdown-c-00000000000000c1"]["data-los"] == at(700)
    done, running = doc.by_id["task-T1"], doc.by_id["task-T2"]
    assert (done["data-state"], done["data-result"], done["data-failed-step"]) == (
        "complete",
        "fail",
        "2",
    )
    assert done["data-running"] == "false"
    assert running["data-running"] == "true"
    assert (running["data-step"], running["data-step-count"]) == ("1", "3")
    assert running["data-stalled"] == "true"
    assert running["data-kind"] == "dynamic"
    assert "data-failed-step" not in running
    assert "Continue the pass?" in doc.text["prompt-P1"]
    assert doc.by_id["open-prompts"]["data-count"] == "1"
    alert = doc.by_id["alert-A1"]
    assert (alert["data-code"], alert["data-severity"], alert["data-scid"]) == (
        "contact-rejected",
        "warning",
        "SC-1",
    )
    assert doc.by_id["open-alerts"]["data-count"] == "1"
    assert doc.order.index("alerts") > doc.order.index("contact-c-00000000000000c1")


def test_fragments_and_their_sse_names(ui: Ui) -> None:
    ui.put(ui.store.put_contact(contact("c-00000000000000c1")))
    html = ui.client.get("/").text
    for name in (
        "sse:contacts-active",
        "sse:contact-c-00000000000000c1",
        "sse:alerts",
        "sse:clock",
        "sse:header",
    ):
        assert name in html
    assert (
        'id="contact-c-00000000000000c1"'
        in ui.client.get("/fragments/contact/c-00000000000000c1").text
    )
    assert ui.client.get("/fragments/contact/unknown").text == ""
    assert 'id="sim-time"' in ui.client.get("/fragments/clock").text


@pytest.mark.req("REQ-055")
@pytest.mark.tc("TC-42")
def test_listing_upcoming_contacts_loads_no_forecast(ui: Ui) -> None:
    items = [contact("c-00000000000000c2", state="scheduled", aos=at(3600), los=at(4200))]
    ui.put(ui.store.put_upcoming("SC-1", items))
    ui.put(
        ui.store.put_upcoming(
            "SC-2", [contact("c-00000000000000c9", "SC-2", "scheduled", aos=at(90000))]
        )
    )
    resp = ui.client.get("/upcoming")
    doc = parse(resp.text)
    row = doc.by_id["upcoming-c-00000000000000c2"]
    assert (row["data-scid"], row["data-aos"], row["data-los"]) == ("SC-1", at(3600), at(4200))
    assert "upcoming-c-00000000000000c9" not in doc.by_id  # beyond the next 24 h
    assert "forecast" not in doc.by_id
    assert "data-predicted" not in resp.text
    assert "data-projected" not in resp.text
    assert ui.executive.calls == []
    later = ui.page("/upcoming", scid="SC-2", **{"from": at(80000), "to": at(100000)})
    assert [k for k in later.by_id if k.startswith("upcoming-c-")] == [
        "upcoming-c-00000000000000c9"
    ]


@pytest.mark.req("REQ-055")
@pytest.mark.req("REQ-056")
@pytest.mark.tc("TC-42")
def test_opening_a_contact_shows_its_forecast_as_predicted(ui: Ui) -> None:
    detail = contact("c-00000000000000c2", state="scheduled", aos=at(3600), los=at(4200))
    ui.put(ui.store.put_upcoming("SC-1", [detail]))
    ui.executive.forecasts["SC-1"] = {
        "scid": "SC-1",
        "computed_at": at(10),
        "contacts": [
            {
                "contact_id": "c-00000000000000c2",
                "contact_execution_id": "ce-c-00000000000000c2",
                "state": "scheduled",
                "aos": at(3600),
                "los": at(4200),
                "activities": [
                    {
                        "activity_id": "t1",
                        "kind": "template",
                        "procedure_id": "p1",
                        "projected_start": at(3630),
                        "projected_end": at(3700),
                        "scope": "spacecraft",
                        "hazardous": False,
                    },
                    {
                        "activity_id": "d1",
                        "kind": "dynamic",
                        "procedure_id": "p2",
                        "projected_start": at(3700),
                        "projected_end": at(3800),
                        "scope": "ground",
                        "hazardous": False,
                    },
                    {
                        "activity_id": "t2",
                        "kind": "template",
                        "procedure_id": "p3",
                        "reason": "won't fit before its bound",
                        "hazardous": False,
                    },
                ],
            }
        ],
    }
    resp = ui.client.get("/upcoming/c-00000000000000c2")
    assert resp.status_code == 200
    doc = parse(resp.text)
    panel = doc.by_id["forecast"]
    assert panel["data-predicted"] == "true"
    assert "Predicted" in doc.text["forecast"]
    assert "data-result" not in resp.text.split('id="forecast"')[1]
    t1, d1, t2 = doc.by_id["forecast-t1"], doc.by_id["forecast-d1"], doc.by_id["forecast-t2"]
    assert (t1["data-kind"], t1["data-scope"], t1["data-hazardous"]) == (
        "template",
        "spacecraft",
        "false",
    )
    assert (t1["data-projected-start"], t1["data-projected-end"]) == (at(3630), at(3700))
    assert d1["data-kind"] == "dynamic"
    assert "dynamic" in doc.text["forecast-d1"]
    assert d1["class"] != t1["class"]
    assert "data-projected-start" not in t2
    assert "won't fit" in doc.text["forecast-t2"]
    css = ui.client.get("/static/app.css").text
    assert "#forecast" in css
    assert "dashed" in css
    assert "tr.forecast-dynamic { font-style: italic" in css
    # cached now: a second opening doesn't ask passplan-executive again
    ui.client.get("/upcoming/c-00000000000000c2")
    assert [c for c in ui.executive.calls if c[0] == "forecast"] == [("forecast", "SC-1")]


@pytest.mark.req("REQ-023")
def test_an_upcoming_contact_offers_its_dynamic_approvals(ui: Ui) -> None:
    """A hazardous dynamic activity's approval is decided before contact.start, while the
    contact is still scheduled (BD-101), so its page offers the grant and deny."""
    activities = [
        {
            "activity_id": "HZ",
            "kind": "dynamic",
            "procedure_id": "thruster-burn",
            "arguments": {},
            "state": "planned",
            "hazardous": True,
            "approval_id": "AP9",
            "approval": "requested",
        },
        {
            "activity_id": "HZ2",
            "kind": "dynamic",
            "procedure_id": "thruster-burn",
            "arguments": {},
            "state": "planned",
            "hazardous": True,
            "approval_id": "AP8",
            "approval": "denied",
            "reason": "approval-denied",
        },
    ]
    detail = contact(
        "c-00000000000000c2", state="scheduled", aos=at(3600), los=at(4200), activities=activities
    )
    ui.put(ui.store.put_contact(detail))
    ui.executive.forecasts["SC-1"] = {"scid": "SC-1", "computed_at": at(10), "contacts": []}
    doc = ui.page("/upcoming/c-00000000000000c2")
    row = doc.by_id["approval-AP9"]
    assert (row["data-activity-id"], row["data-kind"], row["data-approval"]) == (
        "HZ",
        "dynamic",
        "requested",
    )
    assert doc.by_id["act-grant-AP9"]["hx-post"] == "/actions/approvals/AP9/grant"
    assert doc.by_id["act-deny-AP9"]["hx-post"] == "/actions/approvals/AP9/deny"
    assert doc.by_id["approval-AP8"]["data-approval"] == "denied"
    assert "act-grant-AP8" not in doc.by_id  # decided
    assert doc.by_id["approvals"]["hx-target"] == "#action-status"
    # redrawn on the contact's SSE name; empty once the contact is no longer scheduled
    assert 'id="act-grant-AP9"' in ui.client.get("/fragments/approvals/c-00000000000000c2").text
    assert "sse:contact-c-00000000000000c2" in ui.client.get("/upcoming/c-00000000000000c2").text
    ui.put(ui.store.put_contact({**detail, "state": "active"}))
    assert ui.client.get("/fragments/approvals/c-00000000000000c2").text == ""


def test_a_spacecraft_shows_its_list_in_order_and_its_modes(ui: Ui) -> None:
    ui.put(ui.store.put_status(status("SC-1")))
    listed = {
        "scid": "SC-1",
        "list_version": 2,
        "activities": [
            {
                "activity_id": "d2",
                "procedure_id": "p2",
                "arguments": {},
                "added_at": at(0),
                "source": "operator",
            },
            {
                "activity_id": "d1",
                "procedure_id": "p1",
                "arguments": {"n": 1},
                "added_at": at(0),
                "source": "mission-planning",
            },
        ],
    }
    ui.put(ui.store.put_list("SC-1", listed))
    doc = ui.page("/spacecraft/SC-1")
    sc = doc.by_id["spacecraft-SC-1"]
    assert (sc["data-passplan-mode"], sc["data-dynamic-list-mode"]) == ("automated", "automated")
    assert sc["data-schedule-version"] == "3"
    assert [k for k in doc.order if k.startswith("list-activity-")] == [
        "list-activity-d2",
        "list-activity-d1",
    ]
    assert "SC-1" in ui.page("/spacecraft").text["spacecraft-list"]
    # a spacecraft passplan-executive doesn't know still renders
    assert "spacecraft-SC-X" in ui.page("/spacecraft/SC-X").by_id


@pytest.mark.req("REQ-052")
def test_history_lists_completed_contacts_and_opens_one(ui: Ui) -> None:
    ui.executive.add(contact("c-00000000000000c1", state="complete", result="pass", aos=at(100)))
    ui.executive.add(
        contact(
            "c-00000000000000c3",
            state="complete",
            result="partial",
            aos=at(5000),
            tasks=[
                task("T1", "a1", state="complete", result="fail", failed_step=1, reason="limit")
            ],
            activities=[
                {
                    "activity_id": "a1",
                    "kind": "template",
                    "procedure_id": "p",
                    "arguments": {},
                    "state": "complete",
                    "result": "fail",
                    "reason": "procedure failed",
                }
            ],
        )
    )
    doc = ui.page("/history")
    rows = [k for k in doc.order if k.startswith("history-c-")]
    assert rows == ["history-c-00000000000000c3", "history-c-00000000000000c1"]
    assert doc.by_id["history-c-00000000000000c3"]["data-result"] == "partial"
    one = ui.page("/history/c-00000000000000c3")
    assert one.by_id["contact-c-00000000000000c3"]["data-result"] == "partial"
    assert (one.by_id["task-T1"]["data-reason"], one.by_id["task-T1"]["data-failed-step"]) == (
        "limit",
        "1",
    )
    assert one.by_id["activity-a1"]["data-reason"] == "procedure failed"
    assert ui.client.get("/history/none").status_code == 404
    assert ui.executive.calls[0] == (
        "contacts",
        ("history", None, {"X-Demo-User": "operator", "X-Demo-Role": "operator"}),
    )


def test_the_demo_user_and_role_are_kept_in_cookies(ui: Ui) -> None:
    doc = ui.page("/")
    picker = doc.by_id["demo-user"]
    assert (picker["data-user"], picker["data-role"]) == ("operator", "operator")
    assert doc.by_id["demo-user-name"]["value"] == "operator"
    html = ui.client.get("/").text
    assert '<option value="operator" selected>' in html
    assert '<option value="ops-lead">' in html
    resp = ui.client.post(
        "/user",
        content="name=lead+1&role=ops-lead&back=%2Fhistory",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/history"
    doc = ui.page("/")
    assert (doc.by_id["demo-user"]["data-user"], doc.by_id["demo-user"]["data-role"]) == (
        "lead 1",
        "ops-lead",
    )
    assert '<option value="ops-lead" selected>' in ui.client.get("/").text
    # a name that isn't valid, and a role that doesn't exist, are left as they were
    ui.client.post(
        "/user",
        content="name=%3Cb%3E&role=admin",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    doc = ui.page("/history")
    assert (doc.by_id["demo-user"]["data-user"], doc.by_id["demo-user"]["data-role"]) == (
        "lead 1",
        "ops-lead",
    )
    assert ui.executive.calls[-1] == (
        "contacts",
        ("history", None, {"X-Demo-User": "lead 1", "X-Demo-Role": "ops-lead"}),
    )


# ---------------------------------------------------------------------------- operator requests


def test_an_action_bar_with_a_reason_and_a_status_is_on_every_page(ui: Ui) -> None:
    for path in ("/", "/upcoming", "/spacecraft", "/history"):
        doc = ui.page(path)
        assert doc.by_id["action-reason"]["name"] == "reason"
        assert "action-status" in doc.by_id


def test_the_active_panel_offers_its_requests(ui: Ui) -> None:
    activities = [
        {
            "activity_id": "t1",
            "kind": "template",
            "procedure_id": "p1",
            "arguments": {},
            "state": "planned",
            "hazardous": True,
            "approval_id": "AP1",
            "approval": "requested",
        },
        {
            "activity_id": "t2",
            "kind": "template",
            "procedure_id": "p2",
            "arguments": {},
            "state": "complete",
            "result": "pass",
        },
    ]
    detail = contact(
        "c-00000000000000c1",
        activities=activities,
        refusals={"d1": "does-not-fit"},
        tasks=[
            task(
                "T1",
                "t3",
                state="retrying",
                prompt={"prompt_id": "P1", "text": "Retry?", "failed_step": 2},
            )
        ],
    )
    ui.put(ui.store.put_contact(detail))
    listed = {
        "scid": "SC-1",
        "list_version": 1,
        "activities": [{"activity_id": "d1", "procedure_id": "p9", "arguments": {}}],
    }
    ui.put(ui.store.put_list("SC-1", listed))
    doc = ui.page("/")
    assert "act-hold-c-00000000000000c1" in doc.by_id
    assert "act-resume-c-00000000000000c1" not in doc.by_id
    assert doc.by_id["task-T1"]["data-state"] == "retrying"
    assert "Retry?" in doc.text["prompt-P1"]
    assert doc.by_id["act-respond-retry-P1"]["hx-post"] == "/actions/prompts/P1/respond"
    assert '"retry"' in doc.by_id["act-respond-retry-P1"]["hx-vals"]
    assert '"cancel"' in doc.by_id["act-respond-cancel-P1"]["hx-vals"]
    t1, t2 = doc.by_id["control-c-00000000000000c1-t1"], doc.by_id["control-c-00000000000000c1-t2"]
    assert (t1["data-kind"], t1["data-hazardous"], t1["data-approval"]) == (
        "template",
        "true",
        "requested",
    )
    assert t1["data-approval-id"] == "AP1"
    assert doc.by_id["act-grant-AP1"]["hx-post"] == "/actions/approvals/AP1/grant"
    assert doc.by_id["act-deny-AP1"]["hx-post"] == "/actions/approvals/AP1/deny"
    assert (
        doc.by_id["act-start-c-00000000000000c1-t1"]["hx-post"]
        == "/actions/contacts/c-00000000000000c1/activities/t1/start"
    )
    assert "act-start-c-00000000000000c1-t2" not in doc.by_id  # complete
    assert t2["data-result"] == "pass"
    d1 = doc.by_id["control-c-00000000000000c1-d1"]
    assert (d1["data-kind"], d1["data-state"]) == ("dynamic", "listed")
    assert "does-not-fit" in doc.text["control-c-00000000000000c1-d1"]
    assert (
        doc.by_id["act-cancel-c-00000000000000c1-d1"]["hx-post"]
        == "/actions/contacts/c-00000000000000c1/activities/d1/cancel"
    )
    assert doc.by_id["contact-c-00000000000000c1"]["hx-target"] == "#action-status"
    assert doc.by_id["contact-c-00000000000000c1"]["hx-include"] == "#action-reason"
    # the fragment SSE redraws offers the same
    assert (
        'id="act-start-c-00000000000000c1-d1"'
        in ui.client.get("/fragments/contact/c-00000000000000c1").text
    )


def test_hold_forwards_the_demo_user_and_reason_and_redraws_the_contact(ui: Ui) -> None:
    ui.put(ui.store.put_contact(contact("c-00000000000000c1")))
    ui.executive_api.answers["POST", "/v1/contacts/c-00000000000000c1/hold"] = contact(
        "c-00000000000000c1", held=True
    )
    resp = ui.post(
        "/actions/contacts/c-00000000000000c1/hold",
        "reason=antenna+check",
        demo_user="op-2",
        demo_role="operator",
    )
    assert resp.status_code == 200
    done = parse(resp.text).by_id["action-done"]
    assert (done["data-action"], done["data-status"]) == ("contact.hold", "200")
    call = ui.executive_api.calls[-1]
    assert (call["method"], call["path"]) == ("POST", "/v1/contacts/c-00000000000000c1/hold")
    assert call["headers"] == {"X-Demo-User": "op-2", "X-Demo-Role": "operator"}
    assert call["body"] == {"reason": "antenna check"}
    assert "contact-c-00000000000000c1" in ui.sent
    doc = ui.page("/")
    assert doc.by_id["contact-c-00000000000000c1"]["data-held"] == "true"
    assert (
        doc.by_id["act-resume-c-00000000000000c1"]["hx-post"]
        == "/actions/contacts/c-00000000000000c1/resume"
    )
    # no reason: none sent
    ui.executive_api.answers["POST", "/v1/contacts/c-00000000000000c1/resume"] = contact(
        "c-00000000000000c1"
    )
    assert ui.post("/actions/contacts/c-00000000000000c1/resume", "reason=+").status_code == 200
    assert ui.executive_api.calls[-1]["body"] == {}


def test_a_refusal_is_shown_with_its_detail(ui: Ui) -> None:
    ui.put(ui.store.put_contact(contact("c-00000000000000c1")))
    path = "/v1/contacts/c-00000000000000c1/activities/t1/start"
    ui.executive_api.answers["POST", path] = UpstreamError(409, "held: the contact is held", "held")
    resp = ui.post("/actions/contacts/c-00000000000000c1/activities/t1/start")
    assert resp.status_code == 409
    doc = parse(resp.text)
    error = doc.by_id["action-error"]
    assert (error["data-status"], error["data-code"], error["data-action"]) == (
        "409",
        "held",
        "activity.start",
    )
    assert "held: the contact is held" in doc.text["action-error"]
    assert ui.sent == []
    assert ui.page("/").by_id["contact-c-00000000000000c1"]["data-held"] == "false"


def test_an_ops_lead_request_by_an_operator_shows_the_403(ui: Ui) -> None:
    ui.executive_api.answers["POST", "/v1/approvals/AP1/grant"] = UpstreamError(
        403, "Only the Ops Lead may do this (REQ-054)", "forbidden"
    )
    resp = ui.post("/actions/approvals/AP1/grant", demo_user="op-1", demo_role="operator")
    assert resp.status_code == 403
    doc = parse(resp.text)
    assert doc.by_id["action-error"]["data-status"] == "403"
    assert "Only the Ops Lead" in doc.text["action-error"]
    assert ui.executive_api.calls[-1]["headers"]["X-Demo-Role"] == "operator"


def test_a_prompt_answer_and_an_upstream_that_does_not_answer(ui: Ui) -> None:
    ui.executive_api.answers["POST", "/v1/prompts/P1/respond"] = UpstreamError(
        502, "passplan-executive didn't answer"
    )
    resp = ui.post("/actions/prompts/P1/respond", "response=retry&reason=try+again")
    assert resp.status_code == 502
    assert "didn't answer" in parse(resp.text).text["action-error"]
    assert ui.executive_api.calls[-1]["body"] == {"response": "retry", "reason": "try again"}
    resp = ui.post("/actions/prompts/P1/respond", "response=later")
    assert resp.status_code == 422
    assert len(ui.executive_api.calls) == 1
    assert ui.client.post("/actions/prompts/bad%20id/respond").status_code == 422


def test_a_selection_is_paused_and_its_mode_set(ui: Ui) -> None:
    for scid in ("SC-1", "SC-2"):
        ui.put(ui.store.put_status(status(scid)))
    doc = ui.page("/spacecraft")
    box = doc.by_id["select-SC-1"]
    assert (box["type"], box["name"], box["value"], box["form"]) == (
        "checkbox",
        "scid",
        "SC-1",
        "selection",
    )
    assert {"act-pause", "act-unpause", "act-mode-manual", "act-mode-automated"} <= set(doc.by_id)
    assert doc.by_id["act-pause"]["data-requires"] == "ops-lead"
    paused = [{**status(s), "passplan_mode": "paused", "paused": True} for s in ("SC-1", "SC-2")]
    ui.executive_api.answers["POST", "/v1/selections/pause"] = {
        "selection_id": "S1",
        "spacecraft": paused,
    }
    resp = ui.post("/actions/selections/pause", "scid=SC-1&scid=SC-2&scid=SC-1&reason=")
    assert resp.status_code == 200
    assert ui.executive_api.calls[-1]["body"] == {"scids": ["SC-1", "SC-2"]}
    assert {"spacecraft-SC-1", "spacecraft-SC-2", "spacecraft-list"} <= set(ui.sent)
    assert (ui.put(ui.store.status("SC-2")) or {})["passplan_mode"] == "paused"
    rows = parse(ui.client.get("/fragments/spacecraft-list").text)
    assert rows.by_id["spacecraft-row-SC-1"]["data-passplan-mode"] == "paused"
    assert "hx-preserve" in rows.by_id["select-SC-1"]

    manual = [{**status("SC-1"), "dynamic_list_mode": "manual"}]
    path = "/v1/selections/dynamic-list-mode"
    ui.executive_api.answers["PUT", path] = {"selection_id": "S2", "spacecraft": manual}
    assert ui.post("/actions/selections/dynamic-list-mode", "scid=SC-1&mode=manual").is_success
    call = ui.executive_api.calls[-1]
    assert (call["method"], call["body"]) == ("PUT", {"scids": ["SC-1"], "mode": "manual"})
    page = ui.page("/spacecraft/SC-1")
    assert page.by_id["spacecraft-SC-1"]["data-dynamic-list-mode"] == "manual"
    assert page.by_id["selection"]["tag"] == "form"
    # nothing selected, or no mode: refused here, nothing sent
    calls = len(ui.executive_api.calls)
    assert ui.post("/actions/selections/resume", "reason=x").status_code == 422
    assert ui.post("/actions/selections/dynamic-list-mode", "scid=SC-1").status_code == 422
    assert len(ui.executive_api.calls) == calls


def listed(version: int, *ids: str) -> dict[str, Any]:
    return {
        "scid": "SC-1",
        "list_version": version,
        "activities": [
            {"activity_id": i, "procedure_id": f"p-{i}", "arguments": {}, "source": "operator"}
            for i in ids
        ],
    }


@pytest.mark.req("REQ-027")
def test_expired_loads_are_marked_on_the_spacecraft_page(ui: Ui) -> None:
    ui.executive.fleet = [{**status("SC-1"), "schedule_version": 7, "expired_loads": ["d1"]}]
    ui.put(ui.store.put_list("SC-1", listed(2, "d1", "d2")))
    doc = ui.page("/spacecraft/SC-1")
    assert doc.by_id["spacecraft-SC-1"]["data-schedule-version"] == "7"
    assert doc.by_id["list-activity-d1"]["data-expired"] == "true"
    assert doc.by_id["list-activity-d2"]["data-expired"] == "false"
    assert "expired" in doc.text["list-activity-d1"]
    # passplan-executive doesn't answer: the cached status
    ui.executive.fleet = []
    assert ui.page("/spacecraft/SC-1").by_id["list-activity-d1"]["data-expired"] == "true"


def test_the_dynamic_list_is_edited_through_the_administrator(ui: Ui) -> None:
    ui.put(ui.store.put_list("SC-1", listed(2, "d1", "d2")))
    doc = ui.page("/spacecraft/SC-1")
    assert doc.by_id["list-add"]["hx-post"] == "/actions/spacecraft/SC-1/dynamic-list/activities"
    assert {"list-add-procedure", "list-add-position"} <= set(doc.by_id)
    base = "/actions/spacecraft/SC-1/dynamic-list/activities"
    assert doc.by_id["act-down-d1"]["hx-post"] == f"{base}/d1/move"
    assert '"position": 1' in doc.by_id["act-down-d1"]["hx-vals"]
    assert '"position": 0' in doc.by_id["act-up-d2"]["hx-vals"]
    assert "act-up-d1" not in doc.by_id
    assert doc.by_id["act-remove-d2"]["hx-post"] == f"{base}/d2/remove"

    admin = ui.administrator_api
    admin.answers["POST", "/v1/spacecraft/SC-1/dynamic-list/activities"] = {
        "activity_id": "d3",
        "list": listed(3, "d3", "d1", "d2"),
    }
    resp = ui.post(f"{base}", "procedure_id=p-d3&position=0&reason=urgent", demo_user="op-3")
    assert resp.status_code == 200
    assert admin.calls[-1]["body"] == {"procedure_id": "p-d3", "position": 0, "reason": "urgent"}
    assert admin.calls[-1]["headers"] == {"X-Demo-User": "op-3", "X-Demo-Role": "operator"}
    assert "spacecraft-SC-1" in ui.sent
    order = [k for k in ui.page("/spacecraft/SC-1").order if k.startswith("list-activity-")]
    assert order == ["list-activity-d3", "list-activity-d1", "list-activity-d2"]

    admin.answers["POST", "/v1/spacecraft/SC-1/dynamic-list/activities/d3/move"] = listed(
        4, "d1", "d3", "d2"
    )
    assert ui.post(f"{base}/d3/move", "position=1").status_code == 200
    assert admin.calls[-1]["body"] == {"position": 1}
    assert (ui.put(ui.store.dynamic_list("SC-1")) or {})["list_version"] == 4

    admin.answers["GET", "/v1/spacecraft/SC-1/dynamic-list"] = listed(5, "d1", "d2")
    assert ui.post(f"{base}/d3/remove", "reason=not+needed").status_code == 200
    remove, reread = admin.calls[-2], admin.calls[-1]
    assert (remove["method"], remove["path"], remove["query"]) == (
        "DELETE",
        "/v1/spacecraft/SC-1/dynamic-list/activities/d3",
        {"reason": "not needed"},
    )
    assert reread["method"] == "GET"
    assert (ui.put(ui.store.dynamic_list("SC-1")) or {})["list_version"] == 5

    admin.answers["POST", "/v1/spacecraft/SC-1/dynamic-list/activities"] = UpstreamError(
        422, "No such procedure, or it is retired", "unknown-procedure"
    )
    resp = ui.post(base, "procedure_id=nope")
    assert resp.status_code == 422
    assert "No such procedure" in parse(resp.text).text["action-error"]
    calls = len(admin.calls)
    assert ui.post(f"{base}/d1/move", "position=-1").status_code == 422
    assert ui.post(base, "position=1").status_code == 422
    assert len(admin.calls) == calls


def test_a_problem_document_gives_the_detail_and_code() -> None:
    raw = b'{"type":"urn:passplan:problem:held","title":"Conflict","status":409,"detail":"held: x"}'
    error = problem_error(409, raw)
    assert (error.status, error.detail, error.code) == (409, "held: x", "held")
    error = problem_error(403, b'{"type":"about:blank","title":"Forbidden","status":403}')
    assert (error.detail, error.code) == ("Forbidden", "")
    assert problem_error(500, b"<html>").detail == "HTTP 500"


async def test_an_older_list_does_not_replace_a_newer_one(rig: Rig) -> None:
    assert await rig.store.put_list("SC-1", listed(3, "d1"))
    assert not await rig.store.put_list("SC-1", listed(2, "d1", "d2"))
    assert (await rig.store.dynamic_list("SC-1") or {})["list_version"] == 3


UPLOADED = {
    "schedule_version": 5,
    "load_date": "2030-01-02",
    "activity_id": "L1",
    "uploaded_at": "2030-01-01T00:10:00Z",
}


@pytest.mark.req("REQ-011")
@pytest.mark.parametrize(
    ("uploaded", "active", "state"),
    [
        (None, 3, "none"),
        (UPLOADED, 5, "active"),
        (UPLOADED, 6, "active"),
        (UPLOADED, 4, "not-active"),
        (UPLOADED, None, "not-active"),
    ],
)
def test_the_spacecraft_page_shows_uploaded_and_active_loads(
    ui: Ui, uploaded: dict[str, Any] | None, active: int | None, state: str
) -> None:
    view = {**status("SC-1"), "schedule_version": active}
    if uploaded is not None:
        view["uploaded_load"] = uploaded
    ui.executive.fleet = [view]
    doc = ui.page("/spacecraft/SC-1")
    section = doc.by_id["spacecraft-SC-1"]
    assert section["data-load-state"] == state
    shown = doc.by_id["uploaded-load-SC-1"]
    assert shown["data-load-state"] == state
    assert ("not-active" in shown["class"].split()) is (state == "not-active")
    assert doc.by_id["active-load-SC-1"]["data-schedule-version"] == (
        "" if active is None else str(active)
    )
    if uploaded is None:
        assert section["data-uploaded-schedule-version"] == ""
        assert "none" in doc.text["uploaded-load-SC-1"]
    else:
        assert section["data-uploaded-schedule-version"] == shown["data-schedule-version"] == "5"
        assert "2030-01-02" in doc.text["uploaded-load-SC-1"]


@pytest.mark.req("REQ-011")
async def test_a_passed_dynamic_task_or_a_load_alert_rereads_the_statuses(rig: Rig) -> None:
    rig.executive.fleet = [status("SC-1")]
    await rig.updater.load()
    rig.executive.fleet = [{**status("SC-1"), "uploaded_load": UPLOADED}]
    rig.sent.clear()
    complete = {
        "scid": "SC-1",
        "task_id": "T1",
        "activity_id": "L1",
        "kind": "dynamic",
        "contact_id": "c-00000000000000c1",
        "contact_execution_id": "ce-c-00000000000000c1",
        "result": "pass",
        "reason": "completed",
        "executions": 1,
    }
    await rig.updater.handle(event(events.TASK_COMPLETE, complete), None)
    await rig.updater.settle()
    assert (await rig.store.status("SC-1") or {})["uploaded_load"] == UPLOADED
    assert "spacecraft-SC-1" in rig.sent
    rig.executive.fleet = [{**status("SC-1"), "uploaded_load": UPLOADED, "schedule_version": 4}]
    rig.sent.clear()
    alert = {
        "scid": "SC-1",
        "alert_id": "A1",
        "code": "load-at-risk",
        "severity": "critical",
        "message": "load 5 uploaded but spacecraft reports 4",
    }
    await rig.updater.handle(event(events.ALERT_RAISE, alert), None)
    await rig.updater.settle()
    assert (await rig.store.status("SC-1") or {})["schedule_version"] == 4
    assert "spacecraft-SC-1" in rig.sent


async def test_operator_actions_and_approvals_reread_what_they_changed(rig: Rig) -> None:
    rig.executive.fleet = [status("SC-1")]
    await rig.updater.load()
    rig.executive.add(contact("c-00000000000000c1", held=True))
    record = {"scid": "SC-1", "action": "contact.hold", "actor": "op-1", "role": "operator"}
    await rig.updater.handle(
        event(events.OPERATOR_ACTION_RECORD, {**record, "contact_id": "c-00000000000000c1"}), None
    )
    await rig.updater.settle()
    assert (await rig.store.contact("c-00000000000000c1") or {})["held"] is True
    assert "contact-c-00000000000000c1" in rig.sent
    rig.executive.fleet = [{**status("SC-1"), "passplan_mode": "paused"}]
    rig.sent.clear()
    pause = {**record, "action": "passplan.pause", "selection_id": "S1"}
    await rig.updater.handle(event(events.OPERATOR_ACTION_RECORD, pause), None)
    await rig.updater.settle()
    assert (await rig.store.status("SC-1") or {})["passplan_mode"] == "paused"
    assert {"spacecraft-SC-1", "spacecraft-list"} <= set(rig.sent)
    rig.executive.add(
        contact("c-00000000000000c1", activities=[{"activity_id": "t1", "approval": "requested"}])
    )
    request = {
        "scid": "SC-1",
        "contact_execution_id": "ce-c-00000000000000c1",
        "contact_id": "c-00000000000000c1",
        "approval_id": "AP1",
        "activity_id": "t1",
        "procedure_id": "p1",
        "deadline": at(60),
    }
    await rig.updater.handle(event(events.APPROVAL_REQUEST, request), None)
    await rig.updater.settle()
    assert (await rig.store.contact("c-00000000000000c1") or {})["activities"][0][
        "approval"
    ] == "requested"


def test_times_are_rfc3339_with_milliseconds() -> None:
    assert format_time(datetime(2030, 1, 1, tzinfo=UTC)) == "2030-01-01T00:00:00.000Z"


# ---------------------------------------------------------------------------- a big fleet (#45)

FLEET = 200


class Counted:
    """Counts the Redis round trips and the status hashes written."""

    def __init__(self, rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls = 0
        self.hsets = 0
        self.pipelines_before = rig.redis.pipelines
        redis = rig.redis
        for name in ("get", "set", "hgetall", "hget", "hset", "smembers", "sadd", "zrange"):
            monkeypatch.setattr(redis, name, self._counted(getattr(redis, name)))
        pipeline = type(redis).pipeline

        def counted_pipeline(*args: Any, **kwargs: Any) -> Any:
            pipe = pipeline(redis, *args, **kwargs)
            hset = pipe.hset

            def counted_hset(*a: Any, **k: Any) -> Any:
                self.hsets += 1
                return hset(*a, **k)

            pipe.hset = counted_hset  # type: ignore[method-assign]
            return pipe

        monkeypatch.setattr(redis, "pipeline", counted_pipeline)

    def _counted(self, call: Any) -> Any:
        async def counted(*args: Any, **kwargs: Any) -> Any:
            self.calls += 1
            return await call(*args, **kwargs)

        return counted

    def trips(self, rig: Rig) -> int:
        return self.calls + rig.redis.pipelines - self.pipelines_before


async def test_a_status_refresh_of_a_big_fleet_takes_two_round_trips_and_writes_the_changes(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.executive.fleet = [status(f"zz-test-{n:03}") for n in range(FLEET)]
    await rig.updater.load()
    counted = Counted(rig, monkeypatch)
    await rig.updater.apply_statuses(rig.executive.fleet)
    assert (counted.trips(rig), counted.hsets) == (1, 0)  # nothing changed: one read
    assert "spacecraft-list" not in rig.sent
    rig.executive.fleet[7] = {**status("zz-test-007"), "passplan_mode": "paused"}
    await rig.updater.apply_statuses(rig.executive.fleet)
    assert (counted.trips(rig), counted.hsets) == (3, 1)  # one read, one write of one hash
    assert {"spacecraft-zz-test-007", "spacecraft-list"} <= set(rig.sent)
    assert "spacecraft-zz-test-008" not in rig.sent
    assert (await rig.store.status("zz-test-007") or {})["passplan_mode"] == "paused"
    statuses = await rig.store.statuses()
    assert len(statuses) == FLEET
    assert statuses[7]["passplan_mode"] == "paused"


async def test_schedule_events_of_a_big_fleet_share_paced_fleet_reads(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The work per event doesn't grow with the fleet: forecasts for every spacecraft,
    arriving over about 0.5 s, read /v1/spacecraft at most once per pacing interval."""
    rig.executive.fleet = [status(f"zz-test-{n:03}") for n in range(FLEET)]
    rig.updater.statuses_every_s = 0.2
    await rig.updater.load()
    rig.executive.calls.clear()
    counted = Counted(rig, monkeypatch)
    loop = asyncio.get_running_loop()
    began = loop.time()
    for n in range(FLEET):
        body = {"scid": f"zz-test-{n:03}", "computed_at": at(n), "contacts": []}
        await rig.updater.handle(event(events.FORECAST_UPDATE, body), None)
        if n % 20 == 19:
            await asyncio.sleep(0.05)
    await rig.updater.settle()
    took = loop.time() - began
    fleet_reads = [c for c in rig.executive.calls if c[0] == "spacecraft"]
    assert 1 <= len(fleet_reads) <= took / 0.2 + 2
    assert counted.hsets == 0  # no status changed
    # per event: the upcoming list's read and write and the forecast's check, a few trips
    assert counted.trips(rig) / FLEET < 8


async def test_an_event_applied_late_is_logged_once_per_interval(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO")
    await rig.updater.load()
    wall = rig.clock.wall
    assert isinstance(wall, ManualWallClock)

    class Record:
        topic, partition, offset = "passplan.alert.v1", 0, 1

        def __init__(self, seconds_ago: float) -> None:
            self.timestamp = int((wall.now().timestamp() - seconds_ago) * 1000)

    def lagging() -> list[Any]:
        return [r for r in caplog.records if getattr(r, "event.action", "") == "apply-lagging"]

    wall.advance(5)
    await rig.updater.handle(event("unknown.v1", {}), Record(0.5))
    assert lagging() == []
    await rig.updater.handle(event("unknown.v1", {}), Record(2.5))
    assert len(lagging()) == 1
    assert getattr(lagging()[0], "event.duration") == 2_500_000_000
    assert lagging()[0].levelname == "WARNING"
    await rig.updater.handle(event("unknown.v1", {}), Record(3))
    assert len(lagging()) == 1  # within the interval: counted, not logged
    wall.advance(11)
    await rig.updater.handle(event("unknown.v1", {}), Record(1.5))
    assert len(lagging()) == 2
    assert lagging()[1].details["late"] == 2  # type: ignore[attr-defined]
    # an event older than the start-up load counts from the load
    wall.advance(11)
    rig.updater._loaded_at = wall.now().timestamp()
    await rig.updater.handle(event("unknown.v1", {}), Record(600))
    assert len(lagging()) == 2


# ---------------------------------------------------------------------------- the contact timeline


def finished(contact_id: str, scid: str = "SC-1", **extra: Any) -> dict[str, Any]:
    """A contact that ended half an hour before T0."""
    values = {
        "state": "complete",
        "aos": at(-1800),
        "los": at(-1200),
        "start_at": at(-1920),
        "stop_at": at(-1080),
        "result": "pass",
    }
    values.update(extra)
    return contact(contact_id, scid, **values)


def activity(activity_id: str, procedure: str, **extra: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "activity_id": activity_id,
        "kind": "template",
        "procedure_id": procedure,
        "earliest_start": at(0),
        "expected_duration_s": 60,
        "state": "planned",
    }
    values.update(extra)
    return values


def plan(contact_id: str, *names: str, start: float = 1200) -> dict[str, Any]:
    """A forecast contact whose activities ``a1``, ``a2``, ... start a minute apart."""
    return {
        "contact_id": contact_id,
        "activities": [
            {
                "activity_id": f"a{n + 1}",
                "kind": "template",
                "procedure_id": name,
                "projected_start": at(start + 60 * n),
                "projected_end": at(start + 60 * n + 50),
            }
            for n, name in enumerate(names)
        ],
    }


def reads(*items: dict[str, Any], **kwargs: Any) -> Reads:
    return Reads(
        items=[{k: v for k, v in i.items() if k not in ("tasks", "activities")} for i in items],
        details=kwargs.get(
            "details", {i["contact_id"]: i for i in items if i["state"] != "scheduled"}
        ),
        forecasts=kwargs.get("forecasts", {}),
        paused=kwargs.get("paused", set()),
    )


@pytest.mark.req("REQ-066")
def test_the_timeline_window_comes_from_the_query() -> None:
    assert Window.of({}) == Window(1, "h", 1, "h")
    assert Window.of({"before": "3", "before_unit": "n", "after": "2"}) == Window(3, "n", 2, "h")
    assert Window.of({"before": "x", "after": "-1", "after_unit": "bad"}) == Window()
    assert Window.of({"before": "25"}).before == 1
    assert Window.of({"before": "25", "before_unit": "n"}).before == 25


@pytest.mark.req("REQ-066")
def test_the_timeline_selects_by_hours_or_by_contacts() -> None:
    now = T0
    past = [finished(f"c-p{n}", stop_at=at(-600 * n), aos=at(-600 * n - 700)) for n in (1, 2, 7)]
    active = contact("c-a1", aos=at(-60), los=at(500), start_at=at(-180), stop_at=at(620))
    later = [
        contact(f"c-u{n}", state="scheduled", aos=at(1000 * n), los=at(1000 * n + 400))
        for n in (1, 2, 4)
    ]
    items = [*past, active, *later]
    by_hours = [c["contact_id"] for c in select(items, Window(), now)]
    assert by_hours == ["c-p2", "c-p1", "c-a1", "c-u1", "c-u2"]
    by_count = [c["contact_id"] for c in select(items, Window(1, "n", 1, "n"), now)]
    assert by_count == ["c-p1", "c-a1", "c-u1"]
    assert [c["contact_id"] for c in select(items, Window(0, "n", 0, "n"), now)] == ["c-a1"]


@pytest.mark.req("REQ-066")
def test_timeline_rows_show_results_with_their_reason() -> None:
    passed = finished(
        "c-pass",
        activities=[activity("a1", "gep-check", state="complete", result="pass")],
        tasks=[
            task(
                "T1",
                "a1",
                state="complete",
                result="pass",
                step=2,
                step_count=2,
                started_at=at(-1700),
            )
        ],
    )
    failed = finished(
        "c-fail",
        result="fail",
        reason="template activity failed",
        activities=[
            activity("a1", "health-check", state="complete", result="fail"),
            activity("a2", "tx-off", state="complete", result="cancelled"),
        ],
        tasks=[
            task(
                "T1",
                "a1",
                state="complete",
                result="fail",
                failed_step=3,
                step=3,
                step_count=4,
                started_at=at(-1700),
            )
        ],
    )
    cancelled = finished("c-cancel", state="cancelled", result=None, reason="cancelled by ops")
    skipped = finished("c-skip", result="skipped", reason="paused")
    built = build_rows(reads(passed, failed, cancelled, skipped), T0)
    rows = {r["contact_id"]: r for r in built["rows"]}
    assert rows["c-pass"]["label"] == "complete"
    assert rows["c-pass"]["result"] == "pass"
    assert rows["c-pass"]["reason"] == ""
    assert [(m["procedure"], m["state"]) for m in rows["c-pass"]["marks"]] == [
        ("gep-check", "pass")
    ]
    assert (rows["c-pass"]["ran"], rows["c-pass"]["total"]) == (1, 1)
    assert rows["c-fail"]["result"] == "fail"
    assert rows["c-fail"]["reason"] == "health-check failed at step 3/4"
    assert [m["state"] for m in rows["c-fail"]["marks"]] == ["fail", "notrun"]
    assert (rows["c-fail"]["ran"], rows["c-fail"]["total"]) == (1, 2)
    assert rows["c-cancel"]["label"] == "complete"
    assert (rows["c-cancel"]["result"], rows["c-cancel"]["reason"]) == (
        "cancelled",
        "cancelled by ops",
    )
    assert (rows["c-skip"]["result"], rows["c-skip"]["reason"]) == ("skipped", "paused")
    assert built["failed"] == 1
    assert built["now_index"] == 4


@pytest.mark.req("REQ-066")
def test_timeline_rows_show_the_running_step_and_paused() -> None:
    running = contact(
        "c-run",
        aos=at(-60),
        los=at(500),
        start_at=at(-180),
        stop_at=at(620),
        activities=[
            activity("a1", "gep-check", state="complete", result="pass"),
            activity("a2", "health-check", state="executing"),
            activity("a3", "tx-off"),
        ],
        tasks=[
            task(
                "T1",
                "a1",
                state="complete",
                result="pass",
                step=2,
                step_count=2,
                started_at=at(-150),
            ),
            task("T2", "a2", state="running", step=2, step_count=4, started_at=at(-30)),
        ],
    )
    held = {**running, "contact_id": "c-held", "scid": "SC-2", "held": True}
    other = {**running, "contact_id": "c-other", "scid": "SC-3"}
    forecast = {"contacts": [plan("c-run", "gep-check", "health-check", "tx-off", start=-100)]}
    built = build_rows(
        reads(running, held, other, forecasts={"SC-1": forecast}, paused={"SC-3"}), T0
    )
    rows = {r["contact_id"]: r for r in built["rows"]}
    row = rows["c-run"]
    assert row["label"] == "active"
    assert row["group"] == "active"
    assert [m["state"] for m in row["marks"]] == ["pass", "running", "forecast"]
    assert row["running"]["procedure"] == "health-check"
    assert (row["running"]["step"], row["running"]["steps"]) == (2, 4)
    assert (row["ran"], row["total"]) == (2, 3)
    assert row["track"]["now"] is not None
    assert 0 < row["track"]["now"] < 100
    assert rows["c-held"]["label"] == "paused"
    assert rows["c-other"]["label"] == "paused"


@pytest.mark.req("REQ-066")
@pytest.mark.req("REQ-056")
def test_upcoming_timeline_rows_show_their_forecast() -> None:
    soon = contact(
        "c-soon", state="scheduled", aos=at(1200), los=at(1800), start_at=at(1080), stop_at=at(1920)
    )
    unknown = contact(
        "c-unk",
        "SC-2",
        "scheduled",
        aos=at(1300),
        los=at(1900),
        start_at=at(1180),
        stop_at=at(2020),
    )
    forecast = {"contacts": [plan("c-soon", "gep-check", "tx-on")]}
    rows = build_rows(reads(soon, unknown, forecasts={"SC-1": forecast}), T0)["rows"]
    assert [m["state"] for m in rows[0]["marks"]] == ["forecast", "forecast"]
    assert (rows[0]["ran"], rows[0]["total"], rows[0]["known"]) == (0, 2, True)
    assert rows[0]["marks"][0]["pos"] == pytest.approx(120 / 840 * 100, abs=0.01)
    assert (rows[1]["marks"], rows[1]["known"]) == ([], False)


@pytest.mark.req("REQ-066")
def test_the_timeline_page_lists_contacts_around_now(ui: Ui) -> None:
    past = finished("c-00000000000000a1", activities=[], tasks=[])
    active = contact(
        "c-00000000000000a2", aos=at(-60), los=at(500), start_at=at(-180), stop_at=at(620)
    )
    soon = contact(
        "c-00000000000000a3",
        state="scheduled",
        aos=at(1200),
        los=at(1800),
        start_at=at(1080),
        stop_at=at(1920),
    )
    far = contact("c-00000000000000a4", state="scheduled", aos=at(9000), los=at(9600))
    for one in (past, active, soon, far):
        ui.executive.add(one)
    ui.executive.forecasts["SC-1"] = {
        "scid": "SC-1",
        "contacts": [plan(soon["contact_id"], "tx-on")],
    }
    doc = ui.page("/active-beta")
    assert "/active-beta" in doc.links
    assert "action-bar" not in doc.by_id
    rows = [i for i in doc.order if i.startswith("tl-c-") or i == "timeline-now"]
    assert rows == [
        "tl-c-00000000000000a1",
        "tl-c-00000000000000a2",
        "timeline-now",
        "tl-c-00000000000000a3",
    ]
    assert doc.by_id["tl-c-00000000000000a1"]["data-state"] == "complete"
    assert doc.by_id["tl-c-00000000000000a2"]["data-state"] == "active"
    assert doc.by_id["tl-c-00000000000000a3"]["data-total"] == "1"
    assert "/static/timeline.js" in doc.scripts
    assert ui.put(ui.store.forecast("SC-1")) is not None
    fragment = parse(ui.client.get("/fragments/timeline", params={"after": "0"}).text)
    assert "tl-c-00000000000000a3" not in fragment.by_id
    assert "timeline-now" in fragment.by_id


@pytest.mark.req("REQ-066")
def test_the_timeline_shows_a_contact_without_its_detail(ui: Ui) -> None:
    """A contact passplan-executive can't give the detail of keeps its row, without marks."""
    past = finished("c-00000000000000b1")
    ui.executive.add(past)

    async def missing(contact_id: str, *, user: Mapping[str, str] | None = None) -> Any:
        raise ExecutiveError("down")

    ui.executive.contact = missing  # type: ignore[method-assign]
    doc = ui.page("/active-beta")
    assert doc.by_id["tl-c-00000000000000b1"]["data-total"] == "0"


@pytest.mark.req("REQ-066")
@pytest.mark.req("REQ-053")
def test_the_hub_tells_the_timeline_what_changed() -> None:
    async def run() -> list[str]:
        hub = Hub()
        stream = hub.stream(lambda: False, poll_s=0.01)
        await stream.__anext__()
        hub.send("contact-c-1")
        hub.send("alerts")
        hub.send("forecast-SC-1", "upcoming")
        got = [await stream.__anext__() for _ in range(6)]
        await stream.aclose()
        return got

    names = [chunk.split("\n")[0].removeprefix("event: ") for chunk in asyncio.run(run())]
    assert names == ["contact-c-1", "timeline", "alerts", "forecast-SC-1", "upcoming", "timeline"]
