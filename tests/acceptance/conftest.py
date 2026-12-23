"""Acceptance tests for passplan (docs/test-cases.md), run against the Docker Compose stack.

They drive the stack only from outside (docs/test-cases.md §1): HTTP on the 127.0.0.1 host
ports, Kafka on its external listener, the docker compose CLI and the mounted folders
(`content/`, `data/loads/`). Every test carries `@pytest.mark.req("REQ-nnn")` and either
`@pytest.mark.tc("TC-nn")` (docs/design.md §12) or, for a supporting check of the spec that
is not a test case, `@pytest.mark.spec("design §5.3")`, naming the section it checks. A test
never carries both: a supporting check is not evidence for a test case.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

import pytest

from support import (
    admin,
    clock,
    compose,
    config,
    content,
    faults,
    hardening,
    names,
    procs,
    rf,
    simtime,
)
from support import executive as ex
from support import http as web
from support import operator as op

_TC = re.compile(r"^TC-\d{2}$")
_REQ = re.compile(r"^REQ-\d{3}$")
_SPEC = re.compile(r"^(design|event-catalog|redis-keys|conops|test-cases|logging) §\d+(\.\d+)*")

_REPORT: list[str] = []


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Every test must name its requirements and either its test case or the spec section it
    checks (design.md §12)."""
    bad: list[str] = []
    for item in items:
        tcs = [m.args for m in item.iter_markers("tc")]
        specs = [m.args for m in item.iter_markers("spec")]
        reqs = [m.args for m in item.iter_markers("req")]
        tc_ok = len(tcs) == 1 and len(tcs[0]) == 1 and bool(_TC.match(tcs[0][0]))
        spec_ok = bool(specs) and all(
            len(args) == 1 and isinstance(args[0], str) and bool(_SPEC.match(args[0]))
            for args in specs
        )
        req_ok = bool(reqs) and all(args and all(_REQ.match(a) for a in args) for args in reqs)
        if not ((tc_ok and not specs) or (spec_ok and not tcs)) or not req_ok:
            bad.append(item.nodeid)
    if bad:
        raise pytest.UsageError("tests without valid tc/spec/req markers: " + ", ".join(bad))


def pytest_terminal_summary(terminalreporter, exitstatus, config) -> None:
    if _REPORT:
        terminalreporter.section("passplan acceptance report")
        for line in _REPORT:
            terminalreporter.write_line(line)


@pytest.fixture(scope="session")
def report() -> list[str]:
    """Lines printed at the end of the run (TC-49 memory and image sizes, measured values)."""
    return _REPORT


@pytest.fixture(scope="session")
def stack_ready() -> None:
    """The stack must be up and every application ready before a test starts."""
    statuses = web.wait_until_ready(config.APPS)
    if not web.all_ready(statuses):
        pytest.fail(f"stack not ready within {config.READY_WAIT_S:.0f} s: /readyz {statuses}")


@pytest.fixture
def restore_clock(stack_ready: None) -> Iterator[tuple[float, bool]]:
    """Remember sim-clock's speed and pause state and put them back afterwards."""
    with web.client("sim-clock") as c:
        before = clock.get_clock(c, "sim-clock")
    try:
        yield before.speed, before.paused
    finally:
        # Waits until the change has taken effect (design.md §3), so the next test starts
        # at the restored setting.
        simtime.set_speed(before.speed, before.paused)


@pytest.fixture(scope="session")
def content_guard(stack_ready: None) -> Iterator[None]:
    """For tests that write into the mounted `content/` folder: before and after the session,
    put back any tracked file a test changed and remove every `zz-test-*` item, including
    those of an interrupted earlier run (support/content.py)."""
    content.restore_backups()
    content.sweep()
    try:
        yield
    finally:
        content.restore_backups()
        content.sweep()


@pytest.fixture
def list_cleanup(stack_ready: None) -> Iterator[list[tuple[str, str]]]:
    """(scid, activity_id) of every activity a test put on a dynamic list. Teardown removes
    those still listed, so that no test activity is left for passplan-executive to run in
    later increments. Removing one publishes `activity.remove`, which Mission Planning
    ignores for IDs it didn't issue (design.md §6.1)."""
    added: list[tuple[str, str]] = []
    try:
        yield added
    finally:
        by_scid: dict[str, set[str]] = {}
        for scid, activity_id in added:
            by_scid.setdefault(scid, set()).add(activity_id)
        for scid, wanted in by_scid.items():
            try:
                listed = set(admin.ids(admin.get_list(scid)))
            except Exception:  # cleanup must try every spacecraft
                listed = wanted
            for activity_id in sorted(wanted & listed):
                admin.remove(scid, activity_id, reason="acceptance-test cleanup")


