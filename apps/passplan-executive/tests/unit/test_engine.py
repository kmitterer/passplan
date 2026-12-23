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
    CloudEvent,
    ContactScheduleUpdate,
    DynamicListUpdate,
    Horizon,
    ListedActivity,
    ProcedureUpdate,
    ScheduledContact,
    SpacecraftStateReport,
    TaskAdvance,
    TaskBegin,
    TaskCancel,
    TaskExecute,
    TaskFinish,
    TaskPrompt,
    TemplateRetire,
    TemplateUpdate,
    events,
)
from passplan_executive import engine, forecast, operator_requests, service, store
from passplan_executive.domain import (
    APPROVAL_LEAD,
    Catalog,
    ContactExecution,
    DynamicApproval,
    Procedure,
    Spacecraft,
    Telemetry,
    Template,
    UploadedLoad,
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
        contact_id=f"c-000001010000{n:04d}",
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

    def request(self, fn: Callable[[engine.Ctx], Any]) -> Any:
        """An operator request at ``now``, published like any other change."""
        results: list[Any] = []
        if self.telemetry is not None:
            self.sc.telemetry = Telemetry(sampled_at=self.now, values=dict(self.telemetry))
        self._apply(lambda fx: results.append(fn(self.ctx(fx))))
        return results[0]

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


def only_contact(sc: Spacecraft, contact_id: str = "c-0000010100000001") -> ContactExecution:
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
    assert only_contact(sc, "c-0000010100000002").state == "rejected"
    assert only_contact(sc, "c-0000010100000004").state == "scheduled"
    rejects = payloads(fx, events.CONTACT_REJECT)
    assert [(r.contact_id, r.overlapped_contact_id, r.reason) for r in rejects] == [
        ("c-0000010100000002", "c-0000010100000001", "overlap")
    ]
    alerts = payloads(fx, events.ALERT_RAISE)
    assert [a.code for a in alerts] == ["contact-rejected"]


# ---------------------------------------------------------------- overlap re-check (BD-105)


def overlapped(sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]) -> ScheduledContact:
    """Schedule 1: contact 1, and contact 2 rejected for overlapping it. Contact 2."""
    first = contact(1, AOS)
    second = contact(2, first.los - timedelta(minutes=1))
    engine.apply_schedule(engine.Ctx(sc, catalog, T0, new_id), schedule(first, second))
    assert only_contact(sc, "c-0000010100000002").state == "rejected"
    return second


