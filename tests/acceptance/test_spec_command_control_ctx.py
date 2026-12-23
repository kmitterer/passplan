"""Supporting checks (not test cases) of command-control's procedure API (`ctx`), design.md
§6.3, driven with `passplan.task.execute.v1` as a stand-in for passplan-executive
(support/cc.py) and the tests' own procedures (support/procs.py).

- Ground commands don't use the RF path and verify at once; ground values belong to the
  execution and start false.
- Every other command is published on `command-control.uplink.v1` as {scid, command_id,
  command, params, execution_id}; with no link it is dropped by ground and the step fails
  `command not verified within 30 s`, 30 s (simulated) after the uplink, at 10x and while
  the speed changes (never above config.MAX_TEST_SPEED, 10x: D-34).
- `LOAD_SPC`: an invalid load file (outside `LOADS_DIR`, missing, not a load file, another
  scid or schedule_version) fails the step with `load file invalid` and nothing is
  uplinked; a valid one is uplinked as {load_date, schedule_version, contact_count}.
- `wait_for` on a name with no value fails at its timeout; `ctx.sleep` and every timeout
  are simulated: they follow speed changes and stop while the clock is paused.

`wait_for` against telemetry (old frames never verify a step) needs a spacecraft that has
transmitted, so it is checked in test_spec_spacecraft.py and test_tc11_nominal_contact.py.
"""

from __future__ import annotations

import contextlib
import time
import uuid
from datetime import timedelta
from typing import Any

import pytest

from support import cc, config, kafka, logs, names, planning, procs, rf, simtime

pytestmark = [pytest.mark.spec("design §6.3")]

QUIET_REAL_S = 2.0
TOL = cc.TOL_SIM_S
CHANGING = [config.capped(s) for s in (10, 5, 3, 8)]  # changed every 1.1 s (real); D-34


def _timing(problems: list[str], what: str, got: float, expected: float) -> None:
    if abs(got - expected) > TOL:
        problems.append(f"{what}: {got:.2f} s (simulated), expected {expected:.0f} ± {TOL:.0f} s")


def _first(recs: list[kafka.Record], type_: str) -> kafka.Record | None:
    return next((r for r in recs if r.type == type_), None)


@pytest.mark.req("REQ-031", "REQ-702")
def test_spec_ground_values_belong_to_the_execution_and_start_false(
    cc_procs: procs.Procedures, restore_clock: tuple[float, bool]
) -> None:
    """Three executions at once for one spacecraft: A sends GEP_CHECK and sees `gep_ready`
    true 5 s later; B waits for `gep_ready == false`, which holds at once (ground values
    start false); C waits for `gep_ready == true` without sending GEP_CHECK and fails after
    8 s: A's ground values are not C's. No ground command is uplinked."""
    simtime.set_speed(10)
    scid = rf.quiet_scid(600)
    a = cc.Execution(scid, cc_procs["pass-ground"])
    b = cc.Execution(
        scid, cc_procs["wait-one"], arguments={"condition": "gep_ready == false", "timeout_s": 3}
    )
    c = cc.Execution(
        scid, cc_procs["wait-one"], arguments={"condition": "gep_ready == true", "timeout_s": 8}
    )
    with cc.tap() as t:
        for exe in (a, b, c):
            cc.execute(exe)
        for exe in (a, b, c):
            assert cc.wait_finish(t, exe, simtime.real_s(40)), f"no finish ({exe.procedure_id})"
        time.sleep(QUIET_REAL_S)
        ra, rb, rc = (cc.events(t, x) for x in (a, b, c))
        problems = [
            f"uplinked: {r.data.get('command')}" for x in (a, b, c) for r in cc.uplinks(t, x)
        ]
    problems += cc.lifecycle_problems(
        ra, a, result="pass", message="completed 2 steps", step=2, step_count=2, advances=[1, 2]
    )
    problems += cc.lifecycle_problems(
        rb, b, result="pass", message="completed 1 steps", step=1, step_count=1, advances=[1]
    )
    problems += cc.lifecycle_problems(
        rc,
        c,
        result="fail",
        message=cc.not_met(8),
        step=0,
        failed_step=1,
        step_count=1,
        advances=[],
    )
    if len(rb) == 3:
        _timing(problems, "B: gep_ready == false verified after", cc.gap_s(rb[0], rb[1]), 0)
    if len(rc) == 2:
        _timing(problems, "C: failed after", cc.gap_s(rc[0], rc[1]), 8)
    assert not problems, "\n".join(problems)


