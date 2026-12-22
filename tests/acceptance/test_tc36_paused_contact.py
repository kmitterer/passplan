"""TC-36 (REQ-040, REQ-041): a spacecraft is paused for a whole contact. `contact.start` and
`contact.stop` still fire; no task runs; grade skipped; template activities cancelled
("paused").

**Stand-in:** a spacecraft and template of the tests' own (support/executive.py): `sc1`
(spacecraft, AOS), `gnd1` (ground, LOS), and `d1` on its list. The Ops Lead pauses it
(`POST /v1/selections/pause`) before the contact is built and resumes it after
`contact.stop`.

- pause → 200; `GET /v1/spacecraft` and the UI (data-passplan-mode) show `paused`;
- `contact.start` at AOS - 2 min and `contact.stop` at LOS + 2 min (BD-42);
- no `task.execute` for the contact;
- `contact.complete`: result `skipped`, with `sc1` and `gnd1` cancelled, reason "paused";
- `d1` is still listed.
"""

from __future__ import annotations

import pytest

from support import executive as ex
from support import kafka, names, rf, ui
from support import operator as op

pytestmark = [pytest.mark.tc("TC-36"), pytest.mark.req("REQ-040", "REQ-041")]


def test_tc36_paused_for_a_whole_contact_is_skipped(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    list_cleanup: list[tuple[str, str]],
    selections: op.Selections,
) -> None:
    t = ex.add_template(
        ex_templates,
        "tc36",
        [
            ex.Act("sc1", ex_procs["sc"], "aos", 0, {"sleep_s": 2}),
            ex.Act("gnd1", ex_procs["gnd"], "los", 0, {"sleep_s": 2}),
        ],
    )
    s = rf.StandIn("tc36")
    standins.append(s)
    d1 = ex.add_dynamic(s.scid, ex_procs["sc"], {"sleep_s": 2}, list_cleanup)
    ex.wait_listed(s.scid, [d1])
    problems = op.ok_problems(op.pause([s.scid]), "pause")
    selections.paused.add(s.scid)
    got = op.wait_spacecraft(s.scid, "passplan_mode", "paused")
    if got != "paused":
        problems.append(f"GET /v1/spacecraft: passplan_mode {got!r}, expected paused")
    el = ui.page(ui.spacecraft(s.scid)).by_id(ui.id_spacecraft(s.scid))
    problems += ui.attrs_problems(el, "UI spacecraft", {ui.A_PASSPLAN_MODE: "paused"})
    c = ex.soon(s, t, 300)
    with kafka.Tap(*ex.TOPICS) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([c])
        ex.run_past(c)
        problems += op.ok_problems(op.unpause([s.scid]), "resume")
        selections.paused.discard(s.scid)
        ce_id, p = ex.lifecycle_problems(seen, c)
        problems += p
        if ce_id and seen.executes(ce_id):
            problems.append(f"{len(seen.executes(ce_id))} task.execute while paused")
        done = seen.of(names.CONTACT_COMPLETE, contact_id=c.contact_id)
        if len(done) == 1:
            d = done[0].data
            if d.get("result") != "skipped":
                problems.append(f"graded {d.get('result')!r}, expected skipped")
            out = ex.outcomes(done[0])
            for aid in ("sc1", "gnd1"):
                a = out.get(aid, {})
                if a.get("result") != "cancelled" or not ex.contains(a.get("reason"), "paused"):
                    problems.append(f"{aid}: {a}, expected cancelled, 'paused'")
    if d1 not in ex.listed(s.scid):
        problems.append("d1 left the list")
    assert not problems, "\n".join(problems)