@pytest.mark.req("REQ-009")
def test_a_contact_rejected_for_an_overlap_comes_back_when_the_overlap_is_gone(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    second = overlapped(sc, catalog, new_id)
    old = only_contact(sc, "c-0000010100000002").contact_execution_id
    fx = engine.Effects()
    engine.apply_schedule(engine.Ctx(sc, catalog, T0, new_id, fx), schedule(second, version=2))
    back = only_contact(sc, "c-0000010100000002")
    assert (back.state, back.schedule_version) == ("scheduled", 2)
    assert back.contact_execution_id != old
    assert back.activities  # built from the template
    assert old in fx.deleted
    assert fx.events == []  # nothing is published for the replacement


@pytest.mark.req("REQ-009")
def test_a_contact_that_still_overlaps_stays_rejected(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    second = overlapped(sc, catalog, new_id)
    old = only_contact(sc, "c-0000010100000002").contact_execution_id
    fx = engine.Effects()
    engine.apply_schedule(
        engine.Ctx(sc, catalog, T0, new_id, fx), schedule(contact(1, AOS), second, version=2)
    )
    still = only_contact(sc, "c-0000010100000002")
    assert (still.contact_execution_id, still.state) == (old, "rejected")
    assert still.schedule_version == 2  # in the latest schedule
    assert old in fx.contacts
    assert payloads(fx, events.CONTACT_REJECT) == []  # rejected once
    assert only_contact(sc, "c-0000010100000001").state == "scheduled"  # never flipped


@pytest.mark.req("REQ-009")
def test_a_contact_whose_start_has_passed_stays_rejected(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    second = overlapped(sc, catalog, new_id)
    old = only_contact(sc, "c-0000010100000002").contact_execution_id
    late = second.aos - timedelta(minutes=2) + timedelta(seconds=1)  # after its contact.start
    engine.apply_schedule(engine.Ctx(sc, catalog, late, new_id), schedule(second, version=2))
    still = only_contact(sc, "c-0000010100000002")
    assert (still.contact_execution_id, still.state) == (old, "rejected")


@pytest.mark.req("REQ-009")
def test_two_restored_contacts_that_overlap_leave_the_later_rejected_again(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    long = contact(1, AOS, minutes=30)
    b = contact(2, AOS + timedelta(minutes=5))
    c = contact(3, AOS + timedelta(minutes=10))
    engine.apply_schedule(engine.Ctx(sc, catalog, T0, new_id), schedule(long, b, c))
    assert [only_contact(sc, f"c-000001010000000{n}").state for n in (2, 3)] == ["rejected"] * 2
    fx = engine.Effects()
    engine.apply_schedule(engine.Ctx(sc, catalog, T0, new_id, fx), schedule(b, c, version=2))
    assert only_contact(sc, "c-0000010100000002").state == "scheduled"
    assert only_contact(sc, "c-0000010100000003").state == "rejected"
    rejects = payloads(fx, events.CONTACT_REJECT)
    assert [(r.contact_id, r.overlapped_contact_id) for r in rejects] == [
        ("c-0000010100000003", "c-0000010100000002")
    ]


@pytest.mark.req("REQ-009")
def test_a_contact_left_out_of_the_latest_schedule_is_not_restored(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    overlapped(sc, catalog, new_id)
    old = only_contact(sc, "c-0000010100000002").contact_execution_id
    engine.apply_schedule(engine.Ctx(sc, catalog, T0, new_id), schedule(version=2))
    assert only_contact(sc, "c-0000010100000002").contact_execution_id == old
    assert only_contact(sc, "c-0000010100000002").state == "rejected"


@pytest.mark.req("REQ-009")
def test_a_catalog_change_rechecks_overlap_rejections(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    later = TemplateUpdate.model_validate(NOMINAL | {"contact_type": "later"})
    catalog.templates["later"] = Template("later", 1, later)
    first = contact(1, AOS)
    second = contact(2, first.los - timedelta(minutes=1), contact_type="later")
    engine.apply_schedule(engine.Ctx(sc, catalog, T0, new_id), schedule(first, second))
    assert only_contact(sc, "c-0000010100000002").state == "rejected"
    catalog.templates["nominal"].retired = True  # contact 1 is rejected: template-missing
    fx = engine.Effects()
    engine.apply_catalog(engine.Ctx(sc, catalog, T0, new_id, fx), contact_type="nominal")
    assert only_contact(sc, "c-0000010100000001").state == "rejected"
    assert only_contact(sc, "c-0000010100000002").state == "scheduled"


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
    assert only_contact(sc, "c-0000010100000001").phase == "active"
    moved_id = only_contact(sc, "c-0000010100000002").contact_execution_id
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
    assert only_contact(sc, "c-0000010100000001").aos == AOS  # active: finishes as it started
    assert only_contact(sc, "c-0000010100000002").contact_execution_id == moved_id
    assert only_contact(sc, "c-0000010100000002").aos == AOS + timedelta(hours=3)
    assert only_contact(sc, "c-0000010100000002").activities[0].earliest_start == AOS + timedelta(
        hours=3, seconds=-30
    )
    dropped_now = only_contact(sc, "c-0000010100000003")
    assert dropped_now.state == "cancelled"
    assert dropped_now.reason == "schedule-replaced"
    assert dropped_now.cancelled_at == AOS
    assert only_contact(sc, "c-0000010100000005").state == "scheduled"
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
    rejected = only_contact(sc, "c-0000010100000002")
    fx = engine.Effects()
    engine.apply_schedule(
        engine.Ctx(sc, catalog, T0, new_id, fx), schedule(first, contact(2, first.los), version=2)
    )
    again = only_contact(sc, "c-0000010100000002")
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
        ("A1", "c-0000010100000001"),
        ("A2", "c-0000010100000001"),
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
    second_id = only_contact(sc, "c-0000010100000002").contact_execution_id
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
    assert only_contact(sc, "c-0000010100000002").state == "rejected"
    later = TemplateUpdate.model_validate(NOMINAL | {"contact_type": "later"})
    catalog.templates["later"] = Template("later", 1, later)
    fx = engine.Effects()
    engine.apply_catalog(engine.Ctx(sc, catalog, T0, new_id, fx), contact_type="later")
    assert only_contact(sc, "c-0000010100000002").state == "scheduled"
    catalog.templates["nominal"].retired = True
    fx = engine.Effects()
    engine.apply_catalog(engine.Ctx(sc, catalog, T0, new_id, fx), contact_type="nominal")
    assert only_contact(sc, "c-0000010100000001").state == "rejected"
    assert [a.code for a in payloads(fx, events.ALERT_RAISE)] == ["template-missing"]


@pytest.mark.req("REQ-007")
@pytest.mark.tc("TC-06")
def test_a_catalog_change_leaves_the_active_contact_unchanged(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = Sim(sc, catalog, new_id, T0)
    sim.schedule(schedule(contact(1, AOS), contact(2, AOS + timedelta(hours=2))))
    sim.run(AOS + timedelta(seconds=10))
    active, upcoming = (
        only_contact(sc, "c-0000010100000001"),
        only_contact(sc, "c-0000010100000002"),
    )
    assert (active.phase, upcoming.phase) == ("active", "scheduled")
    before = repr(active)
    catalog.procedures["health-check"].retired = True
    fx = engine.Effects()
    engine.apply_catalog(engine.Ctx(sc, catalog, sim.now, new_id, fx), procedure_id="health-check")
    assert repr(active) == before
    later = upcoming.activity("health-check")
    assert later is not None
    assert later.invalid
    assert fx.forecast


@pytest.mark.req("REQ-007")
def test_the_latest_catalog_event_wins_even_with_an_older_version() -> None:
    """A template or procedure file put back to an older version (a revert) is followed:
    passplan-administrator is the only producer and a key's events stay in order (D-31)."""
    executive = service.Executive(None, None, None)  # type: ignore[arg-type]

    def apply(event_type: str, payload: Any) -> None:
        event = CloudEvent.build(
            type=event_type, source="passplan-administrator", time=T0, data=payload
        )
        executive._catalog_change(event)

    changed = TemplateUpdate.model_validate({**NOMINAL, "version": 2, "description": "v2"})
    apply(events.TEMPLATE_UPDATE, changed)
    apply(events.TEMPLATE_UPDATE, TemplateUpdate.model_validate(NOMINAL))
    template = executive.catalog.templates["nominal"]
    assert (template.version, template.document.description) == (1, "Nominal contact")
    newer = procedure_update("tx-off").model_copy(update={"version": 3})
    apply(events.PROCEDURE_UPDATE, newer)
    apply(events.PROCEDURE_UPDATE, procedure_update("tx-off"))
    assert executive.catalog.procedures["tx-off"].version == 1
    apply(
        events.TEMPLATE_RETIRE, TemplateRetire(contact_type="nominal", version=1, revision="a" * 64)
    )
    assert executive.catalog.templates["nominal"].retired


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


@pytest.mark.parametrize("case", [(1, "StepFail"), (None, "ScriptPrompt")])
def test_the_execution_copy_prompts_with_or_without_a_failed_step(
    sc: Spacecraft,
    catalog: Catalog,
    new_id: Callable[[], str],
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[int | None, str],
) -> None:
    """BD-104: task.prompt with failed_step is ``prompt``, without it
    ``promptWithoutFailure``."""
    failed_step, trigger = case
    sim = nominal_run(sc, catalog, new_id)
    sim.hang.add("gep-check")
    sim.run(_gep_start() + timedelta(seconds=5))
    task = only_contact(sc).tasks[0]
    fired: list[str] = []
    mirror = engine._mirror

    def spy(execution: Any, name: str, **guards: Any) -> None:
        fired.append(name)
        mirror(execution, name, **guards)

    monkeypatch.setattr(engine, "_mirror", spy)
    prompt = TaskPrompt(**_base(task), prompt_id="P-1", failed_step=failed_step, text="Go on?")
    sim._apply(lambda fx: engine.on_prompt(sim.ctx(fx), prompt))
    assert fired == [trigger]
    assert only_contact(sc).executions[task.current_execution_id].state == "running.prompting"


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
    assert sc.by_contact_id("c-0000010100000001") is not None
    assert engine.next_due(sc, sim.now) == contact_.stop_at + timedelta(days=7)
    fx = engine.Effects()
    sim.now = contact_.stop_at + timedelta(days=7)
    engine.evaluate(sim.ctx(fx))
    assert sc.by_contact_id("c-0000010100000001") is None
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
    assert [c.contact_id for c in update.contacts] == ["c-0000010100000001", "c-0000010100000002"]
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


# ================================================================ operator requests (§4.9)

OPERATOR = operator_requests.Actor("op-1", "operator", "test")
LEAD = operator_requests.Actor("lead-1", "ops-lead", "test")
CID = "c-0000010100000001"


def refused(sim: Sim, fn: Callable[[engine.Ctx], Any]) -> str:
    """The reason code of a refused request; it published nothing and changed nothing."""
    if sim.telemetry is not None:
        sim.sc.telemetry = Telemetry(sampled_at=sim.now, values=dict(sim.telemetry))
    before = len(sim.published)
    snapshot = repr(sim.sc)
    with pytest.raises(operator_requests.Refused) as caught:
        sim.request(fn)
    assert len(sim.published) == before
    assert repr(sim.sc) == snapshot
    assert caught.value.detail.startswith(f"{caught.value.code}: ")
    return caught.value.code


def records(sim: Sim) -> list[tuple[str, str]]:
    return [(r.action, r.actor) for r in sim.of(events.OPERATOR_ACTION_RECORD)]


def task_of(sc: Spacecraft, activity_id: str) -> Any:
    found = only_contact(sc).task_of_activity(activity_id)
    assert found is not None
    return found


@pytest.mark.req("REQ-043")
@pytest.mark.req("REQ-044")
@pytest.mark.req("REQ-063")
def test_hold_stops_automation_and_resume_starts_what_is_due_late(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    sim.run(AOS + timedelta(seconds=5))
    contact_ = sim.request(lambda ctx: operator_requests.hold(ctx, CID, OPERATOR))
    assert (contact_.state, contact_.held) == ("active.held", True)
    assert [n.actor for n in sim.of(events.CONTACT_HOLD)] == ["op-1"]
    assert refused(sim, lambda ctx: operator_requests.hold(ctx, CID, OPERATOR)) == "held"
    sim.run(AOS + timedelta(seconds=60))
    assert [a for a, _ in tasks_started(sim)] == ["gep-check"]
    sim.request(lambda ctx: operator_requests.resume(ctx, CID, OPERATOR))
    assert (contact_.state, contact_.held) == ("active.automated", False)
    assert refused(sim, lambda ctx: operator_requests.resume(ctx, CID, OPERATOR)) == "not-held"
    sim.run(AOS + timedelta(seconds=61))
    assert ("tx-on", AOS + timedelta(seconds=60)) in tasks_started(sim)
    assert records(sim) == [("contact.hold", "op-1"), ("contact.resume", "op-1")]
    record = sim.of(events.OPERATOR_ACTION_RECORD)[0]
    assert (record.scid, record.contact_id, record.reason) == ("101", CID, "test")


def test_a_request_on_a_contact_that_isnt_active_is_refused(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    assert refused(sim, lambda ctx: operator_requests.hold(ctx, CID, OPERATOR)) == "not-active"
    assert (
        refused(sim, lambda ctx: operator_requests.start_activity(ctx, CID, "tx-on", OPERATOR))
        == "not-active"
    )
    with pytest.raises(operator_requests.NotFound):
        sim.request(lambda ctx: operator_requests.hold(ctx, "c-0000000000000404", OPERATOR))
    with pytest.raises(operator_requests.NotFound):
        sim.request(lambda ctx: operator_requests.start_activity(ctx, CID, "nope", OPERATOR))


@pytest.mark.req("REQ-043")
def test_during_a_hold_the_operator_starts_and_cancels_planned_activities(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    sim.run(AOS + timedelta(seconds=5))
    sim.request(lambda ctx: operator_requests.hold(ctx, CID, OPERATOR))
    sim.request(lambda ctx: operator_requests.start_activity(ctx, CID, "tx-on", OPERATOR))
    tx_on = only_contact(sc).activity("tx-on")
    assert tx_on is not None
    assert tx_on.state == "executing"
    assert tasks_started(sim)[-1] == ("tx-on", AOS + timedelta(seconds=5))
    code = refused(
        sim, lambda ctx: operator_requests.start_activity(ctx, CID, "health-check", OPERATOR)
    )
    assert code == "task-running"
    sim.request(lambda ctx: operator_requests.cancel_activity(ctx, CID, "no-operation", OPERATOR))
    no_op = only_contact(sc).activity("no-operation")
    assert no_op is not None
    assert (no_op.state, no_op.result) == ("complete.cancelled", "cancelled")  # operatorCancel
    assert no_op.reason == "cancelled by operator op-1: test"
    sim.run(only_contact(sc).stop_at + timedelta(seconds=1))
    grades = {g.activity_id: g for g in sim.of(events.CONTACT_COMPLETE)[0].activities}
    assert grades["no-operation"].result == "cancelled"
    assert grades["tx-on"].result == "pass"
    assert grades["health-check"].reason == "not started before contact.stop"
    assert [a for a, _ in records(sim)] == [
        "contact.hold",
        "activity.start",
        "activity.cancel",
    ]


@pytest.mark.req("REQ-039")
def test_an_operator_cancels_a_running_task(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    sim.hang.add("tx-on")
    sim.deaf.add("tx-on")
    sim.run(AOS + timedelta(seconds=35))
    sim.request(lambda ctx: operator_requests.cancel_activity(ctx, CID, "tx-on", OPERATOR))
    task = task_of(sc, "tx-on")
    assert task.state == "cancelling.waiting"
    assert [c.reason for c in sim.of(events.TASK_CANCEL)] == ["cancelled by operator op-1: test"]
    code = refused(sim, lambda ctx: operator_requests.cancel_activity(ctx, CID, "tx-on", OPERATOR))
    assert code == "cancel-pending"
    code = refused(
        sim, lambda ctx: operator_requests.start_activity(ctx, CID, "health-check", OPERATOR)
    )
    assert code == "cancel-pending"
    sim.deaf.discard("tx-on")
    sim._cancel(TaskCancel(**_base(task), reason="again"))
    sim.run(AOS + timedelta(seconds=37))
    assert (task.result, task.reason) == ("cancelled", "cancelled by operator op-1: test")
    code = refused(
        sim, lambda ctx: operator_requests.cancel_activity(ctx, CID, "gep-check", OPERATOR)
    )
    assert code == "not-running"


@pytest.mark.req("REQ-028")
@pytest.mark.req("REQ-040")
@pytest.mark.req("REQ-032")
def test_an_operator_start_follows_the_precedence_of_its_refusals(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    sim.hang.add("tx-on")
    sim.run(AOS + timedelta(seconds=35))
    own = sc.commanding_execution_id
    sim.request(lambda ctx: operator_requests.pause(ctx, LEAD))

    def start(ctx: engine.Ctx) -> Any:
        return operator_requests.start_activity(ctx, CID, "health-check", OPERATOR)

    sc.commanding_execution_id = "another-contacts-execution"
    assert refused(sim, start) == "another-contact-commanding"
    sc.commanding_execution_id = own
    assert refused(sim, start) == "paused"
    sim.request(lambda ctx: operator_requests.unpause(ctx, LEAD))
    assert refused(sim, start) == "task-running"


@pytest.mark.req("REQ-021")
@pytest.mark.req("REQ-022")
@pytest.mark.req("REQ-026")
def test_an_operator_start_goes_through_the_pre_start_checks(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id, "set-heater")
    sim.run(AOS + timedelta(seconds=5))
    sim.request(lambda ctx: operator_requests.hold(ctx, CID, OPERATOR))

    def start(activity_id: str) -> Callable[[engine.Ctx], Any]:
        return lambda ctx: operator_requests.start_activity(ctx, CID, activity_id, OPERATOR)

    assert refused(sim, start("A1")) == "outside-window"  # the window opens at AOS + 60 s
    sim.telemetry = {"battery_soc": 10}
    sim.run(AOS + timedelta(seconds=6))
    assert refused(sim, start("health-check")) == "constraint-false"
    sim.telemetry = {"battery_soc": 80}
    sim.run(only_contact(sc).los - timedelta(seconds=20))
    assert refused(sim, start("health-check")) == "does-not-fit"  # 20 s + 5 s margin
    catalog.procedures.pop("tx-off")
    assert refused(sim, start("tx-off")) == "activity-invalid"


@pytest.mark.req("REQ-038")
@pytest.mark.req("REQ-063")
def test_manual_mode_selects_nothing_and_the_operator_starts_a_dynamic_activity(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id, "set-heater", "no-operation")
    sim.request(lambda ctx: operator_requests.set_mode(ctx, "manual", OPERATOR))
    assert sc.dynamic_list_mode == "manual"  # toManual
    sim.run(AOS + timedelta(seconds=120))
    started = [a for a, _ in tasks_started(sim)]
    assert "A1" not in started
    sim.request(lambda ctx: operator_requests.start_activity(ctx, CID, "A2", OPERATOR))
    assert sc.dynamic_activity("A2").state == "executing"  # type: ignore[union-attr]
    assert tasks_started(sim)[-1] == ("A2", AOS + timedelta(seconds=120))
    sim.run(AOS + timedelta(seconds=200))
    assert sc.dynamic_activity("A2") is None  # passed: removed from the copy
    assert "A1" not in [a for a, _ in tasks_started(sim)]
    sim.request(lambda ctx: operator_requests.set_mode(ctx, "automated", OPERATOR))
    assert sc.dynamic_list_mode == "automated"  # toAutomated
    sim.run(AOS + timedelta(seconds=201))
    assert tasks_started(sim)[-1] == ("A1", AOS + timedelta(seconds=200))
    assert [(r.action, r.mode) for r in sim.of(events.OPERATOR_ACTION_RECORD)] == [
        ("dynamic-list-mode.set", "manual"),
        ("activity.start", None),
        ("dynamic-list-mode.set", "automated"),
    ]


@pytest.mark.req("REQ-037")
def test_the_operator_starts_a_failed_dynamic_activity_again(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id, "set-heater")
    sim.results["A1"] = "fail"
    sim.run(AOS + timedelta(seconds=100))
    assert sc.dynamic[0].state == "listed"  # relisted, not selected again (BD-77)
    sim.results["A1"] = "pass"
    sim.request(lambda ctx: operator_requests.start_activity(ctx, CID, "A1", OPERATOR))
    sim.run(AOS + timedelta(seconds=130))
    results = [c.result for c in sim.of(events.TASK_COMPLETE) if c.activity_id == "A1"]
    assert results == ["fail", "pass"]
    assert sim.of(events.ACTIVITY_COMPLETE)[0].activity_id == "A1"


# ---------------------------------------------------------------- prompts (BD-56, BD-85)


def prompting(sim: Sim, activity_id: str, at: datetime, prompt_id: str = "P-1") -> Any:
    sim.hang.add(activity_id)
    sim.run(at)
    task = task_of(sim.sc, activity_id)
    sim._apply(
        lambda fx: engine.on_prompt(
            sim.ctx(fx), TaskPrompt(**_base(task), prompt_id=prompt_id, text="Retry?")
        )
    )
    assert task.prompt_open
    return task


@pytest.mark.req("REQ-042")
def test_a_retry_cancels_the_execution_and_starts_a_new_one_after_its_finish(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    task = prompting(sim, "tx-on", AOS + timedelta(seconds=35))
    first = task.current_execution_id
    sim.request(lambda ctx: operator_requests.respond(ctx, "P-1", "retry", OPERATOR))
    assert task.state == "retrying.waiting"  # retry
    assert [c.execution_id for c in sim.of(events.TASK_CANCEL)] == [first]
    assert task.current_execution_id == first  # no new execution before the finish
    assert sc.commanding_execution_id == first
    code = refused(sim, lambda ctx: operator_requests.respond(ctx, "P-1", "retry", OPERATOR))
    assert code == "prompt-closed"
    sim.hang.discard("tx-on")
    sim.run(AOS + timedelta(seconds=37))
    assert task.current_execution_id != first  # retryConfirmed
    assert task.executions == [first, task.current_execution_id]
    executes = [e for e in sim.of(events.TASK_EXECUTE) if e.activity_id == "tx-on"]
    assert [e.task_id for e in executes] == [task.task_id, task.task_id]
    assert sim.times(events.TASK_EXECUTE)[-1] == AOS + timedelta(seconds=36)
    assert sc.commanding_execution_id == task.current_execution_id
    # a late event of the replaced execution is ignored (TC-30)
    sim._apply(
        lambda fx: engine.on_advance(
            sim.ctx(fx),
            TaskAdvance(scid="101", task_id=task.task_id, execution_id=first, step=1, step_count=2),
        )
    )
    sim.run(AOS + timedelta(seconds=60))
    complete = next(c for c in sim.of(events.TASK_COMPLETE) if c.activity_id == "tx-on")
    assert (complete.result, complete.executions) == ("pass", 2)
    assert [(r.action, r.response) for r in sim.of(events.OPERATOR_ACTION_RECORD)] == [
        ("prompt.respond", "retry")
    ]


@pytest.mark.req("REQ-031")
@pytest.mark.tc("TC-30")
def test_a_late_result_of_the_execution_a_retry_replaced_is_ignored(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    task = prompting(sim, "tx-on", AOS + timedelta(seconds=35))
    first = task.current_execution_id
    assert first is not None
    sim.request(lambda ctx: operator_requests.respond(ctx, "P-1", "retry", OPERATOR))
    sim.hang.discard("tx-on")
    sim.hang.add("tx-on")  # the new execution keeps running
    sim._apply(
        lambda fx: engine.on_finish(
            sim.ctx(fx),
            TaskFinish(**_base(task), result="cancelled", step=1, message="cancelled"),
        )
    )
    second = task.current_execution_id
    assert second not in (None, first)
    before = (task.state, sc.commanding_execution_id, len(sim.published))
    sim._apply(
        lambda fx: engine.on_finish(
            sim.ctx(fx),
            TaskFinish(
                scid="101",
                task_id=task.task_id,
                execution_id=first,
                result="fail",
                step=1,
                failed_step=1,
                message="a late result",
            ),
        )
    )
    assert (task.state, sc.commanding_execution_id, len(sim.published)) == before
    assert not task.complete


@pytest.mark.req("REQ-042")
@pytest.mark.req("REQ-022")
def test_a_retry_that_no_longer_fits_is_refused(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    task = prompting(sim, "tx-on", only_contact(sc).los - timedelta(seconds=20))
    code = refused(sim, lambda ctx: operator_requests.respond(ctx, "P-1", "retry", OPERATOR))
    assert code == "does-not-fit"
    assert task.state == "running.prompting"


@pytest.mark.req("REQ-042")
def test_a_retry_whose_checks_fail_at_the_finish_completes_cancelled(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    task = prompting(sim, "tx-on", only_contact(sc).los - timedelta(seconds=40))
    sim.deaf.add("tx-on")
    sim.request(lambda ctx: operator_requests.respond(ctx, "P-1", "retry", OPERATOR))
    sim.run(only_contact(sc).los - timedelta(seconds=10))
    finish = TaskFinish(**_base(task), result="cancelled", step=1, message="cancelled")
    sim._apply(lambda fx: engine.on_finish(sim.ctx(fx), finish))
    assert task.state == "complete.cancelled"  # retryTooLate
    assert task.reason == "retry refused: no longer fits"
    assert len(task.executions) == 1


@pytest.mark.req("REQ-031")
def test_a_retry_whose_finish_stalls_recovers_when_it_comes(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    task = prompting(sim, "tx-on", AOS + timedelta(seconds=35))
    sim.deaf.add("tx-on")
    sim.request(lambda ctx: operator_requests.respond(ctx, "P-1", "retry", OPERATOR))
    sim.run(AOS + timedelta(seconds=66))
    assert task.state == "retrying.stalled"  # stallRetry
    assert [s.waiting_for for s in sim.of(events.TASK_STALL)] == ["finish"]
    finish = TaskFinish(**_base(task), result="cancelled", step=1, message="cancelled")
    sim.hang.discard("tx-on")
    sim._apply(lambda fx: engine.on_finish(sim.ctx(fx), finish))
    assert len(sim.of(events.TASK_RECOVER)) == 1  # retryConfirmedAfterStall
    assert len(task.executions) == 2
    assert m_top(task.state) == "starting"


@pytest.mark.req("REQ-042")
def test_a_cancel_response_cancels_the_task(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    task = prompting(sim, "tx-on", AOS + timedelta(seconds=35))
    sim.request(lambda ctx: operator_requests.respond(ctx, "P-1", "cancel", OPERATOR))
    assert task.state == "cancelling.waiting"  # cancelResponse
    sim.run(AOS + timedelta(seconds=40))
    assert (task.result, len(task.executions)) == ("cancelled", 1)
    with pytest.raises(operator_requests.NotFound):
        sim.request(lambda ctx: operator_requests.respond(ctx, "P-404", "cancel", OPERATOR))


@pytest.mark.req("REQ-039")
def test_a_cancel_while_retrying_ends_the_task(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    task = prompting(sim, "tx-on", AOS + timedelta(seconds=35))
    sim.deaf.add("tx-on")
    sim.request(lambda ctx: operator_requests.respond(ctx, "P-1", "retry", OPERATOR))
    sim.request(lambda ctx: operator_requests.cancel_activity(ctx, CID, "tx-on", OPERATOR))
    assert task.state == "cancelling.waiting"  # cancelRetrying
    finish = TaskFinish(**_base(task), result="cancelled", step=1, message="cancelled")
    sim._apply(lambda fx: engine.on_finish(sim.ctx(fx), finish))
    assert (task.state, len(task.executions)) == ("complete.cancelled", 1)


@pytest.mark.req("REQ-036")
def test_contact_stop_completes_a_retrying_task(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    task = prompting(sim, "tx-on", AOS + timedelta(seconds=35))
    sim.deaf.add("tx-on")
    sim.request(lambda ctx: operator_requests.respond(ctx, "P-1", "retry", OPERATOR))
    sim.run(only_contact(sc).stop_at + timedelta(seconds=1))
    assert task.state == "complete.cancelled"  # stopRetrying
    assert len(sim.of(events.TASK_CANCEL)) == 1  # the retry's; none more at the stop


@pytest.mark.req("REQ-040")
@pytest.mark.req("REQ-042")
def test_a_retry_while_paused_is_refused_and_a_cancel_answer_still_accepted(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    task = prompting(sim, "tx-on", AOS + timedelta(seconds=35))
    sim.request(lambda ctx: operator_requests.pause(ctx, LEAD))
    code = refused(sim, lambda ctx: operator_requests.respond(ctx, "P-1", "retry", OPERATOR))
    assert code == "paused"  # D-36: retryChecksPass needs the spacecraft operating
    assert (task.state, task.prompt_open) == ("running.prompting", True)
    sim.request(lambda ctx: operator_requests.respond(ctx, "P-1", "cancel", OPERATOR))
    assert task.state == "cancelling.waiting"


@pytest.mark.req("REQ-040")
@pytest.mark.req("REQ-042")
def test_a_retry_accepted_before_a_pause_completes_cancelled_at_the_finish(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    task = prompting(sim, "tx-on", AOS + timedelta(seconds=35))
    sim.deaf.add("tx-on")
    sim.request(lambda ctx: operator_requests.respond(ctx, "P-1", "retry", OPERATOR))
    assert task.state == "retrying.waiting"
    sim.request(lambda ctx: operator_requests.pause(ctx, LEAD))
    executes = len(sim.of(events.TASK_EXECUTE))
    finish = TaskFinish(**_base(task), result="cancelled", step=1, message="cancelled")
    sim._apply(lambda fx: engine.on_finish(sim.ctx(fx), finish))
    assert task.state == "complete.cancelled"  # retryTooLate
    assert task.reason == "retry refused: spacecraft 101 is paused"
    assert len(task.executions) == 1
    assert len(sim.of(events.TASK_EXECUTE)) == executes


@pytest.mark.req("REQ-043")
def test_a_hold_does_not_stop_a_retry(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    task = prompting(sim, "tx-on", AOS + timedelta(seconds=35))
    sim.request(lambda ctx: operator_requests.hold(ctx, CID, OPERATOR))
    sim.request(lambda ctx: operator_requests.respond(ctx, "P-1", "retry", OPERATOR))
    sim.hang.discard("tx-on")
    sim.run(AOS + timedelta(seconds=37))
    assert len(task.executions) == 2  # retryConfirmed while held


# ---------------------------------------------------------------- approvals (§4.5)


def hazardous_catalog(catalog: Catalog) -> Catalog:
    doc = TemplateUpdate.model_validate(
        {
            **NOMINAL,
            "contact_type": "burn",
            "activities": [
                {
                    "activity_id": "burn",
                    "procedure_id": "thruster-burn",
                    "arguments": {},
                    "earliest_start": {"ref": "aos", "offset_s": 30},
                },
                {
                    "activity_id": "tx-off",
                    "procedure_id": "tx-off",
                    "arguments": {},
                    "earliest_start": {"ref": "los", "offset_s": -30},
                },
            ],
        }
    )
    catalog.templates["burn"] = Template("burn", 1, doc)
    return catalog


def burn_run(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str], start: datetime = T0
) -> Sim:
    sim = Sim(sc, hazardous_catalog(catalog), new_id, start)
    sim.schedule(schedule(contact(1, AOS, contact_type="burn")))
    return sim


def approval_id(sc: Spacecraft) -> str:
    burn = only_contact(sc).activity("burn")
    assert burn is not None
    assert burn.approval_id is not None
    return burn.approval_id


@pytest.mark.req("REQ-023")
def test_an_approval_is_requested_15_minutes_before_contact_start(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = burn_run(sc, catalog, new_id)
    start_at = only_contact(sc).start_at
    sim.run(start_at - timedelta(minutes=15, seconds=1))
    assert sim.of(events.APPROVAL_REQUEST) == []
    sim.run(start_at - timedelta(minutes=10))
    requests = sim.of(events.APPROVAL_REQUEST)
    assert [(r.activity_id, r.procedure_id, r.deadline) for r in requests] == [
        ("burn", "thruster-burn", AOS + timedelta(seconds=30))
    ]
    assert sim.times(events.APPROVAL_REQUEST) == [start_at - timedelta(minutes=15)]
    assert requests[0].approval_id == approval_id(sc)


@pytest.mark.req("REQ-023")
def test_an_approval_is_requested_at_once_for_a_contact_built_late(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = burn_run(sc, catalog, new_id, start=AOS - timedelta(minutes=5))
    sim.run(AOS - timedelta(minutes=5))
    assert sim.times(events.APPROVAL_REQUEST) == [AOS - timedelta(minutes=5)]


@pytest.mark.req("REQ-023")
@pytest.mark.req("REQ-024")
def test_a_granted_hazardous_activity_runs(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = burn_run(sc, catalog, new_id)
    sim.run(AOS - timedelta(minutes=10))
    sim.request(lambda ctx: operator_requests.grant(ctx, approval_id(sc), LEAD))
    burn = only_contact(sc).activity("burn")
    assert burn is not None
    assert burn.approval == "granted"
    code = refused(sim, lambda ctx: operator_requests.grant(ctx, approval_id(sc), LEAD))
    assert code == "approval-closed"
    fc = forecast.compute(sc, sim.catalog, sim.now)
    projected = fc.contacts[0].activities[0]
    assert (projected.approval, projected.projected_start) == (
        "granted",
        AOS + timedelta(seconds=30),
    )
    sim.run(only_contact(sc).stop_at + timedelta(seconds=1))
    assert ("burn", AOS + timedelta(seconds=30)) in tasks_started(sim)
    assert sim.of(events.CONTACT_COMPLETE)[0].result == "pass"
    assert records(sim) == [("approval.grant", "lead-1")]


@pytest.mark.req("REQ-023")
def test_a_denied_hazardous_activity_is_cancelled_approval_denied(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = burn_run(sc, catalog, new_id)
    sim.run(AOS - timedelta(minutes=10))
    sim.request(lambda ctx: operator_requests.deny(ctx, approval_id(sc), LEAD))
    burn = only_contact(sc).activity("burn")
    assert burn is not None
    assert (burn.state, burn.reason) == ("complete.cancelled", "approval-denied")
    sim.run(only_contact(sc).stop_at + timedelta(seconds=1))
    assert "burn" not in [a for a, _ in tasks_started(sim)]
    grades = {g.activity_id: g for g in sim.of(events.CONTACT_COMPLETE)[0].activities}
    assert (grades["burn"].result, grades["burn"].reason) == ("cancelled", "approval-denied")
    assert sim.of(events.ALERT_RAISE) == []


@pytest.mark.req("REQ-023")
def test_a_hazardous_activity_without_an_answer_is_cancelled_at_its_deadline(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = burn_run(sc, catalog, new_id)
    sim.run(AOS + timedelta(seconds=5))
    sim.request(lambda ctx: operator_requests.hold(ctx, CID, OPERATOR))
    sim.run(AOS + timedelta(seconds=31))
    burn = only_contact(sc).activity("burn")
    assert burn is not None
    assert (burn.state, burn.reason) == ("complete.cancelled", "approval-missing")
    alerts = sim.of(events.ALERT_RAISE)
    assert [(a.code, a.severity) for a in alerts] == [("approval-missing", "warning")]
    assert sim.times(events.ALERT_RAISE) == [AOS + timedelta(seconds=30)]
    code = refused(sim, lambda ctx: operator_requests.grant(ctx, approval_id(sc), LEAD))
    assert code == "approval-closed"


@pytest.mark.req("REQ-023")
def test_an_operator_start_of_a_hazardous_activity_needs_its_grant(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = burn_run(sc, catalog, new_id)
    sim.run(AOS + timedelta(seconds=5))

    def start(ctx: engine.Ctx) -> Any:
        return operator_requests.start_activity(ctx, CID, "burn", OPERATOR)

    assert refused(sim, start) == "approval-missing"
    sim.request(lambda ctx: operator_requests.grant(ctx, approval_id(sc), LEAD))
    sim.request(start)
    assert tasks_started(sim)[-1] == ("burn", AOS + timedelta(seconds=5))


@pytest.mark.req("REQ-023")
def test_a_template_deny_while_held_cancels_at_once(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    """``approvalDenied`` has no hold or pause guard (D-27)."""
    sim = burn_run(sc, catalog, new_id)
    sim.run(AOS + timedelta(seconds=5))
    sim.request(lambda ctx: operator_requests.hold(ctx, CID, OPERATOR))
    sim.request(lambda ctx: operator_requests.deny(ctx, approval_id(sc), LEAD))
    burn = only_contact(sc).activity("burn")
    assert burn is not None
    assert (burn.state, burn.reason) == ("complete.cancelled", "approval-denied")
    assert sim.of(events.ALERT_RAISE) == []


# ---------------------------------------------------------------- dynamic approvals (BD-101)

AOS2 = AOS + timedelta(hours=1)
C2 = "c-0000010100000002"
HZ = "HZ"


def dynamic_burn_run(sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]) -> Sim:
    """Two contacts; a hazardous dynamic activity ``HZ`` (thruster-burn) listed from T0."""
    sim = Sim(sc, catalog, new_id, T0)
    sim.schedule(schedule(contact(1, AOS), contact(2, AOS2)))
    sim.lists(dynamic_list("thruster-burn", ids=[HZ]))
    return sim


def hz_requests(sim: Sim) -> list[Any]:
    return [r for r in sim.of(events.APPROVAL_REQUEST) if r.activity_id == HZ]


def hz_approval(sc: Spacecraft, contact_id: str = CID) -> Any:
    found = only_contact(sc, contact_id).dynamic_approval(HZ)
    assert found is not None
    return found


def hz_started(sim: Sim) -> list[datetime]:
    return [t for a, t in tasks_started(sim) if a == HZ]


def start_hz(contact_id: str = CID) -> Callable[[engine.Ctx], Any]:
    return lambda ctx: operator_requests.start_activity(ctx, contact_id, HZ, OPERATOR)


def decide(how: str, approval: str) -> Callable[[engine.Ctx], Any]:
    fn = operator_requests.grant if how == "grant" else operator_requests.deny
    return lambda ctx: fn(ctx, approval, LEAD)


@pytest.mark.req("REQ-023")
@pytest.mark.tc("TC-64")
def test_a_hazardous_dynamic_activity_gets_one_request_per_contact(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = dynamic_burn_run(sc, catalog, new_id)
    c1, c2 = only_contact(sc), only_contact(sc, C2)
    sim.run(c1.start_at - APPROVAL_LEAD - timedelta(seconds=1))
    assert hz_requests(sim) == []
    sim.run(c2.start_at - APPROVAL_LEAD)
    requests = hz_requests(sim)
    assert [
        (r.contact_id, r.contact_execution_id, r.procedure_id, r.deadline) for r in requests
    ] == [
        (CID, c1.contact_execution_id, "thruster-burn", c1.start_at),
        (C2, c2.contact_execution_id, "thruster-burn", c2.start_at),
    ]
    assert sim.times(events.APPROVAL_REQUEST) == [
        c1.start_at - APPROVAL_LEAD,
        c2.start_at - APPROVAL_LEAD,
    ]
    assert len({r.approval_id for r in requests}) == 2
    assert [a.approval_id for a in c2.dynamic_approvals] == [requests[1].approval_id]


@pytest.mark.req("REQ-023")
def test_an_activity_listed_after_the_request_time_waits_for_the_next_contact(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = Sim(sc, catalog, new_id, T0)
    sim.schedule(schedule(contact(1, AOS), contact(2, AOS2)))
    c1, c2 = only_contact(sc), only_contact(sc, C2)
    sim.run(c1.start_at - APPROVAL_LEAD + timedelta(minutes=1))
    sim.lists(dynamic_list("thruster-burn", ids=[HZ]))
    sim.run(AOS + timedelta(seconds=90))
    assert c1.dynamic_approvals == []
    assert refused(sim, start_hz()) == "approval-missing"
    sim.run(c2.start_at - APPROVAL_LEAD)
    assert [r.contact_id for r in hz_requests(sim)] == [C2]
    assert hz_started(sim) == []
    assert sim.of(events.ALERT_RAISE) == []  # nothing was requested for contact 1


@pytest.mark.req("REQ-023")
def test_a_contact_built_late_requests_at_once_and_one_built_after_its_start_none(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = Sim(sc, catalog, new_id, AOS - timedelta(minutes=5))
    sim.lists(dynamic_list("thruster-burn", ids=[HZ]))
    sim.schedule(schedule(contact(1, AOS)))
    sim.run(AOS - timedelta(minutes=5))
    assert [
        (r.deadline, t)
        for r, t in zip(hz_requests(sim), sim.times(events.APPROVAL_REQUEST), strict=True)
    ] == [(only_contact(sc).start_at, AOS - timedelta(minutes=5))]
    late = Spacecraft("101")
    sim = Sim(late, catalog, new_id, AOS - timedelta(minutes=1))
    sim.lists(dynamic_list("thruster-burn", ids=[HZ]))
    sim.schedule(schedule(contact(1, AOS)))
    sim.run(AOS + timedelta(minutes=5))
    assert hz_requests(sim) == []
    assert only_contact(late).dynamic_approvals_requested
    assert sim.of(events.ALERT_RAISE) == []  # nobody could have answered


@pytest.mark.req("REQ-023")
@pytest.mark.req("REQ-035")
def test_a_granted_dynamic_activity_is_selected_in_that_contact(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = dynamic_burn_run(sc, catalog, new_id)
    c1 = only_contact(sc)
    sim.run(c1.start_at - timedelta(minutes=10))
    granted = hz_approval(sc).approval_id
    sim.request(decide("grant", granted))
    assert hz_approval(sc).approval == "granted"
    assert refused(sim, decide("deny", granted)) == "approval-closed"  # a second decision
    sim.run(c1.stop_at + timedelta(seconds=1))
    assert hz_started(sim) == [AOS + timedelta(seconds=80)]  # select: approved
    assert [a.activity_id for a in sim.of(events.ACTIVITY_COMPLETE)] == [HZ]
    assert hz_approval(sc).approval == "granted"  # it ran: nothing lapses
    assert sim.of(events.ALERT_RAISE) == []
    sim.run(AOS2)
    assert [r.contact_id for r in hz_requests(sim)] == [CID]  # passed, so off the list
    assert records(sim) == [("approval.grant", "lead-1")]


@pytest.mark.req("REQ-023")
@pytest.mark.req("REQ-035")
def test_a_missing_dynamic_approval_alerts_and_the_activity_stays_listed(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = dynamic_burn_run(sc, catalog, new_id)
    c1 = only_contact(sc)
    sim.run(c1.start_at)
    missed = hz_approval(sc)
    assert missed.approval == "missing"  # ApprovalDeadline
    alerts = sim.of(events.ALERT_RAISE)
    assert [(a.code, a.severity, a.refs) for a in alerts] == [
        (
            "approval-missing",
            "warning",
            {"contact_id": CID, "activity_id": HZ, "approval_id": missed.approval_id},
        )
    ]
    assert sim.times(events.ALERT_RAISE) == [c1.start_at]
    assert refused(sim, decide("grant", missed.approval_id)) == "approval-closed"
    sim.run(AOS + timedelta(seconds=90))
    assert refused(sim, start_hz()) == "approval-missing"  # operatorStart: not approved
    sim.run(c1.stop_at + timedelta(seconds=1))
    assert hz_started(sim) == []
    assert c1.refusals[HZ] == "approval-missing"
    listed = sc.dynamic_activity(HZ)
    assert listed is not None
    assert listed.state == "listed"
    assert len(sim.of(events.ALERT_RAISE)) == 1


@pytest.mark.req("REQ-023")
@pytest.mark.req("REQ-035")
def test_a_denied_dynamic_activity_stays_listed_without_an_alert(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = dynamic_burn_run(sc, catalog, new_id)
    c1 = only_contact(sc)
    sim.run(c1.start_at - timedelta(minutes=10))
    denied = hz_approval(sc).approval_id
    sim.request(decide("deny", denied))
    assert hz_approval(sc).approval == "denied"
    listed = sc.dynamic_activity(HZ)
    assert listed is not None
    assert listed.state == "listed"
    assert refused(sim, decide("grant", denied)) == "approval-closed"
    sim.run(AOS + timedelta(seconds=90))
    assert refused(sim, start_hz()) == "approval-missing"  # one code for a deny too (D-30)
    sim.run(c1.stop_at + timedelta(seconds=1))
    assert hz_started(sim) == []
    assert c1.refusals[HZ] == "approval-denied"
    assert sim.of(events.ALERT_RAISE) == []
    assert records(sim) == [("approval.deny", "lead-1")]


@pytest.mark.req("REQ-023")
@pytest.mark.tc("TC-64")
def test_a_grant_lapses_at_contact_stop_if_the_activity_did_not_run(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = dynamic_burn_run(sc, catalog, new_id)
    assert sim.telemetry is not None
    sim.telemetry["battery_soc"] = 40  # thruster-burn needs 50
    c1, c2 = only_contact(sc), only_contact(sc, C2)
    sim.run(c1.start_at - timedelta(minutes=10))
    first = hz_approval(sc).approval_id
    sim.request(decide("grant", first))
    sim.run(c1.stop_at + timedelta(seconds=1))
    assert hz_started(sim) == []
    assert reason_code(c1.refusals[HZ]) == "constraint-false"
    assert hz_approval(sc).approval == "lapsed"
    sim.telemetry["battery_soc"] = 80
    sim.run(c2.start_at - APPROVAL_LEAD)
    second = hz_requests(sim)[-1]
    assert (second.contact_id, second.approval_id != first) == (C2, True)
    sim.run(AOS2 + timedelta(seconds=90))
    assert refused(sim, start_hz(C2)) == "approval-missing"  # the grant didn't carry over
    assert hz_started(sim) == []


@pytest.mark.req("REQ-023")
@pytest.mark.req("REQ-042")
def test_a_retry_of_a_dynamic_task_keeps_its_grant(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = dynamic_burn_run(sc, catalog, new_id)
    sim.run(only_contact(sc).start_at - timedelta(minutes=10))
    sim.request(decide("grant", hz_approval(sc).approval_id))
    task = prompting(sim, HZ, AOS + timedelta(seconds=100))
    sim.request(lambda ctx: operator_requests.respond(ctx, "P-1", "retry", OPERATOR))
    sim.hang.discard(HZ)
    sim.run(AOS + timedelta(seconds=300))
    assert len(task.executions) == 2
    assert [e.task_id for e in sim.of(events.TASK_EXECUTE) if e.activity_id == HZ] == [
        task.task_id,
        task.task_id,
    ]
    assert task.result == "pass"
    assert [r.contact_id for r in hz_requests(sim)] == [CID]  # no new request


@pytest.mark.req("REQ-023")
@pytest.mark.req("REQ-055")
def test_the_forecast_projects_a_hazardous_dynamic_activity_only_where_granted(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = dynamic_burn_run(sc, catalog, new_id)
    sim.run(only_contact(sc).start_at - timedelta(minutes=10))

    def projected() -> list[list[tuple[str, str | None]]]:
        fc = forecast.compute(sc, sim.catalog, sim.now)
        return [
            [(a.activity_id, a.approval) for a in c.activities if a.kind == "dynamic"]
            for c in fc.contacts
        ]

    assert projected() == [[], []]
    sim.request(decide("grant", hz_approval(sc).approval_id))
    assert projected() == [[(HZ, "granted")], []]


def test_dynamic_approvals_survive_a_reload(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = dynamic_burn_run(sc, catalog, new_id)
    sim.run(only_contact(sc).start_at - timedelta(minutes=10))
    row = store._contact_row(only_contact(sc))
    assert row["dynamic_approvals_requested"] is True
    reloaded = [DynamicApproval.from_json(a) for a in row["dynamic_approvals"]]
    assert reloaded == only_contact(sc).dynamic_approvals
    assert [a.approval for a in reloaded] == ["requested"]


# ---------------------------------------------------------------- pause (BD-42, BD-44)


@pytest.mark.req("REQ-040")
@pytest.mark.req("REQ-047")
def test_a_contact_paused_throughout_is_skipped(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = Sim(sc, catalog, new_id, T0)
    sim.request(lambda ctx: operator_requests.pause(ctx, LEAD))
    assert (sc.passplan_mode, sc.paused) == ("paused", True)  # pause
    sim.schedule(schedule(contact(1, AOS)))
    sim.run(only_contact(sc).stop_at + timedelta(seconds=1))
    assert tasks_started(sim) == []
    complete = sim.of(events.CONTACT_COMPLETE)[0]
    assert (complete.result, complete.reason) == ("skipped", "paused")  # closeSkipped
    assert {(g.result, g.reason) for g in complete.activities} == {("cancelled", "paused")}
    assert records(sim) == [("passplan.pause", "lead-1")]


@pytest.mark.req("REQ-040")
@pytest.mark.req("REQ-041")
def test_a_pause_lets_the_running_task_finish_and_a_resume_starts_late(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    sim.run(AOS + timedelta(seconds=35))
    sim.request(lambda ctx: operator_requests.pause(ctx, LEAD))
    sim.run(AOS + timedelta(seconds=120))
    assert [a for a, _ in tasks_started(sim)] == ["gep-check", "tx-on"]
    assert task_of(sc, "tx-on").result == "pass"
    sim.request(lambda ctx: operator_requests.pause(ctx, LEAD))  # again: still one mode
    sim.request(lambda ctx: operator_requests.unpause(ctx, LEAD))
    assert sc.passplan_mode == "operating"  # resume
    sim.run(AOS + timedelta(seconds=121))
    assert tasks_started(sim)[-1] == ("no-operation", AOS + timedelta(seconds=120))
    sim.run(only_contact(sc).stop_at + timedelta(seconds=1))
    assert sim.of(events.CONTACT_COMPLETE)[0].result != "skipped"
    assert [a for a, _ in records(sim)] == ["passplan.pause", "passplan.pause", "passplan.resume"]


# ---------------------------------------------------------------- daily loads (BD-36, BD-54)


def load_list(added_at: datetime, *more: str) -> DynamicListUpdate:
    return DynamicListUpdate(
        scid="101",
        list_version=1,
        activities=[
            ListedActivity(
                activity_id=pid if pid != "spc-load" else "L1",
                procedure_id=pid,
                arguments={},
                added_at=added_at,
                source="mission-planning",
            )
            for pid in ("spc-load", *more)
        ],
    )


@pytest.mark.req("REQ-027")
def test_an_expired_load_is_never_started_and_left_out_of_the_forecast(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = Sim(sc, catalog, new_id, T0)
    sim.schedule(schedule(contact(1, AOS)))
    sim.lists(load_list(T0 - timedelta(days=3), "set-heater"))
    load = sc.dynamic_activity("L1")
    assert load is not None
    assert load.expired(T0)
    fc = forecast.compute(sc, catalog, T0)
    assert "L1" not in [a.activity_id for c in fc.contacts for a in c.activities]
    assert "set-heater" in [a.activity_id for c in fc.contacts for a in c.activities]
    sim.run(AOS + timedelta(seconds=90))
    assert "L1" not in [a for a, _ in tasks_started(sim)]
    assert "set-heater" in [a for a, _ in tasks_started(sim)]

    def start(ctx: engine.Ctx) -> Any:
        return operator_requests.start_activity(ctx, CID, "L1", OPERATOR)

    assert refused(sim, start) == "expired-load"
    sim.request(lambda ctx: operator_requests.set_mode(ctx, "manual", OPERATOR))
    sim.request(lambda ctx: operator_requests.hold(ctx, CID, OPERATOR))
    sim.request(lambda ctx: operator_requests.pause(ctx, LEAD))
    assert refused(sim, start) == "expired-load"
    assert sim.of(events.ALERT_RAISE) == []  # its day is over: not at risk


@pytest.mark.req("REQ-027")
def test_a_late_load_during_its_day_is_started(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = Sim(sc, catalog, new_id, T0)
    sim.schedule(schedule(contact(1, AOS)))
    sim.lists(load_list(T0 - timedelta(hours=12)))  # covers the day starting at T0
    sim.run(AOS + timedelta(seconds=150))
    assert "L1" in [a for a, _ in tasks_started(sim)]


@pytest.mark.req("REQ-012")
@pytest.mark.req("REQ-045")
def test_a_load_with_no_contact_left_before_its_day_is_at_risk_once(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = Sim(sc, catalog, new_id, T0)
    sim.telemetry = {"battery_soc": 25}  # spc-load needs 30 %
    sim.schedule(schedule(contact(1, AOS)))
    sim.lists(load_list(T0 + timedelta(minutes=1)))  # covers the next day
    sim.run(AOS)
    assert sim.of(events.ALERT_RAISE) == []
    window_end = only_contact(sc).window_end
    assert window_end is not None
    sim.run(only_contact(sc).stop_at + timedelta(minutes=5))
    alerts = sim.of(events.ALERT_RAISE)
    assert [(a.code, a.severity) for a in alerts] == [("load-at-risk", "critical")]
    assert sim.times(events.ALERT_RAISE) == [window_end]
    requests = sim.of(events.CONTACT_REQUEST)
    day = T0 + timedelta(days=1)
    assert [(r.window_start, r.window_end) for r in requests] == [(window_end, day)]
    sim.schedule(schedule(contact(1, AOS), version=2))
    sim.run(day - timedelta(minutes=1))
    assert len(sim.of(events.CONTACT_REQUEST)) == 1
    assert sc.dynamic_activity("L1").at_risk_reported  # type: ignore[union-attr]


# ---------------------------------------------------------------- uploaded vs active (BD-107)


def upload_list(version: int, load_date: str = "2030-01-02") -> DynamicListUpdate:
    return DynamicListUpdate(
        scid="101",
        list_version=1,
        activities=[
            ListedActivity(
                activity_id="L1",
                procedure_id="spc-load",
                arguments={
                    "loadfile": f"spc-101-{load_date}.load",
                    "load_date": load_date,
                    "schedule_version": version,
                },
                added_at=T0,
                source="mission-planning",
            )
        ],
    )


def uploaded(sim: Sim, reported: int) -> datetime:
    """Run a contact whose spc-load (version 5) passes while the spacecraft reports
    ``reported``; when the load passed."""
    assert sim.telemetry is not None
    sim.telemetry["schedule_version"] = reported
    sim.schedule(schedule(contact(1, AOS)))
    sim.lists(upload_list(5))
    sim.run(only_contact(sim.sc).stop_at)
    (passed,) = [
        t
        for t, o in sim.published
        if o.event_type == events.TASK_COMPLETE and o.payload.activity_id == "L1"
    ]
    return passed


@pytest.mark.req("REQ-011")
def test_a_passed_load_is_uploaded_with_its_version_and_date(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = Sim(sc, catalog, new_id, T0)
    passed = uploaded(sim, 5)
    load = sc.uploaded_load
    assert load is not None
    assert (load.schedule_version, load.load_date, load.activity_id) == (5, "2030-01-02", "L1")
    assert load.uploaded_at == passed
    assert sc.dynamic_activity("L1") is None  # removed from the list: the record stays
    sim.run(only_contact(sc).stop_at + timedelta(minutes=1))
    assert [a.code for a in sim.of(events.ALERT_RAISE)] == []  # active: no alert
    assert not load.not_active_alerted
    assert UploadedLoad.from_doc(load.to_doc()) == load
    row = store._spacecraft_row(sc)
    assert row["uploaded_load"] == load.to_doc()
    assert store._spacecraft_row(Spacecraft("102"))["uploaded_load"] is None


@pytest.mark.req("REQ-011")
def test_a_load_not_reported_active_raises_load_at_risk_once(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = Sim(sc, catalog, new_id, T0)
    passed = uploaded(sim, 4)
    sim.run(only_contact(sc).stop_at + timedelta(minutes=5))
    alerts = sim.of(events.ALERT_RAISE)
    assert [(a.code, a.severity) for a in alerts] == [("load-at-risk", "critical")]
    (alert,) = alerts
    assert alert.message == "load 5 uploaded but spacecraft reports 4"
    assert alert.refs == {
        "activity_id": "L1",
        "schedule_version": "5",
        "reported_schedule_version": "4",
    }
    (when,) = sim.times(events.ALERT_RAISE)
    assert when > passed + timedelta(seconds=2)
    assert sim.of(events.CONTACT_REQUEST) == []  # no contact request
    assert only_contact(sc).result == "pass"  # grading unchanged
    assert sc.uploaded_load is not None
    assert sc.uploaded_load.not_active_alerted


@pytest.mark.req("REQ-011")
@pytest.mark.parametrize(
    ("reported", "sampled_after_s", "alerted"),
    [
        (None, 10, False),  # never reported: no alert
        (6, 10, False),  # a later version: no alert
        (5, 10, False),
        (4, 2, False),  # within one frame of the upload
        (4, 2.001, True),
    ],
)
def test_the_not_active_check(reported: int | None, sampled_after_s: float, alerted: bool) -> None:
    at = T0 + timedelta(hours=2)
    load = UploadedLoad(5, "2030-01-02", "L1", at)
    values: dict[str, Any] = {} if reported is None else {"schedule_version": reported}
    telemetry = Telemetry(at + timedelta(seconds=sampled_after_s), values)
    assert (load.not_active(telemetry) is not None) is alerted
    assert load.not_active(None) is None


@pytest.mark.req("REQ-011")
@pytest.mark.parametrize("result", ["fail", "cancelled"])
def test_a_load_that_did_not_pass_changes_nothing(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str], result: str
) -> None:
    sim = Sim(sc, catalog, new_id, T0)
    earlier = UploadedLoad(3, "2030-01-01", "L0", T0)
    sc.uploaded_load = earlier
    sim.results["L1"] = result
    sim.schedule(schedule(contact(1, AOS)))
    sim.lists(upload_list(5))
    sim.run(only_contact(sc).stop_at + timedelta(minutes=1))
    assert "L1" in [a for a, _ in tasks_started(sim)]
    assert sc.uploaded_load == earlier


@pytest.mark.req("REQ-011")
def test_a_later_upload_replaces_the_record_and_may_alert_again(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = Sim(sc, catalog, new_id, T0)
    sc.uploaded_load = UploadedLoad(3, "2030-01-01", "L0", T0, not_active_alerted=True)
    uploaded(sim, 4)
    sim.run(only_contact(sc).stop_at + timedelta(minutes=1))
    load = sc.uploaded_load
    assert load is not None
    assert (load.schedule_version, load.activity_id, load.not_active_alerted) == (5, "L1", True)
    assert len(sim.of(events.ALERT_RAISE)) == 1


@pytest.mark.req("REQ-011")
@pytest.mark.parametrize(("reported", "changes"), [(4, 1), (5, 0)])
def test_a_state_report_that_shows_the_load_not_active_is_checked_at_once(
    monkeypatch: pytest.MonkeyPatch, reported: int, changes: int
) -> None:
    executive = service.Executive(None, None, None)  # type: ignore[arg-type]
    executive.loaded.set()
    executive.ready.set()
    executive._spacecraft("101").uploaded_load = UploadedLoad(5, "2030-01-02", "L1", T0)
    calls: list[Any] = []

    async def change(scid: str, fn: Any, **_: Any) -> bool:
        calls.append((scid, fn))
        return True

    monkeypatch.setattr(executive, "change", change)
    report = SpacecraftStateReport(
        scid="101",
        sampled_at=T0 + timedelta(seconds=3),
        tx_state="on",
        battery_soc=80,
        storage_used_pct=40,
        schedule_version=reported,
        values={},
    )
    event = CloudEvent.build(
        type=events.SPACECRAFT_STATE_REPORT,
        source="command-control",
        time=T0,
        subject="101",
        data=report,
    )
    record = type("Record", (), {"topic": "t", "partition": 0, "offset": 1})()
    asyncio.run(executive.on_state(event, record))
    assert calls == [("101", engine.load_not_active)] * changes


@pytest.mark.parametrize("handler", ["on_main", "on_state", "on_catalog"])
def test_an_event_whose_payload_does_not_validate_is_rejected_and_skipped(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, handler: str
) -> None:
    executive = service.Executive(None, None, None)  # type: ignore[arg-type]
    executive.loaded.set()
    executive.ready.set()
    calls: list[Any] = []

    async def change(scid: str, fn: Any, **_: Any) -> bool:
        calls.append(scid)
        return True

    monkeypatch.setattr(executive, "change", change)
    event_type = {
        "on_main": events.CONTACT_SCHEDULE_UPDATE,
        "on_state": events.SPACECRAFT_STATE_REPORT,
        "on_catalog": events.TEMPLATE_UPDATE,
    }[handler]
    event = CloudEvent(source="test", type=event_type, time=T0, data={"scid": "101"})
    record = type("Record", (), {"topic": "t", "partition": 0, "offset": 1})()
    with caplog.at_level(logging.WARNING):
        asyncio.run(getattr(executive, handler)(event, record))
    assert calls == []
    (logged,) = [r for r in caplog.records if r.getMessage() == "Event rejected"]
    assert logged.levelno == logging.WARNING
    assert getattr(logged, "event.action") == "event-rejected"
    assert logged.labels["cloudevent_id"] == event.id  # type: ignore[attr-defined]


# ---------------------------------------------------------------- one command authority


@pytest.mark.req("REQ-028")
def test_a_contact_held_up_by_another_contacts_execution_raises_one_alert(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    sim = nominal_run(sc, catalog, new_id)
    sim.run(AOS - timedelta(seconds=10))
    sc.commanding, sc.commanding_execution_id = "commanded", "elsewhere"
    sim.run(AOS + timedelta(seconds=60))
    alerts = sim.of(events.ALERT_RAISE)
    assert [a.code for a in alerts] == ["contact-held-up"]
    assert sim.times(events.ALERT_RAISE) == [AOS + timedelta(seconds=30)]
    assert alerts[0].refs["execution_id"] == "elsewhere"
    assert only_contact(sc).held_up_alerted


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
        ("cancelled by operator op-1: wrong pass", "cancelled-by-operator"),
        ("retry by op-1", "retry-by-operator"),
        ("retry refused: no longer fits", "retry-refused"),
        ("paused", "paused"),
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


@pytest.mark.req("REQ-063")
def test_operator_records_about_a_task_carry_its_trace(
    sc: Spacecraft, catalog: Catalog, new_id: Callable[[], str]
) -> None:
    """A record of an operator start, cancel or prompt response carries the task's trace;
    one about a contact or a selection carries none of a task's (design.md §2.1)."""
    sim = nominal_run(sc, catalog, new_id)
    task = prompting(sim, "tx-on", AOS + timedelta(seconds=35))
    sim.request(lambda ctx: operator_requests.respond(ctx, "P-1", "cancel", OPERATOR))
    sim.request(lambda ctx: operator_requests.hold(ctx, CID, OPERATOR))
    outs = [out for _, out in sim.published if out.event_type == events.OPERATOR_ACTION_RECORD]
    assert [o.payload.action for o in outs] == ["prompt.respond", "contact.hold"]
    assert trace_of(outs[0]) == task.trace_id
    assert outs[1].traceparent is None
    sim.hang.add("no-operation")
    sim.run(AOS + timedelta(seconds=40))  # held: nothing starts by itself
    task_traces = {t.trace_id for t in only_contact(sc).tasks}
    sim.request(lambda ctx: operator_requests.start_activity(ctx, CID, "no-operation", OPERATOR))
    sim.request(lambda ctx: operator_requests.cancel_activity(ctx, CID, "no-operation", OPERATOR))
    outs = [out for _, out in sim.published if out.event_type == events.OPERATOR_ACTION_RECORD]
    started = task_of(sc, "no-operation")
    assert started.trace_id not in task_traces
    assert [(o.payload.action, trace_of(o)) for o in outs[-2:]] == [
        ("activity.start", started.trace_id),
        ("activity.cancel", started.trace_id),
    ]
    assert outs[-2].payload.task_id == started.task_id
