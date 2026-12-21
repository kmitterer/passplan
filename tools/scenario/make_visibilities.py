"""Make the default scenario's visibility file (design.md §6.1, BD-33).

Synthetic, but shaped like the real thing: 12 spacecraft (SCIDs "101" to "112") on near-polar
circular orbits of about 95 min, in two planes of six, seen from Svalbard (78.2 N) on most
orbits and from Fairbanks (64.8 N) on some. A pass is the time the sub-satellite point is
within the site's visibility circle (a fixed Earth central angle, about a 5 degree elevation
mask); passes shorter than 5 min are left out.

Deterministic: a fixed seed, fixed steps and whole-second times. The output is committed as
``content/scenarios/default/visibilities.csv``; a test checks that running this again gives
the same file. Standard library only.

    python tools/scenario/make_visibilities.py > content/scenarios/default/visibilities.csv
"""

from __future__ import annotations

import argparse
import math
import random
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

SEED = 20270104
START = datetime(2027, 1, 4, tzinfo=UTC)
DAYS = 3
STEP_S = 10
MIN_PASS_S = 300
VISIBILITY_DEG = 19.0
"""Earth central angle of the visibility circle: about 5 deg elevation from 600 km."""
EARTH_RATE_DEG_S = 360.0 / 86_164.0
INCLINATION_DEG = 97.8
PLANES = 2
PER_PLANE = 6
FIRST_SCID = 101


@dataclass(frozen=True, slots=True)
class Site:
    name: str
    lat_deg: float
    lon_deg: float


SITES = (Site("svalbard", 78.23, 15.41), Site("fairbanks", 64.86, -147.85))


@dataclass(frozen=True, slots=True)
class Orbit:
    scid: str
    period_s: float
    raan_deg: float
    phase_deg: float


@dataclass(frozen=True, slots=True)
class Visibility:
    scid: str
    site: str
    aos: datetime
    los: datetime


def orbits(seed: int = SEED) -> list[Orbit]:
    """Two planes 90 deg apart, six spacecraft each, with small seeded variations."""
    rng = random.Random(seed)
    result: list[Orbit] = []
    for plane in range(PLANES):
        raan = plane * 90.0 + rng.uniform(-5.0, 5.0)
        for slot in range(PER_PLANE):
            scid = str(FIRST_SCID + plane * PER_PLANE + slot)
            period = 95.0 * 60.0 + rng.uniform(-30.0, 30.0)
            phase = slot * 360.0 / PER_PLANE + plane * 30.0 + rng.uniform(-4.0, 4.0)
            result.append(Orbit(scid, period, raan, phase))
    return result


def central_angle_deg(orbit: Orbit, site: Site, t_s: float) -> float:
    """Angle at the Earth's centre between the sub-satellite point and the site."""
    inc = math.radians(INCLINATION_DEG)
    u = math.radians(orbit.phase_deg + 360.0 * t_s / orbit.period_s)
    lat = math.asin(math.sin(inc) * math.sin(u))
    lon = (
        math.radians(orbit.raan_deg)
        + math.atan2(math.cos(inc) * math.sin(u), math.cos(u))
        - math.radians(EARTH_RATE_DEG_S * t_s)
    )
    site_lat = math.radians(site.lat_deg)
    d_lon = lon - math.radians(site.lon_deg)
    cos_angle = math.sin(lat) * math.sin(site_lat) + math.cos(lat) * math.cos(site_lat) * math.cos(
        d_lon
    )
    return math.degrees(math.acos(max(-1.0, min(1.0, cos_angle))))


def _crossing(orbit: Orbit, site: Site, t0: int, t1: int) -> int:
    """The whole second in (t0, t1] where visibility changes, by bisection."""
    inside0 = central_angle_deg(orbit, site, t0) <= VISIBILITY_DEG
    low, high = t0, t1
    while high - low > 1:
        mid = (low + high) // 2
        if (central_angle_deg(orbit, site, mid) <= VISIBILITY_DEG) == inside0:
            low = mid
        else:
            high = mid
    return high


def visibilities(seed: int = SEED, days: int = DAYS) -> list[Visibility]:
    """Every pass of at least MIN_PASS_S, in order of AOS, then SCID, then site."""
    end_s = days * 86_400
    found: list[Visibility] = []
    for orbit in orbits(seed):
        for site in SITES:
            aos_s: int | None = None
            previous = central_angle_deg(orbit, site, 0) <= VISIBILITY_DEG
            for t in range(STEP_S, end_s + 1, STEP_S):
                inside = central_angle_deg(orbit, site, t) <= VISIBILITY_DEG
                if inside and not previous:
                    aos_s = _crossing(orbit, site, t - STEP_S, t)
                elif previous and not inside and aos_s is not None:
                    los_s = _crossing(orbit, site, t - STEP_S, t)
                    if los_s - aos_s >= MIN_PASS_S:
                        found.append(
                            Visibility(
                                orbit.scid,
                                site.name,
                                START + timedelta(seconds=aos_s),
                                START + timedelta(seconds=los_s),
                            )
                        )
                    aos_s = None
                previous = inside
    found.sort(key=lambda v: (v.aos, v.scid, v.site))
    return found


def _time(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def render(rows: list[Visibility]) -> str:
    lines = ["scid,site,aos,los,contact_type"]
    lines += [f"{v.scid},{v.site},{_time(v.aos)},{_time(v.los)}," for v in rows]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--days", type=int, default=DAYS)
    args = parser.parse_args(argv)
    sys.stdout.buffer.write(render(visibilities(args.seed, args.days)).encode("utf-8"))


if __name__ == "__main__":
    main()
