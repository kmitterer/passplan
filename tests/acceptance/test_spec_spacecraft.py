"""Supporting checks (not test cases) of the spacecraft emulator, design.md §6.4, and of
command-control's telemetry reports (§6.3 "Telemetry").

- `GET /v1/spacecraft` and `/v1/spacecraft/{scid}`: one vehicle per scenario spacecraft with
  every telemetry value; the initial values of a vehicle never commanded; 404 if unknown.
- `POST /v1/faults` `set-telemetry` sets the four settable values and returns them; other
  kinds get 422.
- Storage grows 0.0005 per second (simulated) up to 100.
- No frames while the transmitter is off.
- In a real contact, through command-control and ground: a command with the transmitter off
  is not verified; then the command table (TX_ON, NOOP, SET_HEATER, DUMP, THRUSTER_BURN,
  LOAD_SPC, TX_OFF) with each effect's timing, rejections (`command rejected: <code>`),
  `command_count`, acks in the next frame, frames every 2 s, frame_seq, a DUMP that ends at
  once with the transmitter off and when storage reaches 0, the RF round trip under 300 ms
  real (§6.6), and one
  `spacecraft-state.report` per forwarded frame with the frame's values; `wait_for` never
  verified by a frame sampled before the step began.

The vehicles' values that the tests set are put back afterwards.
"""

from __future__ import annotations

import itertools
import json
import re
import time
from datetime import datetime, timedelta
from typing import Any

import pytest

from support import cc, config, kafka, names, planning, procs, rf, simtime

pytestmark = [pytest.mark.spec("design §6.4")]

TOL = cc.TOL_SIM_S
# §6.6 (#15): rejection reasons are short codes, and the step message carries them.
UNKNOWN_COMMAND = "unknown-command"
BAD_PARAMS = "bad-params"
STORAGE_GROWTH = rf.STORAGE_GROWTH_PER_S
NOT_VERIFIED = "command not verified within 30 s"
UNKNOWN_SCID = "zz-test-no-such-vehicle"


def _types_problems(scid: str, values: dict[str, Any]) -> list[str]:
    p = [f"{scid}: no {k}" for k in rf.TELEMETRY if k not in values]
    kinds: dict[str, tuple[type, ...]] = {
        "battery_soc": (int, float),
        "storage_used_pct": (int, float),
        "temperature_c": (int, float),
        "schedule_version": (int,),
        "command_count": (int,),
        "safe_mode": (bool,),
        "burn_complete": (bool,),
    }
    for k, types in kinds.items():
        v = values.get(k)
        if k in values and (not isinstance(v, types) or (bool not in types and v is True)):
            p.append(f"{scid}: {k} {v!r} is not {'/'.join(t.__name__ for t in types)}")
    for k in ("tx_state", "heater_state"):
        if k in values and values[k] not in ("on", "off"):
            p.append(f"{scid}: {k} {values[k]!r}")
    if "load_date" in values and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(values["load_date"])):
        p.append(f"{scid}: load_date {values['load_date']!r}")
    return p


