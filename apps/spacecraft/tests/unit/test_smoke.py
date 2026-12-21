from __future__ import annotations

from service_kit.testing import smoke_check
from spacecraft.main import SERVICE, create_app


def test_standard_endpoints() -> None:
    smoke_check(create_app, SERVICE)
