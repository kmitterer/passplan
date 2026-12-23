"""The constraint grammar of procedures (design.md §4.4, REQ-021).

An expression is ``<telemetry-name> <op> <literal>``: ``op`` is one of ``== != < <= > >=``
and the literal is a number, ``true``/``false`` or a quoted string. Expressions are parsed
by this small grammar, never ``eval``. passplan-administrator refuses a procedure whose
constraints don't parse; passplan-executive evaluates them with :func:`holds`, and so does
command-control's ``ctx.wait_for`` (design.md §6.3).
"""

from __future__ import annotations

import operator
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

Operator = Literal["==", "!=", "<", "<=", ">", ">="]
LiteralValue = bool | int | float | str

NAME_PATTERN = r"^[A-Za-z_][A-Za-z0-9_.]{0,63}$"
"""A telemetry name: a letter or ``_``, then letters, digits, ``_`` and ``.``; at most 64."""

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


def _same_kind(actual: object, literal: LiteralValue) -> bool:
    if isinstance(literal, bool):
        return isinstance(actual, bool)
    if isinstance(literal, str):
        return isinstance(actual, str)
    return isinstance(actual, int | float) and not isinstance(actual, bool)


def holds(constraint: Constraint, actual: object) -> bool:
    """Whether ``actual`` satisfies ``constraint``.

    A missing value (``None``) or one of another kind than the literal (a string compared
    with a number, a number with a boolean) doesn't hold. Numbers compare by value, so
    ``0 == 0.0``.
    """
    literal = constraint.value
    if actual is None or not _same_kind(actual, literal):
        return False
    if constraint.op in ("==", "!="):
        return (actual == literal) == (constraint.op == "==")
    # Ordering operators: the parser allows them only with numbers.
    return _ORDER[constraint.op](float(actual), float(literal))  # type: ignore[arg-type]


_ORDER: dict[str, Callable[[float, float], bool]] = {
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}
