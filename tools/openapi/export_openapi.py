"""Write each application's OpenAPI document to ``api/<app>.openapi.json``.

The documents are generated from the FastAPI apps (the code is the source of the HTTP
contract; ports and interface defs of the model map to them). ``--check`` writes nothing
and exits 1 when a committed document differs from the code, so a stale contract fails
the tests.

    python tools/openapi/export_openapi.py [--check]
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from typing import Any

from service_kit import Settings

REPO = Path(__file__).resolve().parents[2]
API_DIR = REPO / "api"

# Application name, its package, whether it uses PostgreSQL.
APPS: list[tuple[str, str, bool]] = [
    ("passplan-executive", "passplan_executive", True),
    ("passplan-administrator", "passplan_administrator", True),
    ("passplan-ui", "passplan_ui", False),
    ("sim-clock", "sim_clock", False),
    ("mission-planning", "mission_planning", False),
    ("command-control", "command_control", False),
    ("ground", "ground", False),
    ("spacecraft", "spacecraft", False),
]


def document(app_name: str, package: str, *, use_postgres: bool) -> dict[str, Any]:
    """The app's OpenAPI document; the app is built but not started."""
    module = importlib.import_module(f"{package}.main")
    # Nothing is contacted: the app is only built. The values just have to parse.
    environ = {
        "KAFKA_BOOTSTRAP_SERVERS": "127.0.0.1:1",
        "REDIS_HOST": "127.0.0.1",
        "REDIS_PORT": "1",
        "POSTGRES_HOST": "127.0.0.1",
        "POSTGRES_PORT": "1",
    }
    settings = Settings.from_env(app_name, use_postgres=use_postgres, environ=environ)
    app = module.create_app(settings)
    spec: dict[str, Any] = app.openapi()
    return spec


def render(spec: dict[str, Any]) -> str:
    return json.dumps(spec, indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str]) -> int:
    check = "--check" in argv
    stale: list[str] = []
    API_DIR.mkdir(exist_ok=True)
    for app_name, package, use_postgres in APPS:
        path = API_DIR / f"{app_name}.openapi.json"
        text = render(document(app_name, package, use_postgres=use_postgres))
        current = path.read_text(encoding="utf-8").replace("\r\n", "\n") if path.exists() else None
        if current == text:
            continue
        if check:
            stale.append(path.relative_to(REPO).as_posix())
        else:
            path.write_text(text, encoding="utf-8", newline="\n")
            print(f"wrote {path.relative_to(REPO).as_posix()}")
    if stale:
        print("OpenAPI documents out of date (run the openapi target):", *stale, sep="\n  ")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
