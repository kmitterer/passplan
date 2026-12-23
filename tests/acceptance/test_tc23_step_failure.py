"""TC-23 (REQ-031, REQ-033, REQ-047): `health-check` fails at step 3. `task.complete` carries
fail, step 3 and the message; the UI shows it. The next activity starts. Grade fail.

Everything is real, as in TC-11 (support/passes.py): the next `nominal` contact of a
spacecraft whose transmitter is off. Before it, command-control is told to fail step 3 of
that spacecraft's next `health-check` (design.md §6.7 `fail-step`; message
"injected failure at step 3").

- `health-check`'s `task.complete`: result fail, `failed_step` 3, a reason holding
  command-control's message "injected failure at step 3" (REQ-031);
- the template activity after it (`tx-off`, LOS - 30 s) still starts, at its time, and so do
  the rest (REQ-033): every other template activity has a `task.execute`;
- `contact.complete`: fail, with `health-check` fail and the other template activities pass
  (REQ-047);
- the UI, after the contact (`/history/{contact_id}`): the task's row has
  data-result="fail", data-failed-step="3" and data-reason with the message
  (support/ui.py names).
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from support import executive as ex
from support import faults, kafka, passes, simtime, ui

pytestmark = [
    pytest.mark.tc("TC-23"),
    pytest.mark.req("REQ-031", "REQ-033", "REQ-047"),
    pytest.mark.slow,
]  # slow (#49): runs to a real contact at 10x, about 3 to 5 min real

FAILED_STEP = 3


def test_tc23_health_check_fails_at_step_3(
    stack_ready: None,
    restore_clock: tuple[float, bool],
    fault_injector: faults.Injector,
    report: list[str],
) -> None:
    template = ex.catalog_template("nominal")
    c = passes.pick_nominal(simtime.now())
    passes.storage_ok(c, report, "TC-23")
    simtime.advance_to(ex.start_at(c) - timedelta(seconds=40), then_speed=10)
    fault_injector.fail_step(c.scid, "health-check", FAILED_STEP)
    with kafka.Tap(*passes.TOPICS) as tap:
        seen = ex.Seen(tap, c.scid)
        passes.run_through(c)
    ce_id, problems = ex.lifecycle_problems(seen, c)
    assert ce_id, "\n".join(problems)
    hc, p = ex.task_run(seen, ce_id, "health-check")
    problems += p
    message = faults.INJECTED.format(k=FAILED_STEP)
    if hc is not None and hc.complete is not None:
        d = hc.complete.data
        if d.get("result") != "fail":
            problems.append(f"health-check: task.complete {d.get('result')!r}, expected fail")
        if d.get("failed_step") != FAILED_STEP:
            problems.append(f"health-check: failed_step {d.get('failed_step')!r}, expected 3")
        if not ex.contains(d.get("reason"), message):
            problems.append(f"health-check: reason {d.get('reason')!r} lacks {message!r}")
    for a in template.acts:
        if a.activity_id == "health-check":
            continue
        run, p = ex.task_run(seen, ce_id, a.activity_id)
        problems += p
        if run is None:
            continue
        if a.activity_id == "tx-off":
            problems += ex.near(run.execute, a.at(c), "tx-off started (LOS - 30 s)")
        if (
            hc is not None
            and hc.complete is not None
            and ex.at(hc.execute) <= ex.at(run.execute) < ex.at(hc.complete)
        ):
            problems.append(f"{a.activity_id} started while health-check ran")
    expected = {a.activity_id: "pass" for a in template.acts}
    expected["health-check"] = "fail"
    problems += ex.grade_problems(seen, c, "fail", expected)

    if hc is not None:
        page = ui.get(ui.history_contact(c.contact_id))
        if not page.ok:
            problems.append(f"UI {ui.history_contact(c.contact_id)}: HTTP {page.status}")
        else:
            row = page.doc.by_id(ui.id_task(str(hc.execute.data.get("task_id"))))
            problems += ui.attrs_problems(
                row,
                f"UI task row of health-check ({ui.history_contact(c.contact_id)})",
                {ui.A_RESULT: "fail", ui.A_FAILED_STEP: FAILED_STEP},
            )
            if row is not None and not ex.contains(row.get(ui.A_REASON), message):
                problems.append(
                    f"UI task row of health-check: {ui.A_REASON}={row.get(ui.A_REASON)!r} "
                    f"lacks {message!r}"
                )
    assert not problems, f"contact {c.contact_id} of {c.scid}:\n" + "\n".join(problems)
