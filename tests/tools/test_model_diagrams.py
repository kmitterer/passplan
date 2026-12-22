"""The generated diagrams (docs/state-machines.md, docs/structure.md) match the model, and
the generator reads the model's notation correctly."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[2]


def generator() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "model_diagrams", REPO / "tools" / "diagrams" / "model_diagrams.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["model_diagrams"] = module  # dataclasses resolve their module by name
    spec.loader.exec_module(module)
    return module


gen = generator()


def test_committed_documents_are_current() -> None:
    assert gen.stale() == [], "run the diagrams target"


def test_every_transition_and_state_def_of_the_model_is_drawn() -> None:
    text = gen.BEHAVIOR.read_text(encoding="utf-8")
    code = gen.strip_comments(text)
    machines = gen.parse_machines(text)
    assert [m.name for m in machines] == re.findall(r"\bstate def (\w+)", code)
    drawn = [t.name for m in machines for t in m.transitions()]
    assert sorted(drawn) == sorted(re.findall(r"\btransition (\w+) first", code))


def test_every_connection_of_demo_system_is_drawn() -> None:
    text = gen.STRUCTURE.read_text(encoding="utf-8")
    structure = gen.parse_structure(text)
    demo = dict(gen.named_blocks(text, "part"))["demoSystem"]  # not k8sContext (v2, BD-100)
    assert len(structure.connections) == len(re.findall(r"^\s*connect ", demo, re.M))


MACHINE = """
    state def Sample {
        doc /* A sample machine. */
        attribute ok : Boolean { doc /* A guard. */ }
        entry; then idle;
        state idle;
        state busy {
            doc /* Has two parts. */
            entry; then working;
            state working;
            state stuck;
            // a comment with transition fake first x accept y then z;
            transition hang first working accept after 30 [SI::s]
                do action stall : StallAction then stuck;
        }
        transition go first idle accept g : Go if g.mode == Mode::fast and ok then busy;
        transition done first busy.working accept Stop then idle;
    }
"""


def test_reads_nested_states_guards_actions_and_timers() -> None:
    (machine,) = gen.parse_machines(MACHINE)
    assert machine.doc == "A sample machine."
    assert [s.path for s in machine.states()] == ["idle", "busy", "busy.working", "busy.stuck"]
    assert machine.root.initial == "idle"
    assert machine.states()[1].initial == "busy.working"
    by_name = {t.name: t for t in machine.transitions()}
    assert set(by_name) == {"hang", "go", "done"}
    hang, go, done = by_name["hang"], by_name["go"], by_name["done"]
    assert (hang.source, hang.event, hang.action, hang.target) == (
        "busy.working",
        "after 30 s",
        "StallAction",
        "busy.stuck",
    )
    assert (go.event, go.guard, go.target) == ("Go", "mode == fast and ok", "busy")
    assert (done.source, done.target) == ("busy.working", "idle")


def test_draws_edges_in_the_scope_that_holds_both_ends() -> None:
    (machine,) = gen.parse_machines(MACHINE)
    diagram = gen.render_machine(machine)
    inner = diagram[diagram.index("state busy {") : diagram.index("    }")]
    assert "busy_working --> busy_stuck : after 30 s / StallAction" in inner
    assert "busy_working --> idle : Stop" in diagram.split("    }")[-1]


def test_an_unknown_target_fails_loudly() -> None:
    with pytest.raises(ValueError, match="no state 'nowhere'"):
        gen.parse_machines(
            "state def Bad { entry; then a; state a; transition t first a accept E then nowhere; }"
        )


STRUCTURE = """
    port def Feed { doc /* Events. Data out. */ out item x : X; }
    port def Intake { doc /* HTTP. Requests in. */ in item r : R; }
    port def Api { doc /* HTTP. Both ways. */ in item q : Q; out item a : A; }
    part def P { port feed : Feed; port intake : Intake; port api : Api; }
    part def U { port feed : ~Feed; port intake : ~Intake; port api : ~Api; }
    part demoSystem : DemoSystem {
        part ground : P;
        part ui : U;
        // Group
        connect ground.feed to ui.feed;
        connect ui.intake to ground.intake;
        connect ground.api to ui.api;
    }
"""


def test_structure_edges_follow_the_data() -> None:
    structure = gen.parse_structure(STRUCTURE)
    edges = [gen._edge(c, structure.port_defs[c.interface]) for c in structure.connections]
    assert [(e.source, e.target, e.transport, e.both_ways) for e in edges] == [
        ("ground", "ui", "events", False),
        ("ui", "ground", "HTTP", False),
        ("ground", "ui", "HTTP", True),
    ]
    assert {c.group for c in structure.connections} == {"Group"}
