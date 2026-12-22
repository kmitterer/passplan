"""Supporting check (not a test case): one Nominal contact end to end through the emulated
execution path (design.md §6.2 to §6.5), with the tests standing in for passplan-executive,
which has no domain behaviour in increment 3.

The stand-in runs the `nominal` template's activities (test-cases.md §1) for a real contact
of Mission Planning's schedule: in order, one at a time, each at its earliest start or when
the one before finishes (TC-11), by publishing `task.execute` as passplan-executive will.
Everything else is real: the demo procedures, command-control, ground and spacecraft.

At 10x, 30x and while the speed changes (never above 30x, BD-99), it checks the list below.
The speed changes in a fixed cycle, and in three more cycles drawn from seeds 1 to 3
(speeds between 1x and 30x, a change every 0.7 to 1.9 s real; the same seed gives the same
cycle, so a failure can be repeated):

- every activity begins no earlier than its time, with `step_count` from §6.2, advances
  through every step and finishes pass, `completed N steps`;
- the transmitter goes on after `tx-on` and off after `tx-off`; frames only while it is on;
  frames reach `ground.downlink.v1` (with contact_id, antenna) only in [AOS, LOS); one
  `spacecraft-state.report` per forwarded frame;
- `signal.acquire` at AOS and `signal.lose` at LOS, once each; `GET /v1/links` shows the
  contact mid-way;
- after LOS, `wait_for` on telemetry fails: no frame is sampled after the step began;
- the RF round trip of `no-operation`'s NOOP and `tx-off`'s TX_OFF, from command-control's
  uplink to its next task event, is under 300 ms real (§6.6, #16), at every speed.
"""

from __future__ import annotations

import contextlib
import itertools
import random
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

import pytest

from support import cc, kafka, names, procs, rf, simtime

pytestmark = [pytest.mark.spec("design §6.3")]

TOL = cc.TOL_SIM_S
CHANGING = [10, 30, 4, 20]
CHANGING_PERIOD_REAL_S = 1.3
SEEDS = [1, 2, 3]


def _cycle(speed: str) -> tuple[list[float], float]:
    """The speeds and period (real) of a changing-speed run: the fixed cycle, or one drawn
    from the seed in `changing-seedN`."""
    if speed == "changing":
        return [float(s) for s in CHANGING], CHANGING_PERIOD_REAL_S
    rng = random.Random(int(speed.removeprefix("changing-seed")))
    return [round(rng.uniform(1, 30), 1) for _ in range(6)], round(rng.uniform(0.7, 1.9), 2)


STORAGE_LIMIT = 95  # §6.2: health-check's `storage_used_pct < 95`
# Their step 1 is a command the spacecraft acknowledges at once (the transmitter is on).
ROUND_TRIP_ACTIVITIES = ("no-operation", "tx-off")


@dataclass(frozen=True)
class Activity:
    activity_id: str
    ref: str  # "aos" or "los"
    offset_s: float
    steps: int  # §6.2


NOMINAL = [  # test-cases.md §1, design.md §6.2
    Activity("gep-check", "aos", -30, 2),
    Activity("tx-on", "aos", 30, 2),
    Activity("no-operation", "aos", 30, 1),
    Activity("health-check", "aos", 30, 4),
    Activity("tx-off", "los", -30, 2),
    Activity("archive-telemetry", "los", 0, 2),
]


def _at(a: Activity, c: rf.Contact) -> datetime:
    return (c.aos if a.ref == "aos" else c.los) + timedelta(seconds=a.offset_s)


