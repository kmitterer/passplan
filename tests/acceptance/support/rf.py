"""spacecraft (design.md §6.4), ground (§6.5) and the emulated RF path, from outside.

- `vehicles`, `vehicle`, `set_telemetry`: spacecraft's API.
- `links`: ground's `GET /v1/links`.
- `real_contacts`, `next_contact`, `quiet_scid`: contacts of Mission Planning's latest real
  schedule per spacecraft (the topic is compacted; the tests' own `zz-test-…` SCIDs left out).
- `StandIn`: schedule snapshots for a SCID of the tests' own, `zz-test-…`, outside the
  scenario, as a stand-in for Mission Planning. ground follows the latest snapshot per
  spacecraft (§6.5), so this gives contacts at chosen times without touching the scenario's
  spacecraft. Mission Planning republishes only at its daily cycle, so a stand-in snapshot
  for a real spacecraft would replace its real schedule until then; one for a SCID of the
  tests' own replaces nothing. Each stand-in ends with an empty snapshot ("nothing is
  scheduled", §2.2), so no link is left behind. [assumption, reported: §6.5 doesn't limit
  ground to the scenario's spacecraft]
  passplan-executive follows these snapshots too (from increment 4). A contact's type is
  `NO_TEMPLATE` unless the test names one: a type with no template, which
  passplan-executive rejects with a `template-missing` alert (REQ-004), so it runs nothing
  for the ground and command-control tests' contacts. The executive's own tests name their
  templates (support/executive.py).
- `LoadFiles`: load files the tests write into `data/loads/zz-test-…/` (the folder is
  mounted at `/data/loads` in command-control, §6.1, §10.1).

Response shapes (design.md §6.6): `GET /v1/spacecraft` is `{"spacecraft": [{scid,
values{}}]}`; `GET /v1/spacecraft/{scid}` and the `set-telemetry` response are `{scid,
values{}}`; `GET /v1/links` is `{"links": [...]}`.
"""

from __future__ import annotations

import json
import shutil
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import httpx

from support import config, content, kafka, names, planning, simtime

# §6.4: every vehicle's telemetry values (load_date once a load is stored).
TELEMETRY = (
    "tx_state",
    "battery_soc",
    "storage_used_pct",
    "schedule_version",
    "heater_state",
    "safe_mode",
    "temperature_c",
    "command_count",
    "burn_complete",
)
# §6.4; `schedule_version` (an integer >= 0) from increment 8, for TC-66 (BD-107).
SETTABLE = ("battery_soc", "storage_used_pct", "temperature_c", "safe_mode", "schedule_version")
INITIAL: dict[str, Any] = {
    "tx_state": "off",
    "battery_soc": 80,
    "storage_used_pct": 40,
    "schedule_version": 0,
    "heater_state": "off",
    "safe_mode": False,
    "temperature_c": 20,
    "command_count": 0,
    "burn_complete": False,
}
STORAGE_GROWTH_PER_S = 0.0005  # §6.4 (about 43 a day)
FRAME_PERIOD_S = 2.0  # §6.4: a frame every 2 s while transmitting
CONTAINER_LOADS_DIR = "/data/loads"  # §6.1
# A contact type with no template (never written): passplan-executive rejects such a contact
# and starts nothing for it (REQ-004).
NO_TEMPLATE = f"{content.TEST_PREFIX}no-template"


def _client(app: str) -> httpx.Client:
    return httpx.Client(base_url=config.base_url(app), timeout=5.0)


def _items(body: Any, name: str) -> list[Any]:
    """The list under `name` of an object holding only it (§6.6)."""
    if not isinstance(body, dict) or set(body) != {name} or not isinstance(body[name], list):
        raise AssertionError(f"response is not {{{name!r}: [...]}}: {body!r}")
    return body[name]


def values_of(entry: Any) -> dict[str, Any]:
    """A vehicle's `values` from `{scid, values{}}` (§6.6)."""
    if not isinstance(entry, dict) or set(entry) != {"scid", "values"}:
        raise AssertionError(f"vehicle is not {{scid, values}}: {entry!r}")
    if not isinstance(entry["values"], dict):
        raise AssertionError(f"vehicle values is not an object: {entry!r}")
    return dict(entry["values"])


# ---- spacecraft ----


