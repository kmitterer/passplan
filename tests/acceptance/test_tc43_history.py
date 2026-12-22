"""TC-43 (REQ-052, corrected 2026-12-22, v1-build-log.md): contacts that completed earlier in
the run, after they have left the active view, are in the history, newest first, with grade,
results and reasons. The 7-day retention is the builder's unit test of the purge rule.

1. `test_tc43_completed_contacts_are_in_history_with_grade_results_and_reasons`
   (**stand-in:** a spacecraft and template of the tests' own, support/executive.py). Two
   contacts of 240 s, 300 s apart, each with template activities

   | activity | procedure | earliest start | outcome |
   |---|---|---|---|
   | `ok` | ground, 10 s | AOS - 30 s | pass |
   | `bad` | step 1 fails ("condition not met within 1 s") | AOS + 10 s | fail, failed step 1 |
   | `never` | 600 s expected | AOS + 30 s | doesn't fit: cancelled, no task |
   | `late` | runs an hour | LOS - 30 s | cancelled at LOS ("bound reached") |

   Once both are complete they have left the active view (passplan-executive's
   `view=active` and passplan-ui's `/`). passplan-executive's
   `GET /v1/contacts?view=history&scid=` lists both, newest first, complete, with their
   grade. passplan-ui's `/history?scid=` lists both, newest first, with the grade; opening
   each (`/history/{contact_id}`) shows the grade, every task with the result and reason of
   its `task.complete` (and the failed step), and every template activity with the result
   and reason of `contact.complete`, including `never`, which had no task.
2. `test_tc43_scenario_contacts_completed_earlier_are_in_history`: the scenario's contacts
   that passplan-executive has completed so far in the run (if any; the number and the
   oldest are reported): none is in the active view; the history is newest first by LOS;
   each has a grade; the oldest is listed by passplan-ui's `/history?scid=` and opened with
   its grade and the results and reasons of its template activities.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from support import executive as ex
from support import kafka, names, planning, rf, simtime, ui

pytestmark = [pytest.mark.tc("TC-43"), pytest.mark.req("REQ-052")]

LENGTH_S = 240.0
GAP_S = 300.0


def _history_ids(doc: ui.El, contacts: list[rf.Contact]) -> list[str]:
    return ui.order_of(doc, [ui.id_history(c.contact_id) for c in contacts])


def _opened_problems(c: rf.Contact, seen: ex.Seen) -> list[str]:
    where = f"/history/{c.contact_id}"
    done = seen.of(names.CONTACT_COMPLETE, contact_id=c.contact_id)
    if len(done) != 1:
        return [f"{c.contact_id}: {len(done)} contact.complete"]
    grade = done[0].data.get("result")
    p = ui.get(ui.history_contact(c.contact_id))
    if not p.ok:
        return [f"{where}: HTTP {p.status} {p.content_type!r}"]
    panel = p.doc.by_id(ui.id_contact(c.contact_id))
    problems = ui.attrs_problems(
        panel,
        where,
        {ui.A_SCID: c.scid, ui.A_ANTENNA: c.antenna, ui.A_AOS: c.aos, ui.A_LOS: c.los},
    )
    if panel is None:
        return problems
    problems += ui.attrs_problems(panel, where, {ui.A_RESULT: grade})
    tasks = [r for r in seen.of(names.TASK_COMPLETE) if r.data.get("contact_id") == c.contact_id]
    if not tasks:
        problems.append(f"{c.contact_id}: no task.complete to compare with")
    for r in tasks:
        want: dict[str, Any] = {
            ui.A_ACTIVITY_ID: r.data.get("activity_id"),
            ui.A_RESULT: r.data.get("result"),
            ui.A_REASON: r.data.get("reason") or "",
        }
        if "failed_step" in r.data:
            want[ui.A_FAILED_STEP] = r.data["failed_step"]
        problems += ui.attrs_problems(
            panel.by_id(ui.id_task(str(r.data.get("task_id")))),
            f"{where} task of {r.data.get('activity_id')}",
            want,
        )
    for aid, outcome in ex.outcomes(done[0]).items():
        problems += ui.attrs_problems(
            panel.by_id(ui.id_activity(aid)),
            f"{where} activity {aid}",
            {ui.A_RESULT: outcome.get("result"), ui.A_REASON: outcome.get("reason") or ""},
        )
    return problems


def test_tc43_completed_contacts_are_in_history_with_grade_results_and_reasons(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
) -> None:
    t = ex.add_template(
        ex_templates,
        "tc43",
        [
            ex.Act("ok", ex_procs["gnd"], "aos", -30),
            ex.Act("bad", ex_procs["fail"], "aos", 10),
            ex.Act("never", ex_procs["long"], "aos", 30),
            ex.Act("late", ex_procs["sc"], "los", -30, {"sleep_s": 3600}),
        ],
    )
    s = rf.StandIn("tc43")
    standins.append(s)
    c1 = ex.soon(s, t, LENGTH_S)
    aos2 = c1.los + timedelta(seconds=GAP_S)
    c2 = s.contact(aos2, aos2 + timedelta(seconds=LENGTH_S), "SVB-2", t.contact_type)
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([c1, c2])
        ex.run_past(c1, c2)
        for c in (c1, c2):
            problems += ex.grade_problems(
                seen,
                c,
                "fail",
                {"ok": "pass", "bad": "fail", "never": "cancelled", "late": "cancelled"},
            )

        # They have left the active view.
        if ex.contacts("active", s.scid):
            problems.append(f"{s.scid}: contacts still in passplan-executive's active view")
        front = ui.page(ui.ACTIVE)
        for c in (c1, c2):
            if front.by_id(ui.id_contact(c.contact_id)) is not None:
                problems.append(f"/: {c.contact_id} still shown as active")

        # passplan-executive's history (REQ-052).
        listed = ex.contacts("history", s.scid)
        got = [x.get("contact_id") for x in listed]
        if got != [c2.contact_id, c1.contact_id]:
            problems.append(f"GET /v1/contacts?view=history: {got}, expected c2, c1")
        for x in listed:
            if x.get("state") != "complete" or x.get("result") != "fail":
                problems.append(
                    f"history {x.get('contact_id')}: {x.get('state')!r} {x.get('result')!r}, "
                    "expected complete, fail"
                )

        # passplan-ui's history.
        doc = ui.page(ui.HISTORY, {"scid": s.scid})
        want = [ui.id_history(c2.contact_id), ui.id_history(c1.contact_id)]
        if _history_ids(doc, [c1, c2]) != want:
            problems.append(f"/history: {_history_ids(doc, [c1, c2])}, expected {want}")
        for c in (c1, c2):
            problems += ui.attrs_problems(
                doc.by_id(ui.id_history(c.contact_id)),
                f"/history {c.contact_id}",
                {ui.A_RESULT: "fail"},
            )
            problems += _opened_problems(c, seen)
    assert not problems, "\n".join(problems)


def test_tc43_scenario_contacts_completed_earlier_are_in_history(
    stack_ready: None, report: list[str]
) -> None:
    history = [x for x in ex.contacts("history") if str(x.get("scid")) in planning.SCIDS]
    report.append(f"TC-43: {len(history)} scenario contacts in passplan-executive's history")
    if not history:
        return  # nothing has completed yet in this run; test 1 covers the behaviour
    problems: list[str] = []
    active = {str(x.get("contact_id")) for x in ex.contacts("active")}
    for scid in sorted({str(x.get("scid")) for x in history}):
        mine = [x for x in history if str(x.get("scid")) == scid]
        los = [simtime.parse(str(x.get("los"))) for x in mine]
        if los != sorted(los, reverse=True):
            problems.append(f"history of {scid}: not newest first by LOS")
    for x in history:
        cid = str(x.get("contact_id"))
        if cid in active:
            problems.append(f"{cid}: in history and still in the active view")
        if x.get("state") == "complete" and x.get("result") not in ex.GRADES:
            problems.append(f"{cid}: complete with grade {x.get('result')!r}")
    graded = [x for x in history if x.get("state") == "complete"] or history
    oldest = min(graded, key=lambda x: simtime.parse(str(x.get("los"))))
    cid = str(oldest.get("contact_id"))
    report.append(f"TC-43: oldest scenario contact in history {cid}, LOS {oldest.get('los')}")
    listed = ui.page(ui.HISTORY, {"scid": str(oldest.get("scid"))})
    if listed.by_id(ui.id_history(cid)) is None:
        problems.append(f"/history?scid={oldest.get('scid')}: {cid} not listed")
    doc = ui.page(ui.ACTIVE)
    if doc.by_id(ui.id_contact(cid)) is not None:
        problems.append(f"/: {cid} still shown as active")
    detail = ex.contact(cid) or {}
    p = ui.get(ui.history_contact(cid))
    if not p.ok:
        problems.append(f"/history/{cid}: HTTP {p.status}")
    else:
        panel = p.doc.by_id(ui.id_contact(cid))
        problems += ui.attrs_problems(panel, f"/history/{cid}", {ui.A_RESULT: oldest.get("result")})
        for a in detail.get("activities") or []:
            if a.get("kind") != "template" or panel is None:
                continue
            problems += ui.attrs_problems(
                panel.by_id(ui.id_activity(str(a.get("activity_id")))),
                f"/history/{cid} activity {a.get('activity_id')}",
                {ui.A_RESULT: a.get("result"), ui.A_REASON: a.get("reason") or ""},
            )
    assert not problems, "\n".join(problems)
