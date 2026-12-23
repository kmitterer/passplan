"""The read routes (design.md §4.8) and startup reconciliation (REQ-062), without I/O."""

from __future__ import annotations

import asyncio
import itertools
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from contracts import (
    ContactScheduleUpdate,
    ProcedureUpdate,
    TaskExecute,
    TemplateUpdate,
    events,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient
from passplan_executive import engine, reconcile
from passplan_executive.api import faults_router, router
from passplan_executive.domain import (
    Catalog,
    DynamicApproval,
    Procedure,
    Spacecraft,
    Telemetry,
    Template,
    UploadedLoad,
)
from passplan_executive.forecaster import Forecaster
from service_kit.fakes import FakeRedis
from service_kit.problem import install_problem_handlers
from service_kit.redis_keys import Executive as Keys
from simclock import Anchor, ManualWallClock, SimClock

T0 = datetime(2030, 1, 1, tzinfo=UTC)
AOS = T0 + timedelta(hours=1)


def _catalog() -> Catalog:
    catalog = Catalog()
    for pid, scope, duration in (("gep-check", "ground", 10), ("tx-on", "spacecraft", 20)):
        catalog.procedures[pid] = Procedure.from_update(
            ProcedureUpdate(
                procedure_id=pid,
                version=1,
                revision="c" * 64,
                description=pid,
                scope=scope,
                arguments=[],
                constraints=[],
                expected_duration_s=duration,
                hazardous=False,
            )
        )
    document = TemplateUpdate.model_validate(
        {
            "contact_type": "nominal",
            "version": 1,
            "revision": "d" * 64,
            "description": "two activities",
            "activities": [
                {
                    "activity_id": "gep-check",
                    "procedure_id": "gep-check",
                    "arguments": {},
                    "earliest_start": {"ref": "aos", "offset_s": -30},
                },
                {
                    "activity_id": "tx-on",
                    "procedure_id": "tx-on",
                    "arguments": {},
                    "earliest_start": {"ref": "aos", "offset_s": 30},
                },
            ],
            "dynamic_window": {
                "start": {"ref": "aos", "offset_s": 60},
                "end": {"ref": "los", "offset_s": -60},
            },
        }
    )
    catalog.templates["nominal"] = Template("nominal", 1, document)
    return catalog


def _schedule(*aos_minutes: tuple[str, datetime, str]) -> ContactScheduleUpdate:
    return ContactScheduleUpdate.model_validate(
        {
            "scid": "101",
            "schedule_version": 1,
            "horizon": {"start": T0.isoformat(), "end": (T0 + timedelta(days=1)).isoformat()},
            "contacts": [
                {
                    "contact_id": cid,
                    "antenna": "SVB-1",
                    "aos": aos.isoformat(),
                    "los": (aos + timedelta(minutes=10)).isoformat(),
                    "contact_type": ctype,
                }
                for cid, aos, ctype in aos_minutes
            ],
        }
    )


class FakeExecutive:
    def __init__(self, sc: Spacecraft, catalog: Catalog) -> None:
        self.fleet = {sc.scid: sc}
        self.catalog = catalog
        self.ready = asyncio.Event()
        self.ready.set()


class FakeRelay:
    def __init__(self) -> None:
        self.held = False

    def hold(self) -> None:
        self.held = True

    def release(self) -> None:
        self.held = False


def _ids() -> Any:
    counter = itertools.count(1)
    return lambda: f"id-{next(counter)}"


@pytest.fixture
def built() -> tuple[Spacecraft, Catalog, engine.Ctx]:
    sc, catalog = Spacecraft("101"), _catalog()
    ctx = engine.Ctx(sc, catalog, T0, _ids())
    engine.apply_schedule(
        ctx,
        _schedule(
            ("c-0000010100000001", AOS, "nominal"),
            ("c-0000010100000002", AOS + timedelta(hours=2), "nominal"),
            ("c-0000010100000003", AOS + timedelta(hours=4), "missing"),
        ),
    )
    return sc, catalog, ctx


class FakeProducer:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, Any]] = []
        self.fail = False

    async def publish(self, topic: str, key: str, event: Any) -> None:
        if self.fail:
            raise ConnectionError("broker down")
        self.sent.append((topic, key, event))


