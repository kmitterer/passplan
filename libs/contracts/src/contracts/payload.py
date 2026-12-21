"""Base class for every contract model (design.md §2.4).

Models refuse unknown fields when they are built, and ignore them when they are read, so a
producer can add an optional field without breaking a consumer. Optional fields are left
out of the wire form rather than sent as ``null``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, ValidationInfo, model_validator

READ_CONTEXT = "contracts.read"


class Payload(BaseModel):
    """A contract model. Build it with the constructor; read it with :meth:`from_wire`."""

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    @model_validator(mode="before")
    @classmethod
    def _ignore_unknown_on_read(cls, data: Any, info: ValidationInfo) -> Any:
        if not (info.context and info.context.get(READ_CONTEXT)) or not isinstance(data, Mapping):
            return data
        known: set[str] = set()
        for name, field in cls.model_fields.items():
            known.add(name)
            if field.alias:
                known.add(field.alias)
        return {key: value for key, value in data.items() if key in known}

    @classmethod
    def from_wire(cls, data: Mapping[str, Any]) -> Self:
        """Read a model from its JSON form, ignoring fields this version doesn't know."""
        return cls.model_validate(data, context={READ_CONTEXT: True})

    def to_wire(self) -> dict[str, Any]:
        """The JSON form: aliases, RFC 3339 times, and no ``null`` optional fields."""
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)
