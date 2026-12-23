"""TC-47 (REQ-062, REQ-705): Redis is emptied while passplan-executive and passplan-ui are
stopped. Both rebuild; no contact, task, hold, prompt or list is lost.

"Emptied" (test-cases.md): every key of passplan-executive and passplan-ui is deleted, by
each application's own Redis user, while both are stopped; the emulators keep theirs
(redis-keys.md §6: losing sim-clock's anchor or the vehicles means restarting the
scenario). The keys are listed by the read-only `inspector` user, as in TC-59.

**Stand-in:** five spacecraft and templates of the tests' own (support/executive.py), at
10x: A with a task running (a step every 10 s), B held during its running task, C with an
open prompt (contacts of 900 s), and E with a contact an hour ahead and an activity on its
dynamic list (added through passplan-administrator, as an operator).

Before the stop and once both are ready again:
- passplan-executive's `GET /v1/contacts/{id}` of A, B and C: same state, contact execution,
  hold, activities and tasks; its forecast for E still has the listed activity in E's
  contact;
- passplan-ui's active contacts page has A, B (held) and C with its prompt; its page of E
  lists the activity (design.md §7.1, support/ui.py);
- no task was started again (one `task.execute` each) and the prompt can still be answered.
- Redis has no key of either application while they are stopped; once they run, they have
  rebuilt keys (contacts:active of each).

About 2 minutes real.
"""

from __future__ import annotations

import time
from datetime import timedelta

import pytest

from support import compose, config, forecast, hardening, kafka, names, rf, simtime, ui
from support import executive as ex
from support import http as web
from support import operator as op

pytestmark = [
    pytest.mark.tc("TC-47"),
    pytest.mark.req("REQ-062", "REQ-705"),
    pytest.mark.destructive,
]

STOPPED = (names.EXECUTIVE, "passplan-ui")
LENGTH_S = 900
REBUILD_REAL_S = 15.0  # a bound on waiting for the UI to show a rebuilt state, not a tolerance


def _ui_problems(a: rf.Contact, b: rf.Contact, c: rf.Contact, prompt_id: str, e_scid: str,
                 listed: str, when: str) -> list[str]:  # fmt: skip
    p: list[str] = []
    page = ui.page(ui.ACTIVE)
    for x in (a, b, c):
        if page.by_id(ui.id_contact(x.contact_id)) is None:
            p.append(f"{when}: UI active page has no panel for {x.contact_id}")
    p += ui.attrs_problems(
        page.by_id(ui.id_contact(b.contact_id)), f"{when}: UI panel of B", {ui.A_HELD: ui.TRUE}
    )
    if page.by_id(ui.id_prompt(prompt_id)) is None:
        p.append(f"{when}: UI active page doesn't show C's prompt")
    if ui.page(ui.spacecraft(e_scid)).by_id(ui.id_list_activity(listed)) is None:
        p.append(f"{when}: UI page of E doesn't list its dynamic activity")
    return p


def _forecast_has(scid: str, contact_id: str, activity_id: str) -> bool:
    resp = forecast.get(scid)
    if resp.status_code != 200:
        return False
    return forecast.activity(forecast.contact(resp.json(), contact_id), activity_id) is not None


UiArgs = tuple[rf.Contact, rf.Contact, rf.Contact, str, str, str]


def _ui_until_ok(args: UiArgs, when: str) -> list[str]:
    deadline = time.monotonic() + REBUILD_REAL_S
    while True:
        p = _ui_problems(*args, when)
        if not p or time.monotonic() > deadline:
            return p
        time.sleep(0.5)