@pytest.mark.req("REQ-701")
def test_spec_spacecraft_api_lists_every_vehicle(stack_ready: None) -> None:
    """One vehicle per scenario spacecraft, each with every telemetry value of §6.4; the
    single-vehicle view agrees; an unknown SCID is 404 (problem+json, §2.3)."""
    all_ = rf.vehicles()
    problems: list[str] = []
    if sorted(all_) != sorted(planning.SCIDS):
        problems.append(f"vehicles {sorted(all_)}, scenario spacecraft {sorted(planning.SCIDS)}")
    for scid, values in all_.items():
        problems += _types_problems(scid, values)
        one = rf.vehicle(scid)
        if one.get("tx_state") != values.get("tx_state") or one.get(
            "schedule_version"
        ) != values.get("schedule_version"):
            problems.append(f"{scid}: GET /v1/spacecraft/{scid} disagrees with the list")
    resp = rf.get_spacecraft(f"/{UNKNOWN_SCID}")
    if resp.status_code != 404:
        problems.append(f"GET /v1/spacecraft/{UNKNOWN_SCID}: HTTP {resp.status_code}")
    elif not resp.headers.get("content-type", "").startswith("application/problem+json"):
        problems.append("404 is not problem+json")
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-701")
def test_spec_vehicle_never_commanded_has_initial_values(stack_ready: None) -> None:
    """A vehicle with `command_count` 0 has never accepted a command, so it still has the
    initial values of §6.4, except storage, which has grown (at least 40), and no
    `load_date`. [assumption: no fault was left set; the tests restore what they set]"""
    fresh = {s: v for s, v in rf.vehicles().items() if v.get("command_count") == 0}
    if not fresh:
        pytest.skip("every vehicle has been commanded; nothing to compare (not a finding)")
    problems: list[str] = []
    for scid, values in fresh.items():
        for k, v in rf.INITIAL.items():
            if k == "storage_used_pct":
                if not isinstance(values.get(k), (int, float)) or values[k] < v:
                    problems.append(f"{scid}: storage_used_pct {values.get(k)!r} below 40")
            elif values.get(k) != v:
                problems.append(f"{scid}: {k} {values.get(k)!r}, initially {v!r}")
        if "load_date" in values:
            problems.append(f"{scid}: load_date with no load stored")
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-701", "REQ-704")
def test_spec_set_telemetry_sets_and_returns_the_values(stack_ready: None) -> None:
    """`set-telemetry` sets each settable value, returns the new values, and the vehicle
    shows them; the old values are put back."""
    scid = rf.quiet_scid(60)
    before = rf.vehicle(scid)
    new = {"battery_soc": 55, "temperature_c": -5, "safe_mode": True, "storage_used_pct": 12}
    problems: list[str] = []
    try:
        got = rf.set_telemetry(scid, new)
        shown = rf.vehicle(scid)
        for k, v in new.items():
            if k == "storage_used_pct":  # grows while we look: 0.0005 per second
                ok = all(
                    isinstance(x.get(k), (int, float)) and v <= x[k] < v + 1 for x in (got, shown)
                )
            else:
                ok = got.get(k) == v and shown.get(k) == v
            if not ok:
                problems.append(f"{k}: set {v!r}, returned {got.get(k)!r}, shown {shown.get(k)!r}")
    finally:
        rf.set_telemetry(scid, {k: before[k] for k in rf.SETTABLE if k in before})
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-701", "REQ-704")
@pytest.mark.parametrize(
    "body",
    [
        {"kind": "link-loss", "scid": "101"},
        {"kind": "zz-test-no-such-kind", "scid": "101"},
        {"scid": "101", "values": {"battery_soc": 50}},
    ],
    ids=["later-kind", "unknown-kind", "no-kind"],
)
def test_spec_other_fault_kinds_are_422(body: dict[str, Any], stack_ready: None) -> None:
    """Fault kinds other than `set-telemetry` come in increment 7 and get 422 until then;
    nothing changes."""
    scid = planning.SCIDS[0]
    body = dict(body, scid=scid)
    before = rf.vehicle(scid)
    resp = rf.post_fault(body)
    assert resp.status_code == 422, f"POST /v1/faults {body}: HTTP {resp.status_code}"
    after = rf.vehicle(scid)
    assert after.get("battery_soc") == before.get("battery_soc"), "battery_soc changed"


