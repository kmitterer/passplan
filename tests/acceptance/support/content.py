"""The mounted folders: `content/` (read-only in passplan-administrator, mission-planning and
sim-clock) and `data/loads/` (mission-planning, command-control), design.md §10.1.

Where they are on the host is read from the running containers' bind mounts, so the tests
write into the folder the stack actually mounts, whichever checkout started it. Override
with PASSPLAN_CONTENT_DIR and PASSPLAN_LOADS_DIR.

Temporary content. Tests write procedures and templates whose IDs start with `zz-test-`
(design.md §5.5: IDs are lowercase letters, digits and '-', starting with a letter; the
repository's `.gitignore` ignores `content/**/zz-test-*`). Removal is still made reliable,
so the mounted folder holds no stray items: every writer removes what it wrote in teardown,
and `sweep()` (run at the start and end of the session) removes any `zz-test-*` left by an
interrupted run. A tracked file that a
test changes (only the TC-06 executive test, which changes `nominal.yaml`) is backed up
first and put back by `restore_backups()`, also at the start of the next session.

Writes are atomic: a file or folder is written in a staging folder next to these tests and
renamed into place, so passplan-administrator (which reads every 2 s) never sees half of it.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import time
import uuid
import warnings
from pathlib import Path
from typing import Any

import yaml

from support import compose, config

TEST_PREFIX = "zz-test-"
STAGING = Path(__file__).resolve().parents[1] / ".staging"
BACKUPS = STAGING / "backups"

_DESKTOP = re.compile(r"^/run/desktop/mnt/host/([a-zA-Z])/(.*)$")
_WSL = re.compile(r"^/mnt/([a-zA-Z])/(.*)$")


def _host_path(source: str) -> Path:
    """A bind mount's Source as Docker reports it -> a path on this host."""
    for pattern in (_DESKTOP, _WSL):
        m = pattern.match(source)
        if m and os.name == "nt":
            return Path(f"{m.group(1).upper()}:/{m.group(2)}")
    return Path(source)


def mount_source(service: str, destination: str) -> Path:
    cid = compose.container_id(service)
    for mount in compose.inspect(cid).get("Mounts", []):
        if mount.get("Destination") == destination:
            return _host_path(str(mount.get("Source")))
    raise AssertionError(f"{service} has no mount at {destination} (design.md §10.1)")


_cache: dict[str, Path] = {}


def content_dir() -> Path:
    if "content" not in _cache:
        env = os.environ.get("PASSPLAN_CONTENT_DIR")
        path = Path(env) if env else mount_source("passplan-administrator", "/content")
        assert (path / "scenarios").is_dir(), f"{path} does not look like the content folder"
        _cache["content"] = path
    return _cache["content"]


def loads_dir() -> Path:
    if "loads" not in _cache:
        env = os.environ.get("PASSPLAN_LOADS_DIR")
        _cache["loads"] = Path(env) if env else mount_source("mission-planning", "/data/loads")
    return _cache["loads"]


def procedures_dir() -> Path:
    return content_dir() / "procedures"


def templates_dir() -> Path:
    return content_dir() / "templates"


def new_id(label: str = "") -> str:
    """A fresh test ID: lowercase, digits and '-', well under 64 characters."""
    middle = f"{label}-" if label else ""
    return f"{TEST_PREFIX}{middle}{uuid.uuid4().hex[:10]}"


def _stage() -> Path:
    STAGING.mkdir(parents=True, exist_ok=True)
    path = STAGING / uuid.uuid4().hex
    path.mkdir()
    return path


def _dump(obj: dict[str, Any]) -> str:
    return yaml.safe_dump(obj, sort_keys=False, default_flow_style=False)