def get_spacecraft(path: str = "") -> httpx.Response:
    with _client(names.SPACECRAFT) as c:
        return c.get(f"/v1/spacecraft{path}")


def vehicles() -> dict[str, dict[str, Any]]:
    resp = get_spacecraft()
    assert resp.status_code == 200, f"GET /v1/spacecraft: HTTP {resp.status_code}"
    return {str(v.get("scid")): values_of(v) for v in _items(resp.json(), "spacecraft")}


def vehicle(scid: str) -> dict[str, Any]:
    resp = get_spacecraft(f"/{scid}")
    assert resp.status_code == 200, f"GET /v1/spacecraft/{scid}: HTTP {resp.status_code}"
    return values_of(resp.json())


def post_fault(body: dict[str, Any]) -> httpx.Response:
    with _client(names.SPACECRAFT) as c:
        return c.post("/v1/faults", json=body)


def set_telemetry(scid: str, values: dict[str, Any]) -> dict[str, Any]:
    """`POST /v1/faults` `set-telemetry` (§6.4); returns the new values."""
    resp = post_fault({"kind": "set-telemetry", "scid": scid, "values": values})
    assert resp.status_code in (200, 201), (
        f"POST /v1/faults set-telemetry {sorted(values)}: HTTP {resp.status_code}"
    )
    return values_of(resp.json())


# ---- ground ----


def get_links() -> httpx.Response:
    with _client(names.GROUND) as c:
        return c.get("/v1/links")


def links() -> list[dict[str, Any]]:
    resp = get_links()
    assert resp.status_code == 200, f"GET /v1/links: HTTP {resp.status_code}"
    return [x for x in _items(resp.json(), "links") if isinstance(x, dict)]


def links_of(scid: str) -> list[dict[str, Any]]:
    return [x for x in links() if x.get("scid") == scid]


# ---- Mission Planning's real contacts ----


@dataclass(frozen=True)
class Contact:
    scid: str
    contact_id: str
    antenna: str
    aos: datetime
    los: datetime
    contact_type: str

    @property
    def length_s(self) -> float:
        return (self.los - self.aos).total_seconds()

    def as_dict(self) -> dict[str, Any]:
        return {
            "contact_id": self.contact_id,
            "antenna": self.antenna,
            "aos": simtime.fmt(self.aos),
            "los": simtime.fmt(self.los),
            "contact_type": self.contact_type,
        }


def real_contacts() -> list[Contact]:
    """The contacts of the latest real schedule of every scenario spacecraft, by AOS."""
    out: list[Contact] = []
    for scid, recs in planning.schedule_events().items():
        if scid not in planning.SCIDS or not recs:
            continue
        latest = max(recs, key=lambda r: (r.data.get("schedule_version") or 0, r.offset))
        for c in latest.data.get("contacts") or []:
            out.append(
                Contact(
                    scid=scid,
                    contact_id=str(c["contact_id"]),
                    antenna=str(c["antenna"]),
                    aos=simtime.parse(str(c["aos"])),
                    los=simtime.parse(str(c["los"])),
                    contact_type=str(c.get("contact_type")),
                )
            )
    return sorted(out, key=lambda c: (c.aos, c.scid))


def next_contact(after: datetime, contacts: list[Contact] | None = None, pred=None) -> Contact:
    """The first real contact with AOS at or after `after` that `pred` accepts."""
    for c in contacts if contacts is not None else real_contacts():
        if c.aos >= after and (pred is None or pred(c)):
            return c
    raise AssertionError(
        f"no real contact with AOS after {simtime.fmt(after)} in Mission Planning's latest "
        f"schedules: the scenario may have run out of contacts (restart it: clean, up)"
    )


def quiet_scid(duration_s: float, exclude: tuple[str, ...] = ()) -> str:
    """A scenario spacecraft with no link now and no contact in the next `duration_s`
    simulated seconds (plus a minute of margin), so nothing gets through to it."""
    now = simtime.now()
    end = now + timedelta(seconds=duration_s + 60)
    contacts = real_contacts()
    linked = {str(x.get("scid")) for x in links()}
    for scid in planning.SCIDS:
        if scid in exclude or scid in linked:
            continue
        if any(c.scid == scid and c.aos < end and c.los > now for c in contacts):
            continue
        return scid
    raise AssertionError(f"no spacecraft is without a contact for {duration_s:.0f} s")


