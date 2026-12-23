"""Supporting checks (not test cases) of the ground emulator, design.md §6.5.

Most tests give ground contacts at chosen times with stand-in schedule snapshots for SCIDs of
the tests' own (`zz-test-…`, support/rf.py `StandIn`), so the scenario's spacecraft and
Mission Planning's schedules are untouched. They check:

- `signal.acquire` at AOS and `signal.lose` at LOS (scid, contact_id, antenna, time), once
  each, at 1x, 10x and while the speed changes (at most 10x, D-34); `GET /v1/links` while
  the link is up;
- a contact learned after AOS is acquired at once, one dropped by a newer snapshot is lost
  at once; the same snapshot again, or a newer one with the same contact, signals nothing;
- the link is [AOS, LOS) by simulated time: an uplink at AOS + 0 gets through, one at LOS
  doesn't (at 1x); uplinks go on to `ground.space-uplink.v1` unchanged, only while the link
  is up; drops are logged with `uplink-dropped`;
- (destructive) a restart of ground during a contact publishes no signal twice.

Uplinks for a test SCID come from command-control itself (a NOOP from the tests' own
procedure); spacecraft ignores commands for unknown SCIDs (§6.4).
[assumption, reported: neither command-control nor ground is limited to the scenario's
spacecraft]

Downlink gating needs frames, which only spacecraft sends, so one test uses a real contact:
transmitter on before LOS, frames after LOS not forwarded (`downlink-dropped`), transmitter
off again in the spacecraft's next contact. From increment 4 passplan-executive commands
the scenario's spacecraft in their contacts, so it is stopped for this test (destructive,
`executive_stopped`).
"""

from __future__ import annotations

import contextlib
import time
from datetime import datetime, timedelta

import pytest

from support import cc, compose, config, kafka, logs, names, procs, rf, simtime
from support import http as web

pytestmark = [pytest.mark.spec("design §6.5")]

TOL = cc.TOL_SIM_S
CHANGING = [config.capped(s) for s in (10, 5, 3, 8)]  # D-34: was 10, 30, 3, 20


def _signals(t: kafka.Tap, scid: str) -> list[kafka.Record]:
    return sorted(
        t.records(lambda r: r.topic == names.CONTACT_STATUS_TOPIC and r.key == scid),
        key=lambda r: (r.partition, r.offset),
    )


def _signal_problems(
    rec: kafka.Record, type_: str, c: rf.Contact, at: datetime, what: str
) -> list[str]:
    p: list[str] = []
    if rec.type != type_:
        p.append(f"{what}: {rec.type}, expected {type_}")
    v = rec.value or {}
    if v.get("source") != names.GROUND or v.get("subject") != c.scid:
        p.append(f"{what}: source/subject {v.get('source')!r}/{v.get('subject')!r}")
    d = rec.data
    for k, want in (("scid", c.scid), ("contact_id", c.contact_id), ("antenna", c.antenna)):
        if d.get(k) != want:
            p.append(f"{what}: {k} {d.get(k)!r}, expected {want!r}")
    for label, text in (("envelope time", v.get("time")), ("data.time", d.get("time"))):
        try:
            got = simtime.parse(str(text))
        except ValueError:
            p.append(f"{what}: {label} {text!r} is not a time")
            continue
        off = (got - at).total_seconds()
        if abs(off) > TOL:
            p.append(f"{what}: {label} {off:+.1f} s (simulated) from {simtime.fmt(at)}")
    return p


def _link_problems(scid: str, c: rf.Contact | None) -> list[str]:
    up = rf.links_of(scid)
    if c is None:
        return [f"links for {scid} with no contact now: {up}"] if up else []
    if len(up) != 1:
        return [f"{len(up)} links for {scid} during its contact"]
    want = c.as_dict()
    got = up[0]
    p = []
    for k in ("contact_id", "antenna"):
        if got.get(k) != want[k]:
            p.append(f"link {k} {got.get(k)!r}, expected {want[k]!r}")
    for k in ("aos", "los"):
        try:
            if simtime.parse(str(got.get(k))) != simtime.parse(want[k]):
                p.append(f"link {k} {got.get(k)!r}, expected {want[k]}")
        except ValueError:
            p.append(f"link {k} {got.get(k)!r} is not a time")
    return p


