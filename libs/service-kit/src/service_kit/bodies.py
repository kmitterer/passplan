"""Base model for HTTP request bodies (design.md §2.4).

Request bodies refuse unknown fields with 422, so a mistyped field in an operator's request
is never silently dropped. (Event payloads differ: they ignore unknown fields when read; see
``contracts.payload``.)
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict


class RequestBody(BaseModel):
    """Every HTTP request body model derives from this."""

    model_config = ConfigDict(extra="forbid")


def lenient_body_models(app: FastAPI) -> list[str]:
    """The request bodies of ``app`` that would accept unknown fields (should be none).

    Read from the OpenAPI document, where a body that refuses unknown fields has
    ``additionalProperties: false``.
    """
    spec = app.openapi()
    schemas: dict[str, Any] = spec.get("components", {}).get("schemas", {})
    lenient: list[str] = []
    for path, operations in spec.get("paths", {}).items():
        for method, operation in operations.items():
            content = operation.get("requestBody", {}).get("content", {})
            for media in content.values():
                schema = media.get("schema", {})
                ref = schema.get("$ref", "")
                name = ref.rsplit("/", 1)[-1] if ref else "<inline>"
                resolved = schemas.get(name, schema)
                if resolved.get("type", "object") == "object" and (
                    resolved.get("additionalProperties") is not False
                ):
                    lenient.append(f"{method.upper()} {path}: {name}")
    return lenient
