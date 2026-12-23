"""TC-51 (REQ-703): the same scenario, run twice, gives the same contacts, tasks, results and
grades (design.md §6.8: compared on `(contact_id, activity_id, procedure_id, result,
grade)`; IDs of executions and wall times may differ).

Each run starts from clean, as `make clean` and `make up` do (`docker compose down -v`, then
`up -d`, then every application ready), and runs the default scenario at 10x (D-34:
config.MAX_TEST_SPEED) for 45 simulated minutes from the moment the stack is ready. The
events are then read from passplan-executive's topics (whole topics: the stack is new).

Compared: the real contacts whose `contact.start` (AOS - 2 min) comes at least 2 minutes
(simulated) after the later of the two runs' ready times and whose `contact.stop` (LOS +
2 min) comes at least 30 s before the earlier run's end, so that how fast the stack starts
doesn't decide which contacts are compared. At least three contacts must fall in that
window. For each, every task as `(contact_id, activity_id, procedure_id, result, grade)`,
every template activity that never became a task, and the contact's grade.

**Destructive and slow:** it removes the stack's volumes twice (every earlier state is
lost) and takes about 14 to 18 minutes real (two clean starts of 2 to 4 minutes, two runs
of 4.5 min at 10x, reading the topics). It leaves the stack running, fresh, at 10x.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta

import pytest

from support import config, hardening, kafka, names, rf, simtime
from support import executive as ex

pytestmark = [
    pytest.mark.tc("TC-51"),
    pytest.mark.req("REQ-703"),
    pytest.mark.destructive,
    pytest.mark.slow,
]

RUN_SIM_S = 45 * 60
MARGIN_START = timedelta(minutes=2)
MARGIN_END = timedelta(seconds=30)
MIN_CONTACTS = 3


def _run(label: str, report: list[str]) -> tuple[datetime, datetime, list[kafka.Record]]:
    took = hardening.clean_up()
    ready = simtime.now()
    simtime.advance_to(
        ready + timedelta(seconds=RUN_SIM_S),
        then_speed=10,
        max_real_s=RUN_SIM_S / config.MAX_TEST_SPEED + 60,
    )
    time.sleep(ex.SETTLE_REAL_S)
    end = simtime.now()
    records = kafka.read_topic(names.CONTACT_TOPIC) + kafka.read_topic(names.TASK_TOPIC)
    report.append(
        f"TC-51 {label}: clean start {took:.0f} s real, ready at {simtime.fmt(ready)}, "
        f"{len(records)} contact and task events"
    )
    return ready, end, records


def test_tc51_same_scenario_twice_same_results(report: list[str]) -> None:
    started = time.monotonic()
    ready1, end1, recs1 = _run("run 1", report)
    ready2, end2, recs2 = _run("run 2", report)
    simtime.set_speed(10)
    first = max(ready1, ready2) + MARGIN_START
    last = min(end1, end2) - MARGIN_END
    window = {
        c.contact_id
        for c in rf.real_contacts()
        if ex.start_at(c) >= first and ex.stop_at(c) <= last
    }
    report.append(
        f"TC-51 {len(window)} contacts compared ({simtime.fmt(first)} to {simtime.fmt(last)}), "
        f"{time.monotonic() - started:.0f} s real in all"
    )
    assert len(window) >= MIN_CONTACTS, (
        f"only {len(window)} contacts between {simtime.fmt(first)} and {simtime.fmt(last)}: "
        "the stack took too long to start for the compared window"
    )
    a = hardening.outcomes(recs1, window)
    b = hardening.outcomes(recs2, window)
    graded = {x[0] for x in a if not x[1] and x[4]}
    problems = [f"run 1: {cid} has no contact.complete" for cid in sorted(window - graded)]
    problems += hardening.differences(a, b, "run 1", "run 2")
    report.append(f"TC-51 {len(a)} tuples in run 1, {len(b)} in run 2")
    assert not problems, "\n".join(problems)
