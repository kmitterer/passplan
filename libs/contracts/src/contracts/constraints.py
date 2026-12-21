"""The constraint grammar of procedures (design.md §4.4, REQ-021).

An expression is ``<telemetry-name> <op> <literal>``: ``op`` is one of ``== != < <= > >=``
and the literal is a number, ``true``/``false`` or a quoted string. Expressions are parsed
by this small grammar, never ``eval``. passplan-administrator refuses a procedure whose
constraints don't parse; passplan-executive evaluates them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

Operator = Literal["==", "!=", "<", "<=", ">", ">="]
LiteralValue = bool | int | float | str

_EXPRESSION = re.compile(
    r"""^\s*
    (?P<name>[A-Za-z_][A-Za-z0-9_.]{0,63})
    \s*(?P<op>==|!=|<=|>=|<|>)\s*
    (?P<literal>
        "(?P<dq>[^"\\]*)"
      | '(?P<sq>[^'\\]*)'
      | (?P<bool>true|false)
      | (?P<number>[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)
    )
    \s*$""",
    re.VERBOSE,
)


class ConstraintError(ValueError):
    """An expression that doesn't follow the grammar."""


@dataclass(frozen=True, slots=True)
class Constraint:
    """A parsed expression."""

    name: str
    op: Operator
    value: LiteralValue


def parse_constraint(text: str) -> Constraint:
    """Parse one expression. Raises :class:`ConstraintError` if it isn't valid."""
    match = _EXPRESSION.match(text)
    if match is None:
        raise ConstraintError("not '<telemetry-name> <op> <literal>'")
    op: Operator = match["op"]  # type: ignore[assignment]  # the regex allows only these
    value: LiteralValue
    if match["dq"] is not None:
        value = match["dq"]
    elif match["sq"] is not None:
        value = match["sq"]
    elif match["bool"] is not None:
        value = match["bool"] == "true"
    else:
        number = match["number"]
        value = float(number) if any(c in number for c in ".eE") else int(number)
    if isinstance(value, str | bool) and op not in ("==", "!="):
        raise ConstraintError("strings and booleans compare only with == or !=")
    return Constraint(match["name"], op, value)
