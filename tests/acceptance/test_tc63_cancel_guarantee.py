"""TC-63 (REQ-064): command-control's cancel guarantee (design.md §6.3, BD-102). Not the
`ignore-cancel` fault, which breaks it on purpose (TC-22).

**Stand-in:** a spacecraft and templates of the tests' own (support/executive.py), clock at
10x.

`test_tc63_ignored_cancel_still_ends_the_execution`: contact 1 (240 s, SVB-1) has `stuck`
at AOS, a procedure of the tests' own (`ignorer`, declares 20 s) that sleeps an hour,
catches the cancellation and keeps running for 20 s (real) with asyncio, swallowing every
further cancel, then tries a command. Contact 2 (FBK-1) starts 60 s after contact 1's LOS,
with `next` (spacecraft, 10 s) at its AOS.

- passplan-executive sends `task.cancel` for `stuck` at its bound (LOS, REQ-039);
- command-control publishes exactly one `command-control.task.finish.v1` for the execution,
  `cancelled`, within 2 s (real, plus 1 s for the messages) of that `task.cancel`, and no
  `task.advance` after it, although the script is still running;
- `stuck` completes cancelled; `next` starts at contact 2's AOS (on time, not held up) and
  passes; no `contact-held-up` alert.

`test_tc63_restart_fails_open_executions`: one contact (900 s) with `long1` at AOS
(spacecraft, declares 20 s, sleeps an hour) and `after` (spacecraft, 10 s) at AOS + 5 s.
Once `long1` has begun, command-control is stopped and started again (destructive).

- its execution gets one `task.finish` `fail` whose message contains "interrupted by
  restart" (§6.3 **Restart**), and `long1` completes fail;
- `after` gets its `task.execute` only after that finish (SpacecraftCommanding released),
  and passes.
"""

from __future__ import annotations

import time
from datetime import timedelta

import pytest

from support import cc, compose, config, kafka, names, rf, simtime
from support import executive as ex
from support import http as web

pytestmark = [pytest.mark.tc("TC-63"), pytest.mark.req("REQ-064")]

WITHIN_REAL_S = cc.UNWIND_REAL_S + cc.MESSAGE_ALLOWANCE_REAL_S
LINGER_REAL_S = 20  # the script runs on this long after the cancel
RESTART_MESSAGE = "interrupted by restart"


def _cc_of(tap: kafka.Tap, type_: str, execution_id: str) -> list[kafka.Record]:
    return tap.records(lambda r: r.type == type_ and r.data.get("execution_id") == execution_id)


def test_tc63_ignored_cancel_still_ends_the_execution(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
) -> None:
    t1 = ex.add_template(
        ex_templates,
        "tc63a",
        [
            ex.Act(
                "stuck",
                ex_procs["ignorer"],
                "aos",
                0,
                {"sleep_s": 3600, "linger_real_s": LINGER_REAL_S},
            )
        ],
    )
    t2 = ex.add_template(
        ex_templates, "tc63b", [ex.Act("next", ex_procs["sc"], "aos", 0, {"sleep_s": 2})]
    )
    s = rf.StandIn("tc63")
    standins.append(s)
    first = ex.soon(s, t1, 240, antenna="SVB-1")
    aos2 = first.los + timedelta(seconds=60)
    second = s.contact(aos2, aos2 + timedelta(seconds=240), "FBK-1", t2.contact_type)
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS, names.CC_TASK_TOPIC) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([first, second])
        timeout = simtime.real_s((first.los - simtime.now()).total_seconds() + 30, 10)
        cancel = tap.first(lambda r: r.key == s.scid and r.type == names.TASK_CANCEL, timeout)
        assert cancel is not None, "no task.cancel for stuck at LOS"
        exe_id = str(cancel.data.get("execution_id"))
        finish = tap.first(
            lambda r: r.type == names.TASK_FINISH and r.data.get("execution_id") == exe_id,
            WITHIN_REAL_S + 10,
        )
        if finish is None:
            problems.append("no task.finish for the cancelled execution")
        else:
            late = finish.received_mono - cancel.received_mono
            if late > WITHIN_REAL_S:
                problems.append(
                    f"task.finish {late:.2f} s (real) after task.cancel; command-control "
                    f"must finish a cancelled execution within {cc.UNWIND_REAL_S:.0f} s"
                )
            if finish.data.get("result") != "cancelled":
                problems.append(f"task.finish {finish.data.get('result')!r}, expected cancelled")
        ex.run_past(first, second)
        time.sleep(1)  # the script lingers on; nothing may follow its finish
        finishes = _cc_of(tap, names.TASK_FINISH, exe_id)
        if len(finishes) != 1:
            problems.append(f"{len(finishes)} task.finish for the cancelled execution")
        if finish is not None:
            after = [
                r
                for r in _cc_of(tap, names.TASK_ADVANCE, exe_id)
                if (r.partition, r.offset) > (finish.partition, finish.offset)
            ]
            if after:
                problems.append(f"{len(after)} task.advance after the cancelled finish")

        ce1, p = ex.lifecycle_problems(seen, first)
        problems += p
        ce2, p = ex.lifecycle_problems(seen, second)
        problems += p
        assert ce1, "\n".join(problems)
        assert ce2, "\n".join(problems)
        run, p = ex.task_run(seen, ce1, "stuck")
        problems += p
        if run is not None:
            problems += ex.near(cancel, first.los, "task.cancel for stuck (LOS)")
            if run.execute.data.get("execution_id") != exe_id:
                problems.append("the task.cancel at LOS is not for stuck's execution")
            if run.result != "cancelled":
                problems.append(f"stuck completed {run.result!r}, expected cancelled")
        nxt, p = ex.task_run(seen, ce2, "next")
        problems += p
        if nxt is not None:
            problems += ex.near(nxt.execute, second.aos, "next started (contact 2's AOS)")
            if nxt.result != "pass":
                problems.append(f"next completed {nxt.result!r}")
        if seen.alerts("contact-held-up"):
            problems.append("contact-held-up raised; the cancel guarantee should prevent it")
    assert not problems, "\n".join(problems)


