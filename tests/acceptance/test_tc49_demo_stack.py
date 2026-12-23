"""TC-49 (REQ-701): one `docker compose up` brings every container up healthy; total use stays
within 4 cores and 8 GB; the peak memory and image size of each container are reported
against the targets of design.md §10.1 (at most 128 MB per emulator, 3 GB for the whole
demo). From increment 7 (design.md §6.8) a container over its target is reported, not
failed: the test fails only above the 4-core and 8 GB totals. "Contacts running" is a
separate test, real from increment 4 (passplan-executive runs the scenario's contacts).

Peak memory: the container's cgroup v2 `memory.peak` (support/hardening.py), or the highest
of a few `docker stats` samples where that can't be read.

Sizes: Docker reports memory in MiB and GiB, so the targets are read as 128 MiB and 3 GiB.
A clean laptop can't be reproduced by the test; it runs `up` on the stack as it is.
"""

from __future__ import annotations

import time
from datetime import timedelta

import pytest

from support import compose, config, hardening, simtime
from support import executive as ex
from support import http as web

pytestmark = [pytest.mark.tc("TC-49"), pytest.mark.req("REQ-701")]

MIB = hardening.MIB
GIB = hardening.GIB
LAPTOP_MEMORY = hardening.LAPTOP_MEMORY
LAPTOP_CORES = hardening.LAPTOP_CORES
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
    """design.md §6.8: each container's peak memory and image size are reported against
    §10.1's targets (128 MiB per emulator, 3 GiB for the demo); the test fails only above the
    4-core and 8 GiB totals: the measured memory (peaks added up) and the measured CPU. The
    limits are reported for information only (§10.1, D-25: CPU limits are caps, not a
    budget)."""
    states = compose.ps()
    running = {s: st for s, st in states.items() if st.state == "running"}
    by_name = {st.name: s for s, st in running.items()}
    sampled = hardening.sampled_memory([st.container_id for st in running.values()])

    problems: list[str] = []
    notes: list[str] = []
    total_mem = 0
    total_cpu = 0.0
    limit_mem = 0
    limit_cpu = 0.0
    report.append("TC-49 container        peak memory  target     mem limit  cpu limit  image size")
    for name, (sampled_mem, cpu) in sorted(sampled.items(), key=lambda x: by_name.get(x[0], x[0])):
        service = by_name.get(name, name)
        cid = running[service].container_id
        peak = hardening.peak_memory(cid)
        mem = max(peak or 0, sampled_mem)
        source = "" if peak is not None else " (sampled)"
        total_mem += mem
        total_cpu += cpu
        info = compose.inspect(cid)
        host = info.get("HostConfig", {})
        mem_limit = int(host.get("Memory") or 0)
        cpu_limit = int(host.get("NanoCpus") or 0) / 1e9
        limit_mem += mem_limit
        limit_cpu += cpu_limit
        image = compose.inspect(info["Image"], kind="image")
        image_size = int(image.get("Size") or 0)
        target = hardening.EMULATOR_MEMORY_TARGET if service in config.EMULATORS else None
        report.append(
            f"TC-49 {service:<22} {mem / MIB:7.1f} MiB{source} "
            f"{(f'<= {target // MIB} MiB' if target else '-'):>10} "
            f"{(f'{mem_limit / MIB:.0f} MiB' if mem_limit else 'none'):>10} "
            f"{(f'{cpu_limit:.2f}' if cpu_limit else 'none'):>9} "
            f"{image_size / MIB:8.1f} MiB"
        )
        if target and mem > target:
            notes.append(f"{service}: peak {mem / MIB:.1f} MiB, target <= {target // MIB} MiB")
        if not mem_limit or not cpu_limit:
            notes.append(f"{service}: no memory or CPU limit (design.md §10.1)")
    report.append(
        f"TC-49 total peak memory {total_mem / MIB:.0f} MiB (target <= "
        f"{hardening.DEMO_MEMORY_TARGET // GIB} GiB, laptop {LAPTOP_MEMORY // GIB} GiB); CPU "
        f"{total_cpu:.0f}% of {LAPTOP_CORES * 100}%; sum of limits {limit_mem / GIB:.2f} GiB, "
        f"{limit_cpu:.2f} cores"
    )
    if total_mem > hardening.DEMO_MEMORY_TARGET:
        notes.append(f"total peak memory {total_mem / MIB:.0f} MiB above the 3 GiB target")
    report += [f"TC-49 over target (reported, not failed): {n}" for n in notes]
    if total_mem > LAPTOP_MEMORY:
        problems.append(f"total memory {total_mem / MIB:.0f} MiB > {LAPTOP_MEMORY // MIB} MiB")
    if total_cpu > LAPTOP_CORES * 100:
        problems.append(f"total CPU {total_cpu:.0f}% > {LAPTOP_CORES * 100}%")
    # design.md §10.1, D-25: CPU limits are caps against a runaway container, not a budget
    # that adds up to 4 cores; their sum is reported above, for information only.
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