def _clock(at: datetime = T0) -> SimClock:
    clock = SimClock(ManualWallClock(at))
    clock.set_anchor(Anchor(sim_epoch=at, wall_anchor=at, speed=1, paused=True, clock_version=1))
    return clock


def _forecaster(
    sc: Spacecraft, catalog: Catalog, producer: FakeProducer | None = None, redis: Any = None
) -> Forecaster:
    ready = asyncio.Event()
    ready.set()
    return Forecaster(
        lambda: {sc.scid: sc},
        lambda: catalog,
        ready,
        producer or FakeProducer(),
        _clock(),
        redis=redis,
        settle_s=0,
    )


def _client(sc: Spacecraft, catalog: Catalog, *, faults: bool = False) -> TestClient:
    app = FastAPI()
    app.state.forecaster = _forecaster(sc, catalog)
    install_problem_handlers(app)
    app.include_router(router)
    if faults:
        app.include_router(faults_router)
    app.state.executive = FakeExecutive(sc, catalog)
    app.state.relay = FakeRelay()
    return TestClient(app)


def test_contacts_list_views_and_filters(built: tuple[Spacecraft, Catalog, engine.Ctx]) -> None:
    sc, catalog, _ = built
    client = _client(sc, catalog)
    everything = client.get("/v1/contacts").json()["contacts"]
    assert [(c["contact_id"], c["state"]) for c in everything] == [
        ("c-0000010100000001", "scheduled"),
        ("c-0000010100000002", "scheduled"),
        ("c-0000010100000003", "rejected"),
    ]
    first = everything[0]
    assert set(first) == {
        "scid",
        "contact_id",
        "contact_execution_id",
        "contact_type",
        "antenna",
        "aos",
        "los",
        "start_at",
        "stop_at",
        "state",
        "schedule_version",
    }
    assert first["start_at"] == "2030-01-01T00:58:00.000Z"
    upcoming = client.get("/v1/contacts", params={"view": "upcoming"}).json()["contacts"]
    assert [c["contact_id"] for c in upcoming] == ["c-0000010100000001", "c-0000010100000002"]
    window = {"view": "upcoming", "from": (AOS + timedelta(minutes=1)).isoformat()}
    assert [
        c["contact_id"] for c in client.get("/v1/contacts", params=window).json()["contacts"]
    ] == ["c-0000010100000002"]
    assert client.get("/v1/contacts", params={"scid": "999"}).json() == {"contacts": []}
    assert client.get("/v1/contacts", params={"view": "nope"}).status_code == 422


def test_contact_detail_and_unknown(built: tuple[Spacecraft, Catalog, engine.Ctx]) -> None:
    sc, catalog, _ = built
    client = _client(sc, catalog)
    detail = client.get("/v1/contacts/c-0000010100000001").json()
    assert detail["dynamic_window"] == {
        "start": "2030-01-01T01:01:00.000Z",
        "end": "2030-01-01T01:09:00.000Z",
    }
    assert [(a["activity_id"], a["kind"], a["state"]) for a in detail["activities"]] == [
        ("gep-check", "template", "planned"),
        ("tx-on", "template", "planned"),
    ]
    assert detail["tasks"] == []
    rejected = client.get("/v1/contacts/c-0000010100000003").json()
    assert rejected["reason"] == "no template for contact type missing"
    missing = client.get("/v1/contacts/c-0000010100000099")
    assert missing.status_code == 404
    assert missing.headers["content-type"].startswith("application/problem+json")


@pytest.mark.req("REQ-023")
def test_the_detail_shows_a_contacts_dynamic_approvals(
    built: tuple[Spacecraft, Catalog, engine.Ctx],
) -> None:
    """A hazardous dynamic activity with an approval for this contact gets a row, so the
    approval can be decided before the contact starts (BD-101)."""
    sc, catalog, _ = built
    first = sc.by_contact_id("c-0000010100000001")
    assert first is not None
    first.dynamic_approvals = [DynamicApproval("AP-1", "HZ", "tx-on", "denied")]
    first.refusals["HZ"] = "approval-denied"
    detail = _client(sc, catalog).get("/v1/contacts/c-0000010100000001").json()
    row = detail["activities"][-1]
    assert {k: row[k] for k in ("activity_id", "kind", "state", "hazardous")} == {
        "activity_id": "HZ",
        "kind": "dynamic",
        "state": "planned",
        "hazardous": True,
    }
    assert (row["approval_id"], row["approval"], row["reason"]) == (
        "AP-1",
        "denied",
        "approval-denied",
    )


