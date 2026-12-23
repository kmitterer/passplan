"""The generated diagrams (docs/state-machines.md, docs/structure.md) match the model, and
the generator reads the model's notation correctly."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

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


def test_every_action_def_and_use_case_of_the_model_is_drawn() -> None:
    activities_text = gen.ACTIVITIES.read_text(encoding="utf-8")
    activities = gen.parse_activities(activities_text)
    assert [a.name for a in activities] == re.findall(
        r"\baction def (\w+)", gen.strip_comments(activities_text)
    )
    use_cases_text = gen.USECASES.read_text(encoding="utf-8")
    use_cases = gen.parse_use_cases(use_cases_text)
    assert [uc.uc_id for uc in use_cases] == re.findall(r"<'(UC-\d+)'>", use_cases_text)
    assert all(uc.actors and uc.os_refs for uc in use_cases)


ACTIVITY = """
    action def Sample {
        doc /* A sample activity; UC-99. */
        attribute ok : Boolean { doc /* All is well. */ }
        first start;
        then action prepare { doc /* Get ready. */ }
        then decide fine;
            if ok then finish;
            else retry;
        action retry;
        then joined;
        action finish;
        then joined;
        merge joined;
        then done;
    }
"""


def test_reads_actions_decisions_merges_and_guards() -> None:
    (activity,) = gen.parse_activities(ACTIVITY)
    assert activity.doc == "A sample activity; UC-99."
    kinds = {n.name: n.kind for n in activity.nodes.values()}
    assert kinds == {
        "start": "start",
        "done": "done",
        "prepare": "action",
        "fine": "decide",
        "retry": "action",
        "finish": "action",
        "joined": "merge",
    }
    assert activity.nodes["prepare"].doc == "Get ready."
    assert [(f.source, f.target, f.guard) for f in activity.flows] == [
        ("start", "prepare", ""),
        ("prepare", "fine", ""),
        ("fine", "finish", "ok"),
        ("fine", "retry", "else"),
        ("retry", "joined", ""),
        ("finish", "joined", ""),
        ("joined", "done", ""),
    ]
    assert activity.guards == {"ok": "All is well."}
    diagram = gen.render_activity(activity)
    assert 'n_fine{"fine?"}' in diagram
    assert "n_fine -->|ok| n_finish" in diagram


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ("first start; then decide d; then done;", "needs if/else"),
        ("first start; then action a; then nowhere;", "no node 'nowhere'"),
        ("first start; then action a; then done; action b;", "nothing leads to 'b'"),
        ("first start; then action a; then done; then action b;", "no node before"),
        ("first start; then action a; if x then done;", "not a decision"),
    ],
)
def test_an_activity_outside_the_style_fails_loudly(body: str, error: str) -> None:
    with pytest.raises(ValueError, match=error):
        gen.parse_activities(f"action def Bad {{ {body} }}")


def test_use_cases_are_grouped_by_subject_with_their_actors() -> None:
    structure = gen.parse_structure(gen.STRUCTURE.read_text(encoding="utf-8"))
    (uc,) = gen.parse_use_cases(
        """use case def <'UC-98'> HoldTheLine {
            doc /* Hold it. */
            @ConopsTrace { refs = "OS-98"; }
            subject passplanExecutive : PassPlanExecutive;
            actor opsLead : OpsLead;
            actor ground : GroundEmulator;
        }"""
    )
    assert (uc.uc_id, uc.name, uc.os_refs, uc.subject) == (
        "UC-98",
        "HoldTheLine",
        ["OS-98"],
        "PassPlanExecutive",
    )
    doc = gen.render_use_cases_doc([uc], structure, {"OS-98": ["Seq"]}, [])
    assert 'a_OpsLead["«person»<br/>Ops lead"]' in doc
    assert 'a_GroundEmulator["ground"]' in doc
    assert (
        "| UC-98 | Hold the line | passplan-executive | Ops lead, ground | OS-98 | Seq |  |" in doc
    )


def compose_services() -> dict[str, Any]:
    compose = yaml.safe_load(
        (REPO / "deploy" / "compose" / "docker-compose.yml").read_text(encoding="utf-8")
    )
    services: dict[str, Any] = compose["services"]
    return services


def test_the_deployment_model_matches_the_compose_file() -> None:
    structure = gen.parse_structure(gen.STRUCTURE.read_text(encoding="utf-8"))
    deployment = gen.parse_deployment(gen.DEPLOYMENT.read_text(encoding="utf-8"), structure)
    services = compose_services()
    containers = {
        gen.service_name(p.name): p
        for p in deployment.parts.values()
        if p.kind in gen.CONTAINER_KINDS
    }
    assert sorted(containers) == sorted(services)
    paths = {
        p.name: p.attributes["path"] for p in deployment.parts.values() if "path" in p.attributes
    }
    for name, service in services.items():
        part = containers[name]
        assert service["image"].split(":")[0] == part.attributes["image"], name
        host_ports = [p.split(":")[1] for p in service.get("ports", [])]
        assert host_ports == (
            [part.attributes["hostPort"]] if "hostPort" in part.attributes else []
        ), name
        # Mounts of repository directories and named volumes; config files are left out.
        mounts = set()
        for volume in service.get("volumes", []):
            source, _, mode = [*volume.split(":"), "rw"][:3]
            if source.startswith("./"):
                continue
            mounts.add((source.removeprefix("../../"), "ro" if mode == "ro" else "rw"))
        modelled = {
            (paths[b], "ro" if k == "ReadOnlyMount" else "rw")
            for k, a, b in deployment.links
            if a == part.name and k.endswith("Mount")
        }
        assert mounts == modelled, name
        # The services it waits for: kafka-init stands for kafka (the topics exist).
        waits = {
            "kafka" if dep == "kafka-init" and name != "kafka-init" else dep
            for dep in service.get("depends_on", {})
        }
        uses = {
            gen.service_name(b) for k, a, b in deployment.links if a == part.name and k == "Uses"
        }
        assert uses == waits & set(containers) - {"passplan-administrator"}, name


def test_components_cover_every_port_of_passplan_executive() -> None:
    structure = gen.parse_structure(gen.STRUCTURE.read_text(encoding="utf-8"))
    text = gen.COMPONENTS.read_text(encoding="utf-8")
    components = gen.parse_components(text, structure)
    assert {p for _, p in components.serves} == {
        p.name for p in structure.ports["PassPlanExecutive"]
    }
    without_a_port = text.replace("connection : Serves connect opsEndpoints to ops;", "")
    with pytest.raises(ValueError, match=r"no adapter for port\(s\) \['ops'\]"):
        gen.parse_components(without_a_port, structure)


def test_each_executive_machine_and_activity_is_allocated_to_one_component() -> None:
    structure = gen.parse_structure(gen.STRUCTURE.read_text(encoding="utf-8"))
    components = gen.parse_components(gen.COMPONENTS.read_text(encoding="utf-8"), structure)
    realized = [r for c in components.components.values() for r in c.realizes]
    behavior = gen.BEHAVIOR.read_text(encoding="utf-8")
    activities = gen.ACTIVITIES.read_text(encoding="utf-8")
    machines = set(re.findall(r"\bstate def (\w+)", behavior)) - {"TaskExecutionStates"}
    actions = set(re.findall(r"\baction def (\w+)", activities))
    assert sorted(realized) == sorted(machines | actions)


def test_mermaid_diagrams_in_docs_have_no_semicolons() -> None:
    # In Mermaid ";" ends a statement, so one inside a label or note breaks the whole
    # diagram (GitHub shows a syntax error instead). Covers hand-drawn diagrams, such as
    # those in sequences.md and conops.md, as well as generated ones.
    bad = []
    for doc in sorted((gen.REPO / "docs").glob("*.md")):
        blocks = re.findall(r"```mermaid\n(.*?)```", doc.read_text(encoding="utf-8"), re.S)
        bad += [f"{doc.name}: {ln.strip()}" for b in blocks for ln in b.splitlines() if ";" in ln]
    assert bad == []
