"""Issue #35 (BD-104, D-37): the command-control paths of `TaskExecutionStates`, seen from
passplan-executive. command-control's side of every path (ended early, too many steps,
script error, a prompt with and without `failed_step`, a cancel for an unknown execution,
a restart) is already covered by test_spec_command_control_tasks.py, which matches design.md
§6.3 "How an execution ends" as changed for increment 8; nothing there changes.

What this adds: a contact whose template runs the three new failure endings (no
`failed_step`, so no prompt) and then a ground activity:

| activity | procedure (support/executive.py) | command-control message |
|---|---|---|
| `early` | `ENDS_EARLY`: one step of `STEPS = 2`, then returns | `ended after step 1 of 2` |
| `over` | `OVERRUNS`: two steps, `STEPS = 1` | `more steps than STEPS` |
| `boom` | `RAISES`: one step, then raises `ZzTestExecBoom` | `script error: ZzTestExecBoom` |
| `after` | ground, 10 s | (passes) |

- each of the three: one `task.execute`, command-control's `task.finish` `fail` with no
  `failed_step` and that message, no `task.prompt`, then `task.complete` `fail` whose
  `reason` contains the message [assumed: the reason carries the message, as for the other
  failures]; no second execution;
- `after` runs and passes (a failed task doesn't stop the contact);
- `contact.complete` `fail`, with the three `fail` and `after` `pass`.

**Stand-in:** a spacecraft and template of the tests' own.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from support import executive as ex
from support import kafka, names, rf

pytestmark = [pytest.mark.spec("design §6.3"), pytest.mark.req("REQ-031", "REQ-047")]

MESSAGES = {
    "early": "ended after step 1 of 2",
    "over": "more steps than STEPS",
    "boom": "script error: ZzTestExecBoom",
}


def test_spec_failures_without_failed_step_complete_the_task_as_fail(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
) -> None:
    t = ex.add_template(
        ex_templates,
        "endings",
        [
            ex.Act("early", ex_procs["early"], "aos", 10),
            ex.Act("over", ex_procs["over"], "aos", 40),
            ex.Act("boom", ex_procs["boom"], "aos", 70),
            ex.Act("after", ex_procs["gnd"], "aos", 100),
        ],
    )
    s = rf.StandIn("endings")
    standins.append(s)
    c = ex.soon(s, t, 300)
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS, names.CC_TASK_TOPIC) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([c])
        ex.run_until(c.aos + timedelta(seconds=150))
        ex.run_past(c)
        ce_id, p = ex.lifecycle_problems(seen, c)
        problems += p
        if ce_id is None:
            raise AssertionError("\n".join(problems))
        for act, message in MESSAGES.items():
            run, p = ex.task_run(seen, ce_id, act)
            problems += p
            exes = seen.execute_of(ce_id, act)
            if len(exes) != 1:
                problems.append(f"{act}: {len(exes)} task.execute, expected one")
            if run is None:
                continue
            exe_id = str(run.execute.data.get("execution_id"))
            fins = seen.of(names.TASK_FINISH, execution_id=exe_id)
            if len(fins) != 1:
                problems.append(f"{act}: {len(fins)} task.finish, expected one")
            else:
                f = fins[0].data
                if f.get("result") != "fail" or "failed_step" in f:
                    problems.append(f"{act}: task.finish {f}, expected fail with no failed_step")
                if f.get("message") != message:
                    problems.append(f"{act}: message {f.get('message')!r}, expected {message!r}")
            if seen.of(names.TASK_PROMPT, execution_id=exe_id):
                problems.append(f"{act}: prompted, though no step failed")
            done = run.complete
            if done is None:
                problems.append(f"{act}: no task.complete")
            else:
                d = done.data
                if d.get("result") != "fail":
                    problems.append(f"{act}: task.complete {d.get('result')!r}, expected fail")
                if message not in str(d.get("reason")):
                    problems.append(f"{act}: reason {d.get('reason')!r} lacks {message!r}")
        problems += ex.grade_problems(
            seen, c, "fail", {"early": "fail", "over": "fail", "boom": "fail", "after": "pass"}
        )
    assert not problems, "\n".join(problems)