@pytest.mark.req("REQ-701", "REQ-702")
@pytest.mark.parametrize("speed", ["1", "10", "changing"])  # D-34: "30" dropped
def test_spec_signals_at_aos_and_los(
    speed: str, standins: list[rf.StandIn], restore_clock: tuple[float, bool]
) -> None:
    """A contact published ahead: `signal.acquire` at AOS and `signal.lose` at LOS, once
    each; `GET /v1/links` shows it while the link is up, and not after LOS."""
    changing = speed == "changing"
    slowest = min(CHANGING) if changing else float(speed)
    s = rf.StandIn("gnd")
    standins.append(s)
    lead, length = (8.0, 20.0) if slowest < 3 else (30.0, 90.0)
    problems: list[str] = []
    with kafka.Tap(names.CONTACT_STATUS_TOPIC) as t:
        if not changing:
            simtime.set_speed(float(speed))
        now = simtime.now()
        c = s.contact(now + timedelta(seconds=lead), now + timedelta(seconds=lead + length))
        s.publish([c])
        cycle = simtime.SpeedCycle(CHANGING, 1.1) if changing else contextlib.nullcontext()
        with cycle:
            simtime.wait_until(
                c.aos + timedelta(seconds=TOL + 1), simtime.real_s(lead + 5, slowest)
            )
            problems += _link_problems(s.scid, c)
            simtime.wait_until(
                c.los + timedelta(seconds=TOL + 1), simtime.real_s(length + 5, slowest)
            )
        simtime.set_speed(10)
        time.sleep(1.0)
        problems += _link_problems(s.scid, None)
        sig = _signals(t, s.scid)
    if [r.type for r in sig] != [names.SIGNAL_ACQUIRE, names.SIGNAL_LOSE]:
        problems.append(f"signals {[r.type for r in sig]}, expected one acquire then one lose")
    else:
        problems += _signal_problems(sig[0], names.SIGNAL_ACQUIRE, c, c.aos, "acquire")
        problems += _signal_problems(sig[1], names.SIGNAL_LOSE, c, c.los, "lose")
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-701")
def test_spec_learned_late_and_dropped_contacts(
    standins: list[rf.StandIn], restore_clock: tuple[float, bool]
) -> None:
    """A contact learned after its AOS and before its LOS is acquired at once; the same
    snapshot again, and a newer one with the same contact, signal nothing; a newer snapshot
    without it loses it at once; nothing follows at its old LOS."""
    simtime.set_speed(10)
    s = rf.StandIn("late")
    standins.append(s)
    problems: list[str] = []
    with kafka.Tap(names.CONTACT_STATUS_TOPIC) as t:
        now = simtime.now()
        c = s.contact(now - timedelta(seconds=30), now + timedelta(seconds=90))
        first = s.publish([c])
        learned = simtime.parse(first["time"])
        if not t.wait_for(lambda r: r.key == s.scid, 10):
            problems.append("no signal.acquire for a contact learned after its AOS")
        problems += _link_problems(s.scid, c)
        s.publish([], again=first)
        s.publish([c])
        time.sleep(2.0)
        dropped = s.publish([])
        dropped_at = simtime.parse(dropped["time"])
        t.wait_for(lambda r: r.key == s.scid, 10, count=2)
        problems += _link_problems(s.scid, None)
        simtime.wait_until(c.los + timedelta(seconds=5), simtime.real_s(100))
        time.sleep(1.0)
        sig = _signals(t, s.scid)
    if [r.type for r in sig] != [names.SIGNAL_ACQUIRE, names.SIGNAL_LOSE]:
        problems.append(f"signals {[r.type for r in sig]}, expected one acquire then one lose")
    else:
        problems += _signal_problems(sig[0], names.SIGNAL_ACQUIRE, c, learned, "late acquire")
        problems += _signal_problems(sig[1], names.SIGNAL_LOSE, c, dropped_at, "drop lose")
    assert not problems, "\n".join(problems)


def _noop(scid: str, cc_procs: procs.Procedures) -> cc.Execution:
    exe = cc.Execution(scid, cc_procs["send-one"], arguments={"command": "NOOP"})
    cc.execute(exe)
    return exe


def _forwarded(t: kafka.Tap, up: kafka.Record) -> list[kafka.Record]:
    cid = up.data.get("command_id")
    return t.records(
        lambda r: r.topic == names.SPACE_UPLINK_TOPIC and r.data.get("command_id") == cid
    )