def test_tc47_redis_emptied_while_executive_and_ui_are_stopped(
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    list_cleanup: list[tuple[str, str]],
    report: list[str],
) -> None:
    t_run = ex.add_template(
        ex_templates, "tc47r", [ex.Act("run", ex_procs["tick"], "aos", 0, {"sleep_s": 10})]
    )
    t_ask = ex.add_template(ex_templates, "tc47p", [ex.Act("ask", ex_procs["prompt"], "aos", 0)])
    sa, sb, sc, se = (rf.StandIn(f"tc47{x}") for x in "abce")
    standins.extend([sa, sb, sc, se])
    a = ex.soon(sa, t_run, LENGTH_S, antenna="SVB-3")
    b = ex.soon(sb, t_run, LENGTH_S, antenna="FBK-3")
    c = ex.soon(sc, t_ask, LENGTH_S, antenna="SVB-2")
    e = ex.soon(se, t_run, 600, lead_s=3600, antenna="FBK-2")
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS) as tap:
        seen = {x.scid: ex.Seen(tap, x.scid) for x in (a, b, c)}
        for s, x in ((sa, a), (sb, b), (sc, c), (se, e)):
            s.publish([x])
        listed = ex.add_dynamic(se.scid, ex_procs["sc"], {"sleep_s": 2}, list_cleanup)
        ex.wait_listed(se.scid, [listed])
        ex.run_until(a.aos + timedelta(seconds=20))
        problems += op.ok_problems(op.hold(b.contact_id), "hold of B")
        notice = op.wait_prompt(seen[c.scid], "ask", simtime.real_s(30))
        assert notice is not None, "C: no passplan.task.prompt for ask"
        prompt_id = str(notice.data.get("prompt_id"))
        time.sleep(ex.SETTLE_REAL_S)
        before = {x.contact_id: hardening.contact_state(x.contact_id) for x in (a, b, c)}
        ui_args: UiArgs = (a, b, c, prompt_id, se.scid, listed)
        problems += _ui_until_ok(ui_args, "before")
        if not _forecast_has(se.scid, e.contact_id, listed):
            problems.append("before: E's forecast doesn't have the listed activity")
        assert not problems, "the set-up isn't as intended:\n" + "\n".join(problems)

        with hardening.running_again(*STOPPED):
            for app in STOPPED:
                compose.stop(app)
            # Names only (one SCAN each): the clock runs on at 10x meanwhile, and listing
            # each key's type and PTTL takes minutes on a stack with thousands of keys.
            for app in STOPPED:
                mine = hardening.key_names(f"{app}:")
                report.append(f"TC-47 deleting {len(mine)} keys of {app}")
                hardening.as_app(app, keys=mine)
            left = [k for app in STOPPED for k in hardening.key_names(f"{app}:")]
            assert not left, f"{len(left)} keys of the stopped applications are still there"
            for app in STOPPED:
                compose.start(app)
            statuses = web.wait_until_ready(config.APPS, timeout=config.RECOVERY_S)
            assert web.all_ready(statuses), f"not ready again: {statuses}"
        time.sleep(ex.SETTLE_REAL_S)

        for x in (a, b, c):
            after = hardening.contact_state(x.contact_id)
            problems += hardening.state_differences(before[x.contact_id], after, x.contact_id)
        if not _forecast_has(se.scid, e.contact_id, listed):
            problems.append("after: E's forecast lost the listed activity")
        problems += _ui_until_ok(ui_args, "after")
        rebuilt = {k for app in STOPPED for k in hardening.key_names(f"{app}:")}
        for app in STOPPED:
            if f"{app}:contacts:active" not in rebuilt:
                problems.append(f"after: {app} has not rebuilt {app}:contacts:active")
        problems += op.ok_problems(op.respond(prompt_id, "cancel"), "answer to C's open prompt")
        time.sleep(ex.SETTLE_REAL_S)
        for x, activity_id in ((a, "run"), (b, "run"), (c, "ask")):
            exes = [r for r in seen[x.scid].executes() if r.data.get("activity_id") == activity_id]
            if len(exes) != 1:
                problems.append(f"{x.contact_id}: {len(exes)} task.execute for {activity_id}")
    op.resume(b.contact_id)
    assert not problems, "\n".join(problems)
