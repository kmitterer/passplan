"""The operator routes (design.md §2.3, §4.9): roles, answers, records, Idempotency-Key."""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from contracts import (
    ContactScheduleUpdate,
    ProcedureUpdate,
    TemplateUpdate,
    events,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient
from passplan_executive import engine
from passplan_executive.domain import Catalog, Procedure, Spacecraft, Template
from passplan_executive.operator_api import router
from service_kit.bodies import lenient_body_models
from service_kit.problem import install_problem_handlers
from simclock import Anchor, ManualWallClock, SimClock

T0 = datetime(2030, 1, 1, tzinfo=UTC)
AOS = T0 + timedelta(hours=1)
CID = "c-0000010100000001"
OPERATOR = {"X-Demo-User": "op-1", "X-Demo-Role": "operator"}
LEAD = {"X-Demo-User": "lead-1", "X-Demo-Role": "ops-lead"}


def _catalog() -> Catalog:
    catalog = Catalog()
    for pid, scope, hazardous in (
        ("gep-check", "ground", False),
        ("tx-on", "spacecraft", False),
        ("burn", "spacecraft", True),
    ):
        catalog.procedures[pid] = Procedure.from_update(
            ProcedureUpdate(
                procedure_id=pid,
                version=1,
                revision="c" * 64,
                description=pid,
                scope=scope,
                arguments=[],
                constraints=[],
                expected_duration_s=10,
                hazardous=hazardous,
            )
        )
    document = TemplateUpdate.model_validate(
        {
            "contact_type": "nominal",
            "version": 1,
            "revision": "d" * 64,
            "description": "three activities",
            "activities": [
                {
                    "activity_id": a,
                    "procedure_id": a,
                    "arguments": {},
                    "earliest_start": {"ref": "aos", "offset_s": o},
                }
                for a, o in (("gep-check", -30), ("tx-on", 30), ("burn", 60))
            ],
            "dynamic_window": {
                "start": {"ref": "aos", "offset_s": 60},
                "end": {"ref": "los", "offset_s": -60},
            },
        }
    )
    catalog.templates["nominal"] = Template("nominal", 1, document)
    return catalog


class FakeExecutive:
    """Applies a request at a fixed simulated time and keeps what it published."""

    def __init__(self, sc: Spacecraft, catalog: Catalog, now: datetime) -> None:
        self.fleet = {sc.scid: sc}
        self.catalog = catalog
        self.now = now
        self.ready = asyncio.Event()
        self.ready.set()
        self.published: list[engine.Outgoing] = []
        counter = itertools.count(1)
        self._ids = lambda: f"x-{next(counter)}"

    async def operate(self, scid: str, fn: Callable[[engine.Ctx], Any]) -> Any:
        sc = self.fleet.setdefault(scid, Spacecraft(scid))
        ctx = engine.Ctx(sc, self.catalog, self.now, self._ids)
        result = fn(ctx)
        self.published.extend(ctx.fx.events)
        return result

    def records(self) -> list[Any]:
        return [o.payload for o in self.published if o.event_type == events.OPERATOR_ACTION_RECORD]


@pytest.fixture
def setup() -> tuple[TestClient, FakeExecutive]:
    sc, catalog = Spacecraft("101"), _catalog()
    counter = itertools.count(1)
    ctx = engine.Ctx(sc, catalog, T0, lambda: f"id-{next(counter)}")
    engine.apply_schedule(
        ctx,
        ContactScheduleUpdate.model_validate(
            {
                "scid": "101",
                "schedule_version": 1,
                "horizon": {"start": T0.isoformat(), "end": (T0 + timedelta(days=1)).isoformat()},
                "contacts": [
                    {
                        "contact_id": CID,
                        "antenna": "SVB-1",
                        "aos": AOS.isoformat(),
                        "los": (AOS + timedelta(minutes=10)).isoformat(),
                        "contact_type": "nominal",
                    }
                ],
            }
        ),
    )
    now = AOS + timedelta(seconds=5)
    engine.evaluate(engine.Ctx(sc, catalog, now, ctx.new_id))  # active; approval requested
    executive = FakeExecutive(sc, catalog, now)
    clock = SimClock(ManualWallClock(now))
    clock.set_anchor(Anchor(sim_epoch=now, wall_anchor=now, speed=1, paused=True, clock_version=1))
    app = FastAPI()
    install_problem_handlers(app)
    app.include_router(router)
    app.state.executive = executive
    app.state.runtime = SimpleNamespace(clock=clock)
    return TestClient(app), executive


def test_request_bodies_refuse_unknown_fields(setup: tuple[TestClient, FakeExecutive]) -> None:
    client, executive = setup
    assert lenient_body_models(client.app) == []  # type: ignore[arg-type]
    r = client.post(f"/v1/contacts/{CID}/hold", json={"why": "x"}, headers=OPERATOR)
    assert r.status_code == 422
    assert executive.published == []


@pytest.mark.req("REQ-054")
@pytest.mark.parametrize(
    "headers",
    [{}, {"X-Demo-Role": "operator"}, {"X-Demo-User": "u", "X-Demo-Role": "admin"}],
)
def test_a_request_without_an_allowed_role_is_403(
    setup: tuple[TestClient, FakeExecutive], headers: dict[str, str]
) -> None:
    client, executive = setup
    r = client.post(f"/v1/contacts/{CID}/hold", json={}, headers=headers)
    assert r.status_code == 403
    assert r.headers["content-type"].startswith("application/problem+json")
    assert executive.published == []


@pytest.mark.req("REQ-054")
@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/v1/selections/pause", {"scids": ["101"]}),
        ("POST", "/v1/selections/resume", {"scids": ["101"]}),
        ("POST", "/v1/approvals/x-1/grant", {}),
        ("POST", "/v1/approvals/x-1/deny", {}),
    ],
)
def test_only_the_ops_lead_pauses_resumes_grants_and_denies(
    setup: tuple[TestClient, FakeExecutive], method: str, path: str, body: dict[str, Any]
) -> None:
    client, executive = setup
    r = client.request(method, path, json=body, headers=OPERATOR)
    assert r.status_code == 403
    assert executive.published == []
    assert executive.fleet["101"].passplan_mode == "operating"


