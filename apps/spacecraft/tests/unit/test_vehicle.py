"""The vehicle model: command table, frames, storage and persistence (design.md §6.4)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from contracts import Telecommand
from spacecraft.vehicle import BAD_PARAMS, UNKNOWN_COMMAND, Vehicle, check_command

T0 = datetime(2027, 1, 4, 0, 10, tzinfo=UTC)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def command(name: str, command_id: str = "c-1", **params: Any) -> Telecommand:
    return Telecommand(
        scid="101", command_id=command_id, command=name, params=params, execution_id="e-1"
    )


def transmitting(seconds: float = 0) -> Vehicle:
    """A vehicle whose transmitter came on at ``at(seconds)``."""
    vehicle = Vehicle(scid="101", as_of=at(seconds - 5))
    vehicle.receive(command("TX_ON", "c-on"), at(seconds - 5))
    vehicle.run_until(at(seconds))
    return vehicle


class TestCommandTable:
    @pytest.mark.parametrize(
        ("name", "params", "reason"),
        [
            ("NOOP", {}, None),
            ("TX_ON", {}, None),
            ("TX_OFF", {}, None),
            ("DUMP", {}, None),
            ("THRUSTER_BURN", {}, None),
            ("SET_HEATER", {"state": "on"}, None),
            ("SET_HEATER", {"state": "off"}, None),
            ("SET_HEATER", {"state": "warm"}, BAD_PARAMS),
            ("SET_HEATER", {}, BAD_PARAMS),
            ("NOOP", {"x": 1}, BAD_PARAMS),
            (
                "LOAD_SPC",
                {"load_date": "2027-01-05", "schedule_version": 2, "contact_count": 7},
                None,
            ),
            ("LOAD_SPC", {"load_date": "2027-01-05", "schedule_version": 2}, BAD_PARAMS),
            (
                "LOAD_SPC",
                {"load_date": "tomorrow", "schedule_version": 2, "contact_count": 7},
                BAD_PARAMS,
            ),
            (
                "LOAD_SPC",
                {"load_date": "2027-01-05", "schedule_version": True, "contact_count": 7},
                BAD_PARAMS,
            ),
            ("SELF_DESTRUCT", {}, UNKNOWN_COMMAND),
        ],
    )
    def test_accepted_or_rejected_with_a_reason(
        self, name: str, params: dict[str, Any], reason: str | None
    ) -> None:
        assert check_command(name, params) == reason

    def test_initial_values(self) -> None:
        values = Vehicle(scid="101", as_of=T0).frame_values()
        assert values == {
            "tx_state": "off",
            "battery_soc": 80,
            "storage_used_pct": 40.0,
            "schedule_version": 0,
            "heater_state": "off",
            "safe_mode": False,
            "temperature_c": 20,
            "command_count": 0,
            "burn_complete": False,
        }

    def test_accepted_commands_are_counted_rejected_are_not(self) -> None:
        vehicle = Vehicle(scid="101", as_of=T0)
        vehicle.receive(command("NOOP"), T0)
        ack, _ = vehicle.receive(command("BOGUS", "c-2"), T0)
        assert ack.result == "rejected"
        assert ack.reason == UNKNOWN_COMMAND
        assert vehicle.values["command_count"] == 1

    def test_tx_on_after_5_s_then_frames_every_2_s(self) -> None:
        vehicle = Vehicle(scid="101", as_of=T0)
        ack, frames = vehicle.receive(command("TX_ON"), T0)
        assert ack.result == "accepted"
        assert frames == []  # the transmitter is off: the ack waits for the next frame
        assert vehicle.run_until(at(4.9)) == []
        frames = vehicle.run_until(at(9))
        assert [f.time for f in frames] == [at(5), at(7), at(9)]
        first = frames[0].payload
        assert first.values["tx_state"] == "on"
        assert [a.command_id for a in first.acks] == ["c-1"]
        assert frames[1].payload.acks == []
        assert [f.payload.frame_seq for f in frames] == [0, 1, 2]
        assert vehicle.next_due() == at(11)

    def test_a_frame_at_once_after_a_command_while_on(self) -> None:
        vehicle = transmitting()
        ack, frames = vehicle.receive(command("NOOP", "c-n"), at(0.5))
        assert [f.time for f in frames] == [at(0.5)]
        assert frames[0].payload.acks == [ack]
        assert vehicle.next_due() == at(2.5)

    def test_tx_off_sends_one_last_frame_after_3_s(self) -> None:
        vehicle = transmitting()
        vehicle.receive(command("TX_OFF", "c-off"), at(1))
        frames = vehicle.run_until(at(20))
        assert [f.time for f in frames] == [at(3), at(4)]  # the receipt frame at 1 moved the next
        last = frames[-1].payload
        assert last.values["tx_state"] == "off"
        assert vehicle.next_due() is None

    def test_set_heater_after_2_s(self) -> None:
        vehicle = Vehicle(scid="101", as_of=T0)
        vehicle.receive(command("SET_HEATER", state="on"), T0)
        vehicle.run_until(at(1.9))
        assert vehicle.values["heater_state"] == "off"
        vehicle.run_until(at(2))
        assert vehicle.values["heater_state"] == "on"

    def test_load_spc_after_30_s(self) -> None:
        vehicle = Vehicle(scid="101", as_of=T0)
        params: dict[str, Any] = {
            "load_date": "2027-01-05",
            "schedule_version": 3,
            "contact_count": 7,
        }
        vehicle.receive(command("LOAD_SPC", **params), T0)
        vehicle.run_until(at(29))
        assert vehicle.values["schedule_version"] == 0
        assert "load_date" not in vehicle.values
        vehicle.run_until(at(30))
        assert vehicle.values["schedule_version"] == 3
        assert vehicle.values["load_date"] == "2027-01-05"

    def test_thruster_burn_clears_burn_complete_at_once(self) -> None:
        vehicle = Vehicle(scid="101", as_of=T0)
        vehicle.values["burn_complete"] = True
        vehicle.receive(command("THRUSTER_BURN"), T0)
        assert vehicle.frame_values()["burn_complete"] is False

    def test_thruster_burn(self) -> None:
        vehicle = Vehicle(scid="101", as_of=T0)
        vehicle.values["burn_complete"] = True
        vehicle.receive(command("THRUSTER_BURN"), T0)
        assert vehicle.values_at(at(59))["burn_complete"] is False
        after = vehicle.values_at(at(60))
        assert after["burn_complete"] is True
        assert after["battery_soc"] == 70

    def test_a_repeated_command_restarts_its_effect(self) -> None:
        vehicle = Vehicle(scid="101", as_of=T0)
        vehicle.receive(command("SET_HEATER", "c-1", state="on"), T0)
        vehicle.receive(command("SET_HEATER", "c-2", state="off"), at(1.5))
        vehicle.run_until(at(3))
        assert vehicle.values["heater_state"] == "off"
        vehicle.receive(command("SET_HEATER", "c-3", state="on"), at(3))
        vehicle.receive(command("SET_HEATER", "c-4", state="on"), at(4.5))
        vehicle.run_until(at(6))
        assert vehicle.values["heater_state"] == "off"
        vehicle.run_until(at(6.5))
        assert vehicle.values["heater_state"] == "on"


class TestStorage:
    def test_grows_0_0005_per_second_up_to_100(self) -> None:
        vehicle = Vehicle(scid="101", as_of=T0)
        vehicle.run_until(at(1000))
        assert vehicle.values["storage_used_pct"] == pytest.approx(40.5)
        vehicle.run_until(at(1_000_000))
        assert vehicle.values["storage_used_pct"] == 100.0

    def test_dump_falls_1_per_second_and_ends_at_0_with_a_frame(self) -> None:
        vehicle = transmitting()
        vehicle.receive(command("DUMP"), T0)
        vehicle.run_until(at(10))
        assert vehicle.values["storage_used_pct"] == pytest.approx(30.0, abs=0.05)
        storage = float(vehicle.values["storage_used_pct"])
        empty = at(10 + storage)
        assert vehicle.next_due() is not None
        frames = vehicle.run_until(empty)
        assert frames[-1].time == empty
        assert frames[-1].payload.values["storage_used_pct"] == 0
        assert not vehicle.dumping
        # The dump is over: storage grows again.
        vehicle.run_until(empty + timedelta(seconds=1000))
        assert vehicle.values["storage_used_pct"] == pytest.approx(0.5)

    def test_dump_end_between_two_calls_counts_growth_from_the_end(self) -> None:
        vehicle = transmitting()
        vehicle.values["storage_used_pct"] = 5.0
        vehicle.receive(command("DUMP"), T0)
        frames = vehicle.run_until(at(2005))
        assert at(5) in [f.time for f in frames]
        assert vehicle.values["storage_used_pct"] == pytest.approx(1.0)

    def test_dump_received_while_off_ends_at_once(self) -> None:
        vehicle = Vehicle(scid="101", as_of=T0)
        ack, _ = vehicle.receive(command("DUMP"), T0)
        assert ack.result == "accepted"
        assert not vehicle.dumping
        vehicle.receive(command("TX_ON", "c-on"), at(1))
        vehicle.run_until(at(1000))
        assert vehicle.values["storage_used_pct"] == pytest.approx(40.5)

    def test_tx_off_ends_the_dump(self) -> None:
        vehicle = transmitting()
        vehicle.receive(command("DUMP"), T0)
        vehicle.receive(command("TX_OFF", "c-off"), at(7))
        vehicle.run_until(at(10))
        assert vehicle.values["storage_used_pct"] == pytest.approx(30.0, abs=0.05)
        assert not vehicle.dumping
        vehicle.receive(command("TX_ON", "c-on"), at(10))
        vehicle.run_until(at(2010))  # the transmitter is on again; no dump
        assert vehicle.values["storage_used_pct"] == pytest.approx(31.0, abs=0.05)

    def test_a_repeated_dump_restarts_nothing_but_keeps_draining(self) -> None:
        vehicle = transmitting()
        vehicle.receive(command("DUMP", "c-1"), T0)
        vehicle.receive(command("DUMP", "c-2"), at(20))
        vehicle.run_until(at(30))
        assert vehicle.values["storage_used_pct"] == pytest.approx(10.0, abs=0.05)


class TestPersistence:
    def test_record_round_trip(self) -> None:
        vehicle = transmitting()
        vehicle.receive(command("SET_HEATER", "c-h", state="on"), at(0.5))
        vehicle.receive(command("DUMP", "c-d"), at(0.7))
        vehicle.acks.append(vehicle.receive(command("BOGUS", "c-b"), at(0.8))[0])
        copy = Vehicle.from_record(vehicle.to_record())
        assert copy.to_record() == vehicle.to_record()
        assert copy.run_until(at(30)) == vehicle.run_until(at(30))

    def test_missed_frames_are_skipped_after_a_restart(self) -> None:
        vehicle = transmitting()
        copy = Vehicle.from_record(vehicle.to_record())
        copy.receive(command("TX_OFF", "c-off"), at(-1))  # its last frame falls in the gap
        copy.receive(command("TX_ON", "c-on2"), at(500))
        quiet = copy.run_until(at(600), quiet_until=at(600))
        assert [f.time for f in quiet] == [at(600)]
        assert quiet[0].payload.values["tx_state"] == "on"

    def test_values_at_does_not_change_the_vehicle(self) -> None:
        vehicle = Vehicle(scid="101", as_of=T0)
        vehicle.receive(command("SET_HEATER", state="on"), T0)
        assert vehicle.values_at(at(5))["heater_state"] == "on"
        assert vehicle.values["heater_state"] == "off"
        assert vehicle.as_of == T0

    def test_set_values(self) -> None:
        vehicle = Vehicle(scid="101", as_of=T0)
        vehicle.set_values({"battery_soc": 5, "safe_mode": True}, at(1))
        assert vehicle.values["battery_soc"] == 5
        assert vehicle.values["safe_mode"] is True


def test_a_rejected_fault_command_has_no_effect_and_is_not_counted() -> None:
    """``reject-command`` (design.md §6.7): rejected with the fault's reason."""
    vehicle = transmitting()
    before = vehicle.values["command_count"]
    ack, frames = vehicle.receive(command("SET_HEATER", "c-2", state="on"), at(1), reject="busy")
    assert (ack.result, ack.reason) == ("rejected", "busy")
    assert [a.command_id for a in frames[-1].payload.acks] == ["c-2"]
    vehicle.run_until(at(10))
    assert vehicle.values["heater_state"] == "off"
    assert vehicle.values["command_count"] == before
    assert vehicle.effects == {}
