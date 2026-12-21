"""Content files: procedures and contact templates (design.md §5.1, ADR 0010, REQ-101).

```
<content>/procedures/<procedure_id>/procedure.yaml   metadata
<content>/procedures/<procedure_id>/<procedure_id>.py the script: async def run(ctx, args)
<content>/templates/<contact_type>.yaml               a contact template
```

A scan reads every item, checks it and computes its **revision**: the SHA-256 of the YAML
and, for a procedure, the script. An invalid item (bad YAML, a missing or unknown field, an
ID that doesn't match its folder or file name, a constraint that doesn't parse) is
rejected and treated as absent. Names starting with ``.`` are ignored (editor files).
Pure and synchronous: the caller runs it in a thread.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from contracts import (
    DynamicWindow,
    ProcedureUpdate,
    TemplateActivity,
    TemplateUpdate,
)
from contracts.catalog import CATALOG_ID_PATTERN, CatalogId, ContactType, Scope
from contracts.constraints import ConstraintError, parse_constraint
from contracts.fields import Id
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
)

PROCEDURES = "procedures"
TEMPLATES = "templates"
PROCEDURE_FILE = "procedure.yaml"
TEMPLATE_SUFFIX = ".yaml"
MAX_FILE_BYTES = 1_000_000

Kind = Literal["procedure", "template"]
CATALOG_ID_RE = re.compile(CATALOG_ID_PATTERN)


class ProcedureFile(BaseModel):
    """``procedure.yaml``. Every field is required; unknown fields are refused."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    procedure_id: CatalogId
    version: Annotated[StrictInt, Field(ge=1)]
    description: StrictStr
    scope: Scope
    arguments: list[Id]
    constraints: list[StrictStr]
    expected_duration_s: Annotated[StrictInt | StrictFloat, Field(ge=0)]
    hazardous: StrictBool

    @field_validator("constraints")
    @classmethod
    def _constraints_parse(cls, value: list[str]) -> list[str]:
        for expression in value:
            try:
                parse_constraint(expression)
            except ConstraintError as exc:
                raise ValueError(f"constraint {expression!r}: {exc}") from exc
        return value


class TemplateFile(BaseModel):
    """``<contact_type>.yaml``. Every field is required; unknown fields are refused."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    contact_type: ContactType
    version: Annotated[StrictInt, Field(ge=1)]
    description: StrictStr
    activities: list[TemplateActivity]
    dynamic_window: DynamicWindow

    @field_validator("activities")
    @classmethod
    def _unique_activity_ids(cls, value: list[TemplateActivity]) -> list[TemplateActivity]:
        ids = [activity.activity_id for activity in value]
        if len(ids) != len(set(ids)):
            raise ValueError("activity_id must be unique in the template")
        return value


@dataclass(frozen=True, slots=True)
class LoadedProcedure:
    """A valid procedure: its event payload and its script."""

    payload: ProcedureUpdate
    script: bytes


@dataclass(frozen=True, slots=True)
class LoadedTemplate:
    """A valid template: its event payload."""

    payload: TemplateUpdate


@dataclass(frozen=True, slots=True)
class Rejection:
    """An item that was refused. ``fingerprint`` identifies the files' content."""

    kind: Kind
    key: str
    path: str
    reason: str
    detail: str
    fingerprint: str


@dataclass(slots=True)
class Scan:
    """The valid items found, and the rejected ones."""

    procedures: dict[str, LoadedProcedure] = field(default_factory=dict)
    templates: dict[str, LoadedTemplate] = field(default_factory=dict)
    rejections: list[Rejection] = field(default_factory=list)


class _Rejected(Exception):
    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


def revision(yaml_bytes: bytes, script: bytes = b"") -> str:
    """Lowercase hex SHA-256 of the YAML bytes followed by the script's (design.md §5.5)."""
    return hashlib.sha256(yaml_bytes + script).hexdigest()


