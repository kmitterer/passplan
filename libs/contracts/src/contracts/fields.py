"""Field conventions shared by every contract (design.md §2.4).

- IDs are strings of letters, digits, ``-``, ``_`` and ``.``, at most 64 characters.
  Contact IDs are ``c-`` and 16 lowercase hex digits (REQ-065).
- Times are RFC 3339 UTC with ``Z`` and milliseconds. They are simulated unless the field
  name starts with ``wall_``.
- Durations are seconds, as numbers, in fields ending ``_s``.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Annotated, Any

from pydantic import BeforeValidator, PlainSerializer, StringConstraints

ID_PATTERN = r"^[A-Za-z0-9._-]{1,64}$"
ID_RE = re.compile(ID_PATTERN)

Id = Annotated[str, StringConstraints(pattern=ID_PATTERN)]
"""An identifier, SCIDs included (``"101"``)."""


CONTACT_ID_PATTERN = r"^c-[0-9a-f]{16}$"
CONTACT_ID_RE = re.compile(CONTACT_ID_PATTERN)

ContactId = Annotated[str, StringConstraints(pattern=CONTACT_ID_PATTERN)]
"""A contact's ID (REQ-065, BD-106): ``c-`` and 16 lowercase hex digits, assigned once by
Mission Planning and kept in every schedule version."""


def is_valid_contact_id(value: str) -> bool:
    """True when ``value`` is a contact ID (REQ-065)."""
    return bool(CONTACT_ID_RE.fullmatch(value))


def is_valid_id(value: str) -> bool:
    """True when ``value`` follows the ID convention."""
    return bool(ID_RE.fullmatch(value))


def format_time(value: datetime) -> str:
    """Format an aware datetime as RFC 3339 UTC with milliseconds and ``Z``."""
    if value.tzinfo is None:
        raise ValueError("time must be timezone-aware")
    utc = value.astimezone(UTC)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"


def parse_time(text: str) -> datetime:
    """Parse an RFC 3339 time with an offset; the result is UTC, to the millisecond."""
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        raise ValueError("time must carry an offset, such as Z")
    return _truncate_ms(parsed.astimezone(UTC))


def _truncate_ms(value: datetime) -> datetime:
    return value.replace(microsecond=(value.microsecond // 1000) * 1000)


def _coerce_time(value: Any) -> datetime:
    if isinstance(value, str):
        return parse_time(value)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValueError("time must be timezone-aware")
        return _truncate_ms(value.astimezone(UTC))
    raise ValueError("time must be an RFC 3339 string or a datetime")


Timestamp = Annotated[
    datetime,
    BeforeValidator(_coerce_time),
    PlainSerializer(format_time, return_type=str, when_used="json"),
]
"""A UTC time, kept to the millisecond, written as ``2027-01-04T00:00:00.000Z``."""