@pytest.mark.destructive
def test_tc63_restart_fails_open_executions(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
) -> None:
    t = ex.add_template(
        ex_templates,
        "tc63r",
        [
            ex.Act("long1", ex_procs["sc20"], "aos", 0, {"sleep_s": 3600}),
            ex.Act("after", ex_procs["sc"], "aos", 5, {"sleep_s": 2}),
        ],
    )
    s = rf.StandIn("tc63r")
    standins.append(s)
    c = ex.soon(s, t, 900)
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS, names.CC_TASK_TOPIC) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([c])
        timeout = simtime.real_s((c.aos - simtime.now()).total_seconds() + 30, 10)
        begin = tap.first(lambda r: r.key == s.scid and r.type == names.TASK_BEGIN, timeout)
        assert begin is not None, "no task.begin for long1"
        exe_id = str(begin.data.get("execution_id"))
        try:
            compose.stop(names.COMMAND_CONTROL)
        finally:
            compose.start(names.COMMAND_CONTROL)
        statuses = web.wait_until_ready([names.COMMAND_CONTROL], timeout=config.RECOVERY_S)
        assert web.all_ready(statuses), f"command-control not ready again: {statuses}"
        finish = tap.first(
            lambda r: r.type == names.TASK_FINISH and r.data.get("execution_id") == exe_id, 30
        )
        assert finish is not None, "no task.finish for long1's execution after the restart"
        if finish.data.get("result") != "fail":
            problems.append(f"task.finish {finish.data.get('result')!r}, expected fail")
        if not ex.contains(finish.data.get("message"), RESTART_MESSAGE):
            problems.append(f"task.finish message {finish.data.get('message')!r}")
        starts = seen.of(names.CONTACT_START, contact_id=c.contact_id)
        assert starts, "no contact.start"
        ce_id = str(starts[0].data.get("contact_execution_id"))
        deadline = time.monotonic() + simtime.real_s(60, 10)
        while time.monotonic() < deadline:
            exes = seen.execute_of(ce_id, "after")
            if exes and seen.completes_of(str(exes[0].data.get("task_id"))):
                break
            time.sleep(0.5)
        run, p = ex.task_run(seen, ce_id, "long1")
        problems += p
        if run is not None and run.result != "fail":
            problems.append(f"long1 completed {run.result!r}, expected fail")
        nxt, p = ex.task_run(seen, ce_id, "after")
        problems += p
        if nxt is not None:
            if ex.at(nxt.execute) < ex.at(finish):
                problems.append("after started before long1's execution finished")
            if nxt.result != "pass":
                problems.append(f"after completed {nxt.result!r}")
        if len(_cc_of(tap, names.TASK_FINISH, exe_id)) != 1:
            problems.append("long1's execution finished more than once")
    assert not problems, "\n".join(problems)
