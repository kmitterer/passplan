"""TC-11 (REQ-026, REQ-030, REQ-032, REQ-033, REQ-035, REQ-036, REQ-037, REQ-047, REQ-104):
a Nominal contact with two dynamic activities, no faults. `contact.start` at AOS - 2 min
and `contact.stop` at LOS + 2 min. Tasks run in the three phases, in order, one at a time,
at their times. Both dynamic activities leave the list with one `activity.complete` each.
Grade pass, listing every template activity.

Everything is real: Mission Planning's schedule, passplan-administrator's `nominal` template
and lists, passplan-executive, the demo procedures, command-control, ground and spacecraft.
The test picks the next `nominal` contact of a spacecraft whose transmitter is off and that
has no other contact before it, preferring one whose dynamic list is empty (Mission
Planning's own activities would run too, and must then pass as well). It puts two
activities at the top of that spacecraft's list through passplan-administrator's API, as an
operator: `set-heater` with `{"state": "on"}`, then with `{"state": "off"}`.

At 10x and while the speed changes (never above config.MAX_TEST_SPEED, 10x: D-34): in a
fixed cycle, and in three more drawn from seeds 1 to 3 (speeds between 1x and 10x, a change
every 0.7 to 1.9 s real; the same seed gives the same cycle, so a failure can be repeated).
The changing-speed runs are `slow` (3 to 6 min real each). It checks:

- `contact.start` at AOS - 2 min and `contact.stop` at LOS + 2 min, once each, then one
  `contact.complete` (REQ-036);
- one `task.execute` per template activity and per dynamic activity, with task ID, a new
  execution ID, procedure, arguments as listed, SCID, activity ID, kind and contact execution
  (REQ-030); the phases in order: the AOS-timed template activities in template order, then
  the two dynamic activities in list order (before any other dynamic one), then the
  LOS-timed ones in template order (REQ-033, REQ-035);
- each task starts at its earliest start (the window start for a dynamic one) or when the
  task before it completes, whichever is later, within 2 s simulated (REQ-033), and never
  while another task of the contact runs (REQ-032);
- spacecraft tasks start within [AOS, LOS], ground tasks within [AOS - 2 min, LOS + 2 min]
  (REQ-026);
- every task completes pass; each dynamic activity gets one `activity.complete`
  (REQ-037) and passplan-administrator's list drops it with a `complete` change (REQ-104);
- `contact.complete`: pass, with the six template activities, each pass (REQ-047);
- what increment 3 checked of the same run: command-control runs each execution through
  its steps to pass; the transmitter goes on after `tx-on` and off after `tx-off`; frames
  only while it is on, forwarded only in [AOS, LOS); `signal.acquire` at AOS and
  `signal.lose` at LOS; `GET /v1/links` shows the contact; the RF round trip of
  `no-operation` and `tx-off` under 300 ms real (§6.6, #16); after LOS a `wait_for` on
  telemetry isn't met (no frame is sampled after the step began).
"""

from __future__ import annotations

import contextlib
import itertools
import random
import time
from datetime import datetime, timedelta

import pytest

from support import admin, cc, config, content, kafka, lists, names, planning, procs, rf, simtime
from support import executive as ex

pytestmark = [
    pytest.mark.tc("TC-11"),
    pytest.mark.req(
        "REQ-026",
        "REQ-030",
        "REQ-032",
        "REQ-033",
        "REQ-035",
        "REQ-036",
        "REQ-037",
        "REQ-047",
        "REQ-104",
    ),
]

TOL = ex.TOL_S
CHANGING = [10, 4, 6, 8]  # D-34: within 1x to 10x (was 10, 30, 4, 20)
CHANGING_PERIOD_REAL_S = 1.3
SEEDS = [1, 2, 3]
LEAD_S = 200.0  # the contact's AOS at least this far ahead when the test picks it
LIST_SETTLE_REAL_S = 5.0