def test_an_unknown_id_is_404(setup: tuple[TestClient, FakeExecutive]) -> None:
    client, _ = setup
    for path, body in (
        ("/v1/contacts/c-0000000000000404/hold", {}),
        (f"/v1/contacts/{CID}/activities/nope/start", {}),
        ("/v1/prompts/P-404/respond", {"response": "retry"}),
        ("/v1/approvals/A-404/grant", {}),
    ):
        r = client.post(path, json=body, headers=LEAD)
        assert r.status_code == 404, path


@pytest.mark.req("REQ-043")
@pytest.mark.req("REQ-063")
def test_hold_answers_the_contact_and_a_refusal_is_a_409_with_its_code(
    setup: tuple[TestClient, FakeExecutive],
) -> None:
    client, executive = setup
    r = client.post(f"/v1/contacts/{CID}/hold", json={"reason": "look"}, headers=OPERATOR)
    assert r.status_code == 200
    assert (r.json()["contact_id"], r.json()["held"]) == (CID, True)
    record = executive.records()[0]
    assert (record.action, record.actor, record.role, record.reason) == (
        "contact.hold",
        "op-1",
        "operator",
        "look",
    )
    r = client.post(f"/v1/contacts/{CID}/hold", json={}, headers=OPERATOR)
    assert r.status_code == 409
    assert r.headers["content-type"].startswith("application/problem+json")
    problem = r.json()
    assert problem["type"] == "urn:passplan:problem:held"
    assert problem["detail"].startswith("held: ")
    assert len(executive.records()) == 1


def test_an_idempotency_key_replays_the_first_answer(
    setup: tuple[TestClient, FakeExecutive],
) -> None:
    client, executive = setup
    headers = {**OPERATOR, "Idempotency-Key": "k-1"}
    first = client.post(f"/v1/contacts/{CID}/hold", json={}, headers=headers)
    again = client.post(f"/v1/contacts/{CID}/hold", json={}, headers=headers)
    assert (first.status_code, again.status_code) == (200, 200)
    assert first.json() == again.json()
    assert len(executive.records()) == 1
    other = client.post(f"/v1/contacts/{CID}/resume", json={}, headers=headers)
    assert other.status_code == 422
    refused = {**OPERATOR, "Idempotency-Key": "k-2"}
    first = client.post(f"/v1/contacts/{CID}/hold", json={}, headers=refused)
    client.post(f"/v1/contacts/{CID}/resume", json={}, headers=OPERATOR)
    again = client.post(f"/v1/contacts/{CID}/hold", json={}, headers=refused)
    assert (first.status_code, again.status_code) == (409, 409)
    assert executive.fleet["101"].by_contact_id(CID).held is False  # type: ignore[union-attr]


@pytest.mark.req("REQ-023")
def test_approvals_through_the_api(setup: tuple[TestClient, FakeExecutive]) -> None:
    client, executive = setup
    contact = executive.fleet["101"].by_contact_id(CID)
    assert contact is not None
    burn = contact.activity("burn")
    assert burn is not None
    assert burn.approval_id is not None
    r = client.post(f"/v1/approvals/{burn.approval_id}/grant", json={}, headers=LEAD)
    assert r.status_code == 200
    view = next(a for a in r.json()["activities"] if a["activity_id"] == "burn")
    assert (view["approval_id"], view["approval"]) == (burn.approval_id, "granted")
    r = client.post(f"/v1/approvals/{burn.approval_id}/deny", json={}, headers=LEAD)
    assert r.status_code == 409
    assert r.json()["detail"].startswith("approval-closed: ")


@pytest.mark.req("REQ-040")
@pytest.mark.req("REQ-041")
@pytest.mark.req("REQ-038")
@pytest.mark.req("REQ-063")
def test_a_selection_records_each_spacecraft_with_one_selection_id(
    setup: tuple[TestClient, FakeExecutive],
) -> None:
    client, executive = setup
    r = client.post(
        "/v1/selections/pause", json={"scids": ["101", "102"], "reason": "r"}, headers=LEAD
    )
    assert r.status_code == 200
    body = r.json()
    assert [(s["scid"], s["passplan_mode"], s["paused"]) for s in body["spacecraft"]] == [
        ("101", "paused", True),
        ("102", "paused", True),
    ]
    records = executive.records()
    assert [r.scid for r in records] == ["101", "102"]
    assert {r.selection_id for r in records} == {body["selection_id"]}
    r = client.put(
        "/v1/selections/dynamic-list-mode",
        json={"scids": ["101"], "mode": "manual"},
        headers=OPERATOR,
    )
    assert r.status_code == 200
    assert r.json()["spacecraft"][0]["dynamic_list_mode"] == "manual"
    assert executive.records()[-1].selection_id != body["selection_id"]
    r = client.post("/v1/selections/resume", json={"scids": []}, headers=LEAD)
    assert r.status_code == 422


@pytest.mark.req("REQ-042")
def test_respond_needs_retry_or_cancel(setup: tuple[TestClient, FakeExecutive]) -> None:
    client, _ = setup
    r = client.post("/v1/prompts/P-1/respond", json={"response": "maybe"}, headers=OPERATOR)
    assert r.status_code == 422
