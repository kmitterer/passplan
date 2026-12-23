"""TC-44 (REQ-062): passplan-executive is killed during a task, a hold and an open prompt, and
starts again 20 s (real) later. Everything is as it was; the running task is matched to its
execution, not started twice; contact times that passed meanwhile are applied.

**Stand-in:** four spacecraft and templates of the tests' own (support/executive.py), at 10x:

| contact | template | at the kill (AOS + 30 s of A, B, C) |
|---|---|---|
| A, 900 s | `run`: a step every 10 s until cancelled, at AOS | `run` running |
| B, 900 s | as A | `run` running, the contact held by the operator at AOS + 20 s |
| C, 900 s | `ask`: step 1 then a prompt, at AOS | the prompt open |
| D, 300 s | `early`: ground, 2 s, at AOS - 30 s | not started (see below) |

passplan-executive is killed with SIGKILL and started again 20 s (real) later. D's
`contact.start` (AOS - 2 min) falls 100 s (simulated) into the 200 s down time, and its
`early` 90 s later.

- `GET /v1/contacts/{id}` of A, B and C shows the same state, contact execution, hold,
  activities and tasks before the kill and once it is ready again (support/hardening.py);
- one `task.execute` each for A's and B's `run` and C's `ask`, before the kill: each running
  task is matched to its execution (REQ-062); no second `contact.start` for A, B or C;
- the prompt is still open: the operator's `cancel` answer is accepted (200);
- D: one `contact.start`, after the container is started again (its time passed meanwhile;
  the executive applies it during start-up, before its first ready /readyz); `early` starts
  once, late, and passes.

About 2 minutes real.
"""

from __future__ import annotations

import time
from datetime import timedelta

import pytest

from support import compose, config, hardening, kafka, names, rf, simtime
from support import executive as ex
from support import http as web
from support import operator as op

pytestmark = [pytest.mark.tc("TC-44"), pytest.mark.req("REQ-062"), pytest.mark.destructive]

DOWN_REAL_S = 20.0
LENGTH_S = 900
KILL_AFTER_AOS_S = 30
D_START_INTO_DOWNTIME_S = 100  # simulated; the down time is 200 s at 10x


def test_tc44_executive_killed_mid_contact_carries_on_as_it_was(
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    report: list[str],
) -> None:
    t_run = ex.add_template(
        ex_templates, "tc44r", [ex.Act("run", ex_procs["tick"], "aos", 0, {"sleep_s": 10})]
    )
    t_ask = ex.add_template(ex_templates, "tc44p", [ex.Act("ask", ex_procs["prompt"], "aos", 0)])
    t_late = ex.add_template(
        ex_templates, "tc44l", [ex.Act("early", ex_procs["gnd"], "aos", -30, {"sleep_s": 2})]
    )
    sa, sb, sc, sd = (rf.StandIn(f"tc44{x}") for x in "abcd")
    standins.extend([sa, sb, sc, sd])
    a = ex.soon(sa, t_run, LENGTH_S, antenna="SVB-3")
    b = ex.soon(sb, t_run, LENGTH_S, antenna="FBK-3")
    c = ex.soon(sc, t_ask, LENGTH_S, antenna="SVB-2")
    kill_at = a.aos + timedelta(seconds=KILL_AFTER_AOS_S)
    d_aos = kill_at + timedelta(seconds=D_START_INTO_DOWNTIME_S) - ex.START_OFFSET
    d = sd.contact(d_aos, d_aos + timedelta(seconds=300), "FBK-2", t_late.contact_type)
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS) as tap:
        seen = {x.scid: ex.Seen(tap, x.scid) for x in (a, b, c, d)}
        for s, x in ((sa, a), (sb, b), (sc, c), (sd, d)):
            s.publish([x])
        ex.run_until(a.aos + timedelta(seconds=20))
        problems += op.ok_problems(op.hold(b.contact_id), "hold of B")
        notice = op.wait_prompt(seen[c.scid], "ask", simtime.real_s(30))
        assert notice is not None, "C: no passplan.task.prompt for ask"
        prompt_id = str(notice.data.get("prompt_id"))
        ex.run_until(kill_at)
        time.sleep(ex.SETTLE_REAL_S)
        before = {x.contact_id: hardening.contact_state(x.contact_id) for x in (a, b, c)}
        with hardening.running_again(names.EXECUTIVE):
            compose.kill(names.EXECUTIVE, "SIGKILL")
            killed = simtime.now()
            time.sleep(DOWN_REAL_S)
            # D's contact.start is checked against this, not the first ready /readyz: the
            # executive applies contact times that passed while it was down during start-up,
            # up to about 2 s before its first ready check.
            restarted = simtime.now()
            compose.start(names.EXECUTIVE)
            statuses = web.wait_until_ready([names.EXECUTIVE], timeout=config.RECOVERY_S)
            assert web.all_ready(statuses), f"passplan-executive not ready again: {statuses}"
        back = simtime.now()
        report.append(
            f"TC-44 down {(back - killed).total_seconds():.0f} s simulated "
            f"({simtime.fmt(killed)} to {simtime.fmt(back)})"
        )
        time.sleep(ex.SETTLE_REAL_S)
        for x in (a, b, c):
            after = hardening.contact_state(x.contact_id)
            problems += hardening.state_differences(before[x.contact_id], after, x.contact_id)
        problems += op.ok_problems(op.respond(prompt_id, "cancel"), "answer to C's open prompt")
        ex.run_until(d.aos + timedelta(seconds=30))
        time.sleep(ex.SETTLE_REAL_S)

        for x, activity_id in ((a, "run"), (b, "run"), (c, "ask")):
            exes = [r for r in seen[x.scid].executes() if r.data.get("activity_id") == activity_id]
            if len(exes) != 1:
                problems.append(f"{x.contact_id}: {len(exes)} task.execute for {activity_id}")
            elif ex.at(exes[0]) >= killed:
                problems.append(f"{x.contact_id}: {activity_id} started after the kill")
            starts = seen[x.scid].of(names.CONTACT_START, contact_id=x.contact_id)
            if len(starts) != 1:
                problems.append(f"{x.contact_id}: {len(starts)} contact.start")
        starts = seen[d.scid].of(names.CONTACT_START, contact_id=d.contact_id)
        if len(starts) != 1:
            problems.append(f"D: {len(starts)} contact.start, expected one")
        elif ex.at(starts[0]) < restarted - timedelta(seconds=ex.TOL_S):
            problems.append(f"D: contact.start at {ex.at(starts[0])}, while the executive was down")
        early = seen[d.scid].of(names.TASK_EXECUTE, activity_id="early")
        if len(early) != 1:
            problems.append(f"D: {len(early)} task.execute for early, expected one (late)")
        else:
            done = seen[d.scid].completes_of(str(early[0].data.get("task_id")))
            if [r.data.get("result") for r in done] != ["pass"]:
                problems.append(f"D early: completed {[r.data.get('result') for r in done]}")
    op.resume(b.contact_id)
    assert not problems, "\n".join(problems)