@pytest.mark.req("REQ-701", "REQ-704")
def test_spec_set_telemetry_rejects_what_it_cannot_set(stack_ready: None) -> None:
    """`set-telemetry` sets only the four settable values: asked for `tx_state` it answers
    422, for an unknown vehicle 404 (§6.6), and changes nothing."""
    scid = rf.quiet_scid(60)
    before = rf.vehicle(scid)
    problems: list[str] = []
    resp = rf.post_fault({"kind": "set-telemetry", "scid": scid, "values": {"tx_state": "on"}})
    if resp.status_code != 422:
        problems.append(f"set-telemetry tx_state: HTTP {resp.status_code}, expected 422")
    if rf.vehicle(scid).get("tx_state") != before.get("tx_state"):
        problems.append("set-telemetry changed tx_state")
        rf.post_fault({"kind": "set-telemetry", "scid": scid, "values": {"tx_state": "off"}})
    resp = rf.post_fault(
        {"kind": "set-telemetry", "scid": UNKNOWN_SCID, "values": {"battery_soc": 50}}
    )
    if resp.status_code != 404:
        problems.append(f"set-telemetry for an unknown vehicle: HTTP {resp.status_code}")
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-701", "REQ-702")
def test_spec_storage_grows_and_stops_at_100(restore_clock: tuple[float, bool]) -> None:
    """Storage grows 0.0005 per simulated second (checked over 5 s real at the fastest test
    speed, 50 s simulated at 10x) and stops at 100."""
    top = config.MAX_TEST_SPEED  # D-34: was 30x
    simtime.set_speed(top)
    scid = rf.quiet_scid(600)
    original = rf.vehicle(scid)["storage_used_pct"]
    t_orig = simtime.now()
    problems: list[str] = []
    try:
        t0a = simtime.now()
        rf.set_telemetry(scid, {"storage_used_pct": 50})
        t0b = simtime.now()
        time.sleep(5)
        t1a = simtime.now()
        got = rf.vehicle(scid)["storage_used_pct"]
        t1b = simtime.now()
        lo = 50 + rf.STORAGE_GROWTH_PER_S * ((t1a - t0b).total_seconds() - TOL)
        hi = 50 + rf.STORAGE_GROWTH_PER_S * ((t1b - t0a).total_seconds() + TOL)
        if not lo <= got <= hi:
            problems.append(
                f"storage {got!r} after ~{(t1a - t0b).total_seconds():.0f} s, "
                f"expected {lo:.3f} to {hi:.3f}"
            )
        rf.set_telemetry(scid, {"storage_used_pct": 99.98})
        time.sleep(90 / top)  # 90 s simulated: 0.045 more than fills it from 99.98
        full = rf.vehicle(scid)["storage_used_pct"]
        if full != 100:
            problems.append(f"storage {full!r} after 90 s from 99.98, expected 100")
    finally:
        elapsed = (simtime.now() - t_orig).total_seconds()
        rf.set_telemetry(
            scid, {"storage_used_pct": min(100, original + rf.STORAGE_GROWTH_PER_S * elapsed)}
        )
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-701")
def test_spec_no_frames_while_the_transmitter_is_off(restore_clock: tuple[float, bool]) -> None:
    """A vehicle whose transmitter stays off sends no frames (watched for 100 s simulated)."""
    simtime.set_speed(10)
    off_before = {s for s, v in rf.vehicles().items() if v.get("tx_state") == "off"}
    with kafka.Tap(names.SPACE_DOWNLINK_TOPIC) as t:
        time.sleep(10)
        off_after = {s for s, v in rf.vehicles().items() if v.get("tx_state") == "off"}
        recs = t.records()
    off = off_before & off_after
    assert off, "no vehicle had its transmitter off throughout"
    sent = sorted({str(r.key) for r in recs if r.key in off})
    assert not sent, f"frames from vehicles with the transmitter off: {sent}"


# ---- the command table, in a real contact ----

CONTACT_NEEDED_S = 280.0  # simulated: what the sequence below takes, with margin


