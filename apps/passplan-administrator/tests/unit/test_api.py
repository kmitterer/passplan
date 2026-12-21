"""passplan-administrator HTTP API against in-memory lists (design.md §2.3, §5.3)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from contracts import Arguments, DynamicListUpdate, ListChange, ListedActivity
from fastapi import FastAPI
from fastapi.testclient import TestClient
from passplan_administrator import lists
from passplan_administrator.api import router
from passplan_administrator.content import scan_content
from passplan_administrator.dynamic_lists import (
    Answer,
    Idempotency,
    KeyReusedError,
    ReplayedError,
)
from service_kit.bodies import lenient_body_models
from service_kit.problem import install_problem_handlers
from simclock import Anchor, ManualWallClock, SimClock

REPO = Path(__file__).resolve().parents[4]
T0 = datetime(2027, 1, 4, 6, tzinfo=UTC)
OPERATOR = {"X-Demo-User": "alice", "X-Demo-Role": "operator"}


class MemoryLists:
    """The DynamicLists interface, in memory."""

    def __init__(self) -> None:
        self.items: dict[str, dict[str, ListedActivity]] = {}
        self.order: dict[str, list[str]] = {}
        self.version: dict[str, int] = {}
        self.last: dict[str, DynamicListUpdate] = {}
        self.removed: list[tuple[str, str, str, str | None]] = []
        self.counter = 0
        self.keys: dict[str, tuple[str, Answer]] = {}

    async def current(self, scid: str) -> DynamicListUpdate:
        return self.last.get(scid) or DynamicListUpdate(scid=scid, list_version=0, activities=[])

    def _bump(
        self, scid: str, kind: Any, activity_id: str, actor: str, reason: str | None
    ) -> DynamicListUpdate:
        self.version[scid] = self.version.get(scid, 0) + 1
        body = DynamicListUpdate(
            scid=scid,
            list_version=self.version[scid],
            activities=[self.items[scid][a] for a in self.order[scid]],
            change=ListChange(kind=kind, activity_id=activity_id),
            changed_by=actor,
            reason=reason,
        )
        self.last[scid] = body
        return body

    def _check_key(self, idempotency: Idempotency | None) -> None:
        if idempotency is None:
            return
        seen = self.keys.get(idempotency.key)
        if seen is not None:
            if seen[0] != idempotency.fingerprint:
                raise KeyReusedError(idempotency.key)
            raise ReplayedError(seen[1])

    def _keep(self, idempotency: Idempotency | None, answer: Answer) -> Answer:
        if idempotency is not None:
            self.keys[idempotency.key] = (idempotency.fingerprint, answer)
        return answer

    async def add_by_operator(
        self,
        scid: str,
        *,
        procedure_id: str,
        arguments: Arguments,
        position: int | None,
        actor: str,
        reason: str | None,
        idempotency: Idempotency | None = None,
    ) -> Answer:
        self._check_key(idempotency)
        self.counter += 1
        activity_id = f"op-{self.counter}"
        self.items.setdefault(scid, {})[activity_id] = ListedActivity(
            activity_id=activity_id,
            procedure_id=procedure_id,
            arguments=arguments,
            added_at=T0,
            source="operator",
        )
        self.order[scid] = lists.insert(self.order.get(scid, []), activity_id, position)
        body = self._bump(scid, "add", activity_id, actor, reason)
        return self._keep(
            idempotency, Answer(201, {"activity_id": activity_id, "list": body.to_wire()})
        )

    async def move(
        self,
        scid: str,
        activity_id: str,
        *,
        position: int,
        actor: str,
        reason: str | None,
        idempotency: Idempotency | None = None,
    ) -> Answer:
        self._check_key(idempotency)
        self.order[scid] = lists.move(self.order.get(scid, []), activity_id, position)
        body = self._bump(scid, "move", activity_id, actor, reason)
        return self._keep(idempotency, Answer(200, body.to_wire()))

    async def remove(
        self,
        scid: str,
        activity_id: str,
        *,
        actor: str,
        reason: str | None,
        idempotency: Idempotency | None = None,
    ) -> Answer:
        self._check_key(idempotency)
        self.order[scid] = lists.drop(self.order.get(scid, []), activity_id)
        self.removed.append((scid, activity_id, actor, reason))
        self._bump(scid, "remove", activity_id, actor, reason)
        return self._keep(idempotency, Answer(204, None))


@pytest.fixture
def state() -> SimpleNamespace:
    clock = SimClock(ManualWallClock(T0))
    clock.set_anchor(Anchor(sim_epoch=T0, wall_anchor=T0, speed=1, paused=True, clock_version=1))
    scan = scan_content(REPO / "content")
    synced = asyncio.Event()
    synced.set()
    migrated = asyncio.Event()
    migrated.set()
    return SimpleNamespace(
        runtime=SimpleNamespace(clock=clock),
        database=SimpleNamespace(migrated=migrated),
        catalog=SimpleNamespace(
            procedures=scan.procedures, templates=scan.templates, synced=synced
        ),
        lists=MemoryLists(),
    )


@pytest.fixture
def client(state: SimpleNamespace) -> TestClient:
    app = FastAPI()
    install_problem_handlers(app)
    app.include_router(router)
    app.state.runtime = state.runtime
    app.state.database = state.database
    app.state.catalog = state.catalog
    app.state.lists = state.lists
    return TestClient(app)


def add(client: TestClient, scid: str = "101", **body: Any) -> Any:
    body.setdefault("procedure_id", "dump-storage")
    return client.post(
        f"/v1/spacecraft/{scid}/dynamic-list/activities", json=body, headers=OPERATOR
    )


# ---------------------------------------------------------------------- catalog


@pytest.mark.req("REQ-101")
def test_procedures_and_templates_are_served(client: TestClient) -> None:
    procedures = client.get("/v1/procedures").json()
    assert len(procedures) == 10
    assert {p["procedure_id"] for p in procedures} >= {"tx-on", "thruster-burn"}
    one = client.get("/v1/procedures/thruster-burn").json()
    assert one["hazardous"] is True
    assert len(one["revision"]) == 64

    script = client.get("/v1/procedures/spc-load/script")
    assert script.status_code == 200
    assert script.headers["content-type"].startswith("text/x-python")
    assert "async def run(ctx, args):" in script.text
    spc_load = client.get("/v1/procedures/spc-load").json()
    assert script.headers["x-procedure-revision"] == spc_load["revision"]

    templates = client.get("/v1/templates").json()
    assert [t["contact_type"] for t in templates] == ["blind-acquisition", "nominal"]
    assert client.get("/v1/templates/nominal").json()["dynamic_window"]["start"] == {
        "ref": "aos",
        "offset_s": 60,
    }


@pytest.mark.parametrize(
    "path",
    ["/v1/procedures/nope", "/v1/procedures/nope/script", "/v1/templates/nope"],
)
def test_unknown_items_are_404(client: TestClient, path: str) -> None:
    response = client.get(path)
    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"


def test_catalog_not_read_yet_is_503(client: TestClient, state: SimpleNamespace) -> None:
    state.catalog.synced.clear()
    assert client.get("/v1/procedures").status_code == 503
    assert client.get("/v1/templates/nominal").status_code == 503


# ---------------------------------------------------------------------- dynamic lists


@pytest.mark.req("REQ-102")
def test_empty_list_has_version_zero(client: TestClient) -> None:
    assert client.get("/v1/spacecraft/101/dynamic-list").json() == {
        "scid": "101",
        "list_version": 0,
        "activities": [],
    }


@pytest.mark.req("REQ-103")
def test_add_move_remove(client: TestClient, state: SimpleNamespace) -> None:
    first = add(client, arguments={"state": "on"}, procedure_id="set-heater", reason="cold")
    assert first.status_code == 201
    a = first.json()["activity_id"]
    assert first.json()["list"]["change"] == {"kind": "add", "activity_id": a}
    assert first.json()["list"]["changed_by"] == "alice"
    assert first.json()["list"]["activities"][0]["arguments"] == {"state": "on"}

    b = add(client, position=0).json()["activity_id"]
    listed = client.get("/v1/spacecraft/101/dynamic-list").json()
    assert [x["activity_id"] for x in listed["activities"]] == [b, a]
    assert listed["list_version"] == 2

    moved = client.post(
        f"/v1/spacecraft/101/dynamic-list/activities/{b}/move",
        json={"position": 5},
        headers=OPERATOR,
    )
    assert moved.status_code == 200
    assert [x["activity_id"] for x in moved.json()["activities"]] == [a, b]

    removed = client.delete(
        f"/v1/spacecraft/101/dynamic-list/activities/{a}",
        params={"reason": "not needed"},
        headers=OPERATOR,
    )
    assert removed.status_code == 204
    assert state.lists.removed == [("101", a, "alice", "not needed")]


@pytest.mark.req("REQ-103")
def test_not_listed_is_404(client: TestClient) -> None:
    assert (
        client.delete("/v1/spacecraft/101/dynamic-list/activities/x", headers=OPERATOR).status_code
        == 404
    )
    moved = client.post(
        "/v1/spacecraft/101/dynamic-list/activities/x/move", json={"position": 0}, headers=OPERATOR
    )
    assert moved.status_code == 404
    assert moved.json()["type"] == "urn:passplan:problem:activity-not-listed"


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-Demo-User": "alice"},
        {"X-Demo-Role": "operator"},
        {"X-Demo-User": "alice", "X-Demo-Role": "viewer"},
        {"X-Demo-User": "x" * 65, "X-Demo-Role": "ops-lead"},
    ],
)
def test_edits_need_a_demo_user_and_role(client: TestClient, headers: dict[str, str]) -> None:
    response = client.post(
        "/v1/spacecraft/101/dynamic-list/activities",
        json={"procedure_id": "dump-storage"},
        headers=headers,
    )
    assert response.status_code == 403
    assert (
        client.delete("/v1/spacecraft/101/dynamic-list/activities/x", headers=headers).status_code
        == 403
    )


def test_ops_lead_may_edit(client: TestClient) -> None:
    response = client.post(
        "/v1/spacecraft/101/dynamic-list/activities",
        json={"procedure_id": "dump-storage"},
        headers={"X-Demo-User": "bob", "X-Demo-Role": "ops-lead"},
    )
    assert response.status_code == 201


@pytest.mark.parametrize(
    "body",
    [
        {"procedure_id": "no-such-procedure"},
        {"procedure_id": "dump-storage", "colour": "red"},
        {"procedure_id": "dump-storage", "position": -1},
        {"procedure_id": "dump-storage", "arguments": {"k": [1]}},
        {"procedure_id": "dump-storage", "reason": "x" * 501},
        {"procedure_id": "bad id"},
    ],
)
def test_invalid_additions_are_422(client: TestClient, body: dict[str, Any]) -> None:
    response = client.post(
        "/v1/spacecraft/101/dynamic-list/activities", json=body, headers=OPERATOR
    )
    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"


def test_retired_procedure_is_refused(client: TestClient, state: SimpleNamespace) -> None:
    del state.catalog.procedures["dump-storage"]
    response = add(client)
    assert response.status_code == 422
    assert response.json()["type"] == "urn:passplan:problem:unknown-procedure"


def test_idempotency_key_replays_the_first_response(
    client: TestClient, state: SimpleNamespace
) -> None:
    headers = {**OPERATOR, "Idempotency-Key": "k-1"}
    url = "/v1/spacecraft/101/dynamic-list/activities"
    first = client.post(url, json={"procedure_id": "dump-storage"}, headers=headers)
    again = client.post(url, json={"procedure_id": "dump-storage"}, headers=headers)
    assert first.status_code == again.status_code == 201
    assert first.json() == again.json()
    assert len(state.lists.order["101"]) == 1
    other = client.post(url, json={"procedure_id": "tx-on"}, headers=headers)
    assert other.status_code == 422
    assert other.json()["type"] == "urn:passplan:problem:idempotency-key-reused"


def test_idempotency_key_on_remove(client: TestClient, state: SimpleNamespace) -> None:
    a = add(client).json()["activity_id"]
    headers = {**OPERATOR, "Idempotency-Key": "k-2"}
    url = f"/v1/spacecraft/101/dynamic-list/activities/{a}"
    assert client.delete(url, headers=headers).status_code == 204
    assert client.delete(url, headers=headers).status_code == 204
    assert len(state.lists.removed) == 1


def test_reads_need_no_role(client: TestClient) -> None:
    assert client.get("/v1/spacecraft/101/dynamic-list").status_code == 200
    assert client.get("/v1/procedures").status_code == 200


@pytest.mark.parametrize("path", ["/v1/procedures/Bad_ID", "/v1/templates/Nominal"])
def test_names_outside_the_convention_are_404(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 404


def test_clock_unknown_is_503(client: TestClient, state: SimpleNamespace) -> None:
    state.runtime.clock = SimClock(ManualWallClock(T0))
    assert add(client).status_code == 503


def test_request_bodies_refuse_unknown_fields() -> None:
    app = FastAPI()
    app.include_router(router)
    assert lenient_body_models(app) == []
