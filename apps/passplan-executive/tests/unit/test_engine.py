"""The contact rules (design.md §4.2 to §4.4) on demo content (design.md §6.2), with a
stand-in for command-control in simulated time."""

from __future__ import annotations

import asyncio
import itertools
import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from contracts import (
    AlertRaise,
    ContactScheduleUpdate,
    DynamicListUpdate,
    Horizon,
    ListedActivity,
    ProcedureUpdate,
    ScheduledContact,
    TaskAdvance,
    TaskBegin,
    TaskCancel,
    TaskExecute,
    TaskFinish,
    TaskPrompt,
    TemplateUpdate,
    events,
)
from passplan_executive import engine, forecast, store
from passplan_executive.domain import (
    Catalog,
    ContactExecution,
    Procedure,
    Spacecraft,
    Telemetry,
    Template,
    check_constraints,
    reason_code,
)

T0 = datetime(2030, 1, 1, tzinfo=UTC)

PROCEDURES: dict[str, tuple[str, float, bool, list[str]]] = {
    "gep-check": ("ground", 10, False, []),
    "tx-on": ("spacecraft", 20, False, []),
    "no-operation": ("spacecraft", 10, False, []),
    "health-check": ("spacecraft", 20, False, ["battery_soc >= 20"]),
    "tx-off": ("spacecraft", 15, False, []),
    "archive-telemetry": ("ground", 20, False, []),
    "spc-load": ("spacecraft", 60, False, ["battery_soc >= 30"]),
    "dump-storage": ("spacecraft", 120, False, ["storage_used_pct > 0"]),
    "set-heater": ("spacecraft", 15, False, []),
    "thruster-burn": ("spacecraft", 90, True, ["battery_soc >= 50"]),
}

NOMINAL: dict[str, Any] = {
    "contact_type": "nominal",
    "version": 1,
    "revision": "a" * 64,
    "description": "Nominal contact",
    "activities": [
        {
            "activity_id": a,
            "procedure_id": a,
            "arguments": {},
            "earliest_start": {"ref": r, "offset_s": o},
        }
        for a, r, o in (
            ("gep-check", "aos", -30),
            ("tx-on", "aos", 30),
            ("no-operation", "aos", 30),
            ("health-check", "aos", 30),
            ("tx-off", "los", -30),
            ("archive-telemetry", "los", 0),
        )
    ],
    "dynamic_window": {
        "start": {"ref": "aos", "offset_s": 60},
        "end": {"ref": "los", "offset_s": -60},
    },
}


def procedure_update(pid: str) -> ProcedureUpdate:
    scope, duration, hazardous, constraints = PROCEDURES[pid]
    return ProcedureUpdate(
        procedure_id=pid,
        version=1,
        revision="b" * 64,
        description=pid,
        scope=scope,
        arguments=[],
        constraints=constraints,
        expected_duration_s=duration,
        hazardous=hazardous,
    )


def make_catalog() -> Catalog:
    catalog = Catalog()
    for pid in PROCEDURES:
        catalog.procedures[pid] = Procedure.from_update(procedure_update(pid))
    doc = TemplateUpdate.model_validate(NOMINAL)
    catalog.templates["nominal"] = Template("nominal", 1, doc)
    return catalog


@pytest.fixture
def catalog() -> Catalog:
    return make_catalog()


@pytest.fixture
def sc() -> Spacecraft:
    return Spacecraft("101")


@pytest.fixture
def new_id() -> Callable[[], str]:
    counter = itertools.count(1)
    return lambda: f"id-{next(counter)}"


def contact(
    n: int, aos: datetime, minutes: float = 10, contact_type: str = "nominal"
) -> ScheduledContact:
    return ScheduledContact(
        contact_id=f"C-101-{n:04d}",
        antenna="GEP-1",
        aos=aos,
        los=aos + timedelta(minutes=minutes),
        contact_type=contact_type,
    )


def schedule(
    *contacts: ScheduledContact, version: int = 1, scid: str = "101"
) -> ContactScheduleUpdate:
    return ContactScheduleUpdate(
        scid=scid,
        schedule_version=version,
        horizon=Horizon(start=T0, end=T0 + timedelta(days=2)),
        contacts=list(contacts),
    )


def dynamic_list(
    *procedure_ids: str, version: int = 1, ids: list[str] | None = None
) -> DynamicListUpdate:
    names = ids or [f"A{i}" for i in range(1, len(procedure_ids) + 1)]
    return DynamicListUpdate(
        scid="101",
        list_version=version,
        activities=[
            ListedActivity(
                activity_id=name, procedure_id=pid, arguments={}, added_at=T0, source="operator"
            )
            for name, pid in zip(names, procedure_ids, strict=True)
        ],
    )


# ================================================================ a simulated command-control