def _uplink_problems(rec: kafka.Record, exe: cc.Execution, command: str, params: dict) -> list[str]:
    d = rec.data
    problems: list[str] = []
    if rec.key != exe.scid:
        problems.append(f"uplink key {rec.key!r}, expected {exe.scid!r}")
    if rec.type != names.UPLINK_SEND:
        problems.append(f"uplink type {rec.type!r}, expected {names.UPLINK_SEND}")
    if (rec.value or {}).get("source") != names.COMMAND_CONTROL:
        problems.append(f"uplink source {(rec.value or {}).get('source')!r}")
    expected = {"scid": exe.scid, "command": command, "params": params}
    for k, v in expected.items():
        if d.get(k) != v:
            problems.append(f"uplink {k} {d.get(k)!r}, expected {v!r}")
    try:
        uuid.UUID(str(d.get("command_id")))
    except ValueError:
        problems.append(f"uplink command_id {d.get('command_id')!r} is not a UUID")
    return problems


@pytest.mark.req("REQ-031", "REQ-702")
@pytest.mark.parametrize("speed", ["10", "changing"])  # D-34: "30" dropped
def test_spec_uplink_without_a_link_is_not_verified_within_30_s(
    speed: str, cc_procs: procs.Procedures, restore_clock: tuple[float, bool]
) -> None:
    """For a spacecraft with no link, `NOOP` and `SET_HEATER {state: on}` are published on
    `command-control.uplink.v1` with their params, dropped by ground (nothing on
    `ground.space-uplink.v1`, an info log line `uplink-dropped`), and each step fails with
    `command not verified within 30 s` 30 s (simulated) after its uplink."""
    scid = rf.quiet_scid(120)
    noop = cc.Execution(scid, cc_procs["send-one"], arguments={"command": "NOOP"})
    heater = cc.Execution(
        scid,
        cc_procs["send-one"],
        arguments={"command": "SET_HEATER", "params": '{"state": "on"}'},
    )
    changing = speed == "changing"
    slowest = min(CHANGING) if changing else float(speed)
    if not changing:
        simtime.set_speed(float(speed))
    cycle = simtime.SpeedCycle(CHANGING, 1.1) if changing else contextlib.nullcontext()
    problems: list[str] = []
    with kafka.Tap(names.CC_TASK_TOPIC, names.UPLINK_TOPIC, names.SPACE_UPLINK_TOPIC) as t:
        with cycle:
            cc.execute(noop)
            cc.execute(heater)
            for exe in (noop, heater):
                assert cc.wait_finish(t, exe, simtime.real_s(60, slowest)), "no task.finish"
        time.sleep(QUIET_REAL_S)
        for exe, command, params in ((noop, "NOOP", {}), (heater, "SET_HEATER", {"state": "on"})):
            ups = cc.uplinks(t, exe)
            recs = cc.events(t, exe)
            problems += cc.lifecycle_problems(
                recs,
                exe,
                result="fail",
                message="command not verified within 30 s",
                step=0,
                failed_step=1,
                step_count=1,
                advances=[],
            )
            if len(ups) != 1:
                problems.append(f"{command}: {len(ups)} uplinks, expected 1")
                continue
            problems += [f"{command}: {p}" for p in _uplink_problems(ups[0], exe, command, params)]
            cid = ups[0].data.get("command_id")
            if t.records(
                lambda r, cid=cid: (
                    r.topic == names.SPACE_UPLINK_TOPIC and r.data.get("command_id") == cid
                )
            ):
                problems.append(f"{command}: forwarded to the spacecraft with no link")
            if recs and recs[-1].type == names.TASK_FINISH:
                _timing(problems, f"{command}: uplink to failure", cc.gap_s(ups[0], recs[-1]), 30)
    dropped = logs.with_code(logs.entries(names.GROUND), "uplink-dropped")
    if not any(
        x.get("log.level") == "info" and x.get("labels.scid", scid) == scid for x in dropped
    ):
        problems.append("ground logged no info line with uplink-dropped for the spacecraft")
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-031")
@pytest.mark.parametrize("command", ["noop", "ZZ-TEST", "9ZZ", "Z" * 33, ""])
def test_spec_malformed_command_name_is_not_uplinked(
    command: str, cc_procs: procs.Procedures, restore_clock: tuple[float, bool]
) -> None:
    """A command name that doesn't match `[A-Z][A-Z0-9_]{0,31}` fails the step with
    `invalid command` (failed_step 1, step 0) and nothing is uplinked (§6.6)."""
    simtime.set_speed(10)
    exe = cc.Execution(rf.quiet_scid(120), cc_procs["send-one"], arguments={"command": command})
    with cc.tap() as t:
        cc.execute(exe)
        assert cc.wait_finish(t, exe, simtime.real_s(40)), "no task.finish"
        time.sleep(QUIET_REAL_S)
        recs = cc.events(t, exe)
        ups = cc.uplinks(t, exe)
    problems = cc.lifecycle_problems(
        recs,
        exe,
        result="fail",
        message="invalid command",
        step=0,
        failed_step=1,
        step_count=1,
        advances=[],
    )
    if ups:
        problems.append(f"uplinked: {[u.data.get('command') for u in ups]}")
    assert not problems, "\n".join(problems)


