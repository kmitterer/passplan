"""CloudEvents 1.0 envelope, structured JSON mode, as the Kafka message value (design.md §2.1)."""

from __future__ import annotations

import builtins
import json
import re
import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import Field, field_validator

from contracts.fields import Id, Timestamp
from contracts.payload import Payload

TRACEPARENT_PATTERN = r"^[0-9a-f]{2}-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$"
_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


def new_event_id() -> str:
    """A new CloudEvents ``id``: a random UUID."""
    return str(uuid.uuid4())


class CloudEvent(Payload):
    """The envelope. ``time`` is simulated; ``subject`` is the SCID when the event concerns
    one spacecraft; ``traceparent`` is the W3C trace context extension."""

    specversion: Literal["1.0"] = "1.0"
    id: str = Field(default_factory=new_event_id)
    source: str = Field(min_length=1)
    type: str = Field(min_length=1)
    time: Timestamp
    subject: Id | None = None
    datacontenttype: Literal["application/json"] = "application/json"
    traceparent: str | None = Field(default=None, pattern=TRACEPARENT_PATTERN)
    data: dict[str, Any]

    @field_validator("id")
    @classmethod
    def _id_is_uuid(cls, value: str) -> str:
        if not _UUID_RE.fullmatch(value):
            raise ValueError("id must be a UUID")
        return value

    @classmethod
    def build(
        cls,
        *,
        type: str,
        source: str,
        time: datetime,
        data: Payload,
        subject: str | None = None,
        traceparent: str | None = None,
    ) -> CloudEvent:
        """Wrap a payload model in a new envelope."""
        return cls(
            type=type,
            source=source,
            time=time,
            subject=subject,
            traceparent=traceparent,
            data=data.to_wire(),
        )

    def data_as[P: Payload](self, model: builtins.type[P]) -> P:
        """Read ``data`` as a payload model, ignoring unknown fields."""
        return model.from_wire(self.data)

    def to_bytes(self) -> bytes:
        """The Kafka message value."""
        return json.dumps(self.to_wire(), separators=(",", ":")).encode("utf-8")

    @classmethod
    def from_bytes(cls, raw: bytes) -> CloudEvent:
        """Read a Kafka message value. Raises ``ValueError`` if it isn't a valid envelope."""
        decoded = json.loads(raw)
        if not isinstance(decoded, dict):
            raise ValueError("a CloudEvent must be a JSON object")
        return cls.from_wire(decoded)
