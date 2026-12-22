"""TC-13 (REQ-022, REQ-024, REQ-033, REQ-047): an activity overruns until `tx-off` can no
longer finish before LOS. `tx-off` completes as cancelled ("no longer fits") with no
`task.execute`; `archive-telemetry` still runs; grade fail.

**Stand-in:** a spacecraft of the tests' own and a template of the tests' own
(support/executive.py), contact 300 s long:

| activity | procedure | earliest start |
|---|---|---|
| `gep-check` | `gep-check` (ground) | AOS - 30 s |
| `prep` | 10 s expected, runs 80 s (`sleep_s` 80) | LOS - 90 s |
| `tx-off` | the demo's `tx-off` (spacecraft, 15 s expected) | LOS - 30 s |
| `archive-telemetry` | `archive-telemetry` (ground) | LOS |

The dynamic window ends at LOS - 100 s, so `prep` is in the LOS phase, before `tx-off`.
`prep` runs until about LOS - 10 s. `tx-off` waits for it (one task at a time, REQ-032),
and by then `now + 15 s` is after LOS, its bound (REQ-022): it completes as cancelled with
a reason that says it no longer fits (REQ-033), never sent to command-control. Then
`archive-telemetry` runs at LOS (a failed or cancelled activity doesn't stop the rest), and
the contact is graded fail, `tx-off` listed as cancelled (REQ-047).

Time fit is `now + expected_duration_s + 5 s <= bound` (REQ-022, design.md §4.8). On time,
at LOS - 30 s, `tx-off` would fit with 10 s to spare (30 >= 15 + 5); after `prep`, at about
LOS - 10 s, it misses by 10 s (10 < 15 + 5), so neither side is near the margin.
"""

from __future__ import annotations

import pytest

from support import executive as ex
from support import kafka, names, rf

pytestmark = [
    pytest.mark.tc("TC-13"),
    pytest.mark.req("REQ-022", "REQ-024", "REQ-033", "REQ-047"),
]


def test_tc13_tx_off_no_longer_fits_and_is_cancelled_without_starting(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
) -> None:
    t = ex.add_template(
        ex_templates,
        "tc13",
        [
            ex.Act("gep-check", "gep-check", "aos", -30),
            ex.Act("prep", ex_procs["sc"], "los", -90, {"sleep_s": 80}),
            ex.Act("tx-off", "tx-off", "los", -30),
            ex.Act("archive-telemetry", "archive-telemetry", "los", 0),
        ],
        window=(("aos", 60), ("los", -100)),
    )
    s = rf.StandIn("tc13")
    standins.append(s)
    c = ex.soon(s, t, 300)
    with kafka.Tap(*ex.TOPICS) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([c])
        ex.run_past(c)
        ce_id, problems = ex.lifecycle_problems(seen, c)
        assert ce_id, "\n".join(problems)
        prep, p = ex.task_run(seen, ce_id, "prep")
        problems += p
        if prep is not None and prep.result != "pass":
            problems.append(f"prep: {prep.result} ({prep.reason}), expected pass")
        if seen.execute_of(ce_id, "tx-off"):
            problems.append("tx-off: task.execute published")
        arch, p = ex.task_run(seen, ce_id, "archive-telemetry")
        problems += p
        if arch is not None:
            problems += ex.near(arch.execute, t.act("archive-telemetry").at(c), "archive started")
            if arch.result != "pass":
                problems.append(f"archive-telemetry: {arch.result} ({arch.reason})")
        problems += ex.grade_problems(
            seen,
            c,
            "fail",
            {
                "gep-check": "pass",
                "prep": "pass",
                "tx-off": "cancelled",
                "archive-telemetry": "pass",
            },
        )
        done = seen.of(names.CONTACT_COMPLETE, contact_id=c.contact_id)
        if done:
            why = ex.outcomes(done[0]).get("tx-off", {}).get("reason")
            if not ex.contains(why, "no longer fits"):
                problems.append(f"tx-off reason {why!r}, expected 'no longer fits'")
    assert not problems, "\n".join(problems)
