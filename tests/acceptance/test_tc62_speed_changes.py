"""TC-62 (REQ-702, REQ-703, REQ-031): three contacts without faults while the clock speed
changes at arbitrary moments between 1x and 10x (D-34: config.MAX_TEST_SPEED), with five
seeds, give the same results and grades as at a steady 10x; no false stall, no task started
or cancelled at the wrong simulated time, no `error` log line, no restart.

Then, on what TC-62 left behind (test-cases.md: "All log lines from TC-62", "After TC-62"):
- **TC-56** (REQ-905): every line the applications logged during TC-62 is one JSON object
  with only the fields of logging.md and the right types; no secret or event body;
- **TC-59** (REQ-705): every key in Redis matches exactly one pattern of redis-keys.md, with
  its type and expiry; each application's Redis user is refused another's prefix.
Those checks are in this file, after TC-62, because pytest runs a file's tests in order and
the files in name order. Run alone, they check everything logged so far and Redis as it is.

**Stand-in:** three spacecraft and a template of the tests' own (support/executive.py);
contacts of 240 s, AOS 150 s, 187 s and 221 s ahead, on three antennas:

| activity | procedure | starts | |
|---|---|---|---|
| `g1` | ground, 5 s | AOS - 30 s | |
| `s1` | spacecraft, 15 s | AOS | across AOS |
| `st` | five steps 15 s apart | AOS + 30 s | step progress, under the 30 s watchdog |
| `cx` | a step every 10 s, 5 s to unwind a cancel | LOS - 40 s | cancelled at LOS |
| `g2` | ground, 5 s | LOS + 20 s | after the cancel |

One run at a steady 10x, then one per seed (`SEEDS`, recorded here): the speed changes
every 3 to 40 s (simulated) at random, and also a few seconds before and after every AOS,
LOS and the moment each cancel is pending (support/hardening.py `SpeedPlan`), each speed
drawn from 1x to 10x. Compared per contact (1, 2, 3) on (activity_id, procedure_id, result,
grade) with design.md §6.8's tuple, contact IDs left out; every `task.execute` within 2 s
of its activity's time and `cx`'s `task.cancel` within 2 s of LOS; no `passplan.task.stall`;
no line at level `error` from any application; no container restarted.

About 1 minute real for the 10x run and 2.5 to 3 minutes per seed (590 s simulated at speeds
drawn from 1x to 10x): 14 to 17 minutes in all, so TC-62 is `slow`. TC-56 and TC-59 are not;
run without TC-62 they check everything logged so far.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from datetime import timedelta

import pytest

from support import compose, config, hardening, kafka, logs, names, rf, simtime
from support import executive as ex

SEEDS = [11, 23, 37, 41, 59]
LENGTH_S = 240
LEADS_S = (150, 187, 221)
ANTENNAS = ("SVB-3", "FBK-3", "SVB-2")
CANCEL_UNWIND_S = 5
EXPECTED = {"g1": "pass", "s1": "pass", "st": "pass", "cx": "cancelled", "g2": "pass"}


def _template(ex_procs: ex.ExecProcedures, ex_templates: list[str]) -> ex.Template:
    return ex.add_template(
        ex_templates,
        "tc62",
        [
            ex.Act("g1", ex_procs["gnd"], "aos", -30, {"sleep_s": 5}),
            ex.Act("s1", ex_procs["sc"], "aos", 0, {"sleep_s": 15}),
            ex.Act("st", ex_procs["steps"], "aos", 30, {"sleep_s": 15}),
            ex.Act("cx", ex_procs["tickc"], "los", -40, {"sleep_s": 10}),
            ex.Act("g2", ex_procs["gnd"], "los", 20, {"sleep_s": 5}),
        ],
    )


Compared = list[tuple[str, str, str, str, str]]


def _run(
    label: str, t: ex.Template, standins: list[rf.StandIn], seed: int | None
) -> tuple[Compared, list[str], int]:
    """One run of the three contacts; returns the compared tuples (contact IDs replaced by
    1, 2, 3), the timing problems and the number of speed changes made."""
    made = [rf.StandIn(f"tc62-{i + 1}") for i in range(3)]
    standins.extend(made)
    now = simtime.now()
    cs = [
        s.contact(
            now + timedelta(seconds=lead),
            now + timedelta(seconds=lead + LENGTH_S),
            antenna,
            t.contact_type,
        )
        for s, lead, antenna in zip(made, LEADS_S, ANTENNAS, strict=True)
    ]
    end = max(ex.stop_at(c) for c in cs) + timedelta(seconds=10)
    changes = 0
    with kafka.Tap(*ex.TOPICS) as tap:
        for s, c in zip(made, cs, strict=True):
            s.publish([c])
        if seed is None:
            simtime.set_speed(10)
            ex.run_until(end, slowest=10)
        else:
            moments = [m for c in cs for m in (c.aos, c.los, c.los + timedelta(seconds=2))]
            plan = hardening.SpeedPlan.make(seed, simtime.now(), end, moments)
            with hardening.SpeedDriver(plan) as driver:
                ex.run_until(end, slowest=hardening.MIN_SPEED)
            changes = len(driver.applied)
            simtime.set_speed(10)
        time.sleep(ex.SETTLE_REAL_S)
        problems: list[str] = []
        compared: Compared = []
        for i, (s, c) in enumerate(zip(made, cs, strict=True), start=1):
            seen = ex.Seen(tap, s.scid)
            ce_id, p = ex.lifecycle_problems(seen, c)
            problems += [f"{label} contact {i}: {x}" for x in p]
            for _cid, aid, pid, result, grade in hardening.outcomes(
                tap.records(lambda r, scid=s.scid: r.key == scid), {c.contact_id}
            ):
                compared.append((str(i), aid, pid, result, grade))
            if ce_id is None:
                continue
            for act in t.acts:
                run, p = ex.task_run(seen, ce_id, act.activity_id)
                problems += [f"{label} contact {i}: {x}" for x in p]
                if run is None:
                    continue
                problems += [
                    f"{label} contact {i}: {x}"
                    for x in ex.near(run.execute, act.at(c), f"{act.activity_id} task.execute")
                ]
                if act.activity_id == "cx":
                    if len(run.cancels) != 1:
                        problems.append(f"{label} contact {i}: cx has {len(run.cancels)} cancels")
                    else:
                        problems += [
                            f"{label} contact {i}: {x}"
                            for x in ex.near(run.cancels[0], c.los, "cx task.cancel at LOS")
                        ]
            stalls = seen.of(names.TASK_STALL)
            if stalls:
                problems.append(f"{label} contact {i}: {len(stalls)} passplan.task.stall (false)")
    return sorted(compared), problems, changes


@pytest.mark.tc("TC-62")
@pytest.mark.req("REQ-702", "REQ-703", "REQ-031")
@pytest.mark.slow
def test_tc62_speed_changes_change_no_result(
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    report: list[str],
) -> None:
    hardening.TC62_WINDOW.since = hardening.utc_now_text()
    hardening.TC62_WINDOW.seeds = list(SEEDS)
    before = hardening.started()
    t = _template(ex_procs, ex_templates)
    started = time.monotonic()
    baseline, problems, _ = _run("10x", t, standins, None)
    got: dict[str, dict[str, str]] = {f"contact {i}": {} for i in (1, 2, 3)}
    for i, aid, _pid, result, _grade in baseline:
        if aid:
            got[f"contact {i}"][aid] = result
    for name, results in got.items():
        if results != EXPECTED:
            problems.append(f"10x {name}: results {results}, expected {EXPECTED}")
    report.append(f"TC-62 steady 10x: {time.monotonic() - started:.0f} s real")
    for seed in SEEDS:
        started = time.monotonic()
        compared, p, changes = _run(f"seed {seed}", t, standins, seed)
        problems += p
        problems += hardening.differences(baseline, compared, "10x", f"seed {seed}")
        report.append(
            f"TC-62 seed {seed}: {changes} speed changes, {time.monotonic() - started:.0f} s real"
        )
    hardening.TC62_WINDOW.until = hardening.utc_now_text()
    problems += hardening.restart_problems(before, hardening.started())
    for app in config.APPS:
        lines = hardening.logs_between(app, hardening.TC62_WINDOW.since)
        errors = 0
        for line in lines:
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict) and logs.flatten(obj).get("log.level") == "error":
                errors += 1
        if errors:
            problems.append(f"{app}: {errors} log lines at level error during TC-62")
    assert not problems, "\n".join(problems)


# ---- TC-56 on TC-62's log lines ----


def _tc62_lines(app: str) -> tuple[list[str], str]:
    w = hardening.TC62_WINDOW
    if w.since and w.until:
        return hardening.logs_between(app, w.since, w.until), "TC-62's"
    return [line for line in compose.logs(app) if line.strip()], "all (TC-62 didn't run)"


@pytest.mark.tc("TC-56")
@pytest.mark.req("REQ-905")
@pytest.mark.parametrize("app", config.APPS)
def test_tc56_tc62_log_lines_follow_logging_md(app: str, report: list[str]) -> None:
    lines, which = _tc62_lines(app)
    secrets = logs.secret_values()
    problems: Counter[str] = Counter()
    for line in lines:
        for problem in logs.check_line(line, app):
            problems[problem] += 1
        for name, value in secrets.items():
            if value in line:
                problems[f"contains the value of {name}"] += 1
        if any(m in line for m in logs.EVENT_BODY_MARKERS):
            problems["contains a CloudEvent envelope (specversion)"] += 1
    report.append(f"TC-56 {app}: {len(lines)} lines of {which} checked")
    assert lines, f"{app}: no log lines in {which} window"
    assert not problems, f"{app}: {len(lines)} lines\n" + "\n".join(
        f"{count} lines: {p}" for p, count in problems.most_common()
    )


# ---- TC-59 after TC-62 ----


@pytest.mark.tc("TC-59")
@pytest.mark.req("REQ-705")
def test_tc59_every_redis_key_matches_one_catalog_pattern(
    stack_ready: None, report: list[str]
) -> None:
    keys = hardening.redis_keys()
    rows = hardening.catalog()
    assert rows, "no key pattern read from redis-keys.md"
    assert keys, "Redis holds no key at all"
    by_owner = Counter(k.name.split(":", 1)[0] for k in keys)
    report.append(f"TC-59 {len(keys)} Redis keys: {dict(sorted(by_owner.items()))}")
    problems = hardening.key_problems(keys, rows)
    assert not problems, f"{len(problems)} of {len(keys)} keys:\n" + "\n".join(problems[:100])


@pytest.mark.tc("TC-59")
@pytest.mark.req("REQ-705")
def test_tc59_an_application_is_refused_another_applications_prefix(stack_ready: None) -> None:
    """Each application's Redis user (inside the redis container; its password never leaves
    it) can reach its own prefix, and is refused a read and a delete under the next
    application's prefix (keys `<app>:zz-test:probe`, which never exist). The read-only
    `inspector` user is refused both too: it may read key metadata only (design.md §6.8)."""
    problems: list[str] = []
    apps = config.APPS
    for i, app in enumerate(apps):
        other = apps[(i + 1) % len(apps)]
        own = hardening.as_app(app, "EXISTS", f"{app}:zz-test:probe")
        if own != "0":
            problems.append(f"{app}: EXISTS on its own prefix answered {own[:80]!r}, expected 0")
        for command in ("GET", "DEL"):
            out = hardening.as_app(app, command, f"{other}:zz-test:probe")
            if "NOPERM" not in out:
                problems.append(f"{app}: {command} under {other}'s prefix answered {out[:80]!r}")
    for command in ("GET", "DEL"):
        out = hardening.as_inspector(command, f"{apps[0]}:zz-test:probe")
        if "NOPERM" not in out:
            problems.append(f"inspector: {command} answered {out[:80]!r}, expected NOPERM")
    assert not problems, "\n".join(problems)
