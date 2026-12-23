"""Supporting checks of the watchdog (design.md §4.3, §4.8, §8; event-catalog.md §2.3; model
TaskStates; REQ-031). Not a test case: TC-25 tests the watchdog fully in increment 6.

- 30 s (simulated) without `task.begin` or progress makes passplan-executive publish
  `passplan.task.stall` once, with `waiting_for` (`begin`, `advance`, BD-89); progress then
  publishes `passplan.task.recover`. A stalled task doesn't fail; its bound still applies. If
  it completes instead of making progress, `task.complete` ends the stall and no recover is
  published (event-catalog.md §2.3).
- A stall waiting for `finish` (a cancel not confirmed) needs command-control's "never
  confirms a cancel" fault (design.md §6, increment 7) and isn't checked here.

**Stand-in:** spacecraft and templates of the tests' own (support/executive.py). The
procedure `pause` verifies step 1 at once, sleeps `sleep_s` (simulated), then verifies step
2.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from support import compose, kafka, names, rf, simtime
from support import executive as ex
from support import http as web

TOPICS = (*ex.TOPICS, names.CC_TASK_TOPIC)
WATCHDOG_S = 30.0
# Right after command-control starts again it works off the executions queued while it was
# stopped, and passplan-executive takes the burst of events that follows. Its task.recover
# then comes up to about 0.3 s (real) after the task.begin, which is 3 s simulated at 10x:
# the usual 2 s tolerance (test-cases.md §1) is for a steady stack, not for this burst.
AFTER_RESTART_TOL_S = 5.0
CC = "command-control"


def _stall_problems(
    seen: ex.Seen, execution_id: str, waiting_for: str, last: kafka.Record, what: str
) -> tuple[kafka.Record | None, list[str]]:
    """One `task.stall` for the execution, waiting for `waiting_for`, 30 s after `last`
    (simulated, the event before the silence), with its envelope and fields."""
    stalls = seen.of(names.TASK_STALL, execution_id=execution_id)
    if len(stalls) != 1:
        return None, [f"{what}: {len(stalls)} task.stall, expected one"]
    st = stalls[0]
    p = ex.near(st, ex.at(last) + timedelta(seconds=WATCHDOG_S), f"{what}: task.stall")
    if st.data.get("waiting_for") != waiting_for:
        p.append(f"{what}: waiting_for {st.data.get('waiting_for')!r}, expected {waiting_for!r}")
    p += _notice_problems(st, seen.scid, what)
    return st, p


def _notice_problems(rec: kafka.Record, scid: str, what: str) -> list[str]:
    p = kafka.envelope_problems(rec, type_=str(rec.type), source=ex.APP, key=scid, subject=scid)
    if rec.topic != names.TASK_TOPIC:
        p.append(f"{what}: {rec.type} on {rec.topic}")
    for k in ("scid", "task_id", "execution_id", "since"):
        if not rec.data.get(k):
            p.append(f"{what}: {rec.type} without {k}")
    try:
        since = simtime.parse(str(rec.data.get("since")))
        if since > ex.at(rec) + timedelta(seconds=ex.TOL_S):
            p.append(f"{what}: {rec.type} since {rec.data.get('since')} is after the event")
    except ValueError:
        p.append(f"{what}: {rec.type} since {rec.data.get('since')!r} is not a time")
    return p


def _advances(seen: ex.Seen, execution_id: str) -> list[kafka.Record]:
    return seen.of(names.TASK_ADVANCE, execution_id=execution_id)


@pytest.mark.spec("design §4.8")
@pytest.mark.req("REQ-031")
def test_watchdog_stall_without_progress_recover_and_bound(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
) -> None:
    """Contact 400 s, window AOS + 150 s to LOS - 10 s (empty list):

    | activity | procedure | earliest start | expected |
    |---|---|---|---|
    | `slow` | `pause`, quiet 45 s after step 1 | AOS + 10 s | stall 30 s after step 1, recover at step 2, pass |
    | `stuck` | `pause`, quiet an hour after step 1 | AOS + 70 s | stall 30 s after step 1, once; `task.cancel` at LOS; cancelled ("bound reached"); no recover |
    | `after` | ground, 10 s | LOS | runs and passes |
    """  # noqa: E501
    t = ex.add_template(
        ex_templates,
        "wdog",
        [
            ex.Act("slow", ex_procs["pause"], "aos", 10, {"sleep_s": 45}),
            ex.Act("stuck", ex_procs["pause"], "aos", 70, {"sleep_s": 3600}),
            ex.Act("after", ex_procs["gnd"], "los", 0),
        ],
        window=(("aos", 150), ("los", -10)),
    )
    s = rf.StandIn("wdog")
    standins.append(s)
    c = ex.soon(s, t, 400)
    with kafka.Tap(*TOPICS) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([c])
        ex.run_past(c)
        ce_id, problems = ex.lifecycle_problems(seen, c)
        assert ce_id, "\n".join(problems)
        runs = {}
        for act in ("slow", "stuck", "after"):
            runs[act], p = ex.task_run(seen, ce_id, act)
            problems += p

        slow = runs["slow"]
        if slow is not None:
            exe_id = str(slow.execute.data.get("execution_id"))
            adv = _advances(seen, exe_id)
            if len(adv) != 2:
                problems.append(f"slow: {len(adv)} task.advance, expected 2")
            else:
                st, p = _stall_problems(seen, exe_id, "advance", adv[0], "slow")
                problems += p
                recs = seen.of(names.TASK_RECOVER, execution_id=exe_id)
                if len(recs) != 1:
                    problems.append(f"slow: {len(recs)} task.recover, expected one")
                else:
                    problems += ex.near(recs[0], ex.at(adv[1]), "slow: task.recover (step 2)")
                    problems += _notice_problems(recs[0], s.scid, "slow")
                    if st is not None and (recs[0].partition, recs[0].offset) < (
                        st.partition,
                        st.offset,
                    ):
                        problems.append("slow: task.recover before task.stall")
            if slow.result != "pass":
                problems.append(
                    f"slow: completed {slow.result!r}, expected pass (a stall isn't a failure)"
                )

        stuck = runs["stuck"]
        if stuck is not None:
            exe_id = str(stuck.execute.data.get("execution_id"))
            adv = _advances(seen, exe_id)
            if len(adv) != 1:
                problems.append(f"stuck: {len(adv)} task.advance, expected 1")
            else:
                problems += _stall_problems(seen, exe_id, "advance", adv[0], "stuck")[1]
            if seen.of(names.TASK_RECOVER, execution_id=exe_id):
                problems.append("stuck: task.recover published; task.complete ends the stall")
            if len(stuck.cancels) != 1:
                problems.append(f"stuck: {len(stuck.cancels)} task.cancel, expected one at LOS")
            else:
                problems += ex.near(stuck.cancels[0], c.los, "stuck: task.cancel (bound LOS)")
            if stuck.result != "cancelled" or not ex.contains(stuck.reason, "bound reached"):
                problems.append(
                    f"stuck: completed {stuck.result!r} ({stuck.reason!r}), expected "
                    "cancelled, 'bound reached'"
                )
            if stuck.complete is not None and ex.at(stuck.complete) < c.los - timedelta(
                seconds=ex.TOL_S
            ):
                problems.append("stuck: completed before its bound (a stalled task doesn't fail)")
        after = runs["after"]
        if after is not None and after.result != "pass":
            problems.append(f"after: completed {after.result!r}, expected pass")
    assert not problems, "\n".join(problems)


@pytest.mark.spec("design §4.8")
@pytest.mark.req("REQ-031")
@pytest.mark.destructive
def test_watchdog_stall_without_begin_while_command_control_is_stopped(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
) -> None:
    """command-control is stopped (`docker compose stop`) before a task is due, so its
    `task.execute` waits on Kafka and no `task.begin` comes: one `task.stall` waiting for
    `begin`, 30 s after the `task.execute`. Once command-control is started again it reads
    on from its saved offset (design.md §2.2), begins the execution, and passplan-executive
    publishes one `task.recover` at the `task.begin`; the task passes. Contact 600 s, AOS
    300 s ahead; the task (`work`, 10 s) at AOS + 10 s."""
    t = ex.add_template(ex_templates, "wdogb", [ex.Act("work", ex_procs["sc"], "aos", 10)])
    s = rf.StandIn("wdogb")
    standins.append(s)
    c = ex.soon(s, t, 600, lead_s=300)
    problems: list[str] = []
    with kafka.Tap(*TOPICS) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([c])
        compose.stop(CC)
        try:
            exe = seen.wait(names.TASK_EXECUTE, simtime.real_s(320, 10))
            assert exe, "work: no task.execute"
            stall = seen.wait(names.TASK_STALL, simtime.real_s(WATCHDOG_S + 10, 10))
            assert stall, "work: no task.stall while command-control was stopped"
        finally:
            compose.start(CC)
            web.wait_until_ready([CC])
        exe_id = str(exe[0].data.get("execution_id"))
        begin = seen.wait(names.TASK_BEGIN, 60.0, execution_id=exe_id)
        recover = seen.wait(names.TASK_RECOVER, 30.0, execution_id=exe_id)
        ex.run_past(c)
        problems += _stall_problems(seen, exe_id, "begin", exe[0], "work")[1]
        if len(begin) != 1:
            problems.append(f"work: {len(begin)} task.begin after the restart, expected one")
        elif len(recover) != 1:
            problems.append(f"work: {len(recover)} task.recover, expected one")
        else:
            problems += ex.near(
                recover[0], ex.at(begin[0]), "work: task.recover (task.begin)", AFTER_RESTART_TOL_S
            )
            problems += _notice_problems(recover[0], s.scid, "work")
        ce_id = str(exe[0].data.get("contact_execution_id"))
        run, p = ex.task_run(seen, ce_id, "work")
        problems += p
        if run is not None and run.result != "pass":
            problems.append(f"work: completed {run.result!r}, expected pass")
    assert not problems, "\n".join(problems)