@pytest.mark.req("REQ-701", "REQ-702")
def test_spec_uplink_gating_follows_aos_and_los(
    standins: list[rf.StandIn],
    cc_procs: procs.Procedures,
    restore_clock: tuple[float, bool],
) -> None:
    """At 1x, a contact of 20 s: an uplink before AOS is dropped; one sent as soon as the
    clock reads AOS gets through (the link follows time, not the signal events); one in the
    middle gets through with its data unchanged (type `ground.space-uplink.send.v1`, §6.6);
    one sent once the clock reads LOS is dropped. Drops are logged at info with
    `uplink-dropped`."""
    simtime.set_speed(1)
    s = rf.StandIn("upl")
    standins.append(s)
    now = simtime.now()
    c = s.contact(now + timedelta(seconds=15), now + timedelta(seconds=35))
    s.publish([c])
    sent: dict[str, cc.Execution] = {}
    with kafka.Tap(names.UPLINK_TOPIC, names.SPACE_UPLINK_TOPIC, names.CC_TASK_TOPIC) as t:
        simtime.wait_until(c.aos - timedelta(seconds=6), 30)
        sent["before AOS"] = _noop(s.scid, cc_procs)
        simtime.wait_until(c.aos, 30)
        sent["at AOS"] = _noop(s.scid, cc_procs)
        simtime.wait_until(c.aos + timedelta(seconds=10), 30)
        sent["mid contact"] = _noop(s.scid, cc_procs)
        simtime.wait_until(c.los, 30)
        sent["at LOS"] = _noop(s.scid, cc_procs)
        time.sleep(3.0)
        problems: list[str] = []
        for label, exe in sent.items():
            ups = cc.uplinks(t, exe)
            if len(ups) != 1:
                problems.append(f"{label}: {len(ups)} uplinks from command-control")
                continue
            fwd = _forwarded(t, ups[0])
            through = label in ("at AOS", "mid contact")
            if through and len(fwd) != 1:
                problems.append(f"{label}: forwarded {len(fwd)} times, expected once")
            if not through and fwd:
                problems.append(f"{label}: forwarded with no link")
            if fwd and fwd[0].data != ups[0].data:
                problems.append(f"{label}: forwarded changed: {fwd[0].data} vs {ups[0].data}")
            if fwd and fwd[0].type != names.SPACE_UPLINK_SEND:
                problems.append(f"{label}: forwarded as {fwd[0].type!r}")
            if fwd and fwd[0].key != s.scid:
                problems.append(f"{label}: forwarded with key {fwd[0].key!r}")
        for exe in sent.values():  # end the executions: no frames come for a test SCID
            cc.cancel(exe, "zz-test done")
    dropped = logs.with_code(logs.entries(names.GROUND), "uplink-dropped", scid=s.scid)
    if len([x for x in dropped if x.get("log.level") == "info"]) < 2:
        problems.append(f"{len(dropped)} log lines with uplink-dropped for {s.scid}, expected 2")
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-701", "REQ-705")
@pytest.mark.destructive
def test_spec_restart_publishes_no_signal_twice(
    standins: list[rf.StandIn], restore_clock: tuple[float, bool]
) -> None:
    """ground restarted during a contact: no second `signal.acquire`, and one
    `signal.lose` at LOS."""
    simtime.set_speed(10)
    s = rf.StandIn("rst")
    standins.append(s)
    problems: list[str] = []
    with kafka.Tap(names.CONTACT_STATUS_TOPIC) as t:
        now = simtime.now()
        c = s.contact(now + timedelta(seconds=20), now + timedelta(seconds=600))
        s.publish([c])
        simtime.wait_until(c.aos + timedelta(seconds=5), simtime.real_s(30))
        assert t.wait_for(lambda r: r.key == s.scid, 10), "no signal.acquire"
        try:
            compose.stop(names.GROUND)
        finally:
            compose.start(names.GROUND)
        statuses = web.wait_until_ready([names.GROUND], timeout=config.RECOVERY_S)
        assert web.all_ready(statuses), f"ground not ready again: {statuses}"
        if simtime.now() >= c.los:
            problems.append("the restart outlasted the contact; the test proves less")
        problems += _link_problems(s.scid, c)
        simtime.advance_to(c.los - timedelta(seconds=10), then_speed=10)
        simtime.wait_until(c.los + timedelta(seconds=5), simtime.real_s(20))
        time.sleep(1.0)
        sig = _signals(t, s.scid)
    if [r.type for r in sig] != [names.SIGNAL_ACQUIRE, names.SIGNAL_LOSE]:
        problems.append(f"signals {[r.type for r in sig]}, expected one acquire then one lose")
    else:
        problems += _signal_problems(sig[1], names.SIGNAL_LOSE, c, c.los, "lose")
    assert not problems, "\n".join(problems)


