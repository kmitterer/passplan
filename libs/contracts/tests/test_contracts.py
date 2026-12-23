from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from contracts import ClockSet, CloudEvent, events, topics
from contracts.fields import format_time, is_valid_id, parse_time
from pydantic import ValidationError

REPO = Path(__file__).resolve().parents[3]
EPOCH = datetime(2027, 1, 4, tzinfo=UTC)


def clock_set(**overrides: object) -> ClockSet:
    values: dict[str, object] = {
        "sim_epoch": EPOCH,
        "wall_anchor": datetime(2026, 12, 21, 12, 0, tzinfo=UTC),
        "speed": 10.0,
        "paused": False,
        "clock_version": 1,
    }
    values.update(overrides)
    return ClockSet.model_validate(values)


class TestFields:
    def test_time_format_is_utc_with_milliseconds_and_z(self) -> None:
        value = datetime(2027, 1, 4, 1, 2, 3, 456789, tzinfo=timezone(timedelta(hours=2)))
        assert format_time(value) == "2027-01-03T23:02:03.456Z"

    def test_parse_time_accepts_offsets_and_returns_utc_ms(self) -> None:
        parsed = parse_time("2027-01-04T02:00:00.123456+02:00")
        assert parsed == datetime(2027, 1, 4, 0, 0, 0, 123000, tzinfo=UTC)

    def test_naive_time_is_refused(self) -> None:
        with pytest.raises(ValueError, match="offset"):
            parse_time("2027-01-04T00:00:00")
        with pytest.raises(ValueError, match="aware"):
            format_time(datetime(2027, 1, 4))

    @pytest.mark.parametrize("value", ["101", "c-0000010100000003", "a_b.c", "x" * 64])
    def test_valid_ids(self, value: str) -> None:
        assert is_valid_id(value)

    @pytest.mark.parametrize("value", ["", "x" * 65, "a b", "a:b", "a/b", "a*", "é"])
    def test_invalid_ids(self, value: str) -> None:
        assert not is_valid_id(value)


class TestClockSet:
    def test_wire_form(self) -> None:
        assert clock_set().to_wire() == {
            "sim_epoch": "2027-01-04T00:00:00.000Z",
            "wall_anchor": "2026-12-21T12:00:00.000Z",
            "speed": 10.0,
            "paused": False,
            "clock_version": 1,
        }

    @pytest.mark.parametrize("speed", [0, -1, 30.01, 31, 60])
    def test_speed_out_of_range_is_refused(self, speed: float) -> None:
        with pytest.raises(ValidationError):
            clock_set(speed=speed)

    @pytest.mark.parametrize("speed", [0.5, 1, 30])
    def test_speed_in_range(self, speed: float) -> None:
        assert clock_set(speed=speed).speed == speed

    def test_unknown_field_refused_when_built(self) -> None:
        with pytest.raises(ValidationError):
            clock_set(extra_field=1)

    def test_unknown_field_ignored_when_read(self) -> None:
        wire = clock_set().to_wire() | {"added_later": "x"}
        assert ClockSet.from_wire(wire) == clock_set()


class TestCloudEvent:
    def test_round_trip(self) -> None:
        event = CloudEvent.build(
            type=events.CLOCK_SET,
            source="sim-clock",
            time=EPOCH,
            data=clock_set(),
            traceparent="00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
        )
        wire = json.loads(event.to_bytes())
        assert wire["specversion"] == "1.0"
        assert wire["datacontenttype"] == "application/json"
        assert wire["time"] == "2027-01-04T00:00:00.000Z"
        assert "subject" not in wire  # optional fields are left out, never null
        back = CloudEvent.from_bytes(event.to_bytes())
        assert back == event
        assert back.data_as(ClockSet) == clock_set()

    def test_unknown_extension_ignored_when_read(self) -> None:
        event = CloudEvent.build(type=events.CLOCK_SET, source="s", time=EPOCH, data=clock_set())
        wire = event.to_wire() | {"someextension": "x"}
        assert CloudEvent.from_wire(wire) == event

    def test_id_must_be_uuid_and_subject_an_id(self) -> None:
        with pytest.raises(ValidationError):
            CloudEvent(id="not-a-uuid", source="s", type="t", time=EPOCH, data={})
        with pytest.raises(ValidationError):
            CloudEvent(source="s", type="t", time=EPOCH, data={}, subject="bad id")

    def test_bad_traceparent_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            CloudEvent(source="s", type="t", time=EPOCH, data={}, traceparent="nope")

    def test_from_bytes_refuses_non_objects(self) -> None:
        with pytest.raises(ValueError, match="object"):
            CloudEvent.from_bytes(b"[1, 2]")


class TestTopics:
    def test_names_are_unique_and_versioned(self) -> None:
        names = [topic.name for topic in topics.TOPICS]
        assert len(names) == len(set(names)) == 21
        for topic in topics.TOPICS:
            assert topic.name.endswith(".v1")
            assert topic.name.startswith(topic.producer + ".")
            assert topic.partitions == 3

    def test_compacted_and_retention(self) -> None:
        compacted = {t.name for t in topics.TOPICS if t.compacted}
        assert compacted == {
            "mission-planning.contact-schedule.v1",
            "passplan.dynamic-list.v1",
            "passplan.procedure.v1",
            "passplan.template.v1",
            "command-control.spacecraft-state.v1",
            "sim-clock.clock.v1",
            "passplan.forecast.v1",
        }
        seven_days = {t.name for t in topics.TOPICS if t.retention_ms == topics.RETENTION_7D_MS}
        assert seven_days == {
            "mission-planning.activity.v1",
            "passplan.activity.v1",
            "passplan-administrator.activity.v1",
        }

    def test_every_event_type_goes_on_a_known_topic(self) -> None:
        for event_type, topic in events.EVENT_TOPICS.items():
            assert topic in topics.TOPICS_BY_NAME, event_type
            assert event_type.endswith(".v1")

    def test_kafka_init_file_matches_contracts(self) -> None:
        """kafka-init creates the topics from this file; it must match the contracts."""
        committed = (REPO / "deploy/compose/kafka/topics.txt").read_text(encoding="utf-8")
        assert committed == topics.render_topics_file(), (
            "Regenerate: uv run python -m contracts.topics > deploy/compose/kafka/topics.txt"
        )
