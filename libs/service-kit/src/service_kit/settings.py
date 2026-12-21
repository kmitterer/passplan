"""Settings from environment variables only (twelve-factor).

Secrets are :class:`pydantic.SecretStr`, so they never appear in a log line or a repr.
The defaults suit an application run on the host against the Compose stack's host ports.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from importlib import metadata

from pydantic import BaseModel, ConfigDict, Field, SecretStr


class RedisSettings(BaseModel):
    """Redis connection. Each application connects as its own ACL user (ADR 0008)."""

    model_config = ConfigDict(frozen=True)

    host: str = "127.0.0.1"
    port: int = 16379
    username: str
    password: SecretStr | None = None


class PostgresSettings(BaseModel):
    """PostgreSQL connection. Each application has its own database and user (ADR 0010)."""

    model_config = ConfigDict(frozen=True)

    host: str = "127.0.0.1"
    port: int = 15432
    database: str
    user: str
    password: SecretStr | None = None


class Settings(BaseModel):
    """What every application reads from its environment."""

    model_config = ConfigDict(frozen=True)

    service_name: str
    service_version: str = "0.1.0"
    environment: str = "demo"
    log_level: str = "INFO"
    http_host: str = "0.0.0.0"
    http_port: int = 8080
    kafka_bootstrap_servers: str = "127.0.0.1:19092"
    readiness_interval_s: float = Field(default=2.0, gt=0)
    shutdown_drain_s: int = Field(default=3, ge=0)
    """After SIGTERM, keep serving this long (real) with ``/readyz`` 503 (design.md §10.1)."""
    shutdown_timeout_s: int = Field(default=12, ge=1)
    """Then stop accepting; requests in flight may take this long to finish. Drain, this
    and stopping the components fit in Compose's ``stop_grace_period`` of 20 s."""
    redis: RedisSettings | None = None
    postgres: PostgresSettings | None = None

    @classmethod
    def from_env(
        cls,
        service_name: str,
        *,
        use_redis: bool = True,
        use_postgres: bool = False,
        environ: Mapping[str, str] | None = None,
    ) -> Settings:
        """Read the settings of ``service_name`` from ``environ`` (default ``os.environ``)."""
        env = os.environ if environ is None else environ

        def get(name: str, default: str | None = None) -> str | None:
            value = env.get(name)
            return default if value in (None, "") else value

        values: dict[str, object] = {"service_name": service_name}
        version = get("SERVICE_VERSION") or _package_version(service_name)
        if version:
            values["service_version"] = version
        for field, var in (
            ("environment", "SERVICE_ENVIRONMENT"),
            ("log_level", "LOG_LEVEL"),
            ("http_host", "HTTP_HOST"),
            ("http_port", "HTTP_PORT"),
            ("kafka_bootstrap_servers", "KAFKA_BOOTSTRAP_SERVERS"),
            ("readiness_interval_s", "READINESS_INTERVAL_S"),
            ("shutdown_drain_s", "SHUTDOWN_DRAIN_S"),
            ("shutdown_timeout_s", "SHUTDOWN_TIMEOUT_S"),
        ):
            value = get(var)
            if value is not None:
                values[field] = value
        if use_redis:
            redis: dict[str, object] = {"username": get("REDIS_USERNAME", service_name)}
            for field, var in (
                ("host", "REDIS_HOST"),
                ("port", "REDIS_PORT"),
                ("password", "REDIS_PASSWORD"),
            ):
                value = get(var)
                if value is not None:
                    redis[field] = value
            values["redis"] = RedisSettings.model_validate(redis)
        if use_postgres:
            default_name = service_name.replace("-", "_")
            pg: dict[str, object] = {
                "database": get("POSTGRES_DB", default_name),
                "user": get("POSTGRES_USER", default_name),
            }
            for field, var in (
                ("host", "POSTGRES_HOST"),
                ("port", "POSTGRES_PORT"),
                ("password", "POSTGRES_PASSWORD"),
            ):
                value = get(var)
                if value is not None:
                    pg[field] = value
            values["postgres"] = PostgresSettings.model_validate(pg)
        return cls.model_validate(values)


def _package_version(distribution: str) -> str | None:
    try:
        return metadata.version(distribution)
    except metadata.PackageNotFoundError:
        return None
