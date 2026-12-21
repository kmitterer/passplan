from __future__ import annotations

from mission_planning.main import SERVICE, create_app
from service_kit.testing import smoke_check


def test_standard_endpoints() -> None:
    smoke_check(create_app, SERVICE)
