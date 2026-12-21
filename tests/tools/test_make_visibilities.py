"""The visibility generator is deterministic and matches the committed file (design.md §6.1)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "tools" / "scenario" / "make_visibilities.py"
COMMITTED = REPO / "content" / "scenarios" / "default" / "visibilities.csv"

pytestmark = pytest.mark.req("REQ-703")


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("make_visibilities", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["make_visibilities"] = module
    spec.loader.exec_module(module)
    return module


mv = load()


def test_output_equals_the_committed_file() -> None:
    expected = COMMITTED.read_bytes().replace(b"\r\n", b"\n")
    assert mv.render(mv.visibilities()).encode("utf-8") == expected


def test_same_seed_same_output_other_seed_other_output() -> None:
    one = mv.render(mv.visibilities(seed=7, days=1))
    assert mv.render(mv.visibilities(seed=7, days=1)) == one
    assert mv.render(mv.visibilities(seed=8, days=1)) != one


def test_shape() -> None:
    rows = mv.visibilities()
    assert {v.scid for v in rows} == {str(n) for n in range(101, 113)}
    assert {v.site for v in rows} == {"svalbard", "fairbanks"}
    assert all(mv.MIN_PASS_S <= (v.los - v.aos).total_seconds() < 15 * 60 for v in rows)
    assert rows == sorted(rows, key=lambda v: (v.aos, v.scid, v.site))
    last = max(v.los for v in rows)
    assert (last - mv.START).days == mv.DAYS - 1
    per_site = {site: sum(1 for v in rows if v.site == site) for site in ("svalbard", "fairbanks")}
    assert per_site["svalbard"] > per_site["fairbanks"] > 0
