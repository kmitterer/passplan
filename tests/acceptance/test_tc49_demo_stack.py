"""TC-49 (REQ-701), for what exists in increment 1: one `docker compose up` brings every
container up healthy; total use stays within 4 cores and 8 GB; the memory and image size of
each container are reported against the targets of design.md §10.1 (at most 128 MB per
emulator, 3 GB for the whole demo). "Contacts running" is a separate test, real from
increment 4 (passplan-executive runs the scenario's contacts).

Sizes: Docker reports memory in MiB and GiB, so the targets are read as 128 MiB and 3 GiB.
A clean laptop can't be reproduced by the test; it runs `up` on the stack as it is.
"""

from __future__ import annotations

import time
from datetime import timedelta

import pytest

from support import compose, config, simtime
from support import executive as ex
from support import http as web

pytestmark = [pytest.mark.tc("TC-49"), pytest.mark.req("REQ-701")]

MIB = 1024**2
GIB = 1024**3
EMULATOR_MEMORY_TARGET = 128 * MIB
DEMO_MEMORY_TARGET = 3 * GIB
LAPTOP_MEMORY = 8 * GIB
LAPTOP_CORES = 4
UP_TIMEOUT_S = 600.0
HEALTHY_WAIT_S = 300.0
ACTIVE_WITHIN_REAL_S = 10.0

EXPECTED_SERVICES = set(config.APPS) | {
    config.KAFKA_SERVICE,
    config.KAFKA_INIT_SERVICE,
    config.POSTGRES_SERVICE,
    config.REDIS_SERVICE,
}


def _problems(states: dict[str, compose.ContainerState]) -> list[str]:
    problems = []
    for service in sorted(EXPECTED_SERVICES - set(states)):
        problems.append(f"{service}: no container")
    for service, st in sorted(states.items()):
        if service in config.ONE_SHOT_SERVICES:
            if st.state != "exited" or st.exit_code != 0:
                problems.append(
                    f"{service}: one-shot is {st.state} (exit {st.exit_code}), not exited 0"
                )
        elif st.state != "running" or st.health != "healthy":
            problems.append(f"{service}: {st.state}, health {st.health or 'none (no healthcheck)'}")
    return problems


def test_tc49_one_command_brings_up_a_healthy_stack(report: list[str]) -> None:
    started = time.monotonic()
    compose.run("up", "-d", timeout=UP_TIMEOUT_S)
    deadline = time.monotonic() + HEALTHY_WAIT_S
    problems = ["not checked"]
    while time.monotonic() < deadline:
        problems = _problems(compose.ps())
        if not problems:
            break
        time.sleep(2.0)
    report.append(f"TC-49 up: healthy after {time.monotonic() - started:.0f} s")
    assert not problems, (
        f"not all containers healthy {HEALTHY_WAIT_S:.0f} s after `up`:\n" + "\n".join(problems)
    )
    statuses = web.wait_until_ready(config.APPS, timeout=60)
    assert web.all_ready(statuses), f"healthy but not ready: {statuses}"


def test_tc49_memory_cpu_and_image_sizes(stack_ready: None, report: list[str]) -> None:
    states = compose.ps()
    running = {s: st for s, st in states.items() if st.state == "running"}
    by_name = {st.name: s for s, st in running.items()}
    measured = compose.stats([st.container_id for st in running.values()])

    problems: list[str] = []
    total_mem = 0
    total_cpu = 0.0
    limit_mem = 0
    limit_cpu = 0.0
    report.append("TC-49 container        memory      target     mem limit  cpu limit  image size")
    for row in sorted(measured, key=lambda r: by_name.get(r.name, r.name)):
        service = by_name.get(row.name, row.name)
        total_mem += row.mem_bytes
        total_cpu += row.cpu_percent
        info = compose.inspect(running[service].container_id)
        host = info.get("HostConfig", {})
        mem_limit = int(host.get("Memory") or 0)
        cpu_limit = int(host.get("NanoCpus") or 0) / 1e9
        limit_mem += mem_limit
        limit_cpu += cpu_limit
        image = compose.inspect(info["Image"], kind="image")
        image_size = int(image.get("Size") or 0)
        target = EMULATOR_MEMORY_TARGET if service in config.EMULATORS else None
        report.append(
            f"TC-49 {service:<22} {row.mem_bytes / MIB:7.1f} MiB "
            f"{(f'<= {target // MIB} MiB' if target else '-'):>10} "
            f"{(f'{mem_limit / MIB:.0f} MiB' if mem_limit else 'none'):>10} "
            f"{(f'{cpu_limit:.2f}' if cpu_limit else 'none'):>9} "
            f"{image_size / MIB:8.1f} MiB"
        )
        if target and row.mem_bytes > target:
            problems.append(
                f"{service}: {row.mem_bytes / MIB:.1f} MiB, target <= {target // MIB} MiB"
            )
        if not mem_limit or not cpu_limit:
            problems.append(f"{service}: no memory or CPU limit (design.md §10.1)")
    report.append(
        f"TC-49 total memory {total_mem / MIB:.0f} MiB (target <= {DEMO_MEMORY_TARGET // GIB} GiB, "
        f"laptop {LAPTOP_MEMORY // GIB} GiB); CPU {total_cpu:.0f}% of {LAPTOP_CORES * 100}%; "
        f"sum of limits {limit_mem / GIB:.2f} GiB, {limit_cpu:.2f} cores"
    )
    if total_mem > DEMO_MEMORY_TARGET:
        problems.append(f"total memory {total_mem / MIB:.0f} MiB > {DEMO_MEMORY_TARGET // MIB} MiB")
    if total_mem > LAPTOP_MEMORY:
        problems.append(f"total memory {total_mem / MIB:.0f} MiB > {LAPTOP_MEMORY // MIB} MiB")
    if total_cpu > LAPTOP_CORES * 100:
        problems.append(f"total CPU {total_cpu:.0f}% > {LAPTOP_CORES * 100}%")
    assert not problems, "\n".join(problems)


def test_tc49_contacts_running(restore_clock: tuple[float, bool]) -> None:
    """From increment 4 passplan-executive runs the scenario's contacts. "Contacts running":
    it has upcoming contacts, and one is active now or once the clock reaches the earliest
    upcoming `start_at` (AOS - 2 min)."""
    upcoming = ex.contacts("upcoming")
    assert upcoming, "passplan-executive has no upcoming contact"
    if not ex.contacts("active"):
        first = min(simtime.parse(str(c["start_at"])) for c in upcoming)
        simtime.advance_to(first + timedelta(seconds=10), then_speed=10)
        deadline = time.monotonic() + ACTIVE_WITHIN_REAL_S
        while not ex.contacts("active") and time.monotonic() < deadline:
            time.sleep(0.5)
    active = ex.contacts("active")
    assert active, "no active contact, even after the earliest upcoming start_at"
