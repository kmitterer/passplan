"""TC-41 (REQ-051, REQ-053): three contacts are active, one with a prompt and one with a stall.
All three are shown without any selection, with task states, step k of N, prompt, stall and a
countdown to LOS. Changes show within 1 s (real).

**Stand-in:** three spacecraft of the tests' own, one template of the tests' own (`gnd`, a
ground task at AOS - 30 s; window AOS + 60 s to LOS - 60 s) and one dynamic activity on each
list (support/executive.py):

| contact | dynamic activity | what it does |
|---|---|---|
| prompt | `prompt` | step 1 of 2, then a prompt, never answered: waits for its bound |
| stall | `pause` | step 1 of 2, then quiet for an hour: stalled 30 s later; bound |
| steps | `steps` | five steps, 15 s (simulated) apart |

All three contacts are 300 s long, with AOS 150 s ahead, so all three are active together
from AOS - 2 min. The page `/` is read by a fresh client, with no query and no cookie
("without any selection").

1. **Shown** (once the prompt, the stall and step 2 of the third have been published): a
   panel per contact with SCID, contact ID, antenna, scheduled AOS and LOS, and a countdown
   element that carries the LOS (the browser counts down from it, design.md §7). A row per
   task, with its activity, procedure, kind (`template` for `gnd`, `dynamic` for the
   others) and a state of the model's TaskStates. `gnd` complete with `pass`. Each dynamic
   task running and the one highlighted in its panel; step 1 of 2 for the prompt's and the
   stall's, at least 2 of 5 for the third. The prompt's text in its panel, the stall marked.
   The header counts at least one open prompt. passplan-executive serves the remaining time
   to LOS in seconds (REQ-051).
2. **Changes within 1 s (real)**, while the contacts run to the end: from the moment the
   test sees each event on Kafka to the first answer of `/` that shows it, polled every
   0.1 s (support/ui.py, `PagePoller`), and to passplan-ui's SSE event for it
   (`contacts-active` for a contact that starts or completes, `contact-{contact_id}` for
   everything in its panel):
   `contact.start` (panel appears), `task.execute` (row appears), `task.begin` (N shown),
   each `task.advance` (k shown), `passplan.task.prompt` (prompt shown), `task.stall`
   (stalled shown), `task.complete` (result shown), `contact.complete` (panel gone from
   the active screen).

Element ids, attributes and the remaining-time field are assumed in support/ui.py.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta

import httpx
import pytest

from support import config, kafka, names, rf, simtime, ui
from support import executive as ex

pytestmark = [pytest.mark.tc("TC-41"), pytest.mark.req("REQ-051", "REQ-053")]

LEAD_S = 150.0
LENGTH_S = 300.0
ROLES = {  # label -> (procedure kind, antenna, step_count)
    "prompt": ("prompt", "SVB-1", 2),
    "stall": ("pause", "SVB-2", 2),
    "steps": ("steps", "FBK-1", ex.STEP_COUNT),
}
TOPICS = (names.CONTACT_TOPIC, names.TASK_TOPIC, names.CC_TASK_TOPIC)


def _shown_problems(
    doc: ui.El,
    label: str,
    c: rf.Contact,
    seen: ex.Seen,
    dynamic_id: str,
    step_count: int,
) -> list[str]:
    panel = doc.by_id(ui.id_contact(c.contact_id))
    where = f"{label} {c.contact_id}"
    p = ui.attrs_problems(
        panel,
        f"{where} panel",
        {
            ui.A_SCID: c.scid,
            ui.A_CONTACT_ID: c.contact_id,
            ui.A_ANTENNA: c.antenna,
            ui.A_AOS: c.aos,
            ui.A_LOS: c.los,
        },
    )
    if panel is None:
        return p
    p += ui.attrs_problems(
        panel.by_id(ui.id_countdown(c.contact_id)), f"{where} countdown", {ui.A_LOS: c.los}
    )
    running = [e for e in panel.with_attr(ui.A_RUNNING) if e.get(ui.A_RUNNING) == ui.TRUE]
    if len(running) != 1:
        p.append(f"{where}: {len(running)} tasks highlighted as running, expected one")
    for exe in seen.executes():
        tid = str(exe.data.get("task_id"))
        row = panel.by_id(ui.id_task(tid))
        act = str(exe.data.get("activity_id"))
        p += ui.attrs_problems(
            row,
            f"{where} task {act}",
            {
                ui.A_ACTIVITY_ID: act,
                ui.A_PROCEDURE_ID: exe.data.get("procedure_id"),
                ui.A_KIND: exe.data.get("kind"),
            },
        )
        if row is None:
            continue
        state = row.get(ui.A_STATE)
        if state not in ui.TASK_STATES:
            p.append(f"{where} task {act}: state {state!r} is not a TaskStates name")
        if act == "gnd":
            p += ui.attrs_problems(
                row, f"{where} task gnd", {ui.A_STATE: "complete", ui.A_RESULT: "pass"}
            )
        elif act == dynamic_id:
            if state not in ui.RUNNING_STATES:
                p.append(f"{where} task {act}: state {state!r}, expected a running state")
            if row.get(ui.A_RUNNING) != ui.TRUE:
                p.append(f"{where} task {act}: not highlighted as running")
            if ui.int_of(row, ui.A_STEP_COUNT) != step_count:
                p.append(
                    f"{where} task {act}: N {row.get(ui.A_STEP_COUNT)!r}, expected {step_count}"
                )
            step = ui.int_of(row, ui.A_STEP)
            ok = step is not None and (step >= 2 if label == "steps" else step == 1)
            if not ok:
                want_k = "2 or more" if label == "steps" else "1"
                p.append(f"{where} task {act}: k {row.get(ui.A_STEP)!r}, expected {want_k}")
            stalled = row.get(ui.A_STALLED)
            want = ui.TRUE if label == "stall" else ui.FALSE
            if stalled != want:
                p.append(f"{where} task {act}: stalled {stalled!r}, expected {want!r}")
    if label == "prompt":
        notices = seen.of(names.TASK_PROMPT_NOTICE)
        if not notices:
            p.append(f"{where}: no passplan.task.prompt to show")
        for n in notices:
            el = panel.by_id(ui.id_prompt(str(n.data.get("prompt_id"))))
            if el is None or ex.PROMPT_TEXT not in el.text():
                p.append(f"{where}: prompt {n.data.get('prompt_id')} and its text not shown")
    return p


def _remaining_problems(c: rf.Contact) -> list[str]:
    """REQ-051: passplan-executive serves the remaining time to LOS in seconds."""
    with httpx.Client(base_url=config.base_url(names.EXECUTIVE), timeout=5.0) as cl:
        before = simtime.now()
        resp = cl.get(f"/v1/contacts/{c.contact_id}")
        after = simtime.now()
    if resp.status_code != 200:
        return [f"GET /v1/contacts/{c.contact_id}: HTTP {resp.status_code}"]
    value = resp.json().get(ui.EXEC_REMAINING_FIELD)
    if not isinstance(value, int | float) or isinstance(value, bool):
        return [f"{c.contact_id}: {ui.EXEC_REMAINING_FIELD} {value!r} is not a number"]
    lo = (c.los - after).total_seconds() - ex.TOL_S
    hi = (c.los - before).total_seconds() + ex.TOL_S
    if not lo <= value <= hi:
        return [f"{c.contact_id}: {ui.EXEC_REMAINING_FIELD} {value}, expected {lo:.0f} to {hi:.0f}"]
    return []


def _live_problems(
    label: str,
    c: rf.Contact,
    seen: ex.Seen,
    poller: ui.PagePoller,
    sse: ui.SseListener,
) -> list[str]:
    cid = c.contact_id
    sse_contact = ui.sse_contact(cid)
    p: list[str] = []

    def check(what: str, rec: kafka.Record, shows: Callable[[ui.El], bool], sse_name: str) -> None:
        p.extend(
            ui.lag_problem(f"{label}: {what} on the page", poller.lag(rec.received_mono, shows))
        )
        p.extend(
            ui.lag_problem(
                f"{label}: {what} by SSE {sse_name!r}", sse.lag(sse_name, rec.received_mono)
            )
        )

    for rec in seen.of(names.CONTACT_START, contact_id=cid):
        check("contact.start", rec, ui.has(ui.id_contact(cid)), ui.SSE_CONTACTS_ACTIVE)
    task_of: dict[str, str] = {}
    for rec in seen.executes():
        tid = str(rec.data.get("task_id"))
        task_of[str(rec.data.get("execution_id"))] = tid
        check(
            f"task.execute {rec.data.get('activity_id')}", rec, ui.has(ui.id_task(tid)), sse_contact
        )
    for rec in seen.of(names.TASK_BEGIN):
        tid = task_of.get(str(rec.data.get("execution_id")))
        if tid is None:
            continue
        n = str(rec.data.get("step_count"))
        check("task.begin", rec, ui.attr_is(ui.id_task(tid), ui.A_STEP_COUNT, n), sse_contact)
    for rec in seen.of(names.TASK_ADVANCE):
        tid = task_of.get(str(rec.data.get("execution_id")))
        if tid is None:
            continue
        k = int(rec.data.get("step") or 0)
        check(
            f"task.advance {k}", rec, ui.attr_at_least(ui.id_task(tid), ui.A_STEP, k), sse_contact
        )
    for rec in seen.of(names.TASK_PROMPT_NOTICE):
        pid = ui.id_prompt(str(rec.data.get("prompt_id")))
        check("task.prompt", rec, ui.text_has(pid, ex.PROMPT_TEXT), sse_contact)
    for rec in seen.of(names.TASK_STALL):
        tid = str(rec.data.get("task_id"))
        check("task.stall", rec, ui.attr_is(ui.id_task(tid), ui.A_STALLED, ui.TRUE), sse_contact)
    for rec in seen.of(names.TASK_COMPLETE):
        tid = str(rec.data.get("task_id"))
        result = str(rec.data.get("result"))
        check(
            f"task.complete {result}",
            rec,
            ui.attr_is(ui.id_task(tid), ui.A_RESULT, result),
            sse_contact,
        )
    for rec in seen.of(names.CONTACT_COMPLETE, contact_id=cid):
        check("contact.complete", rec, ui.lacks(ui.id_contact(cid)), ui.SSE_CONTACTS_ACTIVE)
    return p


def test_tc41_every_active_contact_is_shown_and_kept_current(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    list_cleanup: list[tuple[str, str]],
) -> None:
    t = ex.add_template(ex_templates, "tc41", [ex.Act("gnd", ex_procs["gnd"], "aos", -30)])
    stand: dict[str, tuple[rf.StandIn, str]] = {}
    for label, (kind, _, _) in ROLES.items():
        s = rf.StandIn(f"tc41{label}")
        standins.append(s)
        stand[label] = (s, ex.add_dynamic(s.scid, ex_procs[kind], {}, list_cleanup))
    for s, d in stand.values():
        ex.wait_listed(s.scid, [d])

    problems: list[str] = []
    with (
        kafka.Tap(*TOPICS) as tap,
        ui.SseListener() as sse,
        ui.PagePoller(ui.ACTIVE) as poller,
    ):
        aos = simtime.now() + timedelta(seconds=LEAD_S)
        contacts: dict[str, rf.Contact] = {}
        for label, (s, _) in stand.items():
            c = s.contact(aos, aos + timedelta(seconds=LENGTH_S), ROLES[label][1], t.contact_type)
            contacts[label] = c
            s.publish([c])
        seen = {label: ex.Seen(tap, s.scid) for label, (s, _) in stand.items()}

        wait_s = simtime.real_s(LEAD_S + 60 + 60, 10)
        got_prompt = seen["prompt"].wait(names.TASK_PROMPT_NOTICE, wait_s)
        got_stall = seen["stall"].wait(names.TASK_STALL, wait_s)
        # gnd's step 1, then steps 1 and 2 of the third contact's dynamic task
        got_steps = seen["steps"].wait(names.TASK_ADVANCE, wait_s, count=3)
        assert got_prompt, "the prompt's contact: no passplan.task.prompt"
        assert got_stall, "the stall's contact: no passplan.task.stall"
        assert len(got_steps) >= 3, "the third contact: its task didn't reach step 2"

        doc = ui.page(ui.ACTIVE)  # a fresh client: no query, no cookie
        for label, c in contacts.items():
            problems += _shown_problems(
                doc, label, c, seen[label], stand[label][1], ROLES[label][2]
            )
        prompts = ui.int_of(doc.by_id(ui.ID_OPEN_PROMPTS), ui.A_COUNT)
        if prompts is None or prompts < 1:
            problems.append(f"header: open prompts {prompts!r}, expected at least 1")
        problems += _remaining_problems(contacts["prompt"])

        ex.run_past(*contacts.values())
        for label, c in contacts.items():
            problems += _live_problems(label, c, seen[label], poller, sse)
        # The longest wait between two answers the poller got. It includes the test's own
        # side (thread scheduling on the host), so it is held to TC-41's 1 s, not less: a
        # 0.52 s gap once failed here while passplan-ui answered every request in < 0.3 s.
        gap = poller.gaps()
        if gap > ui.LIVE_WITHIN_S:
            problems.append(f"`/` once took {gap:.2f} s (real) to answer")
    assert not problems, "\n".join(problems)