@pytest.mark.req("REQ-030", "REQ-031", "REQ-701", "REQ-702")
@pytest.mark.parametrize("speed", ["10", "30", "changing", *(f"changing-seed{n}" for n in SEEDS)])
def test_spec_nominal_contact_end_to_end(
    speed: str,
    cc_procs: procs.Procedures,
    report: list[str],
    restore_clock: tuple[float, bool],
) -> None:
    changing = speed.startswith("changing")
    speeds, period = _cycle(speed) if changing else ([float(speed)], 0.0)
    slowest = min(speeds)
    if changing:
        report.append(f"nominal contact ({speed}): speeds {speeds}, changed every {period} s")
    now = simtime.now()
    off = {s for s, v in rf.vehicles().items() if v.get("tx_state") == "off"}
    c = rf.next_contact(now + timedelta(seconds=90), pred=lambda c: c.scid in off)
    storage = rf.vehicle(c.scid).get("storage_used_pct")
    if isinstance(storage, (int, float)) and storage >= STORAGE_LIMIT - 5:
        # Nothing in the demo dumps storage; at 0.0005 % per second (§6.4) a vehicle reaches
        # 95 % about 30 h (simulated) after the start, and health-check then fails. Runs
        # that move the clock far can get there, so this is reset and reported.
        rf.set_telemetry(c.scid, {"storage_used_pct": 40})
        report.append(
            f"nominal contact ({speed}): storage of {c.scid} was {storage:.1f} %, reset to 40 "
            "so health-check (< 95) can pass"
        )
    first = _at(NOMINAL[0], c)
    simtime.advance_to(first - timedelta(seconds=10), then_speed=10)
    topics = (
        names.CC_TASK_TOPIC,
        names.UPLINK_TOPIC,
        names.SPACE_DOWNLINK_TOPIC,
        names.DOWNLINK_TOPIC,
        names.STATE_TOPIC,
        names.CONTACT_STATUS_TOPIC,
    )
    problems: list[str] = []
    runs: list[tuple[Activity, cc.Execution, datetime]] = []
    with kafka.Tap(*topics) as t:
        if not changing:
            simtime.set_speed(float(speed))
        cycle = simtime.SpeedCycle(speeds, period) if changing else contextlib.nullcontext()
        links_mid: list[dict] | None = None
        with cycle:
            for a in NOMINAL:
                at = _at(a, c)
                simtime.wait_until(
                    at, simtime.real_s(max(0.0, (at - simtime.now()).total_seconds()), slowest)
                )
                if links_mid is None and a.activity_id == "tx-off":
                    links_mid = rf.links_of(c.scid)
                exe = cc.Execution(
                    c.scid,
                    a.activity_id,  # the demo procedure of the same name
                    kind="template",
                    activity_id=a.activity_id,
                )
                cc.execute(exe)
                runs.append((a, exe, at))
                if cc.wait_finish(t, exe, simtime.real_s(60, slowest)) is None:
                    problems.append(f"{a.activity_id}: no task.finish")
                    break
            simtime.wait_until(c.los + timedelta(seconds=TOL + 2), simtime.real_s(60, slowest))
        simtime.set_speed(10)
        # After LOS no frame comes, so no telemetry can verify a wait_for.
        late = cc.Execution(
            c.scid,
            cc_procs["wait-one"],
            arguments={"condition": 'tx_state == "off"', "timeout_s": 5},
        )
        cc.execute(late)
        cc.wait_finish(t, late, simtime.real_s(20))
        time.sleep(2.0)
        problems += _activity_problems(t, runs)
        problems += _rf_problems(t, c)
        late_recs = cc.events(t, late)
        msg = late_recs[-1].data.get("message") if late_recs else None
        if not isinstance(msg, str) or not cc.not_met(5).match(msg):
            problems.append(f"wait_for after LOS: {msg!r}, expected not met within 5 s")
    if links_mid is not None and len(links_mid) != 1:
        problems.append(f"GET /v1/links before tx-off: {links_mid}")
    elif links_mid and links_mid[0].get("contact_id") != c.contact_id:
        problems.append(f"GET /v1/links: contact_id {links_mid[0].get('contact_id')!r}")
    if rf.vehicle(c.scid).get("tx_state") != "off":
        problems.append(f"{c.scid}: transmitter on after the contact")
    assert not problems, f"contact {c.contact_id} of {c.scid}:\n" + "\n".join(problems)


