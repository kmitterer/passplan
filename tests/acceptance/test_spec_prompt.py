"""Supporting check of prompt publication (design.md §4.8; event-catalog.md §2.2, §2.3; model
TaskStates; REQ-031, REQ-053). Not a test case: TC-26 to TC-29 test prompts and their
responses in increment 6.

From increment 5, a `command-control.task.prompt` of the task's current execution is
published by passplan-executive as one `passplan.task.prompt` (scid, task_id, execution_id,
prompt_id, failed_step only if a step failed, text). Responses come in increment 6, so the
task waits for its bound (design.md §4.8). The model's `running.prompting` has no watchdog,
so a prompting task never stalls (TC-29 says the same).

**Stand-in:** a spacecraft and template of the tests' own (support/executive.py). Contact
400 s, window AOS + 60 s to LOS - 60 s:

| activity | kind | procedure | prompt | bound |
|---|---|---|---|---|
| `d1` | dynamic | step 1 fails, then prompts | `failed_step` 1 | window end |
| `ask` | template, LOS - 50 s | step 1, then prompts | no `failed_step` | LOS |
| `after` | template, LOS | ground, 10 s | none | `contact.stop` |

For each prompting task: one `passplan.task.prompt` matching command-control's prompt
(same IDs and text), within 2 s (simulated) of it, on `passplan.task.v1`; no `task.stall`
while it waits (280 s for `d1`); one `task.cancel` at its bound and `task.complete`
cancelled ("bound reached"), not before. `after` runs and passes.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from support import executive as ex
from support import kafka, names, rf

pytestmark = [pytest.mark.spec("design §4.8"), pytest.mark.req("REQ-031", "REQ-053")]

TOPICS = (*ex.TOPICS, names.CC_TASK_TOPIC)
NOTICE_FIELDS = ("scid", "task_id", "execution_id", "prompt_id", "text")


def _prompt_problems(
    seen: ex.Seen, run: ex.TaskRun, bound, text: str, failed_step: int | None, what: str
) -> list[str]:
    exe_id = str(run.execute.data.get("execution_id"))
    cc = seen.of(names.TASK_PROMPT, execution_id=exe_id)
    notices = seen.of(names.TASK_PROMPT_NOTICE, execution_id=exe_id)
    if len(cc) != 1:
        return [f"{what}: {len(cc)} command-control task.prompt, expected one"]
    if len(notices) != 1:
        return [f"{what}: {len(notices)} passplan.task.prompt, expected one"]
    n, src = notices[0], cc[0]
    p = kafka.envelope_problems(
        n, type_=names.TASK_PROMPT_NOTICE, source=ex.APP, key=seen.scid, subject=seen.scid
    )
    if n.topic != names.TASK_TOPIC:
        p.append(f"{what}: passplan.task.prompt on {n.topic}")
    for k in NOTICE_FIELDS:
        if n.data.get(k) != src.data.get(k):
            p.append(f"{what}: {k} {n.data.get(k)!r}, command-control said {src.data.get(k)!r}")
    if n.data.get("task_id") != run.execute.data.get("task_id"):
        p.append(f"{what}: task_id isn't the task's")
    if text not in str(n.data.get("text")):
        p.append(f"{what}: text {n.data.get('text')!r}")
    if n.data.get("failed_step") != failed_step:
        p.append(f"{what}: failed_step {n.data.get('failed_step')!r}, expected {failed_step!r}")
    p += ex.near(n, ex.at(src), f"{what}: passplan.task.prompt")
    stalls = seen.of(names.TASK_STALL, execution_id=exe_id)
    if stalls:
        p.append(f"{what}: {len(stalls)} task.stall while prompting, expected none")
    if len(run.cancels) != 1:
        p.append(f"{what}: {len(run.cancels)} task.cancel, expected one at its bound")
    else:
        p += ex.near(run.cancels[0], bound, f"{what}: task.cancel (bound)")
    if run.result != "cancelled" or not ex.contains(run.reason, "bound reached"):
        p.append(f"{what}: completed {run.result!r} ({run.reason!r}), expected cancelled")
    if run.complete is not None and ex.at(run.complete) < bound - timedelta(seconds=ex.TOL_S):
        p.append(f"{what}: completed before its bound")
    return p


def test_prompts_are_published_and_the_task_waits_for_its_bound(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    list_cleanup: list[tuple[str, str]],
) -> None:
    t = ex.add_template(
        ex_templates,
        "prompt",
        [
            ex.Act("ask", ex_procs["prompt"], "los", -50),
            ex.Act("after", ex_procs["gnd"], "los", 0),
        ],
    )
    s = rf.StandIn("prompt")
    standins.append(s)
    d1 = ex.add_dynamic(s.scid, ex_procs["fprompt"], {}, list_cleanup)
    ex.wait_listed(s.scid, [d1])
    c = ex.soon(s, t, 400)
    with kafka.Tap(*TOPICS) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([c])
        ex.run_past(c)
        ce_id, problems = ex.lifecycle_problems(seen, c)
        assert ce_id, "\n".join(problems)
        _, window_end = t.window_of(c)
        cases = (
            (d1, window_end, ex.FAILED_PROMPT_TEXT, 1),
            ("ask", c.los, ex.PROMPT_TEXT, None),
        )
        for act, bound, text, failed_step in cases:
            run, p = ex.task_run(seen, ce_id, act)
            problems += p
            if run is not None:
                problems += _prompt_problems(seen, run, bound, text, failed_step, act)
        after, p = ex.task_run(seen, ce_id, "after")
        problems += p
        if after is not None and after.result != "pass":
            problems.append(f"after: completed {after.result!r}, expected pass")
        problems += ex.concurrent(seen, {ce_id})
    assert not problems, "\n".join(problems)
