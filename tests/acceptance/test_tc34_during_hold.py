"""TC-34 (REQ-044): during a hold: start a template activity, start a dynamic one, start one
that fails a check, cancel a running task, cancel a planned activity. Started, started,
refused with the reason, cancelled once confirmed, cancelled without a task.

**Stand-in:** a spacecraft and template of the tests' own (support/executive.py), and its
telemetry from a `kafka.Ticker` with `battery_soc` 5 (fresh), so the constrained procedure
(`battery_soc >= 20`) fails its check. Contact 400 s, window AOS + 60 s to LOS - 60 s:

| activity | procedure | earliest start |
|---|---|---|
| `run` | spacecraft, runs an hour (declares 10 s) | AOS |
| `tmpl` | spacecraft, 10 s | AOS + 10 s |
| `con` | spacecraft, constrained | AOS + 20 s |
| `planned` | spacecraft, 10 s | LOS - 30 s |
| `d1` | dynamic, spacecraft, 10 s | window |

The operator holds the contact at AOS + 5 s (while `run` runs) and, in turn, waiting for
each to settle:

1. cancels `run` → 200; one `task.cancel`; `run` completes cancelled only after
   command-control's `task.finish` for it (BD-57);
2. starts `tmpl` → 200; a `task.execute` (kind template) after the request; passes;
3. at AOS + 70 s starts `d1` → 200; a `task.execute` (kind dynamic); passes;
4. starts `con` → 409 `constraint-false`; no `task.execute` for it;
5. cancels `planned` → 200; it never gets a `task.execute`, and `contact.complete` lists it
   as cancelled (BD-71).

The contact stays held to the end, so nothing else starts by itself.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from support import executive as ex
from support import kafka, names, prompting, rf, simtime
from support import operator as op

pytestmark = [pytest.mark.tc("TC-34"), pytest.mark.req("REQ-044")]

EXECUTE_WITHIN_REAL_S = 5.0  # a bound on waiting for a task.execute, not a tolerance


def _started(seen: ex.Seen, ce_id: str, activity_id: str, kind: str, after, what: str):
    p: list[str] = []
    # the 200 comes first; the task.execute follows through the outbox
    seen.wait(
        names.TASK_EXECUTE,
        EXECUTE_WITHIN_REAL_S,
        contact_execution_id=ce_id,
        activity_id=activity_id,
    )
    exes = seen.execute_of(ce_id, activity_id)
    if len(exes) != 1:
        return [f"{what}: {len(exes)} task.execute, expected one"]
    exe = exes[0]
    if exe.data.get("kind") != kind:
        p.append(f"{what}: kind {exe.data.get('kind')!r}, expected {kind}")
    if ex.at(exe) < after - timedelta(seconds=ex.TOL_S):
        p.append(f"{what}: started before the operator asked")
    done = prompting.wait_complete(seen, str(exe.data.get("task_id")))
    if done is None or done.data.get("result") != "pass":
        p.append(f"{what}: completed {None if done is None else done.data.get('result')!r}")
    return p


def test_tc34_operator_actions_during_a_hold(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    list_cleanup: list[tuple[str, str]],
) -> None:
    t = ex.add_template(
        ex_templates,
        "tc34",
        [
            ex.Act("run", ex_procs["sc"], "aos", 0, {"sleep_s": 3600}),
            ex.Act("tmpl", ex_procs["sc"], "aos", 10, {"sleep_s": 2}),
            ex.Act("con", ex_procs["con"], "aos", 20, {"sleep_s": 2}),
            ex.Act("planned", ex_procs["sc"], "los", -30, {"sleep_s": 2}),
        ],
    )
    s = rf.StandIn("tc34")
    standins.append(s)
    d1 = ex.add_dynamic(s.scid, ex_procs["sc"], {"sleep_s": 2}, list_cleanup)
    ex.wait_listed(s.scid, [d1])
    c = ex.soon(s, t, 400)
    problems: list[str] = []

    def report() -> dict:
        return ex.state_report(s.scid, {"battery_soc": 5}, simtime.now())

    with (
        kafka.Ticker(names.STATE_TOPIC, s.scid, report),
        kafka.Tap(*ex.TOPICS, names.CC_TASK_TOPIC) as tap,
    ):
        seen = ex.Seen(tap, s.scid)
        s.publish([c])
        ex.run_until(c.aos + timedelta(seconds=5))
        problems += op.ok_problems(op.hold(c.contact_id), "hold")
        starts = seen.of(names.CONTACT_START, contact_id=c.contact_id)
        assert starts, "no contact.start"
        ce_id = str(starts[0].data.get("contact_execution_id"))

        # 1. cancel the running task
        runs = seen.wait(
            names.TASK_EXECUTE,
            EXECUTE_WITHIN_REAL_S,
            contact_execution_id=ce_id,
            activity_id="run",
        )
        assert len(runs) == 1, f"{len(runs)} task.execute for run"
        run_exe = str(runs[0].data.get("execution_id"))
        problems += op.ok_problems(op.cancel(c.contact_id, "run"), "cancel run")
        run_done = prompting.wait_complete(seen, str(runs[0].data.get("task_id")))
        if len(seen.cancels_of(run_exe)) != 1:
            problems.append(f"run: {len(seen.cancels_of(run_exe))} task.cancel, expected one")
        finish = prompting.finish_of(seen, run_exe)
        if run_done is None or run_done.data.get("result") != "cancelled":
            problems.append(f"run completed {None if run_done is None else run_done.data}")
        elif finish is None or not prompting.after(run_done, finish):
            problems.append("run completed before command-control confirmed the cancel")

        # 2. start a template activity
        asked = simtime.now()
        problems += op.ok_problems(op.start(c.contact_id, "tmpl"), "start tmpl")
        problems += _started(seen, ce_id, "tmpl", "template", asked, "tmpl")

        # 3. start a dynamic activity (in its window)
        ex.run_until(c.aos + timedelta(seconds=70))
        asked = simtime.now()
        problems += op.ok_problems(op.start(c.contact_id, d1), "start d1")
        problems += _started(seen, ce_id, d1, "dynamic", asked, "d1")

        # 4. start one that fails its check
        r = op.start(c.contact_id, "con")
        problems += op.refused_problems(r, op.CONSTRAINT_FALSE, "start con (battery 5)")

        # 5. cancel a planned activity
        problems += op.ok_problems(op.cancel(c.contact_id, "planned"), "cancel planned")

        ex.run_past(c)
        _, p = ex.lifecycle_problems(seen, c)
        problems += p
        for act in ("con", "planned"):
            if seen.execute_of(ce_id, act):
                problems.append(f"{act}: task.execute published")
        done = seen.of(names.CONTACT_COMPLETE, contact_id=c.contact_id)
        if done:
            got = ex.outcomes(done[0]).get("planned", {})
            if got.get("result") != "cancelled":
                problems.append(f"contact.complete: planned {got}, expected cancelled")
    assert not problems, "\n".join(problems)
