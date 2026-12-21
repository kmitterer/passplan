"""Content files: parsing, validation and revisions (design.md §5.1, REQ-101)."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

import pytest
from passplan_administrator.catalog import Published, differences
from passplan_administrator.content import revision, scan_content

pytestmark = pytest.mark.req("REQ-101")

REPO = Path(__file__).resolve().parents[4]
DEMO = REPO / "content"

PROCEDURE_YAML = """\
procedure_id: {pid}
version: 1
description: Test
scope: spacecraft
arguments: []
constraints: ["battery_soc >= 20"]
expected_duration_s: 20
hazardous: false
"""
TEMPLATE_YAML = """\
contact_type: {ct}
version: 1
description: Test
activities:
  - activity_id: a
    procedure_id: tx-on
    arguments: {{}}
    earliest_start: {{ref: aos, offset_s: -30}}
dynamic_window:
  start: {{ref: aos, offset_s: 60}}
  end: {{ref: los, offset_s: -60}}
"""


def write_procedure(root: Path, pid: str, yaml_text: str | None = None, script: str = "") -> Path:
    folder = root / "procedures" / pid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "procedure.yaml").write_text(
        PROCEDURE_YAML.format(pid=pid) if yaml_text is None else yaml_text, encoding="utf-8"
    )
    (folder / f"{pid}.py").write_text(script or "async def run(ctx, args):\n    pass\n")
    return folder


def write_template(root: Path, name: str, yaml_text: str | None = None) -> Path:
    folder = root / "templates"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.yaml"
    path.write_text(TEMPLATE_YAML.format(ct=name) if yaml_text is None else yaml_text)
    return path


def test_demo_content_is_valid() -> None:
    """design.md §6.2: ten procedures and two templates."""
    scan = scan_content(DEMO)
    assert scan.rejections == []
    assert sorted(scan.procedures) == [
        "archive-telemetry",
        "dump-storage",
        "gep-check",
        "health-check",
        "no-operation",
        "set-heater",
        "spc-load",
        "thruster-burn",
        "tx-off",
        "tx-on",
    ]
    assert sorted(scan.templates) == ["blind-acquisition", "nominal"]
    assert scan.procedures["thruster-burn"].payload.hazardous is True
    assert scan.procedures["set-heater"].payload.arguments == ["state"]
    assert scan.procedures["spc-load"].payload.constraints == ["battery_soc >= 30"]
    nominal = scan.templates["nominal"].payload
    assert [a.activity_id for a in nominal.activities] == [
        "gep-check",
        "tx-on",
        "no-operation",
        "health-check",
        "tx-off",
        "archive-telemetry",
    ]
    assert nominal.activities[0].earliest_start.offset_s == -30
    blind = scan.templates["blind-acquisition"].payload
    assert [
        (a.activity_id, a.earliest_start.ref, a.earliest_start.offset_s) for a in blind.activities
    ] == [
        ("gep-check", "aos", -30),
        ("tx-on", "aos", 0),
        ("no-operation", "aos", 30),
        ("health-check", "aos", 30),
        ("tx-off", "los", -30),
        ("archive-telemetry", "los", 0),
    ]
    used = {a.procedure_id for t in scan.templates.values() for a in t.payload.activities}
    assert used <= set(scan.procedures)


def test_every_demo_script_defines_run() -> None:
    for folder in (DEMO / "procedures").iterdir():
        script = (folder / f"{folder.name}.py").read_text(encoding="utf-8")
        assert "async def run(ctx, args):" in script


def test_revision_covers_yaml_and_script(tmp_path: Path) -> None:
    folder = write_procedure(tmp_path, "p1")
    first = scan_content(tmp_path).procedures["p1"]
    assert first.payload.revision == revision(
        (folder / "procedure.yaml").read_bytes(), (folder / "p1.py").read_bytes()
    )
    assert first.script == (folder / "p1.py").read_bytes()

    (folder / "p1.py").write_text("async def run(ctx, args):\n    ctx.log('x')\n")
    second = scan_content(tmp_path).procedures["p1"]
    assert second.payload.revision != first.payload.revision
    assert second.payload.version == first.payload.version

    assert scan_content(tmp_path).procedures["p1"].payload.revision == second.payload.revision


def test_revision_is_sha256_of_yaml_then_script() -> None:
    """design.md §5.5."""
    assert revision(b"a: 1\n", b"x") == hashlib.sha256(b"a: 1\nx").hexdigest()
    assert revision(b"a: 1\n") == hashlib.sha256(b"a: 1\n").hexdigest()


@pytest.mark.parametrize("name", ["Upper", "under_score", "dot.ted", "9lives", "-dash"])
def test_names_outside_the_catalog_id_convention_are_rejected(tmp_path: Path, name: str) -> None:
    write_procedure(tmp_path, name)
    write_template(tmp_path, name)
    scan = scan_content(tmp_path)
    assert (scan.procedures, scan.templates) == ({}, {})
    assert {r.reason for r in scan.rejections} == {"invalid-name"}


@pytest.mark.parametrize(
    ("yaml_text", "reason"),
    [
        ("procedure_id: [unclosed", "bad-yaml"),
        ("- just\n- a list\n", "bad-yaml"),
        (PROCEDURE_YAML.format(pid="p1").replace("hazardous: false\n", ""), "invalid-field"),
        (PROCEDURE_YAML.format(pid="p1") + "colour: red\n", "invalid-field"),
        (PROCEDURE_YAML.format(pid="other"), "id-mismatch"),
        (PROCEDURE_YAML.format(pid="p1").replace("spacecraft", "moon"), "invalid-field"),
        (PROCEDURE_YAML.format(pid="p1").replace("battery_soc >= 20", "rm -rf /"), "invalid-field"),
        (PROCEDURE_YAML.format(pid="p1").replace("version: 1", "version: '1'"), "invalid-field"),
        (
            PROCEDURE_YAML.format(pid="p1").replace("hazardous: false", "hazardous: 0"),
            "invalid-field",
        ),
    ],
)
def test_invalid_procedures_are_rejected(tmp_path: Path, yaml_text: str, reason: str) -> None:
    write_procedure(tmp_path, "p1", yaml_text)
    scan = scan_content(tmp_path)
    assert scan.procedures == {}
    [rejection] = scan.rejections
    assert (rejection.kind, rejection.key, rejection.reason) == ("procedure", "p1", reason)
    assert rejection.path == "procedures/p1"


def test_procedure_without_script_is_rejected(tmp_path: Path) -> None:
    folder = write_procedure(tmp_path, "p1")
    (folder / "p1.py").unlink()
    [rejection] = scan_content(tmp_path).rejections
    assert rejection.reason == "missing-file"


@pytest.mark.parametrize(
    ("yaml_text", "reason"),
    [
        (TEMPLATE_YAML.format(ct="other"), "id-mismatch"),
        (
            TEMPLATE_YAML.format(ct="t1").replace("ref: aos, offset_s: -30", "ref: now"),
            "invalid-field",
        ),
        (
            TEMPLATE_YAML.format(ct="t1").replace(
                "dynamic_window:",
                "  - activity_id: a\n    procedure_id: x\n    arguments: {}\n"
                "    earliest_start: {ref: los, offset_s: 0}\ndynamic_window:",
            ),
            "invalid-field",
        ),
        (
            TEMPLATE_YAML.format(ct="t1").replace("arguments: {}", "arguments: {k: [1]}"),
            "invalid-field",
        ),
    ],
)
def test_invalid_templates_are_rejected(tmp_path: Path, yaml_text: str, reason: str) -> None:
    write_template(tmp_path, "t1", yaml_text)
    scan = scan_content(tmp_path)
    assert scan.templates == {}
    [rejection] = scan.rejections
    assert (rejection.kind, rejection.key, rejection.reason) == ("template", "t1", reason)


def test_template_naming_an_unknown_procedure_is_valid(tmp_path: Path) -> None:
    """design.md §5.1: passplan-executive marks that activity invalid instead."""
    write_template(tmp_path, "t1")
    assert "t1" in scan_content(tmp_path).templates


def test_dotfiles_and_other_files_are_ignored(tmp_path: Path) -> None:
    write_procedure(tmp_path, "p1")
    write_template(tmp_path, "t1")
    (tmp_path / "templates" / ".t1.yaml.swp").write_text("junk")
    (tmp_path / "templates" / "README.md").write_text("notes")
    (tmp_path / "procedures" / ".hidden").mkdir()
    scan = scan_content(tmp_path)
    assert (sorted(scan.procedures), sorted(scan.templates), scan.rejections) == (
        ["p1"],
        ["t1"],
        [],
    )


def test_missing_folders_mean_no_content(tmp_path: Path) -> None:
    scan = scan_content(tmp_path / "nothing")
    assert (scan.procedures, scan.templates, scan.rejections) == ({}, {}, [])


def test_rejection_fingerprint_follows_the_content(tmp_path: Path) -> None:
    path = write_template(tmp_path, "t1", "not: [valid")
    first = scan_content(tmp_path).rejections[0].fingerprint
    assert scan_content(tmp_path).rejections[0].fingerprint == first
    path.write_text("still: [not valid")
    assert scan_content(tmp_path).rejections[0].fingerprint != first


# ---------------------------------------------------------------------- differences


def test_first_scan_publishes_everything(tmp_path: Path) -> None:
    shutil.copytree(DEMO / "procedures", tmp_path / "procedures")
    shutil.copytree(DEMO / "templates", tmp_path / "templates")
    changes = differences(scan_content(tmp_path), {})
    assert len(changes) == 12
    assert [c.kind for c in changes] == ["procedure"] * 10 + ["template"] * 2
    assert not any(c.retire for c in changes)


def test_unchanged_content_publishes_nothing(tmp_path: Path) -> None:
    write_procedure(tmp_path, "p1")
    scan = scan_content(tmp_path)
    rev = scan.procedures["p1"].payload.revision
    assert differences(scan, {("procedure", "p1"): Published(1, rev, False)}) == []


def test_changed_and_reappearing_items_are_updated(tmp_path: Path) -> None:
    write_procedure(tmp_path, "p1")
    write_procedure(tmp_path, "p2")
    scan = scan_content(tmp_path)
    rev2 = scan.procedures["p2"].payload.revision
    published = {
        ("procedure", "p1"): Published(1, "0" * 64, False),
        ("procedure", "p2"): Published(1, rev2, True),
    }
    changes = differences(scan, published)
    assert [(c.key, c.retire) for c in changes] == [("p1", False), ("p2", False)]


def test_removed_or_invalid_items_are_retired_with_the_published_revision(
    tmp_path: Path,
) -> None:
    write_template(tmp_path, "t1", "broken: [")
    published = {
        ("procedure", "gone"): Published(3, "a" * 64, False),
        ("template", "t1"): Published(2, "b" * 64, False),
        ("template", "old"): Published(1, "c" * 64, True),
    }
    changes = differences(scan_content(tmp_path), published)
    assert [(c.kind, c.key, c.retire) for c in changes] == [
        ("template", "t1", True),
        ("procedure", "gone", True),
    ]
    assert changes[0].payload.to_wire() == {
        "contact_type": "t1",
        "version": 2,
        "revision": "b" * 64,
    }
    assert changes[1].payload.to_wire() == {
        "procedure_id": "gone",
        "version": 3,
        "revision": "a" * 64,
    }
