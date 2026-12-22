"""TC-33 (REQ-043): an operator holds a contact during a task, then resumes it. The running
task finishes; nothing else starts while held; after resume, late activities start if they
still fit.

**Stand-in:** a spacecraft and template of the tests' own (support/executive.py), contact
300 s (bound LOS for these spacecraft activities):

| activity | procedure | earliest start |
|---|---|---|
| `run` | spacecraft, declares 20 s, runs 20 s | AOS |
| `late` | spacecraft, 10 s | AOS + 10 s |
| `big` | spacecraft, declares 120 s (five steps 2 s apart) | AOS + 20 s |

At AOS + 5 s (while `run` runs) the operator holds the contact; at AOS + 200 s resumes it.

- hold → 200; one `passplan.contact.hold` (scid, contact_execution_id, contact_id, actor);
  `GET /v1/contacts/{id}` shows `held` true and the UI's contact panel data-held="true";
- `run` carries on and completes pass;
- no `task.execute` between `run`'s completion and the resume (`late` and `big` are due);
- resume → 200; one `passplan.contact.resume`; held false again;
- `late` starts at the resume (within 2 s simulated, BD-17) and passes; `big` no longer fits
  (100 s left < 120 s + 5 s), so it never starts and isn't graded pass.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from support import executive as ex
from support import kafka, names, rf, simtime, ui
from support import operator as op

pytestmark = [pytest.mark.tc("TC-33"), pytest.mark.req("REQ-043")]


def _held_problems(contact_id: str, held: bool, when: str) -> list[str]:
    p: list[str] = []
    body = ex.contact(contact_id) or {}
    if body.get(op.HELD_FIELD) is not held:
        p.append(f"{when}: GET /v1/contacts/{contact_id} held {body.get(op.HELD_FIELD)!r}")
    panel = ui.page(ui.ACTIVE).by_id(ui.id_contact(contact_id))
    p += ui.attrs_problems(
        panel, f"{when}: UI contact panel", {ui.A_HELD: ui.TRUE if held else ui.FALSE}
    )
    return p


def _notice_problems(seen: ex.Seen, type_: str, c: rf.Contact, ce_id: str | None) -> list[str]:
    recs = seen.of(type_, contact_id=c.contact_id)
    if len(recs) != 1:
        return [f"{len(recs)} {type_}, expected one"]
    r = recs[0]
    p = kafka.envelope_problems(r, type_=type_, source=ex.APP, key=c.scid, subject=c.scid)
    if r.topic != names.CONTACT_TOPIC:
        p.append(f"{type_} on {r.topic}")
    if ce_id and r.data.get("contact_execution_id") != ce_id:
        p.append(f"{type_} names contact execution {r.data.get('contact_execution_id')!r}")
    if r.data.get("actor") != op.USER_OPERATOR:
        p.append(f"{type_} actor {r.data.get('actor')!r}, expected {op.USER_OPERATOR!r}")
    return p


def test_tc33_hold_lets_the_task_finish_and_resume_starts_late_activities(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
) -> None:
    t = ex.add_template(
        ex_templates,
        "tc33",
        [
            ex.Act("run", ex_procs["sc20"], "aos", 0, {"sleep_s": 20}),
            ex.Act("late", ex_procs["sc"], "aos", 10, {"sleep_s": 2}),
            ex.Act("big", ex_procs["steps"], "aos", 20, {"sleep_s": 2}),
        ],
    )
    s = rf.StandIn("tc33")
    standins.append(s)
    c = ex.soon(s, t, 300)
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([c])
        ex.run_until(c.aos + timedelta(seconds=5))
        problems += op.ok_problems(op.hold(c.contact_id), "hold")
        ex.run_until(simtime.now() + timedelta(seconds=5))
        problems += _held_problems(c.contact_id, True, "held")
        ex.run_until(c.aos + timedelta(seconds=200))
        resumed = simtime.now()
        problems += op.ok_problems(op.resume(c.contact_id), "resume")
        ex.run_until(simtime.now() + timedelta(seconds=5))
        problems += _held_problems(c.contact_id, False, "resumed")
        ex.run_past(c)
        ce_id, p = ex.lifecycle_problems(seen, c)
        problems += p
        assert ce_id, "\n".join(problems)
        problems += _notice_problems(seen, names.CONTACT_HOLD, c, ce_id)
        problems += _notice_problems(seen, names.CONTACT_RESUME, c, ce_id)
        run, p = ex.task_run(seen, ce_id, "run")
        problems += p
        if run is not None:
            if run.result != "pass":
                problems.append(f"run completed {run.result!r} ({run.reason!r})")
            if run.cancels:
                problems.append("run was cancelled by the hold")
            if run.complete is not None:
                held_starts = [
                    r.data.get("activity_id")
                    for r in seen.executes(ce_id)
                    if ex.at(run.complete) <= ex.at(r) < resumed
                ]
                if held_starts:
                    problems.append(f"{held_starts} started while held")
        late, p = ex.task_run(seen, ce_id, "late")
        problems += p
        if late is not None:
            problems += ex.near(late.execute, resumed, "late started at the resume")
            if late.result != "pass":
                problems.append(f"late completed {late.result!r}")
        if seen.execute_of(ce_id, "big"):
            problems.append("big started though it no longer fit")
        done = seen.of(names.CONTACT_COMPLETE, contact_id=c.contact_id)
        if done and ex.outcomes(done[0]).get("big", {}).get("result") == "pass":
            problems.append("big graded pass")
    assert not problems, "\n".join(problems)