class Sim:
    """Drives one spacecraft through simulated time with a stand-in for command-control:
    each execution begins at once and finishes pass after its procedure's expected duration
    (or ``durations``), a cancel is confirmed 1 s later. The spacecraft reports
    ``telemetry`` fresh at every step unless it is ``None``."""

    def __init__(
        self, sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str], start: datetime
    ) -> None:
        self.sc, self.catalog, self.new_id, self.now = sc, catalog, new_id, start
        self.queue: list[tuple[datetime, int, Callable[[], None]]] = []
        self.seq = itertools.count()
        self.published: list[tuple[datetime, Any]] = []
        self.durations: dict[str, float] = {}
        self.results: dict[str, str] = {}
        self.hang: set[str] = set()
        self.silent: set[str] = set()  # never begins
        self.deaf: set[str] = set()  # never confirms a cancel
        self.pass_on_cancel: set[str] = set()
        self.finished: set[str] = set()
        self.telemetry: dict[str, Any] | None = {
            "tx_state": "on",
            "battery_soc": 80,
            "storage_used_pct": 40,
        }

    # events published by passplan-executive
    def of(self, event_type: str) -> list[Any]:
        return [o.payload for _, o in self.published if o.event_type == event_type]

    def times(self, event_type: str) -> list[datetime]:
        return [t for t, o in self.published if o.event_type == event_type]

    def ctx(self, fx: engine.Effects) -> engine.Ctx:
        return engine.Ctx(self.sc, self.catalog, self.now, self.new_id, fx)

    def at(self, when: datetime, fn: Callable[[], None]) -> None:
        self.queue.append((when, next(self.seq), fn))
        self.queue.sort(key=lambda q: (q[0], q[1]))

    def _collect(self, fx: engine.Effects) -> None:
        for out in fx.events:
            self.published.append((self.now, out))
            if isinstance(out.payload, TaskExecute):
                self._execute(out.payload)
            elif isinstance(out.payload, TaskCancel):
                self._cancel(out.payload)

    def _apply(self, fn: Callable[[engine.Effects], None]) -> None:
        fx = engine.Effects()
        fn(fx)
        self._collect(fx)

    def _execute(self, ex: TaskExecute) -> None:
        duration = self.durations.get(
            ex.activity_id, self.catalog.procedures[ex.procedure_id].expected_duration_s
        )
        base = {"scid": ex.scid, "task_id": ex.task_id, "execution_id": ex.execution_id}
        if ex.activity_id in self.silent:
            return
        self.at(
            self.now,
            lambda: self._apply(
                lambda fx: engine.on_begin(self.ctx(fx), TaskBegin(**base, step_count=2))
            ),
        )
        if ex.activity_id in self.hang:
            return
        result = self.results.get(ex.activity_id, "pass")
        self.at(self.now + timedelta(seconds=duration), lambda: self._finish(base, result))

    def _finish(self, base: dict[str, str], result: str) -> None:
        if base["execution_id"] in self.finished:
            return
        self.finished.add(base["execution_id"])
        finish = TaskFinish(
            **base,
            result=result,
            step=2 if result == "pass" else 1,
            failed_step=2 if result == "fail" else None,
            message="completed 2 steps" if result == "pass" else f"{result} at step 2",
        )
        self._apply(lambda fx: engine.on_finish(self.ctx(fx), finish))

    def _cancel(self, cancel: TaskCancel) -> None:
        base = {
            "scid": cancel.scid,
            "task_id": cancel.task_id,
            "execution_id": cancel.execution_id,
        }
        found = engine.locate(self.sc, cancel.execution_id)
        activity = found[1].activity_id if found else ""
        if activity in self.deaf:
            return
        result = "pass" if activity in self.pass_on_cancel else "cancelled"
        self.at(self.now + timedelta(seconds=1), lambda: self._finish(base, result))

    def schedule(self, update: ContactScheduleUpdate) -> None:
        self._apply(lambda fx: engine.apply_schedule(self.ctx(fx), update))

    def lists(self, update: DynamicListUpdate) -> None:
        self._apply(lambda fx: engine.apply_dynamic_list(self.ctx(fx), update))

    def run(self, until: datetime) -> None:
        while True:
            if self.telemetry is not None:
                self.sc.telemetry = Telemetry(sampled_at=self.now, values=dict(self.telemetry))
            self._apply(lambda fx: engine.evaluate(self.ctx(fx)))
            due = [
                t
                for t in (
                    engine.next_due(self.sc, self.now),
                    self.queue[0][0] if self.queue else None,
                )
                if t
            ]
            if not due or min(due) > until:
                self.now = until
                return
            self.now = max(self.now, min(due))
            while self.queue and self.queue[0][0] <= self.now:
                _, _, fn = self.queue.pop(0)
                fn()


AOS = T0 + timedelta(hours=1)


def payloads(fx: engine.Effects, event_type: str) -> list[Any]:
    return [o.payload for o in fx.events if o.event_type == event_type]


def tasks_started(sim: Sim) -> list[tuple[str, datetime]]:
    return [
        (p.activity_id, t)
        for t, o in sim.published
        if o.event_type == events.TASK_EXECUTE
        for p in [o.payload]
    ]


def only_contact(sc: Spacecraft, contact_id: str = "C-101-0001") -> ContactExecution:
    found = sc.by_contact_id(contact_id)
    assert found is not None
    return found


# ================================================================ building (TC-01 to TC-05)


