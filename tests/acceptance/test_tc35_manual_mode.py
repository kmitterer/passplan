"""TC-35 (REQ-038): a selection of spacecraft is switched to manual, then back. From the
next dynamic activity on, none starts by itself, and an operator can start one. Template
activities still run. Lists can still be edited.

**Stand-in:** two spacecraft of the tests' own, A and B, with one template of the tests' own
(support/executive.py; `tmpl`, spacecraft, AOS + 10 s) and one contact each at the same time
(SVB-1 and FBK-1), 400 s, window AOS + 60 s to LOS - 60 s. Lists: A [`a1`, `a2`], B [`b1`]
(spacecraft, 10 s each).

- `PUT /v1/selections/dynamic-list-mode` {scids [A, B], mode manual} → 200 before the
  contacts; `GET /v1/spacecraft` and the UI (`/spacecraft/{scid}`,
  data-dynamic-list-mode) show manual for both;
- `tmpl` runs and passes in both contacts;
- no dynamic `task.execute` for A or B until the operator starts one;
- at AOS + 80 s the operator starts `a1` → 200; it runs and passes; `a2` doesn't follow by
  itself;
- the list can still be edited: adding `a3` to A through passplan-administrator → 201;
- at AOS + 150 s the selection is switched back to automated → 200; then `a2`, `a3` (A)
  and `b1` (B) start by themselves, none before the switch.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from support import admin, kafka, names, prompting, rf, simtime, ui
from support import executive as ex
from support import operator as op

pytestmark = [pytest.mark.tc("TC-35"), pytest.mark.req("REQ-038")]


def _mode_problems(scid: str, mode: str) -> list[str]:
    p: list[str] = []
    got = op.wait_spacecraft(scid, "dynamic_list_mode", mode)
    if got != mode:
        p.append(f"GET /v1/spacecraft {scid}: dynamic_list_mode {got!r}, expected {mode}")
    el = ui.page(ui.spacecraft(scid)).by_id(ui.id_spacecraft(scid))
    p += ui.attrs_problems(el, f"UI {ui.spacecraft(scid)}", {ui.A_DYNAMIC_LIST_MODE: mode})
    return p


def test_tc35_manual_mode_for_a_selection(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    list_cleanup: list[tuple[str, str]],
    selections: op.Selections,
) -> None:
    t = ex.add_template(
        ex_templates, "tc35", [ex.Act("tmpl", ex_procs["sc"], "aos", 10, {"sleep_s": 2})]
    )
    a, b = rf.StandIn("tc35a"), rf.StandIn("tc35b")
    standins += [a, b]
    a1 = ex.add_dynamic(a.scid, ex_procs["sc"], {"sleep_s": 2}, list_cleanup)
    a2 = ex.add_dynamic(a.scid, ex_procs["sc"], {"sleep_s": 2}, list_cleanup)
    b1 = ex.add_dynamic(b.scid, ex_procs["sc"], {"sleep_s": 2}, list_cleanup)
    ex.wait_listed(a.scid, [a1, a2])
    ex.wait_listed(b.scid, [b1])
    ca = ex.soon(a, t, 400, antenna="SVB-1")
    cb = b.contact(ca.aos, ca.los, "FBK-1", t.contact_type)
    problems: list[str] = []
    r = op.set_mode([a.scid, b.scid], "manual")
    selections.manual |= {a.scid, b.scid}
    problems += op.ok_problems(r, "manual for A and B")
    for s in (a, b):
        problems += _mode_problems(s.scid, "manual")
    with kafka.Tap(*ex.TOPICS) as tap:
        sa, sb = ex.Seen(tap, a.scid), ex.Seen(tap, b.scid)
        a.publish([ca])
        b.publish([cb])
        ex.run_until(ca.aos + timedelta(seconds=80))
        early = [
            r.data.get("activity_id")
            for r in (*sa.executes(), *sb.executes())
            if r.data.get("kind") == "dynamic"
        ]
        if early:
            problems.append(f"dynamic {early} started by itself in manual mode")
        asked = simtime.now()
        problems += op.ok_problems(op.start(ca.contact_id, a1), "start a1")
        exes = sa.wait(names.TASK_EXECUTE, 5, activity_id=a1)
        if len(exes) != 1:
            problems.append(f"a1: {len(exes)} task.execute after the operator's start")
        else:
            if ex.at(exes[0]) < asked - timedelta(seconds=ex.TOL_S):
                problems.append("a1 started before the operator asked")
            done = prompting.wait_complete(sa, str(exes[0].data.get("task_id")))
            if done is None or done.data.get("result") != "pass":
                problems.append(f"a1 completed {None if done is None else done.data}")
        resp = admin.add(a.scid, ex_procs["sc"], {"sleep_s": 2}, reason="TC-35: edit in manual")
        if resp.status_code != 201:
            problems.append(f"adding a3 in manual mode: HTTP {resp.status_code}, expected 201")
            a3 = None
        else:
            a3 = str(resp.json()["activity_id"])
            list_cleanup.append((a.scid, a3))
        ex.run_until(ca.aos + timedelta(seconds=150))
        if sa.of(names.TASK_EXECUTE, activity_id=a2):
            problems.append("a2 started by itself in manual mode")
        switched = simtime.now()
        problems += op.ok_problems(op.set_mode([a.scid, b.scid], "automated"), "automated")
        selections.manual -= {a.scid, b.scid}
        ex.run_past(ca, cb)
        for s, c, seen, ids in ((a, ca, sa, [a2, a3]), (b, cb, sb, [b1])):
            ce_id, p = ex.lifecycle_problems(seen, c)
            problems += p
            if not ce_id:
                continue
            tmpl, p = ex.task_run(seen, ce_id, "tmpl")
            problems += p
            if tmpl is not None and tmpl.result != "pass":
                problems.append(f"{s.scid} tmpl completed {tmpl.result!r}")
            for aid in ids:
                if aid is None:
                    continue
                run, p = ex.task_run(seen, ce_id, aid)
                problems += p
                if run is not None and ex.at(run.execute) < switched:
                    problems.append(f"{aid} started before the switch back to automated")
    for s in (a, b):
        problems += _mode_problems(s.scid, "automated")
    assert not problems, "\n".join(problems)
