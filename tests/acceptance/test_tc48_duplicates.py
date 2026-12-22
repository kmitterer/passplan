"""TC-48 (REQ-030, REQ-037): every event is delivered twice. Same results as once; no task
runs twice.

**Stand-in:** two spacecraft of the tests' own (support/rf.py), the same template of the
tests' own (support/executive.py) and the same contact times: `gep-check` at AOS - 30 s,
`sc1` at AOS + 30 s, `archive-telemetry` at LOS, and two dynamic activities each, added
through passplan-administrator's API. For the "twice" spacecraft, `kafka.Echo` delivers
every event about it a second time, at once, with the same topic, key, bytes and CloudEvent
`id` (at-least-once delivery): its schedule, its dynamic list, command-control's task events
and spacecraft state, ground's contact status, passplan-executive's own task and activity
events (which command-control, passplan-administrator and Mission Planning consume), and
the template's `template.update`. The other spacecraft is the control.

Events are counted once per (topic, id), so the echoed copies aren't counted as
passplan-executive publishing twice; a second event it publishes has its own id.

- Same results: the same `contact.start`, `contact.stop` and `contact.complete` (grade and
  every activity's result) as the control, at the same times; every task passes.
- No task runs twice: one `task.execute` per activity; command-control publishes one
  `task.begin` per execution (REQ-030: the execution ID is its idempotency key); one
  `activity.complete` per dynamic activity (REQ-037), and both leave the list.
"""

from __future__ import annotations

import time
from datetime import timedelta

import pytest

from support import executive as ex
from support import kafka, names, rf, simtime

pytestmark = [pytest.mark.tc("TC-48"), pytest.mark.req("REQ-030", "REQ-037")]

ECHOED = (
    names.SCHEDULE_TOPIC,
    names.DYNAMIC_LIST_TOPIC,
    names.CC_TASK_TOPIC,
    names.STATE_TOPIC,
    names.CONTACT_STATUS_TOPIC,
    names.TASK_TOPIC,
    names.ACTIVITY_TOPIC,
    names.TEMPLATE_TOPIC,
)
LIST_SETTLE_REAL_S = 5.0


def _results(seen: ex.Seen, c: rf.Contact) -> dict[str, object]:
    done = seen.of(names.CONTACT_COMPLETE, contact_id=c.contact_id)
    if len(done) != 1:
        return {"contact.complete": len(done)}
    return {
        "result": done[0].data.get("result"),
        "activities": {k: v.get("result") for k, v in ex.outcomes(done[0]).items()},
    }


def test_tc48_events_delivered_twice_give_the_same_results(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    list_cleanup: list[tuple[str, str]],
    report: list[str],
) -> None:
    control = rf.StandIn("tc48-once")
    dup = rf.StandIn("tc48-twice")
    standins += [control, dup]
    type_holder: list[str] = []

    def twice(r: kafka.Record) -> bool:
        return r.key == dup.scid or (bool(type_holder) and r.key == type_holder[0])

    with kafka.Echo(*ECHOED, pred=twice) as echo:
        t = ex.Template(
            ex.new_type("tc48"),
            [
                ex.Act("gep-check", "gep-check", "aos", -30),
                ex.Act("sc1", ex_procs["sc"], "aos", 30),
                ex.Act("archive-telemetry", "archive-telemetry", "los", 0),
            ],
        )
        type_holder.append(t.contact_type)
        ex_templates.append(t.contact_type)
        ex.publish_template(t)
        dyn: dict[str, list[str]] = {}
        for s in (control, dup):
            dyn[s.scid] = [ex.add_dynamic(s.scid, ex_procs["sc"], {}, list_cleanup) for _ in "ab"]
            ex.wait_listed(s.scid, dyn[s.scid])
        aos = simtime.now() + timedelta(seconds=ex.LEAD_S)
        cs = {
            s.scid: s.contact(aos, aos + timedelta(seconds=300), contact_type=t.contact_type)
            for s in (control, dup)
        }
        with kafka.Tap(*ex.TOPICS, names.CC_TASK_TOPIC) as tap:
            for s in (control, dup):
                s.publish([cs[s.scid]])
            ex.run_past(*cs.values())
            report.append(f"TC-48: {echo.echoed} events delivered twice")
            problems: list[str] = []
            if echo.echoed == 0:
                problems.append("nothing was delivered twice")
            res = {}
            for s in (control, dup):
                c = cs[s.scid]
                seen = ex.Seen(tap, s.scid, unique=True)
                who = "control" if s is control else "twice"
                ce_id, p = ex.lifecycle_problems(seen, c)
                problems += [f"{who}: {x}" for x in p]
                res[who] = _results(seen, c)
                if ce_id is None:
                    continue
                for act in [a.activity_id for a in t.acts] + dyn[s.scid]:
                    run, p = ex.task_run(seen, ce_id, act)
                    problems += [f"{who}: {x}" for x in p]
                    if run is None:
                        continue
                    if run.result != "pass":
                        problems.append(f"{who}: {act} {run.result} ({run.reason})")
                    exe_id = run.execute.data.get("execution_id")
                    begins = ex.first_copies(
                        tap.records(
                            lambda r, exe_id=exe_id: (
                                r.type == names.TASK_BEGIN and r.data.get("execution_id") == exe_id
                            )
                        )
                    )
                    if len(begins) != 1:
                        problems.append(f"{who}: {act}: {len(begins)} task.begin, expected one")
                for d in dyn[s.scid]:
                    n = len(seen.of(names.ACTIVITY_COMPLETE, activity_id=d))
                    if n != 1:
                        problems.append(f"{who}: {d}: {n} activity.complete, expected one")
                problems += [f"{who}: {x}" for x in ex.concurrent(seen, {ce_id})]
            want = {"result": "pass", "activities": {a.activity_id: "pass" for a in t.acts}}
            for who, got in res.items():
                if got != want:
                    problems.append(f"{who}: {got}, expected {want}")
    for s in (control, dup):
        deadline = time.monotonic() + LIST_SETTLE_REAL_S
        while set(dyn[s.scid]) & set(ex.listed(s.scid)) and time.monotonic() < deadline:
            time.sleep(0.2)
        left = set(dyn[s.scid]) & set(ex.listed(s.scid))
        if left:
            problems.append(f"{s.scid}: still listed after passing: {sorted(left)}")
    assert not problems, "\n".join(problems)