@pytest.mark.req("REQ-001")
@pytest.mark.req("REQ-002")
def test_a_contact_is_built_with_its_templates_times(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    fx = engine.Effects()
    engine.apply_schedule(engine.Ctx(sc, catalog, T0, new_id, fx), schedule(contact(1, AOS)))
    built = only_contact(sc)
    assert built.state == "scheduled"
    assert built.start_at == AOS - timedelta(minutes=2)
    assert built.stop_at == built.los + timedelta(minutes=2)
    assert built.window_start == AOS + timedelta(seconds=60)
    assert built.window_end == built.los - timedelta(seconds=60)
    times = {a.activity_id: (a.earliest_start - AOS).total_seconds() for a in built.activities}
    assert times == {
        "gep-check": -30,
        "tx-on": 30,
        "no-operation": 30,
        "health-check": 30,
        "tx-off": 570,
        "archive-telemetry": 600,
    }
    bounds = {a.activity_id: a.bound for a in built.activities}
    assert bounds["tx-on"] == built.los
    assert bounds["gep-check"] == built.stop_at
    assert fx.events == []  # building publishes nothing


@pytest.mark.req("REQ-009")
def test_an_overlapping_contact_is_rejected_and_one_at_los_accepted(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    first = contact(1, AOS)
    overlapping = contact(2, first.los - timedelta(seconds=1))
    at_los = contact(3, overlapping.los + timedelta(minutes=5))
    after = contact(4, at_los.los)
    fx = engine.Effects()
    engine.apply_schedule(
        engine.Ctx(sc, catalog, T0, new_id, fx), schedule(first, overlapping, at_los, after)
    )
    assert only_contact(sc, "C-101-0002").state == "rejected"
    assert only_contact(sc, "C-101-0004").state == "scheduled"
    rejects = payloads(fx, events.CONTACT_REJECT)
    assert [(r.contact_id, r.overlapped_contact_id, r.reason) for r in rejects] == [
        ("C-101-0002", "C-101-0001", "overlap")
    ]
    alerts = payloads(fx, events.ALERT_RAISE)
    assert [a.code for a in alerts] == ["contact-rejected"]


@pytest.mark.req("REQ-004")
def test_a_contact_type_without_template_is_rejected_with_an_alert(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = Sim(sc, catalog, new_id, T0)
    sim.schedule(schedule(contact(1, AOS, contact_type="unknown-type")))
    sim.run(AOS + timedelta(minutes=20))
    assert only_contact(sc).state == "rejected"
    assert [r.reason for r in sim.of(events.CONTACT_REJECT)] == ["template-missing"]
    assert [a.code for a in sim.of(events.ALERT_RAISE)] == ["template-missing"]
    assert sim.of(events.TASK_EXECUTE) == []
    assert sim.of(events.CONTACT_START) == []


@pytest.mark.req("REQ-003")
@pytest.mark.req("REQ-060")
def test_a_new_schedule_moves_drops_adds_and_leaves_the_active_one(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = Sim(sc, catalog, new_id, T0)
    active, moved, dropped = (
        contact(1, AOS),
        contact(2, AOS + timedelta(hours=2)),
        contact(3, AOS + timedelta(hours=4)),
    )
    sim.schedule(schedule(active, moved, dropped))
    sim.run(AOS)
    assert only_contact(sc, "C-101-0001").phase == "active"
    moved_id = only_contact(sc, "C-101-0002").contact_execution_id
    published = len(sim.published)
    changed_active = contact(1, AOS + timedelta(minutes=1))
    sim.schedule(
        schedule(
            changed_active,
            contact(2, AOS + timedelta(hours=3)),
            contact(5, AOS + timedelta(hours=6)),
            version=2,
        )
    )
    assert only_contact(sc, "C-101-0001").aos == AOS  # active: finishes as it started
    assert only_contact(sc, "C-101-0002").contact_execution_id == moved_id
    assert only_contact(sc, "C-101-0002").aos == AOS + timedelta(hours=3)
    assert only_contact(sc, "C-101-0002").activities[0].earliest_start == AOS + timedelta(
        hours=3, seconds=-30
    )
    dropped_now = only_contact(sc, "C-101-0003")
    assert dropped_now.state == "cancelled"
    assert dropped_now.reason == "schedule-replaced"
    assert dropped_now.cancelled_at == AOS
    assert only_contact(sc, "C-101-0005").state == "scheduled"
    assert sim.published[published:] == []  # nothing published for any of it


@pytest.mark.req("REQ-008")
def test_a_thousand_contacts_build_quickly(catalog: Catalog, new_id: Callable[[], str]) -> None:
    import time

    started = time.perf_counter()
    for scid in range(12):
        sc = Spacecraft(str(100 + scid))
        contacts = [contact(n, AOS + timedelta(minutes=30 * n)) for n in range(84)]
        update = schedule(*contacts, scid=sc.scid)
        engine.apply_schedule(engine.Ctx(sc, catalog, T0, new_id, engine.Effects()), update)
        assert len(sc.contacts) == 84
    assert time.perf_counter() - started < 1.0


def test_a_rejected_contact_that_moves_gets_a_new_contact_execution(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    first = contact(1, AOS)
    fx = engine.Effects()
    engine.apply_schedule(
        engine.Ctx(sc, catalog, T0, new_id, fx),
        schedule(first, contact(2, first.los - timedelta(seconds=1))),
    )
    rejected = only_contact(sc, "C-101-0002")
    fx = engine.Effects()
    engine.apply_schedule(
        engine.Ctx(sc, catalog, T0, new_id, fx), schedule(first, contact(2, first.los), version=2)
    )
    again = only_contact(sc, "C-101-0002")
    assert again.state == "scheduled"
    assert again.contact_execution_id != rejected.contact_execution_id
    assert fx.deleted == {rejected.contact_execution_id}


# ================================================================ running a contact (TC-11 to 17)


def nominal_run(sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str], *lists: str) -> Sim:
    sim = Sim(sc, catalog, new_id, T0)
    sim.schedule(schedule(contact(1, AOS)))
    if lists:
        sim.lists(dynamic_list(*lists))
    return sim


@pytest.mark.req("REQ-030")
@pytest.mark.req("REQ-032")
@pytest.mark.req("REQ-033")
@pytest.mark.req("REQ-037")
@pytest.mark.req("REQ-047")
def test_nominal_contact_with_two_dynamic_activities(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id, "set-heater", "no-operation")
    sim.run(AOS + timedelta(minutes=20))
    ran = only_contact(sc)
    assert sim.times(events.CONTACT_START) == [AOS - timedelta(minutes=2)]
    assert sim.times(events.CONTACT_STOP) == [ran.los + timedelta(minutes=2)]
    started = tasks_started(sim)
    assert [a for a, _ in started] == [
        "gep-check",
        "tx-on",
        "no-operation",
        "health-check",
        "A1",
        "A2",
        "tx-off",
        "archive-telemetry",
    ]
    offsets = [(t - AOS).total_seconds() for _, t in started]
    assert offsets == [-30, 30, 50, 60, 80, 95, 570, 600]
    assert len({e.execution_id for e in sim.of(events.TASK_EXECUTE)}) == 8
    assert [(a.activity_id, a.contact_id) for a in sim.of(events.ACTIVITY_COMPLETE)] == [
        ("A1", "C-101-0001"),
        ("A2", "C-101-0001"),
    ]
    (complete,) = sim.of(events.CONTACT_COMPLETE)
    assert complete.result == "pass"
    assert [(g.activity_id, g.result) for g in complete.activities] == [
        (a, "pass")
        for a in (
            "gep-check",
            "tx-on",
            "no-operation",
            "health-check",
            "tx-off",
            "archive-telemetry",
        )
    ]
    assert [t.result for t in sim.of(events.TASK_COMPLETE)] == ["pass"] * 8
    assert sc.dynamic == []
    assert sc.removed == ["A1", "A2"]
    assert sc.commanding == "free"


@pytest.mark.req("REQ-033")
def test_an_overrun_starts_the_next_activity_late(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    sim.durations["tx-on"] = 40
    sim.run(AOS + timedelta(minutes=20))
    started = dict(tasks_started(sim))
    assert (started["no-operation"] - AOS).total_seconds() == 70
    assert sim.of(events.CONTACT_COMPLETE)[0].result == "pass"


@pytest.mark.req("REQ-022")
@pytest.mark.req("REQ-024")
def test_an_activity_that_no_longer_fits_is_cancelled_without_a_task(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id, "dump-storage")
    sim.durations["A1"] = 500  # runs to the window's end, then is cancelled (bound)
    sim.pass_on_cancel.add("nothing")
    sim.hang.add("A1")
    sim.durations["health-check"] = 20
    # health-check overruns until tx-off can't finish before LOS
    sim.hang.add("health-check")
    sim.run(AOS + timedelta(minutes=20))
    started = [a for a, _ in tasks_started(sim)]
    assert "tx-off" not in started
    assert "archive-telemetry" in started
    (complete,) = sim.of(events.CONTACT_COMPLETE)
    grades = {g.activity_id: (g.result, g.reason) for g in complete.activities}
    assert grades["tx-off"] == ("cancelled", "no longer fits")
    assert grades["health-check"] == ("cancelled", "bound reached")
    assert grades["archive-telemetry"][0] == "pass"
    assert complete.result == "fail"


@pytest.mark.req("REQ-035")
def test_a_dynamic_activity_too_long_for_the_window_stays_listed(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = Sim(sc, catalog, new_id, T0)
    sim.schedule(schedule(contact(1, AOS, minutes=4)))  # window 120 s, from AOS + 60 s
    sim.lists(dynamic_list("thruster-burn", "dump-storage", "set-heater", ids=["H", "LONG", "OK"]))
    sim.run(AOS + timedelta(minutes=10))
    started = [a for a, _ in tasks_started(sim)]
    assert "LONG" not in started
    assert "H" not in started
    assert "OK" in started
    assert [a.activity_id for a in sc.dynamic] == ["H", "LONG"]
    ran = only_contact(sc)
    assert ran.refusals["LONG"] == "no longer fits"
    assert ran.refusals["H"] == "approval-missing"
    assert sim.of(events.CONTACT_COMPLETE)[0].result == "pass"


@pytest.mark.req("REQ-021")
@pytest.mark.req("REQ-024")
def test_a_false_or_stale_constraint_stops_a_start(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id, "spc-load")
    assert sim.telemetry is not None
    sim.telemetry["battery_soc"] = 15
    sim.run(AOS + timedelta(seconds=65))
    health = only_contact(sc).activity("health-check")
    assert health is not None
    assert (health.result, health.reason) == (
        "cancelled",
        "constraint battery_soc >= 20 not met: battery_soc = 15",
    )
    # The last report is 11 s old: stale, the dynamic activity stays listed
    sim.telemetry = None
    sc.telemetry = Telemetry(
        sampled_at=AOS + timedelta(seconds=54), values={"tx_state": "on", "battery_soc": 90}
    )
    sim.run(AOS + timedelta(seconds=120))
    assert [a.activity_id for a in sc.dynamic] == ["A1"]
    reason = only_contact(sc).refusals["A1"]
    assert reason.startswith("constraint battery_soc >= 30 not met: battery_soc = 90 is ")
    assert reason.endswith("s old (limit 10 s)")


@pytest.mark.req("REQ-021")
def test_constraints_against_the_latest_report() -> None:
    now = AOS
    assert (
        check_constraints(["battery_soc >= 20"], None, now)
        == "constraint battery_soc >= 20 not met: battery_soc not reported"
    )
    fresh = Telemetry(sampled_at=now - timedelta(seconds=10), values={"battery_soc": 80})
    assert check_constraints(["battery_soc >= 20"], fresh, now) is None
    stale = Telemetry(sampled_at=now - timedelta(seconds=10.5), values={"battery_soc": 80})
    assert (
        check_constraints(["battery_soc >= 20"], stale, now)
        == "constraint battery_soc >= 20 not met: battery_soc = 80 is 10.5 s old (limit 10 s)"
    )
    assert check_constraints([], None, now) is None
    assert (
        check_constraints(["storage_used_pct > 0"], fresh, now)
        == "constraint storage_used_pct > 0 not met: storage_used_pct not reported"
    )
    on = Telemetry(sampled_at=now, values={"tx_state": "on"})
    assert (
        check_constraints(["tx_state == 'off'"], on, now)
        == "constraint tx_state == 'off' not met: tx_state = 'on'"
    )


@pytest.mark.req("REQ-032")
@pytest.mark.req("REQ-039")
def test_tasks_are_cancelled_at_their_bounds(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id, "set-heater")
    sim.hang.update({"A1", "archive-telemetry"})
    sim.run(AOS + timedelta(minutes=20))
    ran = only_contact(sc)
    cancels = {
        c.task_id: (t, c.reason)
        for t, o in sim.published
        if o.event_type == events.TASK_CANCEL
        for c in [o.payload]
    }
    by_activity = {t.activity_id: t for t in ran.tasks}
    assert cancels[by_activity["A1"].task_id] == (ran.window_end, "bound reached")
    assert cancels[by_activity["archive-telemetry"].task_id] == (ran.stop_at, "bound reached")
    assert by_activity["A1"].result == "cancelled"
    assert by_activity["A1"].reason == "bound reached"
    assert by_activity["archive-telemetry"].result == "cancelled"
    assert [a.activity_id for a in sc.dynamic] == ["A1"]  # relisted


@pytest.mark.req("REQ-032")
def test_a_pass_just_after_the_cancel_counts_as_pass(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id, "set-heater")
    sim.hang.add("A1")
    sim.pass_on_cancel.add("A1")
    sim.run(AOS + timedelta(minutes=20))
    a1 = next(t for t in only_contact(sc).tasks if t.activity_id == "A1")
    assert a1.result == "pass"
    assert [a.activity_id for a in sim.of(events.ACTIVITY_COMPLETE)] == ["A1"]


@pytest.mark.req("REQ-032")
def test_teardown_and_setup_of_two_contacts_overlap(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = Sim(sc, catalog, new_id, T0)
    first = contact(1, AOS)
    second = contact(2, first.los + timedelta(seconds=60))
    sim.schedule(schedule(first, second))
    sim.run(second.los + timedelta(minutes=5))
    started = [
        (o.payload.contact_execution_id, o.payload.activity_id, t)
        for t, o in sim.published
        if o.event_type == events.TASK_EXECUTE
    ]
    second_id = only_contact(sc, "C-101-0002").contact_execution_id
    archive = next(t for c, a, t in started if a == "archive-telemetry" and c != second_id)
    gep = next(t for c, a, t in started if a == "gep-check" and c == second_id)
    assert archive == first.los
    assert gep == second.aos - timedelta(
        seconds=30
    )  # while archive-telemetry (20 s) runs? no: 30 s later
    assert [c.result for c in sim.of(events.CONTACT_COMPLETE)] == ["pass", "pass"]


@pytest.mark.req("REQ-028")
def test_a_spacecraft_task_waits_while_another_execution_commands(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    sc.commanding, sc.commanding_execution_id = "commanded", "elsewhere"
    sim.run(AOS + timedelta(seconds=40))
    assert [a for a, _ in tasks_started(sim)] == ["gep-check"]
    fx = engine.Effects()
    engine.on_finish(
        engine.Ctx(sc, catalog, sim.now, new_id, fx),
        TaskFinish(
            scid="101", task_id="t", execution_id="elsewhere", result="pass", step=1, message="m"
        ),
    )
    assert sc.commanding == "free"
    sim.run(AOS + timedelta(seconds=41))
    assert [a for a, _ in tasks_started(sim)][-1] == "tx-on"


def test_an_event_of_an_execution_that_isnt_current_is_ignored(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    sim.hang.add("gep-check")
    sim.run(AOS - timedelta(seconds=29))
    task = only_contact(sc).tasks[0]
    task.current_execution_id = "a-retry"
    fx = engine.Effects()
    finish = TaskFinish(
        scid="101",
        task_id=task.task_id,
        execution_id=task.executions[0],
        result="pass",
        step=2,
        message="m",
    )
    engine.on_finish(engine.Ctx(sc, catalog, sim.now, new_id, fx), finish)
    assert not task.complete
    assert fx.events == []


@pytest.mark.req("REQ-005")
def test_an_invalid_dynamic_activity_is_never_started(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id, "no-such-procedure", "set-heater")
    sim.run(AOS + timedelta(minutes=20))
    assert [a.code for a in sim.of(events.ALERT_RAISE)] == ["activity-invalid"]
    started = [a for a, _ in tasks_started(sim)]
    assert "A1" not in started
    assert "A2" in started
    sim.lists(dynamic_list("no-such-procedure", version=2))
    assert len(sim.of(events.ALERT_RAISE)) == 1  # once per activity


def test_a_failed_dynamic_activity_is_relisted_and_not_retried_in_the_contact(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id, "set-heater")
    sim.results["A1"] = "fail"
    sim.run(AOS + timedelta(minutes=20))
    assert [a for a, _ in tasks_started(sim)].count("A1") == 1
    assert [a.state for a in sc.dynamic] == ["listed"]
    assert sim.of(events.ACTIVITY_COMPLETE) == []
    complete = sim.of(events.TASK_COMPLETE)
    a1 = next(c for c in complete if c.activity_id == "A1")
    assert (a1.result, a1.failed_step) == ("fail", 2)
    assert sim.of(events.CONTACT_COMPLETE)[0].result == "fail"


def test_a_removal_while_executing_takes_effect_when_the_task_completes(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id, "dump-storage")
    sim.results["A1"] = "fail"
    sim.run(AOS + timedelta(seconds=90))
    assert sc.dynamic[0].state == "executing"
    sim.lists(dynamic_list(version=2))
    assert sc.dynamic[0].removal_requested
    sim.run(AOS + timedelta(minutes=20))
    assert sc.dynamic == []
    sim.lists(dynamic_list("dump-storage", version=1))  # an older list doesn't bring it back
    assert sc.dynamic == []


def test_a_finished_dynamic_activity_does_not_come_back_with_an_older_list(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id, "set-heater")
    sim.run(AOS + timedelta(minutes=20))
    sim.lists(
        dynamic_list("set-heater", version=2)
    )  # published before the admin saw activity.complete
    assert sc.dynamic == []
    sim.lists(dynamic_list(version=3))
    assert sc.removed == []


def test_contact_stop_completes_unfinished_tasks_and_grades(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    sim.hang.add("health-check")
    sim.queue.clear()
    sim.run(AOS + timedelta(minutes=20))
    (complete,) = sim.of(events.CONTACT_COMPLETE)
    assert complete.result == "fail"
    assert {g.activity_id: g.result for g in complete.activities}["archive-telemetry"] == "pass"


def test_a_template_change_rebuilds_upcoming_contacts_and_a_retired_template_rejects(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    fx = engine.Effects()
    engine.apply_schedule(
        engine.Ctx(sc, catalog, T0, new_id, fx),
        schedule(contact(1, AOS), contact(2, AOS + timedelta(hours=1), contact_type="later")),
    )
    assert only_contact(sc, "C-101-0002").state == "rejected"
    later = TemplateUpdate.model_validate(NOMINAL | {"contact_type": "later"})
    catalog.templates["later"] = Template("later", 1, later)
    fx = engine.Effects()
    engine.apply_catalog(engine.Ctx(sc, catalog, T0, new_id, fx), contact_type="later")
    assert only_contact(sc, "C-101-0002").state == "scheduled"
    catalog.templates["nominal"].retired = True
    fx = engine.Effects()
    engine.apply_catalog(engine.Ctx(sc, catalog, T0, new_id, fx), contact_type="nominal")
    assert only_contact(sc, "C-101-0001").state == "rejected"
    assert [a.code for a in payloads(fx, events.ALERT_RAISE)] == ["template-missing"]


@pytest.mark.req("REQ-007")
def test_a_retired_procedure_makes_upcoming_activities_invalid(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    fx = engine.Effects()
    engine.apply_schedule(engine.Ctx(sc, catalog, T0, new_id, fx), schedule(contact(1, AOS)))
    catalog.procedures["health-check"].retired = True
    fx = engine.Effects()
    engine.apply_catalog(engine.Ctx(sc, catalog, T0, new_id, fx), procedure_id="health-check")
    activity = only_contact(sc).activity("health-check")
    assert activity is not None
    assert activity.invalid
    assert [o.code for o in payloads(fx, events.ALERT_RAISE)] == ["activity-invalid"]


# ================================================================ watchdog and prompts (inc 5)


def _base(task: Any) -> dict[str, str]:
    return {"scid": "101", "task_id": task.task_id, "execution_id": task.current_execution_id}


def _gep_start() -> datetime:
    return AOS - timedelta(seconds=30)


@pytest.mark.req("REQ-031")
@pytest.mark.tc("TC-41")
def test_the_watchdog_stalls_a_task_that_never_begins_and_recovers_it(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    sim.silent.add("gep-check")
    sim.run(_gep_start() + timedelta(seconds=29))
    assert sim.of(events.TASK_STALL) == []
    sim.run(_gep_start() + timedelta(seconds=45))
    stalls = sim.of(events.TASK_STALL)
    assert [(s.waiting_for, s.since) for s in stalls] == [("begin", _gep_start())]
    assert sim.times(events.TASK_STALL) == [_gep_start() + timedelta(seconds=30)]
    task = only_contact(sc).tasks[0]
    assert task.state == "starting.stalled"
    assert task.waiting_for == "begin"
    assert not task.complete  # a stall isn't a failure
    sim.run(_gep_start() + timedelta(seconds=120))
    assert len(sim.of(events.TASK_STALL)) == 1  # once per stall
    fx = engine.Effects()
    engine.on_begin(sim.ctx(fx), TaskBegin(**_base(task), step_count=2))
    recovers = payloads(fx, events.TASK_RECOVER)
    assert [(r.task_id, r.since) for r in recovers] == [(task.task_id, _gep_start())]
    assert task.state == "running.executing"
    assert not task.stalled


@pytest.mark.req("REQ-031")
@pytest.mark.tc("TC-41")
def test_a_task_without_progress_stalls_and_progress_recovers_it(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    sim.hang.add("gep-check")
    sim.run(_gep_start() + timedelta(seconds=31))
    task = only_contact(sc).tasks[0]
    assert task.state == "running.stalled"
    assert [s.waiting_for for s in sim.of(events.TASK_STALL)] == ["advance"]
    sim.now = _gep_start() + timedelta(seconds=40)
    fx = engine.Effects()
    engine.on_advance(sim.ctx(fx), TaskAdvance(**_base(task), step=1, step_count=2))
    assert len(payloads(fx, events.TASK_RECOVER)) == 1
    assert task.state == "running.executing"
    sim.run(_gep_start() + timedelta(seconds=69))
    assert len(sim.of(events.TASK_STALL)) == 1  # the watchdog restarted at the progress
    sim.run(_gep_start() + timedelta(seconds=71))
    assert len(sim.of(events.TASK_STALL)) == 2


@pytest.mark.req("REQ-031")
def test_a_stalled_task_completing_publishes_no_recover_and_the_bound_still_applies(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    sim.hang.add("tx-on")
    sim.deaf.add("tx-on")
    contact_ = only_contact(sc)
    sim.run(contact_.los - timedelta(seconds=1))
    task = next(t for t in contact_.tasks if t.activity_id == "tx-on")
    assert task.state == "running.stalled"
    sim.run(contact_.los + timedelta(seconds=1))
    assert [c.reason for c in sim.of(events.TASK_CANCEL)] == ["bound reached"]
    assert task.state == "cancelling.waiting"
    sim.run(contact_.los + timedelta(seconds=31))
    assert [s.waiting_for for s in sim.of(events.TASK_STALL)] == ["advance", "finish"]
    assert task.state == "cancelling.stalled"
    fx = engine.Effects()
    finish = TaskFinish(**_base(task), result="cancelled", step=0, message="cancelled")
    engine.on_finish(sim.ctx(fx), finish)
    assert task.complete
    assert payloads(fx, events.TASK_RECOVER) == []
    assert sim.of(events.TASK_RECOVER) == []


@pytest.mark.req("REQ-042")
@pytest.mark.req("REQ-031")
def test_a_prompt_is_published_and_the_task_isnt_stalled_while_prompting(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    sim.hang.add("gep-check")
    sim.run(_gep_start() + timedelta(seconds=5))
    task = only_contact(sc).tasks[0]
    fx = engine.Effects()
    prompt = TaskPrompt(**_base(task), prompt_id="P-1", failed_step=1, text="Retry step 1?")
    engine.on_prompt(sim.ctx(fx), prompt)
    notices = payloads(fx, events.TASK_PROMPT)
    assert [(n.prompt_id, n.failed_step, n.text) for n in notices] == [("P-1", 1, "Retry step 1?")]
    assert events.topic_for(events.TASK_PROMPT) == "passplan.task.v1"
    assert task.prompt_open
    assert (task.prompt_id, task.prompt_text, task.prompt_failed_step) == (
        "P-1",
        "Retry step 1?",
        1,
    )
    sim.run(_gep_start() + timedelta(seconds=120))
    assert sim.of(events.TASK_STALL) == []
    assert task.state == "running.prompting"


@pytest.mark.req("REQ-031")
def test_a_prompt_after_a_stall_recovers_it(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    sim.hang.add("gep-check")
    sim.run(_gep_start() + timedelta(seconds=40))
    task = only_contact(sc).tasks[0]
    assert task.stalled
    fx = engine.Effects()
    prompt = TaskPrompt(**_base(task), prompt_id="P-2", text="Go on?")
    engine.on_prompt(sim.ctx(fx), prompt)
    assert [o.event_type for o in fx.events] == [events.TASK_RECOVER, events.TASK_PROMPT]
    assert task.state == "running.prompting"
    # stall, recover and prompt carry the task's own trace, like its other events
    stall = [o for _, o in sim.published if o.event_type == events.TASK_STALL]
    assert {trace_of(o) for o in [*stall, *fx.events]} == {task.trace_id}


def test_a_prompt_during_a_cancel_isnt_published(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    sim.hang.add("tx-on")
    sim.deaf.add("tx-on")
    contact_ = only_contact(sc)
    sim.run(contact_.los + timedelta(seconds=1))
    task = next(t for t in contact_.tasks if t.activity_id == "tx-on")
    assert m_top(task.state) == "cancelling"
    fx = engine.Effects()
    engine.on_prompt(sim.ctx(fx), TaskPrompt(**_base(task), prompt_id="P-3", text="x"))
    assert payloads(fx, events.TASK_PROMPT) == []


def m_top(state: str) -> str:
    return state.split(".", 1)[0]


# ================================================================ deletion and forecast flag


@pytest.mark.req("REQ-052")
@pytest.mark.tc("TC-43")
def test_a_finished_contact_is_deleted_seven_simulated_days_after_it_stopped(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    contact_ = only_contact(sc)
    sim.run(contact_.stop_at + timedelta(days=6, hours=23))
    assert contact_.state.startswith("complete")
    assert sc.by_contact_id("C-101-0001") is not None
    assert engine.next_due(sc, sim.now) == contact_.stop_at + timedelta(days=7)
    fx = engine.Effects()
    sim.now = contact_.stop_at + timedelta(days=7)
    engine.evaluate(sim.ctx(fx))
    assert sc.by_contact_id("C-101-0001") is None
    assert fx.deleted == {contact_.contact_execution_id}
    assert fx.events == []


@pytest.mark.req("REQ-055")
def test_changes_that_affect_the_forecast_flag_it(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    fx = engine.Effects()
    engine.apply_schedule(engine.Ctx(sc, catalog, T0, new_id, fx), schedule(contact(1, AOS)))
    assert fx.forecast
    fx = engine.Effects()
    engine.apply_dynamic_list(engine.Ctx(sc, catalog, T0, new_id, fx), dynamic_list("set-heater"))
    assert fx.forecast
    sim = Sim(sc, catalog, new_id, T0)
    sim.hang.add("gep-check")
    sim.run(_gep_start() + timedelta(seconds=1))
    task = only_contact(sc).tasks[0]
    fx = engine.Effects()
    engine.on_advance(sim.ctx(fx), TaskAdvance(**_base(task), step=1, step_count=2))
    assert not fx.forecast  # progress alone doesn't change the forecast
    fx = engine.Effects()
    finish = TaskFinish(**_base(task), result="pass", step=2, message="done")
    engine.on_finish(sim.ctx(fx), finish)
    assert fx.forecast


# ================================================================ forecasts (REQ-055, REQ-056)


def _offsets(update: Any, contact_index: int = 0) -> list[tuple[str, str, float | None]]:
    """(activity, kind, start in seconds from the contact's AOS) of one forecast contact."""
    fc = update.contacts[contact_index]
    return [
        (
            a.activity_id,
            a.kind,
            (a.projected_start - fc.aos).total_seconds() if a.projected_start else None,
        )
        for a in fc.activities
    ]


@pytest.mark.req("REQ-055")
@pytest.mark.tc("TC-42")
def test_the_forecast_projects_template_and_dynamic_activities(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    ctx = engine.Ctx(sc, catalog, T0, new_id)
    engine.apply_schedule(ctx, schedule(contact(1, AOS), contact(2, AOS + timedelta(hours=2))))
    engine.apply_dynamic_list(
        ctx, dynamic_list("set-heater", "dump-storage", "thruster-burn", "no-such-procedure")
    )
    update = forecast.compute(sc, catalog, T0)
    assert (update.scid, update.computed_at, update.truncated) == ("101", T0, False)
    assert (update.schedule_version, update.list_version) == (1, 1)
    assert [c.contact_id for c in update.contacts] == ["C-101-0001", "C-101-0002"]
    assert _offsets(update) == [
        ("gep-check", "template", -30),
        ("tx-on", "template", 30),
        ("no-operation", "template", 50),
        ("health-check", "template", 60),
        ("A1", "dynamic", 80),
        ("A2", "dynamic", 95),
        ("tx-off", "template", 570),
        ("archive-telemetry", "template", 600),
    ]
    first = update.contacts[0]
    a2 = next(a for a in first.activities if a.activity_id == "A2")
    assert a2.projected_end is not None
    assert a2.projected_start is not None
    assert (a2.projected_end - a2.projected_start).total_seconds() == 120
    scopes = {a.activity_id: a.scope for a in first.activities}
    assert (scopes["gep-check"], scopes["tx-on"], scopes["A2"]) == (
        "ground",
        "spacecraft",
        "spacecraft",
    )
    assert first.dynamic_window_start == AOS + timedelta(seconds=60)
    # each dynamic activity is projected once: the second contact has templates only
    assert [k for _, k, _ in _offsets(update, 1)] == ["template"] * 6
    assert update.contacts[1].state == "scheduled"


@pytest.mark.req("REQ-055")
def test_the_forecast_explains_activities_that_cant_run(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    ctx = engine.Ctx(sc, catalog, T0, new_id)
    engine.apply_schedule(ctx, schedule(contact(1, AOS, minutes=3)))
    del catalog.procedures["no-operation"]
    built = only_contact(sc)
    tx_off = next(a for a in built.activities if a.activity_id == "tx-off")
    tx_off.hazardous = True
    update = forecast.compute(sc, catalog, T0)
    rows = {a.activity_id: a for a in update.contacts[0].activities}
    assert rows["no-operation"].reason == "procedure no-operation doesn't exist"
    assert rows["no-operation"].projected_start is None
    assert (rows["tx-off"].reason, rows["tx-off"].approval) == ("approval-missing", "required")
    assert rows["tx-on"].projected_start == AOS + timedelta(seconds=30)
    # a 3-minute contact: health-check (20 s) still fits, the dynamic window is too short
    assert all(a.kind == "template" for a in update.contacts[0].activities)


@pytest.mark.req("REQ-055")
def test_a_manual_dynamic_list_projects_no_dynamic_activities(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    ctx = engine.Ctx(sc, catalog, T0, new_id)
    engine.apply_schedule(ctx, schedule(contact(1, AOS)))
    engine.apply_dynamic_list(ctx, dynamic_list("set-heater"))
    sc.dynamic_list_mode = "manual"
    update = forecast.compute(sc, catalog, T0)
    assert all(a.kind == "template" for a in update.contacts[0].activities)


@pytest.mark.req("REQ-055")
@pytest.mark.req("REQ-056")
def test_the_forecast_of_an_active_contact_leaves_out_what_is_done(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id, "set-heater")
    sim.hang.add("no-operation")
    sim.run(AOS + timedelta(seconds=55))
    update = forecast.compute(sc, catalog, sim.now)
    fc = update.contacts[0]
    assert fc.state == "active"
    rows = [(a.activity_id, a.running) for a in fc.activities]
    assert rows[0] == ("no-operation", True)
    assert "gep-check" not in [a for a, _ in rows]
    assert "tx-on" not in [a for a, _ in rows]
    running = fc.activities[0]
    assert running.projected_start == AOS + timedelta(seconds=50)
    assert running.projected_end == AOS + timedelta(seconds=60)
    assert [a for a, _ in rows[1:]] == ["health-check", "A1", "tx-off", "archive-telemetry"]
    health = fc.activities[1]
    assert health.projected_start == AOS + timedelta(seconds=60)


@pytest.mark.req("REQ-055")
def test_the_forecast_is_capped(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    contacts = [contact(n, AOS + timedelta(minutes=30 * n)) for n in range(1, 103)]
    engine.apply_schedule(engine.Ctx(sc, catalog, T0, new_id), schedule(*contacts))
    update = forecast.compute(sc, catalog, T0)
    assert update.truncated
    assert len(update.contacts) == forecast.MAX_CONTACTS


# ================================================================ hand-over, traces and logs


def hanging_tx_on(sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]) -> Sim:
    """A Nominal contact run until tx-on has been executing for 10 s (it never finishes)."""
    sim = nominal_run(sc, catalog, new_id)
    sim.hang.add("tx-on")
    sim.run(AOS + timedelta(seconds=40))
    return sim


def finish_of(sim: Sim, activity_id: str) -> TaskFinish:
    (execute,) = [e for e in sim.of(events.TASK_EXECUTE) if e.activity_id == activity_id]
    return TaskFinish(
        scid=execute.scid,
        task_id=execute.task_id,
        execution_id=execute.execution_id,
        result="pass",
        step=2,
        message="completed 2 steps",
    )


@pytest.mark.req("REQ-030")
def test_the_next_task_starts_in_the_same_change_as_the_completion(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    """Issue #23: the consumer applies task.finish and evaluates in one change, so the next
    task.execute is staged with the task.complete, not on a later evaluation."""
    from passplan_executive.service import _apply_then_evaluate

    sim = hanging_tx_on(sc, catalog, new_id)
    fx = engine.Effects()
    _apply_then_evaluate(engine.on_finish, finish_of(sim, "tx-on"), sim.ctx(fx))
    assert [(o.event_type, getattr(o.payload, "activity_id", None)) for o in fx.events] == [
        (events.TASK_COMPLETE, "tx-on"),
        (events.TASK_EXECUTE, "no-operation"),
    ]


TRACEPARENT = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-01$")


def trace_of(out: engine.Outgoing) -> str:
    assert out.traceparent is not None
    match = TRACEPARENT.match(out.traceparent)
    assert match is not None
    return match.group(1)


def test_every_task_has_its_own_trace_on_all_its_events(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    """Issue #22: each task gets a trace; task.execute, task.complete and activity.complete
    carry it, whatever context the evaluation runs in."""
    sim = nominal_run(sc, catalog, new_id, "set-heater", "no-operation")
    sim.run(AOS + timedelta(minutes=20))
    by_task: dict[str, set[str]] = {}
    for _, out in sim.published:
        task_id = getattr(out.payload, "task_id", None)
        if task_id is not None:
            by_task.setdefault(task_id, set()).add(trace_of(out))
    assert len(by_task) == 8
    assert all(len(traces) == 1 for traces in by_task.values())
    assert len({t for traces in by_task.values() for t in traces}) == 8
    spans = [out.traceparent for _, out in sim.published if out.traceparent]
    assert len(set(spans)) == len(spans)  # a new span for each event


def test_a_restarted_executive_keeps_and_sets_task_traces(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    """Issue #22: the trace ID is saved with the task; after a reload the task's cancel and
    the next task.execute still carry a trace (the old task's own, and a new one)."""
    sim = hanging_tx_on(sc, catalog, new_id)
    ran = only_contact(sc)
    tx_on = next(t for t in ran.tasks if t.activity_id == "tx-on")
    (execute,) = [o for _, o in sim.published if getattr(o.payload, "activity_id", "") == "tx-on"]
    ran.tasks = [store._task_from_row(store._task_row(t)) for t in ran.tasks]  # reloaded
    assert next(t for t in ran.tasks if t.activity_id == "tx-on").trace_id == tx_on.trace_id
    before = len(sim.published)
    sim.run(tx_on.bound + timedelta(seconds=5))
    after = [o for _, o in sim.published[before:]]
    cancel = next(o for o in after if o.event_type == events.TASK_CANCEL)
    assert trace_of(cancel) == trace_of(execute)
    following = next(o for o in after if o.event_type == events.TASK_EXECUTE)
    assert trace_of(following) != trace_of(execute)


def test_a_task_saved_without_a_trace_gets_one(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = hanging_tx_on(sc, catalog, new_id)
    ran = only_contact(sc)
    tx_on = next(t for t in ran.tasks if t.activity_id == "tx-on")
    tx_on.trace_id = None
    fx = engine.Effects()
    engine.on_finish(sim.ctx(fx), finish_of(sim, "tx-on"))
    (complete,) = [o for o in fx.events if o.event_type == events.TASK_COMPLETE]
    assert trace_of(complete) == tx_on.trace_id
    assert ran.contact_execution_id in fx.contacts


def test_the_outbox_stamps_a_task_trace_before_the_current_one(
    monkeypatch: pytest.MonkeyPatch, sc: Spacecraft
) -> None:
    staged: list[Any] = []

    async def stage(connection: Any, topic: str, key: str, event: Any) -> None:
        staged.append(event)

    monkeypatch.setattr(store, "stage_event", stage)
    fx = engine.Effects()
    alert = AlertRaise(
        scid="101", alert_id="a-1", code="template-missing", severity="warning", message="m"
    )
    fx.emit(events.ALERT_RAISE, alert)
    fx.emit(events.ALERT_RAISE, alert, "00-" + "a" * 32 + "-" + "b" * 16 + "-01")
    asyncio.run(store.save(None, sc, fx, T0))  # type: ignore[arg-type]
    assert staged[0].traceparent is None  # no current span in a unit test
    assert staged[1].traceparent == "00-" + "a" * 32 + "-" + "b" * 16 + "-01"


@pytest.mark.parametrize(
    ("reason", "code"),
    [
        ("bound reached", "bound-reached"),
        ("contact stopped", "contact-stopped"),
        ("no longer fits", "no-longer-fits"),
        ("approval-missing", "approval-missing"),
        ("constraint battery_soc >= 20 not met: battery_soc = 10", "constraint-false"),
        ("command not verified within 30 s", "not-verified"),
        ("condition not met within 45 s", "condition-not-met"),
        ("script error: KeyError", "script-error"),
        ("script unavailable", "script-unavailable"),
        ("injected failure at step 3", "step-failed"),
        ("Something Else: 42", "something-else"),
        ("42", "42"),
        ("!!", "other"),
        (None, None),
    ],
)
def test_reasons_are_logged_as_short_codes(reason: str | None, code: str | None) -> None:
    assert reason_code(reason) == code


VARIABLE_IN_MESSAGE = re.compile(r"\d|://|\[[^\]]*\]|'[^']*'|\"[^\"]*\"")
CODE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


def test_log_messages_are_constant_and_reasons_are_codes(
    caplog: pytest.LogCaptureFixture, sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    """Issue #21 (TC-56): no variable data in ``message``; ``event.reason`` a short code."""
    caplog.set_level(logging.DEBUG, logger="passplan_executive")
    sim = Sim(sc, catalog, new_id, T0)
    sim.schedule(
        schedule(
            contact(1, AOS),
            contact(2, AOS + timedelta(minutes=5)),
            contact(3, AOS + timedelta(hours=2), contact_type="missing"),
        )
    )
    sim.lists(dynamic_list("set-heater", "no-such-procedure"))
    sim.results["health-check"] = "fail"
    sim.hang.add("tx-off")
    sim.run(AOS + timedelta(minutes=20))
    records = [r for r in caplog.records if r.name.startswith("passplan_executive")]
    reasons = {r.__dict__["event.reason"] for r in records if "event.reason" in r.__dict__}
    assert {"template-missing", "contact-rejected", "bound-reached", "fail-at-step"} <= reasons
    assert all(CODE.match(reason) for reason in reasons), reasons
    assert [r.msg for r in records if VARIABLE_IN_MESSAGE.search(r.getMessage())] == []
