"""TC-29 (REQ-031, REQ-039, REQ-042): a prompt is never answered. No stall. The task is
cancelled at its bound.

**Stand-in:** a spacecraft and template of the tests' own (support/executive.py): `ask`
(spacecraft; step 1, then the script prompts) at AOS, in a 300 s contact; its bound is LOS.
Nobody answers.

- one `passplan.task.prompt`; no `task.stall` for the task while it prompts (about 300 s,
  ten times the watchdog's 30 s; the model's `prompting` has no watchdog);
- one `task.cancel` at LOS (within 2 s simulated) and `task.complete` cancelled,
  "bound reached", not before LOS.
"""

from __future__ import annotations

import pytest

from support import executive as ex
from support import kafka, names, rf

pytestmark = [pytest.mark.tc("TC-29"), pytest.mark.req("REQ-031", "REQ-039", "REQ-042")]


def test_tc29_unanswered_prompt_never_stalls_and_is_cancelled_at_its_bound(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
) -> None:
    t = ex.add_template(
        ex_templates, "tc29", [ex.Act("ask", ex_procs["prompt"], "aos", 0, {"sleep_s": 1})]
    )
    s = rf.StandIn("tc29")
    standins.append(s)
    c = ex.soon(s, t, 300)
    with kafka.Tap(*ex.TOPICS, names.CC_TASK_TOPIC) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([c])
        ex.run_past(c)
        ce_id, problems = ex.lifecycle_problems(seen, c)
        assert ce_id, "\n".join(problems)
        run, p = ex.task_run(seen, ce_id, "ask")
        problems += p
        if run is not None:
            task_id = run.execute.data.get("task_id")
            if len(seen.of(names.TASK_PROMPT_NOTICE, task_id=task_id)) != 1:
                problems.append("not one passplan.task.prompt")
            stalls = seen.of(names.TASK_STALL, task_id=task_id)
            if stalls:
                problems.append(
                    f"{len(stalls)} task.stall while prompting "
                    f"(waiting_for {[r.data.get('waiting_for') for r in stalls]})"
                )
            if len(run.cancels) != 1:
                problems.append(f"{len(run.cancels)} task.cancel, expected one")
            else:
                problems += ex.near(run.cancels[0], c.los, "task.cancel at LOS")
            if run.result != "cancelled" or not ex.contains(run.reason, "bound reached"):
                problems.append(f"completed {run.result!r} ({run.reason!r})")
            if run.complete is not None and ex.at(run.complete) < c.los:
                problems.append("completed before LOS")
    assert not problems, "\n".join(problems)
