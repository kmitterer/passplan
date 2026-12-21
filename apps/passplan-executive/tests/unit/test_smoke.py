from __future__ import annotations

from pathlib import Path

import passplan_executive.migrations
from passplan_executive.main import SERVICE, create_app
from service_kit.testing import smoke_check


def test_standard_endpoints() -> None:
    smoke_check(create_app, SERVICE, use_postgres=True)


def test_initial_migration_is_packaged() -> None:
    versions = Path(passplan_executive.migrations.__file__).parent / "versions"
    assert (versions / "0001_outbox_inbox.py").is_file()
    assert (versions.parent / "env.py").is_file()