class Pass:
    """One real contact, driven through command-control with the tests' procedures."""

    def __init__(self, t: kafka.Tap, scid: str, cc_procs: procs.Procedures) -> None:
        self.t, self.scid, self.procs = t, scid, cc_procs
        self.problems: list[str] = []
        self.round_trips: list[tuple[str, float | None]] = []

    def round_trip(self, exe: cc.Execution, what: str) -> None:
        """Keep the RF round trip of a send the spacecraft acknowledges at once (§6.6)."""
        self.round_trips.append((what, cc.round_trip_s(self.t, exe)))

    def run(
        self, case: str, args: dict[str, Any], within_sim_s: float = 60
    ) -> tuple[cc.Execution, list[kafka.Record], list[kafka.Record]]:
        exe = cc.Execution(self.scid, self.procs[case], arguments=args)
        cc.execute(exe)
        if cc.wait_finish(self.t, exe, simtime.real_s(within_sim_s)) is None:
            self.problems.append(f"{case} {args}: no task.finish")
        return exe, cc.events(self.t, exe), cc.uplinks(self.t, exe)

    def send(
        self,
        command: str,
        params: dict[str, Any] | None = None,
        *,
        then: str | None = None,
        timeout_s: float = 10,
        at_once: bool = True,
    ) -> tuple[str | None, kafka.Record | None, list[kafka.Record]]:
        """Send one command; returns its command_id, the frame that acknowledged it, and the
        execution's events. `at_once`: the transmitter is on, so the ack comes at once and
        the RF round trip is kept."""
        args: dict[str, Any] = {"command": command, "params": json.dumps(params or {})}
        case = "send-one"
        if then is not None:
            case = "send-wait"
            args |= {"condition": then, "timeout_s": timeout_s}
        exe, recs, ups = self.run(case, args, 40 + timeout_s)
        if at_once:
            self.round_trip(exe, command)
        if len(ups) != 1:
            self.problems.append(f"{command}: {len(ups)} uplinks")
            return None, None, recs
        cid = str(ups[0].data.get("command_id"))
        acks = rf.acks_for(self.frames(), cid)
        return cid, (acks[0][0] if acks else None), recs

    def frames(self) -> list[kafka.Record]:
        return rf.frames_of(self.t, names.SPACE_DOWNLINK_TOPIC, self.scid)

    def ack(self, cid: str | None) -> dict[str, Any] | None:
        found = rf.acks_for(self.frames(), cid) if cid else []
        if len(found) != 1:
            self.problems.append(f"command {cid}: acknowledged in {len(found)} frames, expected 1")
        return found[0][1] if found else None

    def value_change(
        self, name: str, value: Any, since: datetime, expected_s: float, what: str
    ) -> None:
        """`name` first shows `value` in a frame `expected_s` after `since`: not in a frame
        sampled before `expected_s - TOL`, and by `expected_s + frame period + TOL`."""
        frames = [f for f in self.frames() if cc.sim_time(f) >= since]
        first = next((f for f in frames if rf.frame_values(f).get(name) == value), None)
        if first is None:
            self.problems.append(f"{what}: no frame with {name} {value!r}")
            return
        at = (cc.sim_time(first) - since).total_seconds()
        if not expected_s - TOL <= at <= expected_s + rf.FRAME_PERIOD_S + TOL:
            self.problems.append(
                f"{what}: {name} {value!r} first in a frame {at:.1f} s (simulated) after the "
                f"command, expected {expected_s:.0f} s"
            )

    def check_pass(self, recs: list[kafka.Record], what: str) -> None:
        fin = recs[-1] if recs and recs[-1].type == names.TASK_FINISH else None
        if fin is None or fin.data.get("result") != "pass":
            self.problems.append(f"{what}: {fin.data if fin else 'no finish'}")


def _wait_sim(seconds: float) -> None:
    simtime.wait_until(simtime.now() + timedelta(seconds=seconds), simtime.real_s(seconds))


@pytest.mark.destructive
@pytest.mark.slow  # #49: runs to a real contact of 280 s at 10x, 3 to 5 min real
@pytest.mark.req("REQ-031", "REQ-701", "REQ-702", "REQ-704")
def test_spec_command_table_in_a_real_contact(
    executive_stopped: None,
    cc_procs: procs.Procedures,
    load_files: rf.LoadFiles,
    restore_clock: tuple[float, bool],
) -> None:
    """In the next real contact of at least 280 s, of a vehicle with its transmitter off, at
    10x (each check is in the docstring of the step below). passplan-executive, which from
    increment 4 commands the scenario's spacecraft in their contacts, is stopped meanwhile
    (`executive_stopped`)."""
    now = simtime.now()
    off = {s for s, v in rf.vehicles().items() if v.get("tx_state") == "off"}
    c = rf.next_contact(
        now + timedelta(seconds=60), pred=lambda c: c.length_s >= CONTACT_NEEDED_S and c.scid in off
    )
    simtime.advance_to(c.aos - timedelta(seconds=20), then_speed=10)
    scid = c.scid
    start = rf.vehicle(scid)
    topics = (
        names.CC_TASK_TOPIC,
        names.UPLINK_TOPIC,
        names.SPACE_UPLINK_TOPIC,
        names.SPACE_DOWNLINK_TOPIC,
        names.DOWNLINK_TOPIC,
        names.STATE_TOPIC,
    )
    with kafka.Tap(*topics) as t:
        p = Pass(t, scid, cc_procs)
        try:
            simtime.wait_until(c.aos + timedelta(seconds=2), 30)
            _sequence(p, c, start, load_files)
        finally:
            rf.set_telemetry(
                scid, {k: start[k] for k in ("battery_soc", "temperature_c", "safe_mode")}
            )
            if rf.vehicle(scid).get("tx_state") != "off" and simtime.now() < c.los - timedelta(
                seconds=40
            ):
                p.send("TX_OFF")
        if simtime.now() > c.los:
            p.problems.append("the sequence ran past LOS: its later checks don't hold")
        _wait_sim(4)
        p.problems += _frame_and_report_problems(t, c)
    slow = [
        f"{what} {'not measured' if rt is None else f'{rt * 1000:.0f} ms'}"
        for what, rt in p.round_trips
        if rt is None or rt >= cc.RF_ROUND_TRIP_REAL_S
    ]
    if slow:
        p.problems.append(
            f"RF round trip (real) not under {cc.RF_ROUND_TRIP_REAL_S * 1000:.0f} ms "
            f"(§6.6, #16): {', '.join(slow)}"
        )
    assert not p.problems, "\n".join(p.problems)


