"""TC-07 (REQ-055, REQ-056): the schedule, a template, a list and a task result each change in
turn. A new forecast within 5 s (real) each time, on `passplan.forecast.v1` only. No
predicted value ever appears on a contact, task or activity topic.

**Stand-in:** a spacecraft of the tests' own, a template of the tests' own and its dynamic
list (support/executive.py). Template `tc07`, window AOS + 60 s to LOS - 60 s:

| activity | procedure (expected) | earliest start |
|---|---|---|
| `gnd` | ground, 10 s | AOS - 30 s |
| `sc1` | spacecraft, 10 s | AOS + 30 s (AOS + 45 s in version 2) |
| `arch` | ground, 10 s | LOS |

Contacts: `c1`, 300 s, AOS 900 s (simulated) ahead, which runs at the end; `c2`, 300 s, AOS
10 min after `c1`'s LOS, which stays upcoming.

The changes, each timed from the moment the test sees the change's own event on Kafka (its
own schedule's publication, then `template.update`, `dynamic-list.update`,
`task.complete`) to the first forecast for the spacecraft after it:
1. **schedule**: `c1` and `c2` published (version 1), then `c2` moved 120 s later (version
   2). The forecast carries the new `schedule_version`, and `c2`'s template activities are
   projected at their earliest starts (± 2 s), each ending `expected_duration_s` later
   (REQ-055: "from earliest starts and expected_duration_s"). The activities are far enough
   apart not to wait for each other.
2. **template**: version 2 moves `sc1` to AOS + 45 s; the forecast projects `c2`'s `sc1`
   there.
3. **list**: one dynamic activity added; the forecast carries the new `list_version` and
   projects the activity, as `dynamic`, into a contact's dynamic window.
4. **task result**: `c1` runs (the clock goes at 30x until 2 min before `contact.start`, then
   10x); `gnd`'s `task.complete` is followed by a forecast whose `computed_at` is not before
   it.

All the while the test watches every topic passplan-executive publishes on: the forecast
events are on `passplan.forecast.v1` only and nothing else is there; no event on
`passplan.contact.v1`, `passplan.task.v1` or `passplan.activity.v1` carries a predicted field
(support/forecast.py, `PREDICTED_KEYS`). Every forecast's envelope and payload are checked
too (event-catalog.md §2.4).
"""

from __future__ import annotations

import dataclasses
import time
from datetime import timedelta

import pytest

from support import admin, content, kafka, names, rf, simtime
from support import executive as ex
from support import forecast as fc

pytestmark = [pytest.mark.tc("TC-07"), pytest.mark.req("REQ-055", "REQ-056")]

TOPICS = (
    names.FORECAST_TOPIC,
    names.CONTACT_TOPIC,
    names.TASK_TOPIC,
    names.ACTIVITY_TOPIC,
    names.ALERT_TOPIC,
    names.CONTACT_REQUEST_TOPIC,
    names.OPERATOR_ACTION_TOPIC,
    names.TEMPLATE_TOPIC,
    names.DYNAMIC_LIST_TOPIC,
)


def _lag(what: str, rec: kafka.Record | None, trigger_mono: float) -> list[str]:
    if rec is None:
        return [f"{what}: no new forecast within {fc.WITHIN_S:.0f} s (real)"]
    lag = rec.received_mono - trigger_mono
    if lag > fc.WITHIN_S:
        return [f"{what}: new forecast after {lag:.1f} s (real), more than {fc.WITHIN_S:.0f} s"]
    return []


def _projection_problems(
    rec: kafka.Record | None,
    c: rf.Contact,
    t: ex.Template,
    procs: ex.ExecProcedures,
    what: str,
) -> list[str]:
    if rec is None:
        return []
    fc_contact = fc.contact(rec.data, c.contact_id)
    if fc_contact is None:
        return [f"{what}: {c.contact_id} not in the forecast"]
    p: list[str] = []
    for act in t.acts:
        a = fc.activity(fc_contact, act.activity_id)
        spec = procs.spec(act.procedure_id)
        assert spec is not None
        if a is None:
            p.append(f"{what}: {c.contact_id}/{act.activity_id} not in the forecast")
            continue
        if a.get("kind") != "template":
            p.append(f"{what}: {act.activity_id} kind {a.get('kind')!r}, expected 'template'")
        start, end = fc.start(a), fc.end(a)
        want = act.at(c)
        if start is None or abs((start - want).total_seconds()) > ex.TOL_S:
            p.append(
                f"{what}: {act.activity_id} projected_start {a.get('projected_start')!r}, "
                f"expected {simtime.fmt(want)}"
            )
        elif end is None or abs((end - start).total_seconds() - spec.expected_duration_s) > (
            ex.TOL_S
        ):
            p.append(
                f"{what}: {act.activity_id} projected_end {a.get('projected_end')!r}, expected "
                f"{spec.expected_duration_s:g} s after its start"
            )
    return p