def scan_content(content_dir: Path) -> Scan:
    """Read every procedure and template under ``content_dir``."""
    scan = Scan()
    for folder in _entries(content_dir / PROCEDURES, directories=True):
        key = folder.name
        try:
            scan.procedures[key] = load_procedure(folder)
        except _Rejected as rejected:
            scan.rejections.append(
                _rejection(
                    "procedure",
                    key,
                    folder,
                    content_dir,
                    rejected,
                    fingerprint=_fingerprint(folder),
                )
            )
    for path in _entries(content_dir / TEMPLATES, directories=False):
        if path.suffix != TEMPLATE_SUFFIX:
            continue
        key = path.stem
        try:
            scan.templates[key] = load_template(path)
        except _Rejected as rejected:
            scan.rejections.append(
                _rejection(
                    "template", key, path, content_dir, rejected, fingerprint=_fingerprint(path)
                )
            )
    return scan


def load_procedure(folder: Path) -> LoadedProcedure:
    """Read and check one procedure folder."""
    key = folder.name
    if not CATALOG_ID_RE.fullmatch(key):
        raise _Rejected("invalid-name", "the folder name is not a valid procedure ID")
    yaml_bytes = _read(folder / PROCEDURE_FILE)
    script = _read(folder / f"{key}.py")
    data = _parse_yaml(yaml_bytes)
    try:
        parsed = ProcedureFile.model_validate(data)
    except ValidationError as exc:
        raise _Rejected("invalid-field", _summary(exc)) from exc
    if parsed.procedure_id != key:
        raise _Rejected("id-mismatch", "procedure_id does not equal the folder name")
    payload = ProcedureUpdate(
        revision=revision(yaml_bytes, script),
        **parsed.model_dump(),
    )
    return LoadedProcedure(payload=payload, script=script)


def load_template(path: Path) -> LoadedTemplate:
    """Read and check one template file."""
    key = path.stem
    if not CATALOG_ID_RE.fullmatch(key):
        raise _Rejected("invalid-name", "the file name is not a valid contact type")
    yaml_bytes = _read(path)
    data = _parse_yaml(yaml_bytes)
    try:
        parsed = TemplateFile.model_validate(data)
    except ValidationError as exc:
        raise _Rejected("invalid-field", _summary(exc)) from exc
    if parsed.contact_type != key:
        raise _Rejected("id-mismatch", "contact_type does not equal the file name")
    payload = TemplateUpdate(
        contact_type=parsed.contact_type,
        version=parsed.version,
        revision=revision(yaml_bytes),
        description=parsed.description,
        activities=parsed.activities,
        dynamic_window=parsed.dynamic_window,
    )
    return LoadedTemplate(payload=payload)


def _entries(folder: Path, *, directories: bool) -> Iterator[Path]:
    if not folder.is_dir():
        return
    for entry in sorted(folder.iterdir()):
        if entry.name.startswith("."):
            continue
        if entry.is_dir() == directories:
            yield entry


def _read(path: Path) -> bytes:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise _Rejected("too-large", f"{path.name} is larger than {MAX_FILE_BYTES} bytes")
        return path.read_bytes()
    except FileNotFoundError as exc:
        raise _Rejected("missing-file", f"{path.name} is missing") from exc
    except OSError as exc:
        raise _Rejected("unreadable", f"{path.name} could not be read") from exc


def _parse_yaml(raw: bytes) -> dict[str, Any]:
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise _Rejected("bad-yaml", "the YAML does not parse") from exc
    if not isinstance(data, dict):
        raise _Rejected("bad-yaml", "the YAML is not a mapping")
    return data


def _summary(exc: ValidationError) -> str:
    problems = []
    for error in exc.errors()[:5]:
        where = ".".join(str(part) for part in error.get("loc", ())) or "(root)"
        problems.append(f"{where}: {error.get('msg', '')}")
    return "; ".join(problems)


def _fingerprint(path: Path) -> str:
    """Identifies the current content of a rejected item, so it is logged once."""
    digest = hashlib.sha256(path.name.encode())
    files = sorted(p for p in path.rglob("*") if p.is_file()) if path.is_dir() else [path]
    for file in files:
        digest.update(file.name.encode())
        try:
            digest.update(file.read_bytes()[:MAX_FILE_BYTES])
        except OSError:
            digest.update(b"<unreadable>")
    return digest.hexdigest()


def _rejection(
    kind: Kind, key: str, path: Path, root: Path, rejected: _Rejected, *, fingerprint: str
) -> Rejection:
    try:
        relative = path.relative_to(root).as_posix()
    except ValueError:
        relative = path.name
    return Rejection(kind, key, relative, rejected.reason, rejected.detail, fingerprint)