# ---- LOAD_SPC ----

LOAD_DATE = "2027-01-05"


def _load_contacts(scid: str) -> list[rf.Contact]:
    day = simtime.parse(f"{LOAD_DATE}T00:00:00.000Z")
    return [
        rf.Contact(
            scid,
            planning.new_contact_id(),
            ant,
            day + timedelta(hours=h),
            day + timedelta(hours=h, minutes=m),
            "nominal",
        )
        for ant, h, m in (("SVB-1", 1, 8), ("FBK-2", 3, 9))
    ]


INVALID_LOADS = [
    "another-scid",
    "another-version",
    "not-json",
    "not-a-load-file",
    "missing",
    "outside-loads-dir",
    "escapes-loads-dir",
]


@pytest.mark.req("REQ-031")
@pytest.mark.parametrize("case", INVALID_LOADS)
def test_spec_load_spc_with_an_invalid_load_file(
    case: str,
    cc_procs: procs.Procedures,
    load_files: rf.LoadFiles,
    restore_clock: tuple[float, bool],
) -> None:
    """`LOAD_SPC` reads the load file first: it must be inside `LOADS_DIR`, parse as a load
    file (§6.1) and have the execution's scid and the given schedule_version. Otherwise the
    step fails with `load file invalid` and nothing is uplinked."""
    simtime.set_speed(10)
    scid = rf.quiet_scid(120)
    version = 7
    good = rf.load_file(scid, LOAD_DATE, version, _load_contacts(scid))
    other = next(s for s in ("101", "102") if s != scid)
    paths: dict[str, Any] = {
        "another-scid": lambda: load_files.write(f"{case}.json", dict(good, scid=other)),
        "another-version": lambda: load_files.write(
            f"{case}.json", dict(good, schedule_version=version + 1)
        ),
        "not-json": lambda: load_files.write(f"{case}.json", "{ this is not json"),
        "not-a-load-file": lambda: load_files.write(
            f"{case}.json", {k: v for k, v in good.items() if k != "contacts"}
        ),
        "missing": lambda: f"{rf.CONTAINER_LOADS_DIR}/{load_files.folder}/does-not-exist.json",
        "outside-loads-dir": lambda: "/etc/hostname",
        "escapes-loads-dir": lambda: (
            f"{load_files.write('inside.json', good).rsplit('/', 1)[0]}/../../../etc/hostname"
        ),
    }
    exe = cc.Execution(
        scid,
        cc_procs["load-spc"],
        arguments={"loadfile": paths[case](), "schedule_version": version},
    )
    with cc.tap() as t:
        cc.execute(exe)
        assert cc.wait_finish(t, exe, simtime.real_s(60)), "no task.finish"
        time.sleep(QUIET_REAL_S)
        recs = cc.events(t, exe)
        ups = cc.uplinks(t, exe)
    problems = cc.lifecycle_problems(
        recs,
        exe,
        result="fail",
        message="load file invalid",
        step=0,
        failed_step=1,
        step_count=1,
        advances=[],
    )
    if ups:
        problems.append(f"uplinked despite an invalid load file: {[u.data for u in ups]}")
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-031")
def test_spec_load_spc_with_a_valid_load_file_is_uplinked(
    cc_procs: procs.Procedures, load_files: rf.LoadFiles, restore_clock: tuple[float, bool]
) -> None:
    """A valid load file is uplinked as `LOAD_SPC` {load_date, schedule_version,
    contact_count}; with no link the step then fails `command not verified within 30 s`."""
    simtime.set_speed(10)
    scid = rf.quiet_scid(120)
    contacts = _load_contacts(scid)
    path = load_files.write(f"{LOAD_DATE}.json", rf.load_file(scid, LOAD_DATE, 7, contacts))
    exe = cc.Execution(
        scid, cc_procs["load-spc"], arguments={"loadfile": path, "schedule_version": 7}
    )
    with cc.tap() as t:
        cc.execute(exe)
        assert cc.wait_finish(t, exe, simtime.real_s(60)), "no task.finish"
        time.sleep(QUIET_REAL_S)
        recs = cc.events(t, exe)
        ups = cc.uplinks(t, exe)
    problems = cc.lifecycle_problems(
        recs,
        exe,
        result="fail",
        message="command not verified within 30 s",
        step=0,
        failed_step=1,
        step_count=1,
        advances=[],
    )
    if len(ups) != 1:
        problems.append(f"{len(ups)} uplinks, expected 1")
    else:
        params = {"load_date": LOAD_DATE, "schedule_version": 7, "contact_count": len(contacts)}
        problems += _uplink_problems(ups[0], exe, "LOAD_SPC", params)
    assert not problems, "\n".join(problems)