def test_tc07_each_change_gives_a_new_forecast_on_its_own_topic(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    list_cleanup: list[tuple[str, str]],
) -> None:
    acts = [
        ex.Act("gnd", ex_procs["gnd"], "aos", -30),
        ex.Act("sc1", ex_procs["sc"], "aos", 30),
        ex.Act("arch", ex_procs["gnd"], "los", 0),
    ]
    t = ex.add_template(ex_templates, "tc07", acts)
    s = rf.StandIn("tc07")
    standins.append(s)
    c1 = ex.soon(s, t, 300, lead_s=900)
    c2 = s.contact(
        c1.los + timedelta(minutes=10),
        c1.los + timedelta(minutes=15),
        contact_type=t.contact_type,
    )
    problems: list[str] = []
    with kafka.Tap(*TOPICS) as tap:
        seen = ex.Seen(tap, s.scid)

        # 1. The schedule: published, then c2 moved.
        trigger = time.monotonic()
        s.publish([c1, c2])
        f = fc.first_after(
            tap,
            s.scid,
            trigger,
            lambda r: r.data.get("schedule_version") == 1 and fc.contact(r.data, c2.contact_id),
        )
        problems += _lag("schedule published", f, trigger)
        problems += _projection_problems(f, c2, t, ex_procs, "schedule published")

        moved = dataclasses.replace(
            c2, aos=c2.aos + timedelta(seconds=120), los=c2.los + timedelta(seconds=120)
        )
        trigger = time.monotonic()
        s.publish([c1, moved])
        f = fc.first_after(tap, s.scid, trigger, lambda r: r.data.get("schedule_version") == 2)
        problems += _lag("schedule changed", f, trigger)
        problems += _projection_problems(f, moved, t, ex_procs, "schedule changed")

        # 2. The template: sc1 moves to AOS + 45 s.
        t2 = ex.Template(
            t.contact_type,
            [a if a.activity_id != "sc1" else dataclasses.replace(a, offset_s=45) for a in acts],
            t.window,
            version=2,
        )
        content.write_template(t2.contact_type, t2.body())
        update = tap.first(
            lambda r: (
                r.topic == names.TEMPLATE_TOPIC
                and r.key == t2.contact_type
                and r.type == names.TEMPLATE_UPDATE
                and r.data.get("version") == 2
            ),
            ex.PUBLISHED_WITHIN_S,
        )
        assert update is not None, f"template {t2.contact_type} v2 was not published"
        f = fc.first_after(tap, s.scid, update.received_mono)
        problems += _lag("template changed", f, update.received_mono)
        problems += _projection_problems(f, moved, t2, ex_procs, "template changed")

        # 3. The list: one dynamic activity added.
        d1 = ex.add_dynamic(s.scid, ex_procs["sc"], {"sleep_s": 1}, list_cleanup)
        listed = tap.first(
            lambda r: (
                r.topic == names.DYNAMIC_LIST_TOPIC and r.key == s.scid and d1 in admin.ids(r.data)
            ),
            10.0,
        )
        assert listed is not None, f"no dynamic-list.update with {d1}"
        list_version = listed.data.get("list_version")
        f = fc.first_after(
            tap, s.scid, listed.received_mono, lambda r: r.data.get("list_version") == list_version
        )
        problems += _lag("list changed", f, listed.received_mono)
        if f is not None:
            placed = [(c, fc.activity(fc.contact(f.data, c.contact_id), d1)) for c in (c1, moved)]
            placed = [(c, a) for c, a in placed if a is not None and fc.start(a) is not None]
            if not placed:
                problems.append(f"list changed: {d1} is projected into no contact")
            for c, a in placed:
                w_start, w_end = t2.window_of(c)
                st, en = fc.start(a), fc.end(a)
                if a.get("kind") != "dynamic":
                    problems.append(f"list changed: {d1} kind {a.get('kind')!r}")
                if st is None or en is None or st < w_start or en > w_end:
                    problems.append(
                        f"list changed: {d1} projected {a.get('projected_start')} to "
                        f"{a.get('projected_end')}, outside {c.contact_id}'s dynamic window"
                    )

        # 4. A task result: c1's first task completes.
        simtime.run_until(ex.start_at(c1), max_real_s=120)
        done = seen.wait(names.TASK_COMPLETE, simtime.real_s(150, 10))
        assert done, f"{c1.contact_id}: no task.complete"
        f = fc.first_after(tap, s.scid, done[0].received_mono)
        problems += _lag("task result", f, done[0].received_mono)
        if f is not None:
            try:
                computed = simtime.parse(str(f.data.get("computed_at")))
                if computed < ex.at(done[0]) - timedelta(seconds=ex.TOL_S):
                    problems.append(
                        f"task result: forecast computed_at {f.data.get('computed_at')} is "
                        f"before the task.complete at {simtime.fmt(ex.at(done[0]))}"
                    )
            except ValueError:
                pass  # reported by payload_problems

        for rec in fc.of(tap, s.scid):
            problems += fc.payload_problems(rec, s.scid)
        problems += fc.separation_problems(tap)
    assert not problems, "\n".join(problems)
