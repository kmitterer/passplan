"""TC-12 (REQ-033): `tx-on` runs 20 s longer than expected. The next activity starts late,
as soon as `tx-on` completes; grade pass.

**Stand-in:** a spacecraft of the tests' own and a template of the tests' own
(support/executive.py), shaped like the Nominal contact's AOS phase:

| activity | procedure | earliest start |
|---|---|---|
| `gep-check` | `gep-check` (ground) | AOS - 30 s |
| `tx-on` | 20 s expected, runs 40 s (`sleep_s` 40) | AOS + 30 s |
| `no-operation` | 10 s expected | AOS + 40 s |
| `archive-telemetry` | `archive-telemetry` (ground) | LOS |

`tx-on` is planned to end at AOS + 50 s but ends at about AOS + 70 s. `no-operation` (due at
AOS + 40 s) starts when `tx-on`'s `task.complete` is published (within 2 s simulated), not
before and not at its planned time; it still fits (REQ-022), so every activity passes and
the contact is graded pass. The demo's `tx-on` isn't used: its constraint needs telemetry
that a stand-in spacecraft doesn't have (TC-15 covers constraints).
"""

from __future__ import annotations

import pytest

from support import executive as ex
from support import kafka, rf

pytestmark = [pytest.mark.tc("TC-12"), pytest.mark.req("REQ-033")]


def test_tc12_next_activity_starts_late_when_tx_on_overruns(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
) -> None:
    t = ex.add_template(
        ex_templates,
        "tc12",
        [
            ex.Act("gep-check", "gep-check", "aos", -30),
            ex.Act("tx-on", ex_procs["sc20"], "aos", 30, {"sleep_s": 40}),
            ex.Act("no-operation", ex_procs["sc"], "aos", 40),
            ex.Act("archive-telemetry", "archive-telemetry", "los", 0),
        ],
    )
    s = rf.StandIn("tc12")
    standins.append(s)
    c = ex.soon(s, t, 300)
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([c])
        ex.run_past(c)
        ce_id, problems = ex.lifecycle_problems(seen, c)
        assert ce_id, "\n".join(problems)
        tx_on, p = ex.task_run(seen, ce_id, "tx-on")
        problems += p
        nop, p = ex.task_run(seen, ce_id, "no-operation")
        problems += p
        if tx_on is not None and tx_on.complete is not None and nop is not None:
            done = ex.at(tx_on.complete)
            problems += ex.near(tx_on.execute, t.act("tx-on").at(c), "tx-on started")
            ran = (done - ex.at(tx_on.execute)).total_seconds()
            if ran < 38:
                problems.append(f"tx-on ran {ran:.1f} s, expected about 40 s (not an overrun)")
            problems += ex.near(nop.execute, done, "no-operation started (tx-on's completion)")
            if ex.at(nop.execute) < done:
                problems.append("no-operation started before tx-on completed")
        problems += ex.concurrent(seen, {ce_id})
        problems += ex.grade_problems(seen, c, "pass", {a.activity_id: "pass" for a in t.acts})
    assert not problems, "\n".join(problems)