@pytest.mark.req("REQ-051")
def test_an_active_contact_has_its_time_to_los(
    built: tuple[Spacecraft, Catalog, engine.Ctx],
) -> None:
    sc, catalog, ctx = built
    contact = sc.by_contact_id("c-0000010100000001")
    assert contact is not None
    now = contact.aos + timedelta(seconds=100)
    engine.evaluate(engine.Ctx(sc, catalog, now, ctx.new_id))
    assert contact.phase == "active"
    client = _client(sc, catalog)
    client.app.state.runtime = SimpleNamespace(clock=_clock(now))  # type: ignore[attr-defined]
    detail = client.get("/v1/contacts/c-0000010100000001").json()
    assert detail["los_remaining_s"] == (contact.los - now).total_seconds()
    assert detail["held"] is False
    assert "los_remaining_s" not in client.get("/v1/contacts/c-0000010100000002").json()


@pytest.mark.req("REQ-011")
def test_spacecraft_list(built: tuple[Spacecraft, Catalog, engine.Ctx]) -> None:
    sc, catalog, _ = built
    body = _client(sc, catalog).get("/v1/spacecraft").json()
    assert body == {
        "spacecraft": [
            {
                "scid": "101",
                "passplan_mode": "operating",
                "dynamic_list_mode": "automated",
                "paused": False,
                "contact_schedule_version": 1,
                "commanding": "free",
                "expired_loads": [],
            }
        ]
    }
    sc.telemetry = Telemetry(sampled_at=T0, values={"schedule_version": 4})
    (view,) = _client(sc, catalog).get("/v1/spacecraft").json()["spacecraft"]
    assert (view["schedule_version"], view["contact_schedule_version"]) == (4, 1)
    assert "uploaded_load" not in view  # before the first upload (BD-107)
    sc.uploaded_load = UploadedLoad(5, "2030-01-02", "L1", T0, not_active_alerted=True)
    expected = {
        "schedule_version": 5,
        "load_date": "2030-01-02",
        "activity_id": "L1",
        "uploaded_at": "2030-01-01T00:00:00Z",
    }
    (view,) = _client(sc, catalog).get("/v1/spacecraft").json()["spacecraft"]
    assert view["uploaded_load"] == expected


def test_the_fault_hook_holds_and_releases_the_outbox(
    built: tuple[Spacecraft, Catalog, engine.Ctx],
) -> None:
    sc, catalog, _ = built
    client = _client(sc, catalog, faults=True)
    assert client.post("/v1/faults", json={"kind": "hold-outbox"}).json() == {
        "kind": "hold-outbox",
        "outbox_held": True,
    }
    assert client.post("/v1/faults", json={"kind": "release-outbox"}).json()["outbox_held"] is False
    assert client.post("/v1/faults", json={"kind": "drop-database"}).status_code == 422
    assert _client(sc, catalog).post("/v1/faults", json={"kind": "hold-outbox"}).status_code in (
        404,
        405,
    )


@pytest.mark.req("REQ-062")
def test_reconcile_applies_a_finish_that_was_missed(
    built: tuple[Spacecraft, Catalog, engine.Ctx],
) -> None:
    sc, catalog, _ = built
    ctx = engine.Ctx(sc, catalog, AOS - timedelta(seconds=30), _ids())
    engine.evaluate(ctx)
    (execute,) = [o.payload for o in ctx.fx.events if isinstance(o.payload, TaskExecute)]
    views = {
        execute.execution_id: {
            "execution_id": execute.execution_id,
            "task_id": execute.task_id,
            "scid": "101",
            "state": "complete",
            "step": 2,
            "step_count": 2,
            "result": "pass",
            "message": "completed 2 steps",
            "requested_at": "2030-01-01T00:59:30.000Z",
        }
    }

    async def lookup(execution_id: str) -> dict[str, Any] | None:
        return views.get(execution_id)

    fetched = asyncio.run(reconcile.fetch(sc, lookup))
    assert fetched == views
    later = engine.Ctx(sc, catalog, AOS - timedelta(seconds=20), _ids())
    reconcile.apply(later, fetched)
    contact = sc.by_contact_id("c-0000010100000001")
    assert contact is not None
    assert contact.tasks[0].result == "pass"
    assert [o.event_type for o in later.fx.events] == [events.TASK_COMPLETE]