def _cycle(speed: str) -> tuple[list[float], float]:
    """The speeds and period (real) of a changing-speed run: the fixed cycle, or one drawn
    from the seed in `changing-seedN`."""
    if speed == "changing":
        return [config.capped(s) for s in CHANGING], CHANGING_PERIOD_REAL_S
    rng = random.Random(int(speed.removeprefix("changing-seed")))
    top = config.MAX_TEST_SPEED
    return [round(rng.uniform(1, top), 1) for _ in range(6)], round(rng.uniform(0.7, 1.9), 2)


STORAGE_LIMIT = 95  # §6.2: health-check's `storage_used_pct < 95`
# Their step 1 is a command the spacecraft acknowledges at once (the transmitter is on).
ROUND_TRIP_ACTIVITIES = ("no-operation", "tx-off")
STEPS = {  # design.md §6.2
    "gep-check": 2,
    "tx-on": 2,
    "no-operation": 1,
    "health-check": 4,
    "tx-off": 2,
    "archive-telemetry": 2,
    "set-heater": 2,
}
HEATER = [{"state": "on"}, {"state": "off"}]


# simulated: the checks after contact.stop take about a minute at 10x; the next contact's
# tx-on comes at its AOS + 30 s
NEXT_GAP_S = 180
DAILY_MARGIN = timedelta(minutes=2)  # mission-planning's daily `spc-load` takes a moment to list
PICK_RETRY = timedelta(days=2)  # simulated: how far `_pick` runs the clock to find a contact


def _eligible(now: datetime, daily: timedelta) -> list[rf.Contact]:
    """The next `nominal` contacts, AOS at least LEAD_S ahead, of a spacecraft whose
    transmitter is off, with no other contact of it before or running, and none starting
    until NEXT_GAP_S after its `contact.stop` (passplan-executive runs that next contact too:
    its `tx-on` would bring frames and leave the transmitter on before the checks end); the
    first twelve. Not one whose time, from now
    to its `contact.stop`, spans mission-planning's daily cycle (`daily_at` of the scenario,
    design.md §6.1): the `spc-load` it adds to the list would appear mid-contact."""
    off = {s for s, v in rf.vehicles().items() if v.get("tx_state") == "off"}
    contacts = rf.real_contacts()

    def spans_daily_cycle(c: rf.Contact) -> bool:
        end = ex.stop_at(c) + DAILY_MARGIN
        day = planning.day_start(now)
        while day + daily <= end:
            if day + daily > now - DAILY_MARGIN:
                return True
            day += timedelta(days=1)
        return False

    def ok(c: rf.Contact) -> bool:
        return (
            c.contact_type == "nominal"
            and c.scid in off
            and c.aos >= now + timedelta(seconds=LEAD_S)
            and not any(
                o.scid == c.scid and o.aos < c.aos and ex.stop_at(o) > now for o in contacts
            )
            and not any(
                o.scid == c.scid and c.aos < o.aos < ex.stop_at(c) + timedelta(seconds=NEXT_GAP_S)
                for o in contacts
            )
            and not spans_daily_cycle(c)
        )

    return [c for c in contacts if ok(c)][:12]


def _pick() -> rf.Contact:
    """A contact `_eligible` accepts: one whose list is empty if there is one among them,
    else the first. If none is left (every contact in Mission Planning's latest schedules spans the
    daily cycle), runs the clock at 10x (D-34) past the next daily cycle, when Mission Planning
    publishes new schedules, and tries again, for at most PICK_RETRY (simulated)."""
    daily = planning.daily_time(content.scenario())
    give_up = simtime.now() + PICK_RETRY
    while True:
        now = simtime.now()
        found = _eligible(now, daily)
        if found:
            for c in found:
                if not ex.listed(c.scid):
                    return c
            return found[0]
        cycle = planning.day_start(now) + daily
        if cycle + DAILY_MARGIN <= now:
            cycle += timedelta(days=1)
        after = cycle + DAILY_MARGIN
        assert after <= give_up, (
            "no nominal contact ahead in Mission Planning's latest schedules, "
            f"also after running the clock to {simtime.fmt(now)}"
        )
        simtime.advance_to(
            after, then_speed=10, max_real_s=PICK_RETRY.total_seconds() / config.MAX_TEST_SPEED
        )


