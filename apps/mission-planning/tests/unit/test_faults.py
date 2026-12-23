"""``POST /v1/faults`` (design.md §6.7): mission-planning accepts only ``clear``."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mission_planning.main import SERVICE, create_app
from service_kit.testing import offline_settings


def test_clear_is_accepted() -> None:
    with TestClient(create_app(offline_settings(SERVICE))) as client:
        answer = client.post("/v1/faults", json={"kind": "clear"})
        assert answer.status_code == 202
        accepted = answer.json()
        assert accepted["kind"] == "clear"
        assert str(uuid.UUID(accepted["fault_id"])) == accepted["fault_id"]


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"kind": "no-link", "scid": "101", "contact_id": "c-0123456789abcdef"},
        {"kind": "set-telemetry", "scid": "101", "values": {"battery_soc": 5}},
        {"kind": "clear", "scid": "101"},
    ],
)
def test_anything_else_is_422(body: dict[str, Any]) -> None:
    with TestClient(create_app(offline_settings(SERVICE))) as client:
        answer = client.post("/v1/faults", json=body)
        assert answer.status_code == 422
        assert answer.headers["content-type"] == "application/problem+json"