@pytest.mark.destructive
@pytest.mark.slow  # #49: a real contact and the next one, up to 20 min real at 10x
@pytest.mark.req("REQ-701", "REQ-702")
def test_spec_downlink_gating_in_a_real_contact(
    executive_stopped: None, cc_procs: procs.Procedures, restore_clock: tuple[float, bool]
) -> None:
    """A real contact of a spacecraft with its transmitter off: TX_ON 60 s before LOS.
    Frames sampled in [AOS, LOS) reach `ground.downlink.v1` with contact_id and antenna;
    frames after LOS (and before the next contact, at least 60 s later) keep coming on
    `spacecraft.space-downlink.v1` but are dropped (`downlink-dropped`). In the spacecraft's
    next contact, TX_OFF turns it off again."""
    vehicles = rf.vehicles()
    contacts = rf.real_contacts()
    now = simtime.now() + timedelta(seconds=60)

    def gap(c: rf.Contact) -> float:
        later = [d for d in contacts if d.scid == c.scid and d.aos > c.los]
        return (later[0].aos - c.los).total_seconds() if later else float("inf")

    candidates = [
        c
        for c in contacts
        if c.los - timedelta(seconds=90) > now
        and vehicles.get(c.scid, {}).get("tx_state") == "off"
        and c.length_s >= 120
        and c.aos < now + timedelta(hours=2)
        and gap(c) >= 60  # room for frames after LOS, before the next contact's AOS
    ]
    assert candidates, "no real contact in the next 2 h (simulated) of a vehicle with tx off"
    c = min(candidates, key=gap)
    nxt = rf.next_contact(c.los, contacts, pred=lambda d: d.scid == c.scid)
    problems: list[str] = []
    with kafka.Tap(
        names.CC_TASK_TOPIC,
        names.UPLINK_TOPIC,
        names.SPACE_DOWNLINK_TOPIC,
        names.DOWNLINK_TOPIC,
    ) as t:
        simtime.advance_to(c.los - timedelta(seconds=60), then_speed=10)
        on = cc.Execution(
            c.scid,
            cc_procs["send-wait"],
            arguments={"command": "TX_ON", "condition": 'tx_state == "on"', "timeout_s": 20},
        )
        cc.execute(on)
        if not cc.wait_finish(t, on, simtime.real_s(40)):
            problems.append("TX_ON: no finish")
        simtime.wait_until(c.los + timedelta(seconds=30), simtime.real_s(80))
        try:
            frames = rf.frames_of(t, names.SPACE_DOWNLINK_TOPIC, c.scid)
            fwd = {
                r.data.get("frame_seq")
                for r in t.records(lambda r: r.topic == names.DOWNLINK_TOPIC and r.key == c.scid)
            }
            inside = [f for f in frames if c.aos <= cc.sim_time(f) < c.los]
            # after LOS and before the next contact, whose link is up again
            outside = [f for f in frames if c.los <= cc.sim_time(f) < nxt.aos]
            if not inside or not outside:
                problems.append(f"frames: {len(inside)} in the contact, {len(outside)} after LOS")
            missed = [f.data.get("frame_seq") for f in inside if f.data.get("frame_seq") not in fwd]
            leaked = [f.data.get("frame_seq") for f in outside if f.data.get("frame_seq") in fwd]
            types = {
                r.type
                for r in t.records(
                    lambda r: (
                        r.key == c.scid
                        and r.topic in (names.SPACE_DOWNLINK_TOPIC, names.DOWNLINK_TOPIC)
                    )
                )
            }
            if not types <= {names.SPACE_DOWNLINK_SEND, names.DOWNLINK_SEND}:
                problems.append(f"frame event types {sorted(map(str, types))}")
            # frames near LOS are judged by ground's clock: leave out the tolerance band
            leaked = [
                f.data.get("frame_seq")
                for f in outside
                if f.data.get("frame_seq") in leaked
                and cc.sim_time(f) >= c.los + timedelta(seconds=TOL)
            ]
            missed = [
                f.data.get("frame_seq")
                for f in inside
                if f.data.get("frame_seq") in missed
                and cc.sim_time(f) < c.los - timedelta(seconds=TOL)
            ]
            if missed:
                problems.append(f"frames in the contact not forwarded: {missed}")
            if leaked:
                problems.append(f"frames after LOS forwarded: {leaked}")
            dropped = logs.with_code(logs.entries(names.GROUND), "downlink-dropped", scid=c.scid)
            if not any(x.get("log.level") == "info" for x in dropped):
                problems.append("ground logged no info line with downlink-dropped")
        finally:
            simtime.advance_to(nxt.aos + timedelta(seconds=3), then_speed=10)
            off = cc.Execution(c.scid, cc_procs["send-one"], arguments={"command": "TX_OFF"})
            cc.execute(off)
            fin = cc.wait_finish(t, off, simtime.real_s(40))
            if fin is None or fin.data.get("result") != "pass":
                problems.append(f"TX_OFF in the next contact: {fin.data if fin else 'no finish'}")
            simtime.wait_until(simtime.now() + timedelta(seconds=6), simtime.real_s(6))
            if rf.vehicle(c.scid).get("tx_state") != "off":
                problems.append(f"{c.scid}: transmitter still on (left on by this test)")
    assert not problems, "\n".join(problems)