def _sequence(p: Pass, c: rf.Contact, start: dict[str, Any], load_files: rf.LoadFiles) -> None:
    scid = c.scid
    count = start["command_count"]

    # 1. NOOP and DUMP at once, with the transmitter off: no frame, so neither is verified,
    # 30 s after the uplink. A DUMP received with the transmitter off ends at once (§6.6,
    # #11): storage keeps growing 0.0005 per second.
    rf.set_telemetry(scid, {"storage_used_pct": 50})
    storage0, at0 = rf.vehicle(scid).get("storage_used_pct"), simtime.now()
    sends = {
        command: cc.Execution(scid, p.procs["send-one"], arguments={"command": command})
        for command in ("NOOP", "DUMP")
    }
    for exe in sends.values():
        cc.execute(exe)
    for command, exe in sends.items():
        if cc.wait_finish(p.t, exe, simtime.real_s(60)) is None:
            p.problems.append(f"{command}, transmitter off: no task.finish")
        recs, ups = cc.events(p.t, exe), cc.uplinks(p.t, exe)
        if not recs or recs[-1].data.get("message") != NOT_VERIFIED:
            p.problems.append(
                f"{command}, transmitter off: {recs[-1].data if recs else 'no events'}"
            )
        elif ups:
            at = cc.gap_s(ups[0], recs[-1])
            if abs(at - 30) > TOL:
                p.problems.append(f"{command}, transmitter off: failed {at:.1f} s after the uplink")
    if p.frames():
        p.problems.append("frames with the transmitter off")
    count += 2  # accepted (they arrived), just never acknowledged in a frame
    storage1, at1 = rf.vehicle(scid).get("storage_used_pct"), simtime.now()
    if isinstance(storage0, (int, float)) and isinstance(storage1, (int, float)):
        dt = (at1 - at0).total_seconds()
        want = storage0 + STORAGE_GROWTH * dt
        if abs(storage1 - want) > STORAGE_GROWTH * TOL + 0.0002:
            p.problems.append(
                f"DUMP with the transmitter off: storage {storage0} -> {storage1} in {dt:.1f} s,"
                f" expected about {want:.4f} (the dump ends at once, storage grows)"
            )

    # 2. TX_ON: tx_state on after 5 s; frames start; its ack is in the first frame.
    cid, frame, recs = p.send("TX_ON", then='tx_state == "on"', timeout_s=20, at_once=False)
    p.check_pass(recs, "TX_ON")
    fwd = p.t.records(
        lambda r: r.topic == names.SPACE_UPLINK_TOPIC and r.data.get("command_id") == cid
    )
    first = p.frames()[0] if p.frames() else None
    if fwd and first is not None:
        at = (cc.sim_time(first) - cc.sim_time(fwd[0])).total_seconds()
        if abs(at - 5) > TOL:
            p.problems.append(f"TX_ON: first frame {at:.1f} s after the command, expected 5")
        if rf.frame_values(first).get("tx_state") != "on":
            p.problems.append(
                f"TX_ON: first frame tx_state {rf.frame_values(first).get('tx_state')!r}"
            )
    if frame is not first:
        p.problems.append("TX_ON: not acknowledged in the first frame")
    ack = p.ack(cid)
    if ack and ack.get("result") != "accepted":
        p.problems.append(f"TX_ON ack {ack}")
    count += 1

    # 3. NOOP: acknowledged at once, in a frame sent when it arrived; command_count + 1.
    cid, frame, recs = p.send("NOOP")
    p.check_pass(recs, "NOOP")
    fwd = p.t.records(
        lambda r: r.topic == names.SPACE_UPLINK_TOPIC and r.data.get("command_id") == cid
    )
    count += 1
    if frame is not None and fwd:
        at = (cc.sim_time(frame) - cc.sim_time(fwd[0])).total_seconds()
        if not -TOL <= at <= TOL:
            p.problems.append(f"NOOP: acknowledged {at:.1f} s after it was sent, not at once")
        if rf.frame_values(frame).get("command_count") != count:
            p.problems.append(
                f"NOOP: command_count {rf.frame_values(frame).get('command_count')!r}, "
                f"expected {count}"
            )

    # 4. Rejections: wrong params, missing params, a well-formed command the spacecraft
    # doesn't know (uplinked, §6.6). The ack says rejected with the reason code, `bad-params`
    # or `unknown-command` (#15); the step fails `command rejected: <code>`; command_count
    # unchanged. A rejection is acknowledged at once too: its round trip counts.
    for command, params, reason in (
        ("SET_HEATER", {"state": "warm"}, BAD_PARAMS),
        ("SET_HEATER", {}, BAD_PARAMS),
        ("ZZ_TEST_BOGUS", {}, UNKNOWN_COMMAND),
    ):
        cid, frame, recs = p.send(command, params)
        msg = recs[-1].data.get("message") if recs else None
        if msg != f"command rejected: {reason}":
            p.problems.append(
                f"{command} {params}: message {msg!r}, expected 'command rejected: {reason}'"
            )
        ack = p.ack(cid)
        if ack and (ack.get("result") != "rejected" or ack.get("reason") != reason):
            p.problems.append(f"{command} {params}: ack {ack}, expected rejected, {reason}")
        if frame is not None and rf.frame_values(frame).get("command_count") != count:
            p.problems.append(f"{command} {params}: command_count changed on a rejection")

    # 5. SET_HEATER on: heater_state on after 2 s.
    cid, frame, recs = p.send("SET_HEATER", {"state": "on"}, then='heater_state == "on"')
    p.check_pass(recs, "SET_HEATER on")
    if frame is not None:
        p.value_change("heater_state", "on", cc.sim_time(frame), 2, "SET_HEATER on")
    count += 1

    # 6. DUMP from 10%: storage falls 1 per second and reaches 0 about 10 s later.
    rf.set_telemetry(scid, {"storage_used_pct": 10})
    cid, frame, recs = p.send("DUMP", then="storage_used_pct == 0", timeout_s=20)
    p.check_pass(recs, "DUMP")
    count += 1
    if frame is not None:
        t0 = cc.sim_time(frame)
        for f in p.frames():
            dt = (cc.sim_time(f) - t0).total_seconds()
            v = rf.frame_values(f).get("storage_used_pct")
            if 0 <= dt <= 12 and isinstance(v, (int, float)):
                want = max(0.0, 10 - dt)
                if abs(v - want) > TOL * 1.0:  # 2 s (simulated) at 1 % per second
                    p.problems.append(f"DUMP: storage {v} at {dt:.1f} s, expected about {want:.1f}")
        p.value_change("storage_used_pct", 0, t0, 10, "DUMP")
    zeros = [
        f
        for f in p.frames()
        if frame is not None
        and cc.sim_time(f) >= cc.sim_time(frame)
        and rf.frame_values(f).get("storage_used_pct") == 0
    ]
    dump_done = cc.sim_time(zeros[0]) if zeros else None

    # 7. THRUSTER_BURN twice, 20 s apart, with LOAD_SPC alongside: burn_complete false at
    # once; the second burn restarts the timer, so true 60 s after it, with battery_soc 10
    # lower, once (§6.6); the load's schedule_version and load_date after 30 s.
    rf.set_telemetry(scid, {"battery_soc": 80})
    burn_at = None
    for n in (1, 2):
        cid, frame, recs = p.send("THRUSTER_BURN")
        p.check_pass(recs, f"THRUSTER_BURN {n}")
        count += 1
        if frame is None:
            break
        burn_at = cc.sim_time(frame)
        if rf.frame_values(frame).get("burn_complete") is not False:
            p.problems.append(f"THRUSTER_BURN {n}: burn_complete not false in its ack frame")
        if n == 1:
            simtime.wait_until(burn_at + timedelta(seconds=20), simtime.real_s(25))
    version = max(1, int(start.get("schedule_version") or 0)) + 1
    # a date the spacecraft doesn't already report: from increment 6 passplan-executive runs
    # the daily `spc-load` in real contacts, so today's or tomorrow's may be on board
    day = simtime.now()
    load_date = simtime.fmt(day)[:10]
    while load_date == start.get("load_date"):
        day += timedelta(days=1)
        load_date = simtime.fmt(day)[:10]
    path = load_files.write(f"{load_date}.json", rf.load_file(scid, load_date, version, [c]))
    load_exe, recs, ups = p.run("load-spc", {"loadfile": path, "schedule_version": version})
    p.round_trip(load_exe, "LOAD_SPC")
    p.check_pass(recs, "LOAD_SPC")
    count += 1
    cid = str(ups[0].data.get("command_id")) if ups else None
    load_acks = rf.acks_for(p.frames(), cid) if cid else []
    load_at = cc.sim_time(load_acks[0][0]) if load_acks else None
    if burn_at is not None:
        simtime.wait_until(burn_at + timedelta(seconds=66), simtime.real_s(70))
    if load_at is not None:
        # the burn wait covers the load's 30 s: it was sent after the second burn
        simtime.wait_until(load_at + timedelta(seconds=36), simtime.real_s(40))
        p.value_change("schedule_version", version, load_at, 30, "LOAD_SPC")
        p.value_change("load_date", load_date, load_at, 30, "LOAD_SPC")
    if burn_at is not None:
        p.value_change("burn_complete", True, burn_at, 60, "THRUSTER_BURN")
        p.value_change("battery_soc", 70, burn_at, 60, "THRUSTER_BURN battery")
        lowest = min(
            (
                rf.frame_values(f).get("battery_soc", 80)
                for f in p.frames()
                if cc.sim_time(f) >= burn_at
            ),
            default=None,
        )
        if lowest is not None and lowest < 70:
            p.problems.append(
                f"repeated THRUSTER_BURN: battery_soc fell to {lowest}, not once to 70"
            )

    # The dump ended when storage reached 0 (§6.6, #11): it has grown 0.0005 per second
    # since, with the transmitter still on. It reached 0 at most one frame period before
    # the first frame showing 0.
    if dump_done is not None:
        for f in p.frames():
            dt = (cc.sim_time(f) - dump_done).total_seconds()
            v = rf.frame_values(f).get("storage_used_pct")
            if dt <= 0 or not isinstance(v, (int, float)):
                continue
            low = STORAGE_GROWTH * (dt - TOL) - 0.00005
            high = STORAGE_GROWTH * (dt + rf.FRAME_PERIOD_S + TOL) + 0.00005
            if not low <= v <= high:
                p.problems.append(
                    f"after the dump: storage {v} {dt:.0f} s after it reached 0, expected "
                    f"{max(low, 0):.4f} to {high:.4f} (it grows again once the dump ends)"
                )
                break

    # 8. SET_HEATER off, then TX_OFF: acknowledged at once; after 3 s one last frame with
    # tx_state off; then no frames.
    cid, frame, recs = p.send("SET_HEATER", {"state": "off"}, then='heater_state == "off"')
    p.check_pass(recs, "SET_HEATER off")
    count += 1
    cid, frame, recs = p.send("TX_OFF")
    p.check_pass(recs, "TX_OFF")
    count += 1
    if frame is not None:
        t0 = cc.sim_time(frame)
        _wait_sim(10)
        after = [f for f in p.frames() if cc.sim_time(f) > t0]
        offs = [f for f in after if rf.frame_values(f).get("tx_state") == "off"]
        if len(offs) != 1 or after[-1] is not offs[0]:
            p.problems.append(
                "TX_OFF: tx_state of the frames after its ack "
                f"{[rf.frame_values(f).get('tx_state') for f in after]}, "
                f"expected on... then one off"
            )
        else:
            at = (cc.sim_time(offs[0]) - t0).total_seconds()
            if abs(at - 3) > TOL:
                p.problems.append(f"TX_OFF: last frame {at:.1f} s after the ack, expected 3")
            if rf.frame_values(offs[0]).get("command_count") != count:
                p.problems.append(
                    f"command_count {rf.frame_values(offs[0]).get('command_count')!r}, "
                    f"expected {count}"
                )
    if rf.vehicle(scid).get("tx_state") != "off":
        p.problems.append("tx_state not off at the end")

    # 9. With frames stopped, `wait_for` on values the last frame had never holds: that frame
    # was sampled before the step began (§6.3).
    _, recs, _ = p.run("wait-one", {"condition": 'tx_state == "off"', "timeout_s": 5}, 30)
    msg = recs[-1].data.get("message") if recs else None
    if not isinstance(msg, str) or not cc.not_met(5).match(msg):
        p.problems.append(f"wait_for on an old frame's value: {msg!r}, expected not met in 5 s")


