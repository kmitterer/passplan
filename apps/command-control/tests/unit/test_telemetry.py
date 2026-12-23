"""Telemetry decoding and the script fetch (design.md §6.3)."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
from command_control.procedures import (
    AdministratorClient,
    ProcedureUnknownError,
    ScriptUnavailableError,
)
from command_control.runner import Runner
from command_control.telemetry import TelemetryDecoder
from contracts import (
    CloudEvent,
    CommandAck,
    DownlinkFrame,
    SpacecraftStateReport,
    events,
)
from service_kit.fakes import FakeRedis, Recorder
from service_kit.redis_keys import CommandControl
from simclock import Anchor, ManualWallClock, SimClock

T0 = datetime(2027, 1, 4, 0, 10, 3, tzinfo=UTC)
VALUES: dict[str, Any] = {
    "tx_state": "on",
    "battery_soc": 79.5,
    "storage_used_pct": 12.25,
    "schedule_version": 3,
    "heater_state": "off",
    "safe_mode": False,
}


def decoder() -> tuple[TelemetryDecoder, Runner, Recorder, FakeRedis]:
    wall = ManualWallClock(datetime(2026, 12, 21, tzinfo=UTC))
    clock = SimClock(wall)
    clock.set_anchor(Anchor(T0, wall.now(), 1, False, 1))
    redis, recorder = FakeRedis(), Recorder()

    async def fetch(_: str) -> bytes:
        raise AssertionError

    runner = Runner(clock, recorder, redis, fetch, loads_dir=Path("."))  # type: ignore[arg-type]
    return TelemetryDecoder(runner, recorder, redis), runner, recorder, redis  # type: ignore[arg-type]


def downlink(values: dict[str, Any], acks: list[CommandAck] | None = None) -> CloudEvent:
    frame = DownlinkFrame(
        scid="101",
        frame_seq=7,
        values=values,
        acks=acks or [],
        contact_id="c-0000000000000001",
        antenna="SVB-1",
    )
    return CloudEvent.build(
        type=events.TELEMETRY_FORWARD, source="ground", time=T0, subject="101", data=frame
    )


def record(offset: int) -> SimpleNamespace:
    return SimpleNamespace(topic="ground.downlink.v1", partition=0, offset=offset)


async def test_a_frame_becomes_a_state_report() -> None:
    decode, runner, recorder, redis = decoder()
    seen: list[tuple[str, datetime, dict[str, Any], list[CommandAck]]] = []
    runner.on_frame = lambda *args: seen.append(args)  # type: ignore[method-assign]
    ack = CommandAck(command_id="k", result="accepted")
    await decode.handle(downlink(VALUES, [ack]), record(5))
    ((topic, key, event),) = recorder.sent
    assert (topic, key, event.type, event.time) == (
        "command-control.spacecraft-state.v1",
        "101",
        events.SPACECRAFT_STATE_REPORT,
        T0,
    )
    report = event.data_as(SpacecraftStateReport)
    assert (report.tx_state, report.battery_soc, report.storage_used_pct) == ("on", 79.5, 12.25)
    assert (report.schedule_version, report.sampled_at) == (3, T0)
    assert report.values == VALUES
    assert seen == [("101", T0, VALUES, [ack])]
    state = redis.hashes[CommandControl.spacecraft_state("101")]
    assert state["sampled_at"] == "2027-01-04T00:10:03.000Z"
    assert json.loads(state["values"]) == VALUES
    assert redis.strings[CommandControl.offset("ground.downlink.v1", 0)] == "5"


@pytest.mark.parametrize(
    "values", [{k: v for k, v in VALUES.items() if k != "tx_state"}, VALUES | {"battery_soc": "x"}]
)
async def test_a_frame_without_the_state_fields_is_rejected(values: dict[str, Any]) -> None:
    decode, _, recorder, redis = decoder()
    await decode.handle(downlink(values), record(6))
    assert recorder.sent == []
    assert CommandControl.spacecraft_state("101") not in redis.hashes
    assert redis.strings[CommandControl.offset("ground.downlink.v1", 0)] == "6"


async def test_other_event_types_are_skipped() -> None:
    decode, _, recorder, redis = decoder()
    event = downlink(VALUES)
    other = CloudEvent.model_validate(event.model_dump() | {"type": "ground.other.v1"})
    await decode.handle(other, record(8))
    assert recorder.sent == []
    assert CommandControl.offset("ground.downlink.v1", 0) not in redis.strings


# ---------------------------------------------------------------------- script fetch


class Handler(BaseHTTPRequestHandler):
    answers: ClassVar[list[int]] = []
    paths: ClassVar[list[str]] = []

    def do_GET(self) -> None:
        Handler.paths.append(self.path)
        status = Handler.answers.pop(0) if Handler.answers else 200
        body = b"STEPS = 1\n" if status == 200 else b"{}"
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def server() -> Iterator[str]:
    Handler.answers, Handler.paths = [], []
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def client(url: str) -> AdministratorClient:
    return AdministratorClient(url, delays=lambda: iter([0.0, 0.0, 0.0]))


async def test_fetch_returns_the_script(server: str) -> None:
    assert await client(server)("tx-on") == b"STEPS = 1\n"
    assert Handler.paths == ["/v1/procedures/tx-on/script"]


async def test_fetch_404_is_procedure_unknown_without_retry(server: str) -> None:
    Handler.answers = [404]
    with pytest.raises(ProcedureUnknownError):
        await client(server)("nope")
    assert len(Handler.paths) == 1


async def test_fetch_retries_then_succeeds(server: str) -> None:
    Handler.answers = [503, 500]
    assert await client(server)("tx-on") == b"STEPS = 1\n"
    assert len(Handler.paths) == 3


async def test_fetch_gives_up_after_3_attempts(server: str) -> None:
    Handler.answers = [503, 503, 503, 503]
    with pytest.raises(ScriptUnavailableError):
        await client(server)("tx-on")
    assert len(Handler.paths) == 3


async def test_fetch_without_a_server_is_unavailable() -> None:
    probe = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = probe.server_address[1]
    probe.server_close()  # nothing listens there now
    async with asyncio.timeout(20):
        with pytest.raises(ScriptUnavailableError):
            await client(f"http://127.0.0.1:{port}")("tx-on")
