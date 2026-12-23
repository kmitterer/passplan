"""TC-40 (REQ-063): each kind of operator action is taken once. One
`operator-action.record` each, per spacecraft, with actor, time and reason.

**Stand-in:** two spacecraft of the tests' own, A and B, and a template of the tests' own
(support/executive.py) for a contact of A (300 s, built 150 s ahead, so approvals are
requested at once):

| activity | procedure | earliest start |
|---|---|---|
| `ask` | spacecraft, prompts after step 1 | AOS |
| `late` | spacecraft, runs an hour (declares 10 s) | AOS + 5 s |
| `h1`, `h2` | hazardous, 10 s | AOS + 40 s, AOS + 50 s |

The actions, each with its own `reason`:

| action | request | by | spacecraft |
|---|---|---|---|
| `passplan.pause` | selection pause [A, B] | Ops Lead | A, B (one `selection_id`) |
| `passplan.resume` | selection resume [A, B] | Ops Lead | A, B (one `selection_id`) |
| `dynamic-list-mode.set` | mode manual [A, B] | Operator | A, B (one `selection_id`) |
| `approval.grant` | grant `h1` | Ops Lead | A |
| `approval.deny` | deny `h2` | Ops Lead | A |
| `contact.hold` | hold A's contact (while `ask` prompts) | Operator | A |
| `prompt.respond` | answer `ask` with cancel | Operator | A |
| `activity.start` | start `late` | Operator | A |
| `activity.cancel` | cancel `late` | Operator | A |
| `contact.resume` | resume A's contact | Operator | A |

For each: exactly one record per spacecraft concerned, on `passplan.operator-action.v1`,
key SCID, source passplan-executive, with `action`, `actor` (the `X-Demo-User`), `reason`
as sent and an envelope time within 2 s (simulated) of the request; a selection's records
share one `selection_id`, different for each selection (event-catalog.md §2.5).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta

import httpx
import pytest

from support import executive as ex
from support import kafka, names, prompting, rf, simtime
from support import operator as op

pytestmark = [pytest.mark.tc("TC-40"), pytest.mark.req("REQ-063")]


class Log:
    """The accepted requests: (action, scids, actor, reason, simulated time)."""

    def __init__(self) -> None:
        self.done: list[tuple[str, list[str], str, str, datetime]] = []
        self.problems: list[str] = []

    def act(
        self, action: str, scids: list[str], actor: str, send: Callable[[str], httpx.Response]
    ) -> httpx.Response:
        reason = f"TC-40 {action}"
        at = simtime.now()
        resp = send(reason)
        self.problems += op.ok_problems(resp, action)
        self.done.append((action, scids, actor, reason, at))
        return resp


def test_tc40_every_operator_action_is_recorded_per_spacecraft(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    selections: op.Selections,
) -> None:
    t = ex.add_template(
        ex_templates,
        "tc40",
        [
            ex.Act("ask", ex_procs["prompt"], "aos", 0, {"sleep_s": 1}),
            ex.Act("late", ex_procs["sc"], "aos", 5, {"sleep_s": 3600}),
            ex.Act("h1", ex_procs["haz"], "aos", 40, {"sleep_s": 2}),
            ex.Act("h2", ex_procs["haz"], "aos", 50, {"sleep_s": 2}),
        ],
    )
    a, b = rf.StandIn("tc40a"), rf.StandIn("tc40b")
    standins += [a, b]
    both = [a.scid, b.scid]
    lead, oper = op.USER_OPS_LEAD, op.USER_OPERATOR
    log = Log()
    c = ex.soon(a, t, 300)
    with kafka.Tap(*ex.TOPICS, names.OPERATOR_ACTION_TOPIC) as tap:
        seen = ex.Seen(tap, a.scid)
        log.act(op.A_PAUSE, both, lead, lambda r: op.pause(both, reason=r))
        selections.paused |= set(both)
        log.act(op.A_UNPAUSE, both, lead, lambda r: op.unpause(both, reason=r))
        selections.paused -= set(both)
        log.act(op.A_MODE, both, oper, lambda r: op.set_mode(both, "manual", reason=r))
        selections.manual |= set(both)

        a.publish([c])
        reqs = seen.wait(names.APPROVAL_REQUEST, 10, count=2)
        ids = {r.data.get("activity_id"): str(r.data.get("approval_id")) for r in reqs}
        assert {"h1", "h2"} <= set(ids), f"approval.requests for {sorted(ids)}"
        log.act(op.A_GRANT, [a.scid], lead, lambda r: op.grant(ids["h1"], reason=r))
        log.act(op.A_DENY, [a.scid], lead, lambda r: op.deny(ids["h2"], reason=r))

        lead_s = (c.aos - simtime.now()).total_seconds()
        notice = op.wait_prompt(seen, "ask", simtime.real_s(lead_s, 10))
        assert notice is not None, "ask didn't prompt"
        log.act(op.A_HOLD, [a.scid], oper, lambda r: op.hold(c.contact_id, reason=r))
        prompt_id = str(notice.data.get("prompt_id"))
        log.act(op.A_RESPOND, [a.scid], oper, lambda r: op.respond(prompt_id, "cancel", reason=r))
        prompting.wait_complete(seen, str(notice.data.get("task_id")))
        ex.run_until(c.aos + timedelta(seconds=8))
        log.act(op.A_START, [a.scid], oper, lambda r: op.start(c.contact_id, "late", reason=r))
        seen.wait(names.TASK_EXECUTE, 5, activity_id="late")
        log.act(op.A_CANCEL, [a.scid], oper, lambda r: op.cancel(c.contact_id, "late", reason=r))
        log.act(op.A_RESUME, [a.scid], oper, lambda r: op.resume(c.contact_id, reason=r))
        problems = list(log.problems)

        selection_ids: dict[str, set[str]] = {}
        for action, scids, actor, reason, at in log.done:
            for scid in scids:
                recs = op.wait_records(tap, scid, action)
                if len(recs) != 1:
                    problems.append(f"{action} for {scid}: {len(recs)} records, expected one")
                    continue
                problems += op.record_problems(recs[0], scid, action, actor, reason, at)
                if len(scids) > 1:
                    sel = recs[0].data.get(op.SELECTION_FIELD)
                    if not isinstance(sel, str) or not sel:
                        problems.append(f"{action} for {scid}: no {op.SELECTION_FIELD}")
                    else:
                        selection_ids.setdefault(action, set()).add(sel)
        for action, sels in selection_ids.items():
            if len(sels) != 1:
                problems.append(f"{action}: the records name {len(sels)} selection IDs")
        flat = [next(iter(v)) for v in selection_ids.values() if len(v) == 1]
        if len(set(flat)) != len(flat):
            problems.append("two selections share a selection_id")
        unexpected = {
            r.data.get("action")
            for r in op.records(tap)
            if r.key in both and r.data.get("action") not in op.ACTIONS
        }
        if unexpected:
            problems.append(f"records with unknown actions {sorted(map(str, unexpected))}")
    assert not problems, "\n".join(problems)
