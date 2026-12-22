"""The simulated clock seen from outside: each application's GET /v1/clock (design.md §3:
`sim_time`, `speed`, `paused`, `clock_version`), sim-clock's PUT /v1/clock, and the
anchor event `sim-clock.clock.set.v1` on the compacted `sim-clock.clock.v1` topic
(`sim_epoch`, `wall_anchor`, `speed`, `paused`)."""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx
from aiokafka import AIOKafkaConsumer, TopicPartition
from aiokafka.admin import AIOKafkaAdminClient

from support import config

# design.md §2.4: RFC 3339 UTC with Z and milliseconds.
RFC3339_MS_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")


def parse_time(text: str) -> float:
    """RFC 3339 'Z' time -> POSIX seconds."""
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


@dataclass
class ClockSample:
    app: str
    sim_time_text: str
    sim_time: float  # POSIX seconds, simulated
    speed: float
    paused: bool
    clock_version: int
    wall_sent: float  # host time.time() before the request
    wall_received: float  # host time.time() after the response

    @property
    def rtt(self) -> float:
        return self.wall_received - self.wall_sent

    @property
    def wall_mid(self) -> float:
        return (self.wall_sent + self.wall_received) / 2


def get_clock(c: httpx.Client, app: str) -> ClockSample:
    t0 = time.time()
    resp = c.get("/v1/clock")
    t1 = time.time()
    resp.raise_for_status()
    body = resp.json()
    return ClockSample(
        app=app,
        sim_time_text=body["sim_time"],
        sim_time=parse_time(body["sim_time"]),
        speed=float(body["speed"]),
        paused=bool(body["paused"]),
        clock_version=int(body["clock_version"]),
        wall_sent=t0,
        wall_received=t1,
    )


def best_sample(c: httpx.Client, app: str, n: int = 5) -> ClockSample:
    """The sample with the smallest round trip out of n, so that the uncertainty of when the
    application read its clock (± rtt/2) is as small as the link allows. This picks the best
    measurement; it doesn't retry a check."""
    samples = [get_clock(c, app) for _ in range(n)]
    return min(samples, key=lambda s: s.rtt)


def put_clock(speed: float, paused: bool, extra: dict[str, Any] | None = None) -> httpx.Response:
    body: dict[str, Any] = {"speed": speed, "paused": paused}
    if extra:
        body.update(extra)
    with httpx.Client(base_url=config.base_url("sim-clock"), timeout=config.HTTP_TIMEOUT_S) as c:
        return c.put("/v1/clock", json=body)


# TC-50: any two applications agree within 50 ms (real); times carry milliseconds.
AGREEMENT_REAL_S = 0.050
ROUNDING_SIM_S = 0.001


def offset_real(s: ClockSample, speed: float) -> float:
    """Where this application's clock is, in real seconds, relative to an ideal clock at
    `speed` started at host time 0. Only differences between applications mean anything."""
    return s.sim_time / speed - s.wall_mid


def agreement_problems(samples: dict[str, ClockSample], speed: float) -> list[str]:
    """TC-50's comparison: each pair of views, converted to "simulated time at the same host
    instant" with the known speed, within 50 ms (real) plus both half round trips plus the
    1 ms rounding of the times."""
    problems = []
    apps = list(samples)
    for i, a in enumerate(apps):
        for b in apps[i + 1 :]:
            sa, sb = samples[a], samples[b]
            diff = abs(offset_real(sa, speed) - offset_real(sb, speed))
            allowed = AGREEMENT_REAL_S + (sa.rtt + sb.rtt) / 2 + 2 * ROUNDING_SIM_S / speed
            if diff > allowed:
                problems.append(
                    f"{a} vs {b}: {diff * 1000:.1f} ms real apart (allowed {allowed * 1000:.1f}: "
                    f"{a}={sa.sim_time_text} rtt {sa.rtt * 1000:.1f} ms, "
                    f"{b}={sb.sim_time_text} rtt {sb.rtt * 1000:.1f} ms)"
                )
    return problems


def response_version(resp: httpx.Response) -> int | None:
    """The clock_version of the anchor a successful PUT /v1/clock returned (design.md §3),
    or None if the body doesn't carry one."""
    try:
        body = resp.json()
    except ValueError:
        return None
    v = body.get("clock_version") if isinstance(body, dict) else None
    return v if isinstance(v, int) and not isinstance(v, bool) else None


@dataclass
class Anchor:
    sim_epoch: float
    wall_anchor: float
    speed: float
    paused: bool
    clock_version: int | None
    raw_data: dict[str, Any]

    def expected_sim(self, wall: float) -> float:
        if self.paused:
            return self.sim_epoch
        return self.sim_epoch + (wall - self.wall_anchor) * self.speed


async def _read_latest_anchor(timeout_s: float) -> dict[str, Any] | None:
    consumer = AIOKafkaConsumer(
        bootstrap_servers=config.KAFKA_BOOTSTRAP,
        group_id=None,
        enable_auto_commit=False,
        auto_offset_reset="earliest",
        request_timeout_ms=int(timeout_s * 1000),
    )
    admin = AIOKafkaAdminClient(bootstrap_servers=config.KAFKA_BOOTSTRAP)
    await admin.start()
    try:
        described = await admin.describe_topics([config.CLOCK_TOPIC])
    finally:
        await admin.close()
    parts = {p["partition"] for t in described for p in t.get("partitions", [])}
    if not parts:
        return None
    await consumer.start()
    try:
        tps = [TopicPartition(config.CLOCK_TOPIC, p) for p in sorted(parts)]
        consumer.assign(tps)
        await consumer.seek_to_beginning(*tps)
        end = await consumer.end_offsets(tps)
        latest: tuple[int, dict[str, Any]] | None = None  # (kafka timestamp, event)
        deadline = time.monotonic() + timeout_s

        async def behind() -> bool:
            return any([await consumer.position(tp) < end[tp] for tp in tps])

        while await behind():
            if time.monotonic() > deadline:
                break
            batch = await consumer.getmany(timeout_ms=500)
            for records in batch.values():
                for rec in records:
                    if rec.key != config.CLOCK_KEY or rec.value is None:
                        continue
                    event = json.loads(rec.value)
                    if event.get("type") != config.CLOCK_EVENT_TYPE:
                        continue
                    if latest is None or rec.timestamp >= latest[0]:
                        latest = (rec.timestamp, event)
        return latest[1] if latest else None
    finally:
        await consumer.stop()


def latest_anchor(timeout_s: float = 10.0) -> tuple[Anchor | None, dict[str, Any] | None]:
    """The latest clock anchor event on the topic, and the raw CloudEvent."""
    event = asyncio.run(_read_latest_anchor(timeout_s))
    if event is None:
        return None, None
    data = event["data"]
    anchor = Anchor(
        sim_epoch=parse_time(data["sim_epoch"]),
        wall_anchor=parse_time(data["wall_anchor"]),
        speed=float(data["speed"]),
        paused=bool(data["paused"]),
        clock_version=int(data["clock_version"]) if "clock_version" in data else None,
        raw_data=data,
    )
    return anchor, event
