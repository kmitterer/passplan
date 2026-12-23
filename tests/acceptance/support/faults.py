"""Emulator faults on demand (design.md §6.7, REQ-704): `POST /v1/faults` on command-control,
ground and spacecraft.

Fixed by the spec: the body `{"kind": ..., ...}` with the fields of §6.7's table; 202 with
`{fault_id, kind}`, except `set-telemetry`, which takes effect at once: 200 with `{scid,
values{}}` (§6.4, D-44); 422 for an unknown kind or a missing or bad field; `{"kind": "clear"}`
removes the emulator's pending faults; faults are kept in memory and each applies once
unless it has `count`. A fault that names a procedure applies to that procedure's next
execution for that spacecraft after it is accepted.

Assumed (see `ASSUMED`):
- `count` is an integer field of the same body ("applies once unless it has `count`").
- Several faults may be pending for one execution and all apply to it: a `prompt` and a
  `stall` of phase `finish` on the same procedure make its next execution prompt and, once
  it is cancelled, hold its `task.finish` back (TC-28).
- `fail-step` fails the step without performing it (a failed `send` uplinks nothing).
- `stall` holds the execution itself back, so events stay in order: a held `task.advance`
  is not overtaken by later steps or by `task.finish`.

The fixture `faults` (conftest.py) posts `clear` to every emulator a test used, in teardown.
"""

from __future__ import annotations

from typing import Any

import httpx

from support import config, names

CC = names.COMMAND_CONTROL
GROUND = names.GROUND
SPACECRAFT = names.SPACECRAFT
EMULATORS = (CC, GROUND, SPACECRAFT)
STALL_PHASES = ("begin", "advance", "finish")
INJECTED = "injected failure at step {k}"  # §6.7 fail-step's message
PROMPT_TEXT = "Acceptance test: injected prompt, retry or cancel?"

ASSUMED = (
    "faults: `count` is an integer field of the fault body",
    "faults: several faults pending for one execution all apply to it (prompt + stall finish)",
    "faults: fail-step fails the step without performing it",
    "faults: a stall holds the execution back, so its events stay in order",
)


def post(emulator: str, body: dict[str, Any]) -> httpx.Response:
    with httpx.Client(base_url=config.base_url(emulator), timeout=5.0) as c:
        return c.post("/v1/faults", json=body)


SET_TELEMETRY = "set-telemetry"


def _telemetry_answer(emulator: str, body: dict[str, Any], resp: httpx.Response) -> dict:
    """`set-telemetry` answers 200 with `{scid, values{}}` (design.md §6.4, §6.7, D-44)."""
    what = f"{emulator} POST /v1/faults {SET_TELEMETRY}"
    assert resp.status_code == 200, (
        f"{what}: HTTP {resp.status_code} {resp.text[:200]!r}, expected 200 (D-44)"
    )
    answer = resp.json()
    assert isinstance(answer, dict), f"{what} answered {answer!r}"
    assert answer.get("scid") == body.get("scid"), f"{what} answered {answer!r}, wrong scid"
    assert isinstance(answer.get("values"), dict), f"{what} answered {answer!r}, no values{{}}"
    return answer


class Injector:
    """Posts faults and remembers which emulators got one, so teardown can clear them."""

    def __init__(self) -> None:
        self.used: set[str] = set()
        self.accepted: list[dict[str, Any]] = []

    def inject(self, emulator: str, body: dict[str, Any]) -> dict[str, Any]:
        self.used.add(emulator)
        resp = post(emulator, body)
        if body.get("kind") == SET_TELEMETRY:
            return _telemetry_answer(emulator, body, resp)
        assert resp.status_code == 202, (
            f"{emulator} POST /v1/faults {body.get('kind')}: HTTP {resp.status_code} "
            f"{resp.text[:200]!r}, expected 202 (design.md §6.7)"
        )
        answer = resp.json()
        assert isinstance(answer, dict), f"{emulator} POST /v1/faults answered {answer!r}"
        assert answer.get("kind") == body["kind"], (
            f"{emulator} POST /v1/faults answered {answer!r}, expected {{fault_id, kind}}"
        )
        assert isinstance(answer.get("fault_id"), str), f"{emulator}: no fault_id in {answer!r}"
        assert answer["fault_id"], f"{emulator}: empty fault_id"
        self.accepted.append({"emulator": emulator, **body, "fault_id": answer["fault_id"]})
        return answer

    def clear(self) -> None:
        for emulator in sorted(self.used):
            post(emulator, {"kind": "clear"})

    # ---- command-control ----

    def fail_step(self, scid: str, procedure_id: str, step: int, count: int | None = None) -> None:
        body: dict[str, Any] = {
            "kind": "fail-step",
            "scid": scid,
            "procedure_id": procedure_id,
            "step": step,
        }
        if count is not None:
            body["count"] = count
        self.inject(CC, body)

    def prompt(self, scid: str, procedure_id: str, step: int, text: str) -> None:
        self.inject(
            CC,
            {
                "kind": "prompt",
                "scid": scid,
                "procedure_id": procedure_id,
                "step": step,
                "text": text,
            },
        )

    def stall(self, scid: str, procedure_id: str, phase: str, seconds: float) -> None:
        assert phase in STALL_PHASES
        self.inject(
            CC,
            {
                "kind": "stall",
                "scid": scid,
                "procedure_id": procedure_id,
                "phase": phase,
                "seconds": seconds,
            },
        )

    def overrun(self, scid: str, procedure_id: str, seconds: float) -> None:
        self.inject(
            CC, {"kind": "overrun", "scid": scid, "procedure_id": procedure_id, "seconds": seconds}
        )

    def ignore_cancel(self, scid: str, procedure_id: str) -> None:
        self.inject(CC, {"kind": "ignore-cancel", "scid": scid, "procedure_id": procedure_id})

    # ---- ground ----

    def no_link(self, scid: str, contact_id: str) -> None:
        self.inject(GROUND, {"kind": "no-link", "scid": scid, "contact_id": contact_id})

    def drop_early(self, scid: str, contact_id: str, seconds_before_los: float) -> None:
        self.inject(
            GROUND,
            {
                "kind": "drop-early",
                "scid": scid,
                "contact_id": contact_id,
                "seconds_before_los": seconds_before_los,
            },
        )

    def late_aos(self, scid: str, contact_id: str, seconds: float) -> None:
        self.inject(
            GROUND, {"kind": "late-aos", "scid": scid, "contact_id": contact_id, "seconds": seconds}
        )

    # ---- spacecraft ----

    def reject_command(self, scid: str, command: str, reason: str) -> None:
        self.inject(
            SPACECRAFT,
            {"kind": "reject-command", "scid": scid, "command": command, "reason": reason},
        )