def _exe(rec: kafka.Record) -> cc.Execution:
    """The execution passplan-executive asked for, as support/cc.py describes one."""
    d = rec.data
    tp = str((rec.value or {}).get("traceparent", "")).split("-")
    return cc.Execution(
        scid=str(d.get("scid")),
        procedure_id=str(d.get("procedure_id")),
        arguments=dict(d.get("arguments") or {}),
        execution_id=str(d.get("execution_id")),
        task_id=str(d.get("task_id")),
        activity_id=str(d.get("activity_id")),
        kind=str(d.get("kind")),
        contact_execution_id=str(d.get("contact_execution_id")),
        trace_id=tp[1] if len(tp) == 4 else "",
    )


SPEEDS = [
    "10",  # D-34: "30" dropped
    pytest.param("changing", marks=pytest.mark.slow),
    *(pytest.param(f"changing-seed{n}", marks=pytest.mark.slow) for n in SEEDS),
]


@pytest.mark.parametrize("speed", SPEEDS)
def test_tc11_nominal_contact_with_two_dynamic_activities(
    speed: str,
    cc_procs: procs.Procedures,
    report: list[str],
    restore_clock: tuple[float, bool],
    list_cleanup: list[tuple[str, str]],
) -> None:
    changing = speed.startswith("changing")
    speeds, period = _cycle(speed) if changing else ([float(speed)], 0.0)
    slowest = min(speeds)
    if changing:
        report.append(f"TC-11 ({speed}): speeds {speeds}, changed every {period} s")
    template = ex.catalog_template("nominal")
    c = _pick()
    others = ex.listed(c.scid)
    storage = rf.vehicle(c.scid).get("storage_used_pct")
    if isinstance(storage, (int, float)) and storage >= STORAGE_LIMIT - 5:
        # Nothing in the demo dumps storage unless Mission Planning lists dump-storage; at
        # 0.0005 % per second (§6.4) a vehicle reaches 95 % about 30 h (simulated) after the
        # start, and health-check then fails. So this is reset and reported.
        rf.set_telemetry(c.scid, {"storage_used_pct": 40})
        report.append(
            f"TC-11 ({speed}): storage of {c.scid} was {storage:.1f} %, reset to 40 "
            "so health-check (< 95) can pass"
        )
    dyn = [
        ex.add_dynamic(c.scid, "set-heater", args, list_cleanup, position=i)
        for i, args in enumerate(HEATER)
    ]
    ex.wait_listed(c.scid, dyn)
    if others:
        report.append(f"TC-11 ({speed}): {c.scid} also lists {others} (Mission Planning's)")
    simtime.advance_to(ex.start_at(c) - timedelta(seconds=20), then_speed=10)
    topics = (
        *ex.TOPICS,
        names.DYNAMIC_LIST_TOPIC,
        names.CC_TASK_TOPIC,
        names.UPLINK_TOPIC,
        names.SPACE_DOWNLINK_TOPIC,
        names.DOWNLINK_TOPIC,
        names.STATE_TOPIC,
        names.CONTACT_STATUS_TOPIC,
    )
    problems: list[str] = []
    with kafka.Tap(*topics) as t:
        if not changing:
            simtime.set_speed(float(speed))
        cycle = simtime.SpeedCycle(speeds, period) if changing else contextlib.nullcontext()
        with cycle:
            mid = c.los - timedelta(seconds=40)
            simtime.wait_until(mid, simtime.real_s((mid - simtime.now()).total_seconds(), slowest))
            links_mid = rf.links_of(c.scid)
            end = ex.stop_at(c) + timedelta(seconds=5)
            simtime.wait_until(end, simtime.real_s((end - simtime.now()).total_seconds(), slowest))
        simtime.set_speed(10)
        # After LOS no frame comes, so no telemetry can verify a wait_for. [stand-in for
        # passplan-executive: a check of command-control's, design.md §6.3]
        late = cc.Execution(
            c.scid,
            cc_procs["wait-one"],
            arguments={"condition": 'tx_state == "off"', "timeout_s": 5},
        )
        cc.execute(late)
        cc.wait_finish(t, late, simtime.real_s(20))
        time.sleep(ex.SETTLE_REAL_S)
        seen = ex.Seen(t, c.scid)
        ce_id, p = ex.lifecycle_problems(seen, c)
        problems += p
        assert ce_id, f"contact {c.contact_id} of {c.scid}:\n" + "\n".join(problems)
        problems += _task_problems(t, seen, c, ce_id, template, dyn)
        problems += _rf_problems(t, c)
        late_recs = cc.events(t, late)
        msg = late_recs[-1].data.get("message") if late_recs else None
        if not isinstance(msg, str) or not cc.not_met(5).match(msg):
            problems.append(f"wait_for after LOS: {msg!r}, expected not met within 5 s")
        problems += ex.grade_problems(
            seen, c, "pass", {a.activity_id: "pass" for a in template.acts}
        )
        for d in dyn:
            if not t.records(lists.is_change(c.scid, "complete", d)):
                problems.append(f"{d}: no dynamic-list.update with a complete change")
    deadline = time.monotonic() + LIST_SETTLE_REAL_S
    while set(dyn) & set(ex.listed(c.scid)) and time.monotonic() < deadline:
        time.sleep(0.2)
    if set(dyn) & set(ex.listed(c.scid)):
        problems.append(f"still listed after passing: {set(dyn) & set(ex.listed(c.scid))}")
    if len(links_mid) != 1:
        problems.append(f"GET /v1/links before tx-off: {links_mid}")
    elif links_mid[0].get("contact_id") != c.contact_id:
        problems.append(f"GET /v1/links: contact_id {links_mid[0].get('contact_id')!r}")
    if rf.vehicle(c.scid).get("tx_state") != "off":
        problems.append(f"{c.scid}: transmitter on after the contact")
    assert not problems, f"contact {c.contact_id} of {c.scid}:\n" + "\n".join(problems)