# ---- wait_for, sleep and simulated time ----


@pytest.mark.req("REQ-031", "REQ-702")
@pytest.mark.parametrize("speed", config.speeds_within([1, 10, 30]))
def test_spec_wait_for_a_name_without_a_value_times_out(
    speed: float, cc_procs: procs.Procedures, restore_clock: tuple[float, bool]
) -> None:
    """A name with no such value doesn't hold: the step fails with `condition not met
    within 4 s` at its 4 s (simulated) timeout."""
    simtime.set_speed(speed)
    scid = rf.quiet_scid(120)
    exe = cc.Execution(
        scid, cc_procs["wait-one"], arguments={"condition": "zz_no_such_value == 1", "timeout_s": 4}
    )
    with cc.tap() as t:
        cc.execute(exe)
        assert cc.wait_finish(t, exe, simtime.real_s(20, speed)), "no task.finish"
        time.sleep(QUIET_REAL_S)
        recs = cc.events(t, exe)
    problems = cc.lifecycle_problems(
        recs,
        exe,
        result="fail",
        message=cc.not_met(4),
        step=0,
        failed_step=1,
        step_count=1,
        advances=[],
    )
    if len(recs) == 2:
        _timing(problems, "timeout", cc.gap_s(recs[0], recs[1]), 4)
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-702")
@pytest.mark.parametrize("speed", config.speeds_within([5, 10]))  # D-34: was 10, 30
def test_spec_sleep_is_simulated(
    speed: float, cc_procs: procs.Procedures, restore_clock: tuple[float, bool]
) -> None:
    """`ctx.sleep(20)` lasts 20 s simulated: step 1 is verified 20 s after `task.begin`."""
    simtime.set_speed(speed)
    exe = cc.Execution(rf.quiet_scid(120), cc_procs["sleeper"], arguments={"sleep_s": 20})
    with cc.tap() as t:
        cc.execute(exe)
        assert cc.wait_finish(t, exe, simtime.real_s(60, speed)), "no task.finish"
        time.sleep(QUIET_REAL_S)
        recs = cc.events(t, exe)
    problems = cc.lifecycle_problems(
        recs, exe, result="pass", message="completed 2 steps", step=2, step_count=2, advances=[1, 2]
    )
    if len(recs) == 4:
        _timing(problems, "sleep", cc.gap_s(recs[0], recs[1]), 20)
        _timing(problems, "gep_ready", cc.gap_s(recs[1], recs[2]), 5)
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-702")
def test_spec_timers_follow_speed_changes(
    cc_procs: procs.Procedures, restore_clock: tuple[float, bool]
) -> None:
    """Timers are in simulated time and re-armed when the speed changes (design.md §3). A
    60 s sleep begun at 1x and sped up to 10x after 2 s (real), and ones begun at 10x and
    slowed to 1x or 5x after 0.25 s (real), each end 60 s (simulated) after they began,
    within the 2 s tolerance. The change takes effect 250 ms after it is made (§3), so each
    case also checks that it took effect while the sleep was still running: otherwise it
    would not test anything."""
    scid = rf.quiet_scid(600)
    problems: list[str] = []
    top = config.MAX_TEST_SPEED  # D-34: was 30x
    cases = ((1.0, top, 2.0), (top, 1.0, 0.25), (top, config.capped(5.0), 0.25))
    for first, second, after_real in cases:
        what = f"{first:g}x then {second:g}x"
        simtime.set_speed(first)
        exe = cc.Execution(scid, cc_procs["sleeper"], arguments={"sleep_s": 60})
        with cc.tap() as t:
            cc.execute(exe)
            begin = cc.wait_type(t, exe, names.TASK_BEGIN, 10)
            assert begin is not None, "no task.begin"
            time.sleep(after_real)
            simtime.set_speed(second)  # returns once the change has taken effect
            changed_after = (simtime.now() - cc.sim_time(begin)).total_seconds()
            if changed_after > 60 - TOL:
                problems.append(
                    f"{what}: the change took effect {changed_after:.1f} s (simulated) into the "
                    "60 s sleep, too late for this case to test anything"
                )
            adv = cc.wait_type(t, exe, names.TASK_ADVANCE, 60 / second + 15)
            if adv is None:
                problems.append(f"{what}: the sleep did not end in time")
                continue
            _timing(
                problems,
                f"{what} (changed {changed_after:.1f} s in): sleep",
                cc.gap_s(begin, adv),
                60,
            )
            assert cc.wait_finish(t, exe, 30), "no task.finish"
    assert not problems, "\n".join(problems)