def test_reconcile_moves_a_running_task_on_and_skips_unknown_ones(
    built: tuple[Spacecraft, Catalog, engine.Ctx],
) -> None:
    sc, catalog, _ = built
    ctx = engine.Ctx(sc, catalog, AOS - timedelta(seconds=30), _ids())
    engine.evaluate(ctx)
    contact = sc.by_contact_id("c-0000010100000001")
    assert contact is not None
    task = contact.tasks[0]

    async def lookup(execution_id: str) -> dict[str, Any] | None:
        return {"task_id": task.task_id, "state": "running", "step": 1, "step_count": 2}

    async def unknown(execution_id: str) -> dict[str, Any] | None:
        return None

    assert asyncio.run(reconcile.fetch(sc, unknown)) == {}
    reconcile.apply(engine.Ctx(sc, catalog, AOS, _ids()), asyncio.run(reconcile.fetch(sc, lookup)))
    assert task.state == "running.executing"
    assert contact.executions[task.current_execution_id].step == 1


@pytest.mark.req("REQ-055")
@pytest.mark.req("REQ-056")
@pytest.mark.tc("TC-42")
def test_the_forecast_route(built: tuple[Spacecraft, Catalog, engine.Ctx]) -> None:
    sc, catalog, _ = built
    client = _client(sc, catalog)
    body = client.get("/v1/spacecraft/101/forecast").json()
    assert body["scid"] == "101"
    assert [c["contact_id"] for c in body["contacts"]] == [
        "c-0000010100000001",
        "c-0000010100000002",
    ]
    first = body["contacts"][0]["activities"][0]
    assert first == {
        "activity_id": "gep-check",
        "kind": "template",
        "procedure_id": "gep-check",
        "projected_start": "2030-01-01T00:59:30.000Z",
        "projected_end": "2030-01-01T00:59:40.000Z",
        "running": False,
        "scope": "ground",
        "hazardous": False,
    }
    missing = client.get("/v1/spacecraft/999/forecast")
    assert missing.status_code == 404


@pytest.mark.req("REQ-055")
@pytest.mark.req("REQ-056")
def test_the_forecaster_publishes_marked_spacecraft_on_the_forecast_topic(
    built: tuple[Spacecraft, Catalog, engine.Ctx],
) -> None:
    sc, catalog, _ = built
    producer, redis = FakeProducer(), FakeRedis()
    forecaster = _forecaster(sc, catalog, producer, redis)

    async def scenario() -> None:
        await forecaster.start()
        for _ in range(50):
            if producer.sent:
                break
            await asyncio.sleep(0.01)
        await forecaster.stop()

    asyncio.run(scenario())
    assert len(producer.sent) == 1  # every spacecraft once at start-up
    topic, key, event = producer.sent[0]
    assert (topic, key) == ("passplan.forecast.v1", "101")
    assert event.type == events.FORECAST_UPDATE
    assert event.data["scid"] == "101"
    assert redis.strings[Keys.forecast_cache("101")]
    assert forecaster.latest["101"].contacts


def test_a_forecast_that_cant_be_published_stays_marked(
    built: tuple[Spacecraft, Catalog, engine.Ctx],
) -> None:
    sc, catalog, _ = built
    producer = FakeProducer()
    producer.fail = True
    forecaster = _forecaster(sc, catalog, producer)
    forecaster.mark("101")
    assert asyncio.run(forecaster.publish_marked()) is False
    producer.fail = False
    assert asyncio.run(forecaster.publish_marked()) is True
    assert [k for _, k, _ in producer.sent] == ["101"]