# ---- stand-in schedules for the tests' own SCIDs ----


class StandIn:
    """Stand-in for Mission Planning's `contact-schedule.update.v1` for one SCID of the
    tests' own (`zz-test-…`), never one of the scenario's."""

    def __init__(self, label: str = "gnd") -> None:
        self.scid = f"{content.TEST_PREFIX}{label}-{uuid.uuid4().hex[:8]}"
        self.version = 0
        self.published: list[dict[str, Any]] = []
        self._n = 0

    def contact(
        self,
        aos: datetime,
        los: datetime,
        antenna: str = "SVB-1",
        contact_type: str = NO_TEMPLATE,
        contact_id: str | None = None,
    ) -> Contact:
        self._n += 1
        cid = contact_id or planning.new_contact_id()  # #28: valid as old and new IDs
        return Contact(self.scid, cid, antenna, aos, los, contact_type)

    def publish(self, contacts: list[Contact], *, again: dict[str, Any] | None = None) -> dict:
        """Publish a snapshot with these contacts (or exactly the event `again`)."""
        if again is not None:
            event = again
        else:
            self.version += 1
            now = simtime.now()
            starts = [c.aos for c in contacts] or [now]
            ends = [c.los for c in contacts] or [now]
            event = kafka.cloudevent(
                names.SCHEDULE_UPDATE,
                names.MISSION_PLANNING,
                {
                    "scid": self.scid,
                    "schedule_version": self.version,
                    "horizon": {
                        "start": simtime.fmt(min([now, *starts])),
                        "end": simtime.fmt(max([now, *ends]) + timedelta(hours=1)),
                    },
                    "contacts": [c.as_dict() for c in contacts],
                },
                simtime.now_text(),
                subject=self.scid,
            )
        kafka.publish(names.SCHEDULE_TOPIC, self.scid, event)
        self.published.append(event)
        return event

    def close(self) -> None:
        """An empty snapshot: nothing scheduled, so no link is left (§2.2)."""
        self.publish([])


# ---- load files ----


class LoadFiles:
    """Load files written by the tests into `data/loads/zz-test-…/` (removed on close)."""

    def __init__(self) -> None:
        self.folder = f"{content.TEST_PREFIX}loads-{uuid.uuid4().hex[:8]}"
        self.host = content.loads_dir() / self.folder

    def write(self, name: str, body: dict[str, Any] | str) -> str:
        """Write one file; returns its absolute path in command-control's container."""
        self.host.mkdir(parents=True, exist_ok=True)
        text = body if isinstance(body, str) else json.dumps(body, indent=2)
        tmp = self.host / f".{name}.tmp"
        tmp.write_text(text, encoding="utf-8", newline="\n")
        tmp.replace(self.host / name)
        return f"{CONTAINER_LOADS_DIR}/{self.folder}/{name}"

    def close(self) -> None:
        shutil.rmtree(self.host, ignore_errors=True)


def load_file(
    scid: str, load_date: str, schedule_version: int, contacts: list[Contact]
) -> dict[str, Any]:
    """A load file as §6.1 describes it."""
    return {
        "scid": scid,
        "load_date": load_date,
        "schedule_version": schedule_version,
        "contacts": [
            {
                "contact_id": c.contact_id,
                "antenna": c.antenna,
                "aos": simtime.fmt(c.aos),
                "los": simtime.fmt(c.los),
            }
            for c in contacts
        ],
    }


# ---- frames ----


def frames_of(t: kafka.Tap, topic: str, scid: str) -> list[kafka.Record]:
    """Frames of one spacecraft on a downlink topic, in the order they were published."""
    return sorted(
        t.records(lambda r: r.topic == topic and r.key == scid),
        key=lambda r: (r.partition, r.offset),
    )


def frame_values(rec: kafka.Record) -> dict[str, Any]:
    v = rec.data.get("values")
    return v if isinstance(v, dict) else {}


def acks_for(frames: list[kafka.Record], command_id: str) -> list[tuple[kafka.Record, dict]]:
    out = []
    for f in frames:
        for ack in f.data.get("acks") or []:
            if isinstance(ack, dict) and ack.get("command_id") == command_id:
                out.append((f, ack))
    return out