def _move_into_place(staged: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(staged, target)
    except OSError:  # another volume: copy (not atomic, but still complete before return)
        if staged.is_dir():
            shutil.copytree(staged, target, dirs_exist_ok=True)
            shutil.rmtree(staged, ignore_errors=True)
        else:
            shutil.copyfile(staged, target)
            staged.unlink(missing_ok=True)


def procedure_meta(procedure_id: str, version: int = 1, **overrides: Any) -> dict[str, Any]:
    """A valid procedure.yaml (design.md §5.1)."""
    meta: dict[str, Any] = {
        "procedure_id": procedure_id,
        "version": version,
        "description": "Acceptance-test procedure (temporary)",
        "scope": "spacecraft",
        "arguments": [],
        "constraints": [],
        "expected_duration_s": 10,
        "hazardous": False,
    }
    meta.update(overrides)
    return meta


SCRIPT = (
    '"""Temporary procedure written by the acceptance tests."""\n\n\n'
    "async def run(ctx, args):\n"
    '    ctx.log("acceptance test procedure")\n'
)


def write_procedure(
    procedure_id: str,
    meta: dict[str, Any] | None = None,
    script: str = SCRIPT,
    yaml_text: str | None = None,
    folder: str | None = None,
) -> Path:
    """Create or replace content/procedures/<folder>/ with procedure.yaml and
    <procedure_id>.py. `yaml_text` replaces the YAML verbatim (to write an invalid file);
    `folder` defaults to the procedure ID."""
    folder = folder or procedure_id
    assert folder.startswith(TEST_PREFIX), "tests only write zz-test-* content"
    target = procedures_dir() / folder
    staged = _stage()
    text = yaml_text if yaml_text is not None else _dump(meta or procedure_meta(procedure_id))
    if target.exists():  # change: replace the files one by one, YAML last
        (staged / f"{procedure_id}.py").write_text(script, encoding="utf-8", newline="\n")
        (staged / "procedure.yaml").write_text(text, encoding="utf-8", newline="\n")
        existing_script = target / f"{procedure_id}.py"
        if not existing_script.exists() or existing_script.read_text(encoding="utf-8") != script:
            _move_into_place(staged / f"{procedure_id}.py", existing_script)
        _move_into_place(staged / "procedure.yaml", target / "procedure.yaml")
        shutil.rmtree(staged, ignore_errors=True)
    else:
        folder_path = staged / folder
        folder_path.mkdir()
        (folder_path / "procedure.yaml").write_text(text, encoding="utf-8", newline="\n")
        (folder_path / f"{procedure_id}.py").write_text(script, encoding="utf-8", newline="\n")
        _move_into_place(folder_path, target)
        shutil.rmtree(staged, ignore_errors=True)
    return target


def remove_procedure(folder: str) -> None:
    """Take the folder away in one rename, then delete it."""
    assert folder.startswith(TEST_PREFIX)
    target = procedures_dir() / folder
    if not target.exists():
        return
    _take_away(target, _stage() / folder)


REMOVE_RETRY_S = 2.0  # real: how long a file lock may hold up a removal before the fallback


def _take_away(target: Path, trash: Path) -> None:
    """Move `target` out of content/ in one rename, then delete it. On Windows a file in it
    can be locked for a moment (WinError 5, e.g. by a scanner or the bind mount): retry for
    up to REMOVE_RETRY_S, then delete it in place, and if even that fails leave it and warn.
    A teardown never fails a run because of this; `zz-test-*` leftovers are swept by the
    next session's content guard."""
    deadline = time.monotonic() + REMOVE_RETRY_S
    while True:
        try:
            os.replace(target, trash)
            break
        except PermissionError:
            if time.monotonic() > deadline:
                if target.is_dir():
                    shutil.rmtree(target, ignore_errors=True)
                else:
                    with contextlib.suppress(OSError):
                        target.unlink()
                if target.exists():
                    warnings.warn(
                        f"could not remove {target.name} (locked); left in place", stacklevel=2
                    )
                shutil.rmtree(trash.parent, ignore_errors=True)
                return
            time.sleep(0.1)
    shutil.rmtree(trash.parent, ignore_errors=True)


def template_body(
    contact_type: str, version: int = 1, tx_off_offset_s: int = -30, **overrides: Any
) -> dict[str, Any]:
    """A valid template (design.md §5.1), shaped like the Nominal contact."""
    body: dict[str, Any] = {
        "contact_type": contact_type,
        "version": version,
        "description": "Acceptance-test template (temporary)",
        "activities": [
            _act("gep-check", "aos", -30),
            _act("tx-on", "aos", 30),
            _act("tx-off", "los", tx_off_offset_s),
            _act("archive-telemetry", "los", 0),
        ],
        "dynamic_window": {
            "start": {"ref": "aos", "offset_s": 60},
            "end": {"ref": "los", "offset_s": -60},
        },
    }
    body.update(overrides)
    return body


def _act(procedure_id: str, ref: str, offset_s: int, activity_id: str | None = None) -> dict:
    return {
        "activity_id": activity_id or procedure_id,
        "procedure_id": procedure_id,
        "arguments": {},
        "earliest_start": {"ref": ref, "offset_s": offset_s},
    }


def write_template(contact_type: str, body: dict[str, Any] | None = None) -> Path:
    assert contact_type.startswith(TEST_PREFIX), "tests only write zz-test-* content"
    target = templates_dir() / f"{contact_type}.yaml"
    staged = _stage()
    tmp = staged / f"{contact_type}.yaml"
    tmp.write_text(_dump(body or template_body(contact_type)), encoding="utf-8", newline="\n")
    _move_into_place(tmp, target)
    shutil.rmtree(staged, ignore_errors=True)
    return target


def remove_template(contact_type: str) -> None:
    assert contact_type.startswith(TEST_PREFIX)
    target = templates_dir() / f"{contact_type}.yaml"
    if not target.exists():
        return
    _take_away(target, _stage() / target.name)


def backup_and_replace(relative: str, text: str) -> None:
    """Change a tracked content file (relative to content/), keeping its original bytes in
    the staging folder until `restore_backups()` puts them back."""
    target = content_dir() / relative
    BACKUPS.mkdir(parents=True, exist_ok=True)
    backup = BACKUPS / relative.replace("/", "__")
    if not backup.exists():
        backup.write_bytes(target.read_bytes())
    staged = _stage()
    tmp = staged / target.name
    tmp.write_text(text, encoding="utf-8", newline="\n")
    _move_into_place(tmp, target)
    shutil.rmtree(staged, ignore_errors=True)


def restore_backups() -> list[str]:
    """Put back every tracked file a test changed. Returns what was restored."""
    restored: list[str] = []
    if not BACKUPS.is_dir():
        return restored
    for backup in sorted(BACKUPS.iterdir()):
        relative = backup.name.replace("__", "/")
        target = content_dir() / relative
        staged = _stage()
        tmp = staged / target.name
        shutil.copyfile(backup, tmp)
        _move_into_place(tmp, target)
        shutil.rmtree(staged, ignore_errors=True)
        backup.unlink()
        restored.append(relative)
    return restored


def sweep() -> list[str]:
    """Remove every zz-test-* procedure and template. Returns what was removed."""
    removed: list[str] = []
    if procedures_dir().is_dir():
        for path in procedures_dir().glob(f"{TEST_PREFIX}*"):
            remove_procedure(path.name)
            removed.append(f"procedures/{path.name}")
    if templates_dir().is_dir():
        for path in templates_dir().glob(f"{TEST_PREFIX}*"):
            remove_template(path.stem)
            removed.append(f"templates/{path.name}")
    if STAGING.is_dir():  # leftover staging folders; backups stay until restored
        for path in STAGING.iterdir():
            if path != BACKUPS:
                shutil.rmtree(path, ignore_errors=True)
    return removed


def scenario(name: str = "default") -> dict[str, Any]:
    path = content_dir() / "scenarios" / f"{name}.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def scenario_path(name: str = "default") -> Path:
    return content_dir() / "scenarios" / f"{name}.yaml"


def repo_content_is_mounted() -> bool:
    """Whether the content folder the stack mounts is this checkout's (informational)."""
    try:
        return content_dir().resolve() == (config.REPO_ROOT / "content").resolve()
    except OSError:
        return False