def _frame_and_report_problems(t: kafka.Tap, c: rf.Contact) -> list[str]:
    """Frames: scid, frame_seq increasing, every telemetry value, envelope `time` = sampled
    time, at most 2 s (+ tolerance) apart while on. ground forwards each frame sent while the
    link is up with contact_id and antenna added, otherwise unchanged; command-control
    reports each forwarded frame once with `sampled_at` = the frame's time and its values."""
    p: list[str] = []
    frames = rf.frames_of(t, names.SPACE_DOWNLINK_TOPIC, c.scid)
    if not frames:
        return ["no frames at all"]
    seqs = [f.data.get("frame_seq") for f in frames]
    if any(not isinstance(s, int) for s in seqs) or seqs != sorted(set(seqs)):
        p.append(f"frame_seq not increasing: {seqs[:20]}")
    for f in frames:
        if f.data.get("scid") != c.scid or not isinstance(f.data.get("acks"), list):
            p.append(f"frame {f.data.get('frame_seq')}: scid/acks {f.data.get('scid')!r}")
        missing = [k for k in rf.TELEMETRY if k not in rf.frame_values(f)]
        if missing:
            p.append(f"frame {f.data.get('frame_seq')}: no {missing}")
    on = [f for f in frames if rf.frame_values(f).get("tx_state") == "on"]
    for a, b in itertools.pairwise(on):
        gap = cc.gap_s(a, b)
        if gap > rf.FRAME_PERIOD_S + TOL:
            p.append(
                f"frames {a.data.get('frame_seq')} to {b.data.get('frame_seq')}: {gap:.1f} s apart"
            )
    fwd = {
        r.data.get("frame_seq"): r
        for r in t.records(lambda r: r.topic == names.DOWNLINK_TOPIC and r.key == c.scid)
    }
    reports = [r for r in t.records(lambda r: r.topic == names.STATE_TOPIC and r.key == c.scid)]
    for f in frames:
        ft = cc.sim_time(f)
        g = fwd.get(f.data.get("frame_seq"))
        inside = c.aos <= ft < c.los
        if not inside:
            if g is not None:
                p.append(
                    f"frame {f.data.get('frame_seq')} at {simtime.fmt(ft)} "
                    "forwarded outside [AOS, LOS)"
                )
            continue
        if g is None:
            p.append(f"frame {f.data.get('frame_seq')} not forwarded during the contact")
            continue
        if g.data.get("contact_id") != c.contact_id or g.data.get("antenna") != c.antenna:
            p.append(
                f"forwarded frame: contact_id {g.data.get('contact_id')!r}, "
                f"antenna {g.data.get('antenna')!r}"
            )
        if {k: v for k, v in g.data.items() if k not in ("contact_id", "antenna")} != f.data:
            p.append(f"frame {f.data.get('frame_seq')}: forwarded with other changes")
        if f.type != names.SPACE_DOWNLINK_SEND or g.type != names.DOWNLINK_SEND:
            p.append(f"frame {f.data.get('frame_seq')}: types {f.type!r}, {g.type!r}")
        mine = [r for r in reports if r.data.get("sampled_at") == (f.value or {}).get("time")]
        if len(mine) > 1:
            # A frame sent at once after a command can share its `time` with the periodic
            # frame just before it (seen in increment 4); the values tell them apart.
            mine = [r for r in mine if r.data.get("values") == rf.frame_values(f)]
        if len(mine) != 1:
            p.append(f"frame {f.data.get('frame_seq')}: {len(mine)} spacecraft-state reports")
            continue
        r = mine[0].data
        vals = rf.frame_values(f)
        if r.get("scid") != c.scid or r.get("values") != vals:
            p.append(f"report for frame {f.data.get('frame_seq')}: values differ from the frame")
        for k in ("tx_state", "battery_soc", "storage_used_pct", "schedule_version"):
            if r.get(k) != vals.get(k):
                p.append(f"report for frame {f.data.get('frame_seq')}: {k} {r.get(k)!r}")
        if mine[0].type != names.STATE_REPORT:
            p.append(f"report type {mine[0].type!r}")
    return p