def _activity_problems(
    t: kafka.Tap, runs: list[tuple[Activity, cc.Execution, datetime]]
) -> list[str]:
    p: list[str] = []
    prev_finish: kafka.Record | None = None
    for a, exe, at in runs:
        recs = cc.events(t, exe)
        p += [
            f"{a.activity_id}: {x}"
            for x in cc.lifecycle_problems(
                recs,
                exe,
                result="pass",
                message=f"completed {a.steps} steps",
                step=a.steps,
                step_count=a.steps,
                advances=list(range(1, a.steps + 1)),
            )
        ]
        if not recs:
            continue
        if a.activity_id in ROUND_TRIP_ACTIVITIES:
            rt = cc.round_trip_s(t, exe)
            if rt is None or rt >= cc.RF_ROUND_TRIP_REAL_S:
                p.append(
                    f"{a.activity_id}: RF round trip "
                    f"{'not measured' if rt is None else f'{rt * 1000:.0f} ms'} (real), "
                    f"expected under {cc.RF_ROUND_TRIP_REAL_S * 1000:.0f} ms (§6.6)"
                )
        begun = (cc.sim_time(recs[0]) - at).total_seconds()
        if begun < -TOL:
            p.append(f"{a.activity_id}: began {-begun:.1f} s before its time")
        if prev_finish is not None and cc.sim_time(recs[0]) < cc.sim_time(prev_finish):
            p.append(f"{a.activity_id}: began before the activity before it finished")
        prev_finish = recs[-1]
    return p


def _rf_problems(t: kafka.Tap, c: rf.Contact) -> list[str]:
    p: list[str] = []
    frames = rf.frames_of(t, names.SPACE_DOWNLINK_TOPIC, c.scid)
    if not frames:
        return ["no frames during the contact"]
    states = [rf.frame_values(f).get("tx_state") for f in frames]
    if "off" in states[:-1] or states[-1] != "off":
        p.append(f"frames' tx_state {states}: expected on, then one last off")
    fwd = {
        r.data.get("frame_seq"): r
        for r in t.records(lambda r: r.topic == names.DOWNLINK_TOPIC and r.key == c.scid)
    }
    reports = t.records(lambda r: r.topic == names.STATE_TOPIC and r.key == c.scid)
    for f in frames:
        seq, ft = f.data.get("frame_seq"), cc.sim_time(f)
        g = fwd.get(seq)
        if not c.aos <= ft < c.los:
            if g is not None and not c.los <= ft < c.los + timedelta(seconds=TOL):
                p.append(f"frame {seq} at {simtime.fmt(ft)} forwarded outside [AOS, LOS)")
            continue
        if g is None:
            p.append(f"frame {seq} not forwarded during the contact")
            continue
        if g.data.get("contact_id") != c.contact_id or g.data.get("antenna") != c.antenna:
            p.append(
                f"frame {seq}: forwarded with contact_id {g.data.get('contact_id')!r}, "
                f"antenna {g.data.get('antenna')!r}"
            )
        mine = [r for r in reports if r.data.get("sampled_at") == (f.value or {}).get("time")]
        if len(mine) != 1 or mine[0].data.get("values") != rf.frame_values(f):
            p.append(f"frame {seq}: {len(mine)} reports, or values that differ")
    on = [f for f in frames if rf.frame_values(f).get("tx_state") == "on"]
    for a, b in itertools.pairwise(on):
        if cc.gap_s(a, b) > rf.FRAME_PERIOD_S + TOL:
            p.append(
                f"frames {a.data.get('frame_seq')}, {b.data.get('frame_seq')}: "
                f"{cc.gap_s(a, b):.1f} s apart"
            )
    sig = sorted(
        t.records(lambda r: r.topic == names.CONTACT_STATUS_TOPIC and r.key == c.scid),
        key=lambda r: r.offset,
    )
    mine_sig = [r for r in sig if r.data.get("contact_id") == c.contact_id]
    if [r.type for r in mine_sig] != [names.SIGNAL_ACQUIRE, names.SIGNAL_LOSE]:
        p.append(f"signals {[r.type for r in mine_sig]}, expected one acquire then one lose")
    else:
        for r, want in zip(mine_sig, (c.aos, c.los), strict=True):
            off = (cc.sim_time(r) - want).total_seconds()
            if abs(off) > TOL:
                p.append(f"{r.type} {off:+.1f} s (simulated) from {simtime.fmt(want)}")
    return p