@pytest.mark.req("REQ-702")
def test_spec_a_paused_clock_pauses_sleeps_and_timeouts(
    cc_procs: procs.Procedures, restore_clock: tuple[float, bool]
) -> None:
    """While the clock is paused nothing times out: a 20 s sleep and a 10 s `wait_for`
    timeout, begun at 10x and paused for 3 s (real), neither end during the pause and end
    20 s and 10 s (simulated) after they began. The pause takes effect 250 ms (real, 2.5 s
    simulated at 10x) after it is made (design.md §3); the test checks that both were still
    running when it did, otherwise it would not test anything."""
    simtime.set_speed(10)
    scid = rf.quiet_scid(600)
    sleeper = cc.Execution(scid, cc_procs["sleeper"], arguments={"sleep_s": 20})
    waiter = cc.Execution(
        scid,
        cc_procs["wait-one"],
        arguments={"condition": "zz_no_such_value == 1", "timeout_s": 10},
    )
    problems: list[str] = []
    with cc.tap() as t:
        cc.execute(sleeper)
        cc.execute(waiter)
        begins: dict[str, kafka.Record] = {}
        for exe in (sleeper, waiter):
            begin = cc.wait_type(t, exe, names.TASK_BEGIN, 10)
            assert begin is not None, "no task.begin"
            begins[exe.execution_id] = begin
        simtime.set_speed(10, paused=True)  # returns once the pause has taken effect
        paused_at = time.monotonic()
        frozen = simtime.now()
        for exe, length in ((sleeper, 20), (waiter, 10)):
            into = (frozen - cc.sim_time(begins[exe.execution_id])).total_seconds()
            if into > length - TOL:
                problems.append(
                    f"the pause took effect {into:.1f} s (simulated) into a {length} s timer, "
                    "too late for this test to test anything"
                )
        try:
            time.sleep(3.0)
        finally:
            during = [
                r
                for r in t.records(lambda r: r.topic == names.CC_TASK_TOPIC)
                if r.received_mono > paused_at + 0.5
                and r.data.get("execution_id") in (sleeper.execution_id, waiter.execution_id)
            ]
            simtime.set_speed(10, paused=False)
        problems += [f"published while paused: {r.type}" for r in during]
        for exe in (sleeper, waiter):
            assert cc.wait_finish(t, exe, simtime.real_s(30)), "no task.finish"
        time.sleep(QUIET_REAL_S)
        rs, rw = cc.events(t, sleeper), cc.events(t, waiter)
    adv = _first(rs, names.TASK_ADVANCE)
    if adv is not None:
        _timing(problems, "sleep across the pause", cc.gap_s(rs[0], adv), 20)
    fin = _first(rw, names.TASK_FINISH)
    if fin is not None:
        _timing(problems, "timeout across the pause", cc.gap_s(rw[0], fin), 10)
        if fin.data.get("result") != "fail":
            problems.append(f"wait_for result {fin.data.get('result')!r}, expected fail")
    assert not problems, "\n".join(problems)
