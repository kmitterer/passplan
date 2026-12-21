"""Small comparison helpers shared by the tests."""

from __future__ import annotations

import re
from typing import Any

REVISION = re.compile(r"^[0-9a-f]{64}$")  # design.md §5.5: lowercase hex SHA-256


def revision_problems(value: Any, where: str) -> list[str]:
    """A catalog `revision` must be lowercase hex SHA-256, 64 characters (design.md §5.5).
    How the bytes are combined is internal, so only the format is checked."""
    if isinstance(value, str) and REVISION.match(value):
        return []
    return [f"{where}.revision {value!r} is not lowercase hex SHA-256 (64 characters)"]


def subset_problems(expected: Any, got: Any, path: str) -> list[str]:
    """Everything in `expected` must be in `got` with the same value. Extra fields in `got`
    are allowed (design.md §2.4: a producer may add an optional field). Lists must match
    element by element; 60 and 60.0 are equal."""
    if isinstance(expected, dict):
        if not isinstance(got, dict):
            return [f"{path}: expected an object, got {type(got).__name__}"]
        problems: list[str] = []
        for key, value in expected.items():
            if key not in got:
                problems.append(f"{path}.{key}: missing")
            else:
                problems += subset_problems(value, got[key], f"{path}.{key}")
        return problems
    if isinstance(expected, list):
        if not isinstance(got, list):
            return [f"{path}: expected a list, got {type(got).__name__}"]
        if len(expected) != len(got):
            return [f"{path}: {len(got)} items, expected {len(expected)}"]
        return [
            p
            for i, (e, g) in enumerate(zip(expected, got, strict=True))
            for p in subset_problems(e, g, f"{path}[{i}]")
        ]
    if isinstance(expected, bool) or isinstance(got, bool):
        same = type(expected) is type(got) and expected == got
    else:
        same = expected == got
    return [] if same else [f"{path}: {got!r}, expected {expected!r}"]


def exactly_equal(a: Any, b: Any) -> bool:
    """Equal including JSON types: True is not 1, 1 is not "1", and 3 is not 3.0 (arguments
    must arrive unchanged, REQ-005; a number that changes from integer to decimal has been
    changed)."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(exactly_equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(exactly_equal(x, y) for x, y in zip(a, b, strict=True))
    return a == b
