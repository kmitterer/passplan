"""TC-46 (REQ-705): each application in turn is killed and restarted mid-contact, after at least
1,000 events. It has the same state as before, and reads only the events after its saved
position, never the earlier ones (measured from its first position).

One test per application, at 10x. **Stand-in:** a spacecraft and template of the tests' own
(support/executive.py): a contact of 600 s with `first` (spacecraft, 2 s, at AOS) and
`later` (ground, 2 s, at LOS - 60 s), and on its dynamic list an activity that never fits
(it declares 600 s), so it stays listed. The application is killed (SIGKILL) at AOS + 20 s,
when `first` is done and nothing else is due for minutes, and started again at once.

Before the kill the stack's topics must hold at least 1,000 events (support/hardening.py
`ASSUMED`); the test runs the clock at config.MAX_TEST_SPEED (10x, D-34) until they do.

**Same state:** what the application shows from outside, read before the kill and once every
application is ready again:

| application | state compared |
|---|---|
| passplan-executive | `GET /v1/contacts/{id}`: state, contact execution, hold, activities, tasks |
| passplan-ui | the contact's panel (its state and task rows) and the listed activity's row |
| passplan-administrator | the spacecraft's dynamic list |
| sim-clock | speed and pause; simulated time didn't go back |
| mission-planning | the latest schedule version of every scenario spacecraft (no new one) |
| command-control | `GET /v1/executions/{id}` of `first`'s execution |
| ground | `GET /v1/links` for the spacecraft (the link still up, same contact) |
| spacecraft | the stable values of a spacecraft with no contact for 15 minutes |

**Saved position** (design.md §6.8): every consumer logs `consumer-resumed` with `details`
`{consumer, offsets}`, each partition's starting offset. Consumers that re-read a compacted
topic from the start by design log `consumer-replayed` instead and are exempt (they are
counted in the report). For each consumer and partition logged as resumed before the kill,
the restart logs it again, and its starting offset is at least the partition's end offset
5 s (real) before the kill (everything published until then was applied, none is read
again) and at most the end offset after the restart (nothing published meanwhile is
skipped). The events between the first position and the kill are reported. sim-clock
consumes no topic (design.md §6.8), so for it only the state is compared.

About 1 to 1.5 minutes real per application, 8 to 12 minutes in all: `slow`.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest

from support import (
    admin,
    cc,
    clock,
    config,
    hardening,
    kafka,
    logs,
    names,
    planning,
    rf,
    simtime,
    ui,
)
from support import executive as ex
from support import http as web

pytestmark = [
    pytest.mark.tc("TC-46"),
    pytest.mark.req("REQ-705"),
    pytest.mark.destructive,
    pytest.mark.slow,
]

MIN_EVENTS = 1000
# 90 min simulated at 10x (D-34): as far as the 180 s at 30x it replaces reached
EVENTS_WAIT_REAL_S = 5400 / config.MAX_TEST_SPEED
CAUGHT_UP_REAL_S = 5.0
KILL_AFTER_AOS_S = 20
STABLE = ("tx_state", "schedule_version", "heater_state", "safe_mode", "command_count")


@dataclass
class Ctx:
    c: rf.Contact
    seen: ex.Seen
    listed: str
    quiet: str


def _executive(x: Ctx) -> dict[str, Any]:
    return hardening.contact_state(x.c.contact_id)


def _ui(x: Ctx) -> dict[str, Any]:
    panel = ui.page(ui.ACTIVE).by_id(ui.id_contact(x.c.contact_id))
    row = ui.page(ui.spacecraft(x.c.scid)).by_id(ui.id_list_activity(x.listed))
    return {
        "panel": None if panel is None else panel.get(ui.A_STATE),
        "tasks": [] if panel is None else sorted(panel.ids_with_prefix("task-")),
        "listed": row is not None,
    }


def _administrator(x: Ctx) -> dict[str, Any]:
    return {"list": admin.ids(admin.get_list(x.c.scid))}


def _sim_clock(x: Ctx) -> dict[str, Any]:
    with web.client(hardening.SIM_CLOCK) as client:
        s = clock.get_clock(client, hardening.SIM_CLOCK)
    return {"speed": s.speed, "paused": s.paused}


def _mission_planning(x: Ctx) -> dict[str, Any]:
    return {
        scid: max(int(r.data.get("schedule_version") or 0) for r in recs)
        for scid, recs in planning.schedule_events().items()
        if recs
    }


def _command_control(x: Ctx) -> dict[str, Any]:
    exes = x.seen.of(names.TASK_EXECUTE, activity_id="first")
    if len(exes) != 1:
        return {"first": f"{len(exes)} task.execute"}
    resp = cc.get_execution(str(exes[0].data.get("execution_id")))
    return {"status": resp.status_code, "body": resp.json() if resp.status_code == 200 else None}


def _ground(x: Ctx) -> dict[str, Any]:
    return {
        "links": sorted(
            (str(k.get("contact_id")), str(k.get("antenna")), str(k.get("aos")), str(k.get("los")))
            for k in rf.links_of(x.c.scid)
        )
    }


def _spacecraft(x: Ctx) -> dict[str, Any]:
    values = rf.vehicle(x.quiet)
    return {k: values.get(k) for k in STABLE}


PROBES: dict[str, Callable[[Ctx], dict[str, Any]]] = {
    names.EXECUTIVE: _executive,
    "passplan-ui": _ui,
    names.ADMINISTRATOR: _administrator,
    hardening.SIM_CLOCK: _sim_clock,
    names.MISSION_PLANNING: _mission_planning,
    names.COMMAND_CONTROL: _command_control,
    names.GROUND: _ground,
    names.SPACECRAFT: _spacecraft,
}


def _enough_events(report: list[str]) -> None:
    total = hardening.total_events()
    if total >= MIN_EVENTS:
        return
    top = config.MAX_TEST_SPEED
    simtime.set_speed(top)
    deadline = time.monotonic() + EVENTS_WAIT_REAL_S
    while total < MIN_EVENTS and time.monotonic() < deadline:
        time.sleep(5.0)
        total = hardening.total_events()
    simtime.set_speed(10)
    report.append(f"TC-46 ran at {top:g}x until the topics held {total} events")
    assert total >= MIN_EVENTS, f"only {total} events after {EVENTS_WAIT_REAL_S:.0f} s at {top:g}x"


def _position_problems(
    app: str,
    first: dict[hardening.Position, int],
    consumed: set[hardening.Position],
    caught: dict[hardening.Partition, int],
    resumed: dict[hardening.Position, int],
    end: dict[hardening.Partition, int],
) -> list[str]:
    p: list[str] = []
    for key in sorted(consumed - set(resumed)):
        p.append(f"{app} {_name(key)}: no {hardening.CONSUMER_RESUMED} after the restart")
    for key, off in sorted(resumed.items()):
        tp = (key[1], key[2])
        if tp in caught and off < caught[tp]:
            p.append(
                f"{app} {_name(key)}: resumed at {off}, before {caught[tp]} (reads "
                f"{caught[tp] - off} events again; first position {first.get(key)})"
            )
        if tp in end and off > end[tp]:
            p.append(f"{app} {_name(key)}: resumed at {off}, past the end {end[tp]} (skips events)")
    return p


def _name(key: hardening.Position) -> str:
    return f"{key[0] or '?'} {key[1]}:{key[2]}"


@pytest.mark.parametrize("app", config.APPS)
def test_tc46_application_restarts_from_its_saved_position(
    app: str,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    list_cleanup: list[tuple[str, str]],
    report: list[str],
) -> None:
    _enough_events(report)
    t = ex.add_template(
        ex_templates,
        "tc46",
        [
            ex.Act("first", ex_procs["sc"], "aos", 0, {"sleep_s": 2}),
            ex.Act("later", ex_procs["gnd"], "los", -60, {"sleep_s": 2}),
        ],
    )
    s = rf.StandIn("tc46")
    standins.append(s)
    c = ex.soon(s, t, 600, antenna="SVB-3")
    quiet = rf.quiet_scid(900)
    problems: list[str] = []
    with kafka.Tap(*ex.TOPICS) as tap:
        seen = ex.Seen(tap, s.scid)
        s.publish([c])
        listed = ex.add_dynamic(s.scid, ex_procs["long"], {"sleep_s": 2}, list_cleanup)
        ex.wait_listed(s.scid, [listed])
        ex.run_until(c.aos + timedelta(seconds=KILL_AFTER_AOS_S))
        time.sleep(ex.SETTLE_REAL_S)
        ctx = Ctx(c, seen, listed, quiet)
        before = PROBES[app](ctx)
        clock_before = simtime.now()

        lines = logs.entries(app)
        resumed_before = hardening.resumed_lines(lines)
        replayed = set(
            hardening.merged(hardening.resumed_lines(lines, hardening.CONSUMER_REPLAYED))
        )
        first = hardening.first_positions(resumed_before)
        consumed = set(hardening.merged(resumed_before))
        topics = sorted({key[1] for key in consumed})
        caught = hardening.end_offsets(topics) if topics else {}
        time.sleep(CAUGHT_UP_REAL_S)
        with hardening.running_again(app):
            hardening.kill_and_start(app)
        end = hardening.end_offsets(topics) if topics else {}
        time.sleep(ex.SETTLE_REAL_S)
        after = PROBES[app](ctx)

        problems += hardening.state_differences(before, after, app)
        if app == hardening.SIM_CLOCK and simtime.now() < clock_before:
            problems.append("sim-clock: simulated time went back after the restart")
        if app in hardening.CONSUMERS:
            if not consumed and not replayed:
                problems.append(
                    f"{app}: no {hardening.CONSUMER_RESUMED} or {hardening.CONSUMER_REPLAYED} "
                    "line before the kill"
                )
            resumed = hardening.merged(hardening.resumed_lines(logs.entries(app)[len(lines) :]))
            problems += _position_problems(app, first, consumed, caught, resumed, end)
            since_first = sum(
                max(caught.get((key[1], key[2]), 0) - off, 0) for key, off in first.items()
            )
            report.append(
                f"TC-46 {app}: {len(consumed)} resumed positions, {since_first} events between "
                f"their first position and the kill; {len(replayed)} replayed (exempt)"
            )
        problems += [f"{app} restart: {x}" for x in _no_duplicates(seen)]
    assert not problems, "\n".join(problems)


def _no_duplicates(seen: ex.Seen) -> list[str]:
    """`first` ran once, whichever application was restarted."""
    n = len(seen.of(names.TASK_EXECUTE, activity_id="first"))
    return [] if n == 1 else [f"{n} task.execute for first"]