def _scope(procedure_id: str, cache: dict[str, str]) -> str:
    if procedure_id not in cache:
        resp = admin.get(f"/v1/procedures/{procedure_id}")
        cache[procedure_id] = str(resp.json().get("scope")) if resp.status_code == 200 else "?"
    return cache[procedure_id]


def _task_problems(
    t: kafka.Tap,
    seen: ex.Seen,
    c: rf.Contact,
    ce_id: str,
    template: ex.Template,
    dyn: list[str],
) -> list[str]:
    p: list[str] = []
    exes = seen.executes(ce_id)
    order = [str(r.data.get("activity_id")) for r in exes]
    aos_phase = [a.activity_id for a in template.acts if a.ref == "aos"]
    los_phase = [a.activity_id for a in template.acts if a.ref == "los"]
    extra = [a for a in order if a not in {*aos_phase, *los_phase, *dyn}]
    want = [*aos_phase, *dyn, *extra, *los_phase]
    if order != want:
        p.append(f"tasks started in the order {order}, expected {want}")
    if len(set(order)) != len(order):
        p.append(f"an activity started twice: {order}")
    p += ex.concurrent(seen, {ce_id})
    window_start, _ = template.window_of(c)
    scopes: dict[str, str] = {}
    previous_done: datetime | None = None
    for rec in exes:
        act = str(rec.data.get("activity_id"))
        d = rec.data
        p += kafka.envelope_problems(
            rec, type_=names.TASK_EXECUTE, source=ex.APP, key=c.scid, subject=c.scid
        )
        kind = "template" if act in {*aos_phase, *los_phase} else "dynamic"
        if d.get("kind") != kind:
            p.append(f"{act}: kind {d.get('kind')!r}, expected {kind!r}")
        for k in ("task_id", "execution_id", "procedure_id"):
            if not d.get(k):
                p.append(f"{act}: task.execute without {k}")
        if d.get("scid") != c.scid:
            p.append(f"{act}: scid {d.get('scid')!r}")
        if act in dyn and d.get("arguments") != HEATER[dyn.index(act)]:
            p.append(f"{act}: arguments {d.get('arguments')!r}, expected {HEATER[dyn.index(act)]}")
        if kind == "template":
            earliest = template.act(act).at(c)
            if d.get("procedure_id") != template.act(act).procedure_id:
                p.append(f"{act}: procedure {d.get('procedure_id')!r}")
        else:
            earliest = window_start
        expected = earliest if previous_done is None else max(earliest, previous_done)
        p += ex.near(rec, expected, f"{act} started")
        started = ex.at(rec)
        scope = _scope(str(d.get("procedure_id")), scopes)
        lo, hi = (c.aos, c.los) if scope == "spacecraft" else (ex.start_at(c), ex.stop_at(c))
        if not lo - timedelta(seconds=TOL) <= started <= hi + timedelta(seconds=TOL):
            p.append(f"{act} ({scope}) started at {simtime.fmt(started)}, outside its scope")
        run, q = ex.task_run(seen, ce_id, act)
        p += q
        if run is None or run.complete is None:
            previous_done = None
            continue
        previous_done = ex.at(run.complete)
        p += kafka.envelope_problems(
            run.complete, type_=names.TASK_COMPLETE, source=ex.APP, key=c.scid, subject=c.scid
        )
        if run.result != "pass":
            who = "Mission Planning's " if act in extra else ""
            p.append(f"{who}{act}: completed {run.result!r} ({run.reason!r}), expected pass")
        if run.cancels:
            p.append(f"{act}: task.cancel sent")
        # command-control's side of the same execution (design.md §6.3)
        exe = _exe(rec)
        name = str(d.get("procedure_id"))
        if name in STEPS and act not in extra:
            n = STEPS[name]
            p += [
                f"{act}: {x}"
                for x in cc.lifecycle_problems(
                    cc.events(t, exe),
                    exe,
                    result="pass",
                    message=f"completed {n} steps",
                    step=n,
                    step_count=n,
                    advances=list(range(1, n + 1)),
                )
            ]
        if act in ROUND_TRIP_ACTIVITIES:
            rt = cc.round_trip_s(t, exe)
            if rt is None or rt >= cc.RF_ROUND_TRIP_REAL_S:
                p.append(
                    f"{act}: RF round trip "
                    f"{'not measured' if rt is None else f'{rt * 1000:.0f} ms'} (real), "
                    f"expected under {cc.RF_ROUND_TRIP_REAL_S * 1000:.0f} ms (§6.6)"
                )
    for d in dyn:
        done = seen.of(names.ACTIVITY_COMPLETE, activity_id=d)
        if len(done) != 1:
            p.append(f"{d}: {len(done)} activity.complete, expected one")
            continue
        a = done[0]
        p += kafka.envelope_problems(
            a, type_=names.ACTIVITY_COMPLETE, source=ex.APP, key=c.scid, subject=c.scid
        )
        run, _ = ex.task_run(seen, ce_id, d)
        want_fields = {
            "scid": c.scid,
            "activity_id": d,
            "procedure_id": "set-heater",
            "contact_id": c.contact_id,
            "task_id": None if run is None else run.execute.data.get("task_id"),
        }
        for k, v in want_fields.items():
            if a.data.get(k) != v:
                p.append(f"{d}: activity.complete {k} {a.data.get(k)!r}, expected {v!r}")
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
        if len(mine) > 1:  # a frame sent at once after a command can share the time
            mine = [r for r in mine if r.data.get("values") == rf.frame_values(f)]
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
