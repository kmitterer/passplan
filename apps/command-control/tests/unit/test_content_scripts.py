"""The demo's procedure scripts load and declare the steps of design.md §6.2."""

from __future__ import annotations

from pathlib import Path

import pytest
from command_control.procedures import load_script

PROCEDURES = Path(__file__).resolve().parents[4] / "content" / "procedures"
STEPS = {
    "gep-check": 2,
    "tx-on": 2,
    "no-operation": 1,
    "health-check": 4,
    "tx-off": 2,
    "archive-telemetry": 2,
    "spc-load": 2,
    "dump-storage": 2,
    "set-heater": 2,
    "thruster-burn": 2,
}


def test_every_procedure_is_listed() -> None:
    assert sorted(p.name for p in PROCEDURES.iterdir() if p.is_dir()) == sorted(STEPS)


@pytest.mark.parametrize("procedure_id", sorted(STEPS))
def test_script_loads_with_its_steps(procedure_id: str) -> None:
    source = (PROCEDURES / procedure_id / f"{procedure_id}.py").read_bytes()
    assert load_script(source, procedure_id).steps == STEPS[procedure_id]
