"""``consumer-resumed``: every consumer logs where each partition starts (design.md §6.8)."""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest
from aiokafka.structs import TopicPartition
from service_kit import kafka, logs

pytestmark = [pytest.mark.req("REQ-705"), pytest.mark.req("REQ-905")]


def _resumed(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if getattr(r, "event.action", None) == "consumer-resumed"]


def test_one_line_with_each_partitions_next_offset(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    kafka.log_resumed(
        "event-consumer",
        {
            TopicPartition("b.v1", 1): 7,
            TopicPartition("a.v1", 2): 0,
            TopicPartition("a.v1", 0): 12,
        },
    )
    (line,) = _resumed(caplog)
    assert line.details == {  # type: ignore[attr-defined]
        "consumer": "event-consumer",
        "offsets": {"a.v1:0": 12, "a.v1:2": 0, "b.v1:1": 7},
    }


def test_the_offsets_stay_a_json_object_in_the_log_line(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    kafka.log_resumed("c", {TopicPartition("t", 0): 3, TopicPartition("t", 1): 9})
    formatter = logs.EcsFormatter(
        service_name="ground", service_version="0.1.0", environment="demo"
    )
    line = json.loads(formatter.format(_resumed(caplog)[0]))
    assert line["event.action"] == "consumer-resumed"
    assert line["details"]["offsets"] == {"t:0": 3, "t:1": 9}


class _Positions:
    def __init__(self, positions: dict[TopicPartition, int]) -> None:
        self._positions = positions

    async def position(self, tp: TopicPartition) -> int:
        return self._positions[tp]


async def test_a_group_consumer_logs_after_each_assignment(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    tp = TopicPartition("t", 1)
    listener = kafka._ResumeLogger("g", _Positions({tp: 41}))  # type: ignore[arg-type]
    await listener.on_partitions_assigned(set())
    assert _resumed(caplog) == []
    await listener.on_partitions_assigned({tp})
    (line,) = _resumed(caplog)
    assert line.details == {"consumer": "g", "offsets": {"t:1": 41}}  # type: ignore[attr-defined]


async def test_unknown_positions_are_logged_without_stopping_the_consumer(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)

    class Broken:
        async def position(self, tp: Any) -> int:
            raise RuntimeError("not assigned")

    listener = kafka._ResumeLogger("g", Broken())  # type: ignore[arg-type]
    await listener.on_partitions_assigned({TopicPartition("t", 0)})
    (line,) = _resumed(caplog)
    assert getattr(line, "event.outcome") == "unknown"


def test_a_consumer_that_rebuilds_from_a_compacted_topic_logs_consumer_replayed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    kafka.log_resumed("clock-follower", {TopicPartition("sim-clock.clock.v1", 0): 0}, replay=True)
    assert _resumed(caplog) == []
    (line,) = [r for r in caplog.records if getattr(r, "event.action", None) == "consumer-replayed"]
    assert line.details["offsets"] == {"sim-clock.clock.v1:0": 0}  # type: ignore[attr-defined]
