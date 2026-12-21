"""The committed OpenAPI documents match the code (api/, CLAUDE.md traceability)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

REPO = Path(__file__).resolve().parents[2]


def exporter() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "export_openapi", REPO / "tools" / "openapi" / "export_openapi.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_committed_documents_are_current() -> None:
    export = exporter()
    stale = []
    for app_name, package, use_postgres in export.APPS:
        path = REPO / "api" / f"{app_name}.openapi.json"
        expected = export.render(export.document(app_name, package, use_postgres=use_postgres))
        committed = (
            path.read_text(encoding="utf-8").replace("\r\n", "\n") if path.exists() else None
        )
        if committed != expected:
            stale.append(path.name)
    assert stale == [], f"run the openapi target; out of date: {stale}"


def test_every_app_has_a_document() -> None:
    apps = {p.name for p in (REPO / "apps").iterdir() if (p / "pyproject.toml").exists()}
    assert {name for name, _, _ in exporter().APPS} == apps