@pytest.fixture(scope="session")
def cc_procs(content_guard: None) -> Iterator[procs.Procedures]:
    """The tests' own procedures for command-control (support/procs.py), written once per
    session and served by passplan-administrator before the first test uses them."""
    written = procs.Procedures()
    try:
        written.write()
        written.wait_served()
        yield written
    finally:
        written.remove()


@pytest.fixture
def standins(stack_ready: None) -> Iterator[list[rf.StandIn]]:
    """Stand-in schedules for SCIDs of the tests' own (support/rf.py). Teardown publishes an
    empty snapshot for each, so no link is left."""
    made: list[rf.StandIn] = []
    try:
        yield made
    finally:
        for s in made:
            s.close()


@pytest.fixture
def load_files(stack_ready: None) -> Iterator[rf.LoadFiles]:
    """Load files a test writes into `data/loads/zz-test-…/`, removed afterwards."""
    files = rf.LoadFiles()
    try:
        yield files
    finally:
        files.close()


@pytest.fixture(scope="session")
def ex_procs(content_guard: None) -> Iterator[ex.ExecProcedures]:
    """The procedures of passplan-executive's tests (support/executive.py), written once per
    session and served by passplan-administrator before the first test uses them."""
    written = ex.ExecProcedures()
    try:
        written.write()
        written.wait_served()
        yield written
    finally:
        written.remove()


@pytest.fixture
def ex_templates(content_guard: None) -> Iterator[list[str]]:
    """Contact types of the templates a test wrote (support/executive.py); removed in
    teardown."""
    written: list[str] = []
    try:
        yield written
    finally:
        for contact_type in written:
            content.remove_template(contact_type)


@pytest.fixture
def executive_stopped(stack_ready: None) -> Iterator[None]:
    """passplan-executive stopped for the test and started again afterwards (destructive).

    From increment 4 passplan-executive commands the scenario's spacecraft in every real
    contact (the Nominal template); the emulator checks that send their own commands in a
    real contact need that contact to themselves. Once started again it applies the contact
    times that passed while it was down (design.md §4.8)."""
    compose.stop(names.EXECUTIVE)
    try:
        yield
    finally:
        compose.start(names.EXECUTIVE)
        statuses = web.wait_until_ready([names.EXECUTIVE], timeout=config.RECOVERY_S)
        assert web.all_ready(statuses), f"passplan-executive not ready again: {statuses}"


@pytest.fixture
def at_10x(restore_clock: tuple[float, bool]) -> None:
    """The clock at 10x (test-cases.md §1), put back afterwards."""
    simtime.set_speed(10)


@pytest.fixture
def fault_injector(stack_ready: None) -> Iterator[faults.Injector]:
    """Emulator faults on demand (design.md §6.7, support/faults.py); teardown clears the
    pending faults of every emulator the test used."""
    inj = faults.Injector()
    try:
        yield inj
    finally:
        inj.clear()


@pytest.fixture
def scenario_faults(stack_ready: None) -> Iterator[hardening.ScenarioFaults]:
    """Entries a test adds to sim-clock's scenario runner (`POST /v1/scenario/faults`,
    design.md §6.8). They can't be removed, so teardown waits until each is posted, then
    clears the pending faults of every emulator they target (support/hardening.py)."""
    added = hardening.ScenarioFaults()
    try:
        yield added
    finally:
        left = added.settle()
        for target in sorted(added.targets):
            faults.post(target, {"kind": "clear"})
        if left:
            pytest.fail(f"scenario faults never posted: {left}")


@pytest.fixture
def selections(stack_ready: None) -> Iterator[op.Selections]:
    """SCIDs a test paused or switched to manual; teardown puts them back (Ops Lead resume,
    then automated)."""
    made = op.Selections()
    try:
        yield made
    finally:
        if made.paused:
            op.unpause(sorted(made.paused), reason="acceptance-test cleanup")
        if made.manual:
            op.set_mode(sorted(made.manual), "automated", reason="acceptance-test cleanup")
