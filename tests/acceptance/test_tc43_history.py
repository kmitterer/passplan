"""TC-43 (REQ-052): a contact that completed 6 days ago is still in the history, with grade,
results and reasons.

**What can be checked within the rules, and what can't.** A contact that completed 6
simulated days ago needs 6 simulated days to pass after it: 4.8 h (real) at 30x, the most
the clock may run (BD-99), and the default scenario has three days of visibilities. The
clock can't jump (`PUT /v1/clock` sets only speed and pause, design.md §3), and an older
completion can't be planted without reaching into passplan-executive's database
(test-cases.md §1). So TC-43 as written can't be run; the verifier reports it with a proposed
correction. These two tests check what can be:

1. `test_tc43_completed_contacts_are_in_history_with_grade_results_and_reasons`
   (**stand-in:** a spacecraft and template of the tests' own, support/executive.py). Two
   contacts of 240 s, 300 s apart, each with template activities

   | activity | procedure | earliest start | outcome |
   |---|---|---|---|
   | `ok` | ground, 10 s | AOS - 30 s | pass |
   | `bad` | step 1 fails ("condition not met within 1 s") | AOS + 10 s | fail, failed step 1 |
   | `never` | 600 s expected | AOS + 30 s | doesn't fit: cancelled, no task |
   | `late` | runs an hour | LOS - 30 s | cancelled at LOS ("bound reached") |

   Once both are complete: passplan-executive's `GET /v1/contacts?view=history&scid=` lists
   both, newest first, complete, with their grade. passplan-ui's `/history?scid=` lists
   both, newest first, with the grade; opening each (`/history/{contact_id}`) shows the
   grade, every task with the result and reason of its `task.complete` (and the failed
   step), and every template activity with the result and reason of `contact.complete`,
   including `never`, which had no task.
2. `test_tc43_history_reaches_back_to_the_scenario_start`: the oldest real contact in
   passplan-executive's history, and how old it is, are reported. While less than 7 simulated
   days have passed since the scenario started, nothing may have been removed: the oldest
   completed in the first 4 h (the default scenario has contacts from its first minute).
   passplan-ui shows it with its grade and the results of its template activities.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from support import content, kafka, names, planning, rf, simtime, ui
from support import executive as ex

pytestmark = [pytest.mark.tc("TC-43"), pytest.mark.req("REQ-052")]

LENGTH_S = 240.0
GAP_S = 300.0
RETENTION = timedelta(days=7)  # REQ-052, design.md §7.1
FIRST_HOURS = timedelta(hours=4)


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


def test_tc43_history_reaches_back_to_the_scenario_start(
    stack_ready: None, report: list[str]
) -> None:
    start = simtime.parse(str(content.scenario()["clock"]["start_time"]))
    now = simtime.now()
    history = [x for x in ex.contacts("history") if str(x.get("scid")) in planning.SCIDS]
    problems: list[str] = []
    if not history:
        assert now < start + FIRST_HOURS, (
            f"no scenario contact in passplan-executive's history {now - start} after the start"
        )
        report.append("TC-43: no scenario contact completed yet; nothing to check")
        return
    oldest = min(history, key=lambda x: simtime.parse(str(x.get("los"))))
    los = simtime.parse(str(oldest.get("los")))
    report.append(
        f"TC-43: oldest contact in history {oldest.get('contact_id')}, LOS "
        f"{(now - los).total_seconds() / 86400:.2f} simulated days ago "
        f"(scenario started {(now - start).total_seconds() / 86400:.2f} days ago)"
    )
    if now - start < RETENTION and now >= start + FIRST_HOURS and los > start + FIRST_HOURS:
        problems.append(
            f"the oldest contact in history has LOS {simtime.fmt(los)}: those of the scenario's "
            f"first {FIRST_HOURS} are gone, less than 7 days after it started"
        )
    cid = str(oldest.get("contact_id"))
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
                {ui.A_RESULT: a.get("result")},
            )
    listed = ui.page(ui.HISTORY, {"scid": str(oldest.get("scid"))})
    if listed.by_id(ui.id_history(cid)) is None:
        problems.append(f"/history?scid={oldest.get('scid')}: {cid} not listed")
    assert not problems, "\n".join(problems)
