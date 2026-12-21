"""Follows one spacecraft's dynamic list through its `passplan.dynamic-list.update.v1` events
(design.md §5.2, §5.3) and checks each change against the list before it.

Other producers (the real Mission Planning, at its daily cycle) may change the same list
while a test runs. So each change is checked against the event with the list_version just
before it, never against what the test last saw: that is design.md §5.3's "applies the
change to the list as it is".
"""

from __future__ import annotations

from typing import Any

from support import admin, kafka, names


def is_list_update(scid: str):
    def pred(r: kafka.Record) -> bool:
        return r.key == scid and r.type == names.DYNAMIC_LIST_UPDATE

    return pred


def is_change(scid: str, kind: str, activity_id: str):
    def pred(r: kafka.Record) -> bool:
        change = r.data.get("change") or {}
        return (
            r.key == scid
            and r.type == names.DYNAMIC_LIST_UPDATE
            and change.get("kind") == kind
            and change.get("activity_id") == activity_id
        )

    return pred


class ListHistory:
    def __init__(self, tap: kafka.Tap, scid: str, baseline: dict[str, Any]) -> None:
        self.tap = tap
        self.scid = scid
        self.versions: dict[int, dict[str, Any]] = {int(baseline["list_version"]): baseline}

    def refresh(self) -> None:
        for rec in self.tap.records(is_list_update(self.scid)):
            version = rec.data.get("list_version")
            if isinstance(version, int):
                self.versions[version] = rec.data

    def wait_change(self, kind: str, activity_id: str, timeout_s: float) -> kafka.Record | None:
        rec = self.tap.first(is_change(self.scid, kind, activity_id), timeout_s)
        self.refresh()
        return rec

    def latest(self) -> dict[str, Any]:
        self.refresh()
        return self.versions[max(self.versions)]

    def check_change(
        self, rec: kafka.Record, *, position: int | None = None
    ) -> tuple[list[str], dict[str, Any] | None]:
        """Problems with one change, and the list before it. `position` is where an operator
        add or move put the activity (None: at the end, as Mission Planning adds)."""
        self.refresh()
        data = rec.data
        version = data.get("list_version")
        where = f"list_version {version} ({rec.describe()})"
        problems = admin.list_body_problems(data, self.scid, where)
        if not isinstance(version, int):
            return problems, None
        before = self.versions.get(version - 1)
        if before is None:
            return [
                *problems,
                f"{where}: no list_version {version - 1} seen before it; list_version must go "
                f"up by one with every change (seen: {sorted(self.versions)})",
            ], None
        change = data.get("change") or {}
        kind, aid = change.get("kind"), change.get("activity_id")
        prev = list(before.get("activities", []))
        prev_ids = [a.get("activity_id") for a in prev]
        got = list(data.get("activities", []))
        got_ids = [a.get("activity_id") for a in got]

        if kind == "add":
            if aid in prev_ids:
                problems.append(f"{where}: add of {aid}, which was already listed")
            expected = list(prev_ids)
            expected.insert(len(expected) if position is None else position, aid)
        elif kind in ("remove", "complete"):
            if aid not in prev_ids:
                problems.append(f"{where}: {kind} of {aid}, which was not listed")
            expected = [i for i in prev_ids if i != aid]
        elif kind == "move":
            expected = [i for i in prev_ids if i != aid]
            expected.insert(len(expected) if position is None else position, aid)
        else:
            return [*problems, f"{where}: unknown change kind {kind!r}"], before
        if got_ids != expected:
            problems.append(
                f"{where}: {kind} {aid} at position {position} turned {prev_ids} into "
                f"{got_ids}, expected {expected}"
            )
        prev_by_id = {a.get("activity_id"): a for a in prev}
        for a in got:
            old = prev_by_id.get(a.get("activity_id"))
            if old is not None and old != a:
                problems.append(f"{where}: {a.get('activity_id')} changed while {kind} {aid}")
        return problems, before
