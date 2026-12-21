"""Telemetry decoding (design.md §6.3, Telemetry).

Each frame on ``ground.downlink.v1`` goes to the runner (values for the waiting steps,
acknowledgements for the sends), is published as ``command-control.spacecraft-state.report.v1``
and is kept as the spacecraft's latest state in Redis.
"""

from __future__ import annotations

import json
import logging
from functools import partial
from typing import Any

import redis.asyncio as aioredis
from contracts import CloudEvent, DownlinkFrame, SpacecraftStateReport, events, topics
from contracts.fields import format_time
from contracts.status import STATE_FIELDS
from pydantic import ValidationError
from service_kit import actions
from service_kit.backoff import retrying
from service_kit.kafka import EventConsumer
from service_kit.redis_keys import CommandControl
from service_kit.redis_store import next_offsets

from command_control import metrics
from command_control.runner import SERVICE, Publisher, Runner

log = logging.getLogger(__name__)


class TelemetryDecoder:
    def __init__(self, runner: Runner, publisher: Publisher, redis: aioredis.Redis) -> None:
        self._runner = runner
        self._publisher = publisher
        self._redis = redis

    async def handle(self, event: CloudEvent, record: Any) -> None:
        if event.type != events.TELEMETRY_FORWARD:
            return
        try:
            frame = event.data_as(DownlinkFrame)
            report = report_of(frame, event)
        except ValidationError:
            log.warning(
                "Event rejected",
                extra={
                    "event.action": actions.EVENT_REJECTED,
                    "event.reason": "invalid-payload",
                    "labels": {"cloudevent_id": event.id, "cloudevent_type": event.type},
                },
            )
            report = None
        if report is not None:
            self._runner.on_frame(frame.scid, event.time, frame.values, frame.acks)
            out = CloudEvent.build(
                type=events.SPACECRAFT_STATE_REPORT,
                source=SERVICE,
                time=event.time,
                subject=frame.scid,
                data=report,
                traceparent=event.traceparent,
            )
            await retrying(
                "kafka",
                partial(self._publisher.publish, topics.SPACECRAFT_STATE.name, frame.scid, out),
            )
            metrics.REPORTS.inc()
        await retrying("redis", partial(self._save, report, record))

    async def _save(self, report: SpacecraftStateReport | None, record: Any) -> None:
        async with self._redis.pipeline(transaction=True) as pipe:
            if report is not None:
                pipe.hset(
                    CommandControl.spacecraft_state(report.scid),
                    mapping={
                        "sampled_at": format_time(report.sampled_at),
                        "values": json.dumps(report.values),
                    },
                )
            pipe.set(CommandControl.offset(record.topic, record.partition), str(record.offset))
            await pipe.execute()


def report_of(frame: DownlinkFrame, event: CloudEvent) -> SpacecraftStateReport:
    """The report of one frame; ``ValidationError`` if a state field is missing or wrong."""
    state = {name: frame.values.get(name) for name in STATE_FIELDS}
    return SpacecraftStateReport.model_validate(
        {"scid": frame.scid, "sampled_at": event.time, **state, "values": frame.values}
    )


def downlink_consumer(
    bootstrap_servers: str, client_id: str, decoder: TelemetryDecoder, redis: aioredis.Redis
) -> EventConsumer:
    async def offsets(topic: str, partitions: list[int]) -> dict[int, int]:
        return await next_offsets(redis, CommandControl.offset, topic, partitions)

    return EventConsumer(
        "downlink-consumer",
        bootstrap_servers,
        client_id,
        [topics.DOWNLINK.name],
        decoder.handle,
        auto_offset_reset="latest",
        start_offsets=offsets,
    )


def task_consumer(
    bootstrap_servers: str, client_id: str, runner: Runner, redis: aioredis.Redis
) -> EventConsumer:
    async def offsets(topic: str, partitions: list[int]) -> dict[int, int]:
        return await next_offsets(redis, CommandControl.offset, topic, partitions)

    return EventConsumer(
        "task-consumer",
        bootstrap_servers,
        client_id,
        [topics.PASSPLAN_TASK.name],
        runner.handle_task_event,
        auto_offset_reset="latest",
        start_offsets=offsets,
    )
