"""The docker compose CLI, used to stop, start and signal containers and to read their
state, logs and resource use. Nothing here reads an application's internals."""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Any

from support import config


class ComposeError(RuntimeError):
    pass


def _base() -> list[str]:
    cmd = ["docker", "compose", "-f", str(config.COMPOSE_FILE)]
    if config.COMPOSE_ENV_FILE:
        cmd += ["--env-file", config.COMPOSE_ENV_FILE]
    if config.COMPOSE_PROJECT:
        cmd += ["-p", config.COMPOSE_PROJECT]
    return cmd


def _text(data: bytes | None) -> str:
    return (data or b"").decode("utf-8", errors="replace").replace("\r\n", "\n")


def run(
    *args: str,
    timeout: float = 120.0,
    check: bool = True,
    input_text: str | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run `docker compose <args>` (with `input_text` on its standard input, and `env` added
    to this process's environment for Compose's variable substitution). The command line
    is safe to show; the output may not be (for example `config`), so it is never put in an
    exception message."""
    # Bytes, not text mode: on Windows text mode turns every "\n" written to stdin into
    # "\r\n", so a password or key read in the container would end in a CR.
    raw = subprocess.run(
        [*_base(), *args],
        env=None if env is None else {**os.environ, **env},
        input=None if input_text is None else input_text.encode("utf-8"),
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    proc = subprocess.CompletedProcess(
        raw.args, raw.returncode, _text(raw.stdout), _text(raw.stderr)
    )
    if check and proc.returncode != 0:
        raise ComposeError(
            f"docker compose {' '.join(args)} exited {proc.returncode}: {proc.stderr[-2000:]}"
        )
    return proc


def docker(*args: str, timeout: float = 60.0) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        raise ComposeError(f"docker {args[0]} exited {proc.returncode}: {proc.stderr[-2000:]}")
    return proc


def _json_lines(text: str) -> list[dict[str, Any]]:
    text = text.strip()
    if not text:
        return []
    if text.startswith("["):  # older compose versions print one array
        return list(json.loads(text))
    return [json.loads(line) for line in text.splitlines() if line.strip()]


@dataclass
class ContainerState:
    service: str
    container_id: str
    name: str
    state: str  # running, exited, ...
    health: str  # healthy, unhealthy, starting, "" when there is no healthcheck
    exit_code: int
    image: str


def ps(all_containers: bool = True) -> dict[str, ContainerState]:
    args = ["ps", "--format", "json"]
    if all_containers:
        args.insert(1, "-a")
    out: dict[str, ContainerState] = {}
    for row in _json_lines(run(*args).stdout):
        out[row["Service"]] = ContainerState(
            service=row["Service"],
            container_id=row["ID"],
            name=row["Name"],
            state=row.get("State", ""),
            health=row.get("Health", "") or "",
            exit_code=int(row.get("ExitCode", 0) or 0),
            image=row.get("Image", ""),
        )
    return out


def container_id(service: str) -> str:
    cid = run("ps", "-a", "-q", service).stdout.strip().splitlines()
    if not cid:
        raise ComposeError(f"no container for service {service}")
    return cid[0]


def stop(service: str, timeout: float = 120.0) -> None:
    run("stop", service, timeout=timeout)


def start(service: str, timeout: float = 120.0) -> None:
    run("start", service, timeout=timeout)


def kill(service: str, signal: str) -> None:
    run("kill", "-s", signal, service, timeout=60.0)


def logs(service: str) -> list[str]:
    proc = run("logs", "--no-color", "--no-log-prefix", service, timeout=120.0)
    return proc.stdout.splitlines()


def resolved_config() -> dict[str, Any]:
    """`docker compose config` as JSON. It contains resolved secrets: never print it."""
    return json.loads(run("config", "--format", "json").stdout)


def service_env(service: str) -> dict[str, str]:
    """A service's environment from the resolved compose configuration (may hold secrets:
    never print it)."""
    env = resolved_config()["services"][service].get("environment") or {}
    if isinstance(env, list):
        env = dict(item.split("=", 1) for item in env if "=" in item)
    return {k: str(v) for k, v in env.items() if v is not None}


_DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)(h|ms|m|s|us|ns)")
_UNIT_S = {"h": 3600.0, "m": 60.0, "s": 1.0, "ms": 1e-3, "us": 1e-6, "ns": 1e-9}


def parse_go_duration(text: str) -> float:
    total = 0.0
    pos = 0
    for match in _DURATION_PART.finditer(text):
        if match.start() != pos:
            raise ValueError(f"not a duration: {text!r}")
        total += float(match.group(1)) * _UNIT_S[match.group(2)]
        pos = match.end()
    if pos != len(text) or pos == 0:
        raise ValueError(f"not a duration: {text!r}")
    return total


def stop_grace_period_s(service: str) -> float:
    """The service's stop_grace_period from the compose file; Docker's default is 10 s."""
    svc = resolved_config()["services"][service]
    value = svc.get("stop_grace_period")
    if value is None:
        return 10.0
    if isinstance(value, (int, float)):  # some versions print nanoseconds
        return float(value) / 1e9 if value > 10_000 else float(value)
    return parse_go_duration(str(value))


class DieWatcher:
    """Watches `docker events` for the `die` event of one container, so that its exit code is
    known even if a restart policy starts it again at once."""

    def __init__(self, cid: str) -> None:
        self._cid = cid
        self._events: queue.Queue[dict[str, Any]] = queue.Queue()
        self._proc = subprocess.Popen(
            [
                "docker",
                "events",
                "--filter",
                f"container={cid}",
                "--filter",
                "event=die",
                "--format",
                "{{json .}}",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
        )
        self.died = threading.Event()
        self.died_at_monotonic: float | None = None
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()
        time.sleep(0.5)  # let `docker events` subscribe before anything happens

    def _read(self) -> None:
        assert self._proc.stdout is not None
        for line in self._proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if self.died_at_monotonic is None:
                self.died_at_monotonic = time.monotonic()
            self._events.put(event)
            self.died.set()

    def wait(self, timeout: float) -> dict[str, Any] | None:
        try:
            return self._events.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self) -> None:
        self._proc.kill()
        self._proc.wait(timeout=10)


_SIZE = re.compile(r"^\s*([\d.]+)\s*([A-Za-z]*)\s*$")
_SIZE_UNITS = {
    "": 1,
    "b": 1,
    "kb": 1000,
    "mb": 1000**2,
    "gb": 1000**3,
    "tb": 1000**4,
    "kib": 1024,
    "mib": 1024**2,
    "gib": 1024**3,
    "tib": 1024**4,
}


def parse_size(text: str) -> int:
    """'45.3MiB' -> bytes."""
    match = _SIZE.match(text)
    if not match:
        raise ValueError(f"not a size: {text!r}")
    return int(float(match.group(1)) * _SIZE_UNITS[match.group(2).lower()])


@dataclass
class Stats:
    name: str
    mem_bytes: int
    mem_limit_bytes: int
    cpu_percent: float


def stats(container_ids: list[str]) -> list[Stats]:
    proc = docker("stats", "--no-stream", "--format", "{{json .}}", *container_ids, timeout=120.0)
    out: list[Stats] = []
    for row in _json_lines(proc.stdout):
        used, _, limit = row["MemUsage"].partition("/")
        out.append(
            Stats(
                name=row["Name"],
                mem_bytes=parse_size(used),
                mem_limit_bytes=parse_size(limit),
                cpu_percent=float(row["CPUPerc"].rstrip("%") or 0),
            )
        )
    return out


def inspect(container_or_image: str, kind: str = "container") -> dict[str, Any]:
    proc = docker(kind, "inspect", container_or_image)
    return json.loads(proc.stdout)[0]
