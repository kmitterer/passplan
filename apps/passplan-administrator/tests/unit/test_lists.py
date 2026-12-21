"""Dynamic-list edit rules (design.md §5.3, REQ-102 to REQ-105)."""

from __future__ import annotations

import pytest
from passplan_administrator import lists

pytestmark = pytest.mark.req("REQ-102")


def test_insert_defaults_to_the_end() -> None:
    assert lists.insert(["a", "b"], "c") == ["a", "b", "c"]


@pytest.mark.req("REQ-103")
@pytest.mark.parametrize(
    ("position", "expected"),
    [(0, ["c", "a", "b"]), (1, ["a", "c", "b"]), (2, ["a", "b", "c"]), (99, ["a", "b", "c"])],
)
def test_insert_at_a_position(position: int, expected: list[str]) -> None:
    assert lists.insert(["a", "b"], "c", position) == expected


def test_insert_does_not_change_its_argument() -> None:
    order = ["a"]
    lists.insert(order, "b", 0)
    assert order == ["a"]


def test_an_activity_is_listed_once() -> None:
    with pytest.raises(ValueError, match="already listed"):
        lists.insert(["a"], "a")


@pytest.mark.req("REQ-103")
@pytest.mark.parametrize(
    ("activity", "position", "expected"),
    [
        ("c", 0, ["c", "a", "b"]),
        ("a", 2, ["b", "c", "a"]),
        ("a", 1, ["b", "a", "c"]),
        ("b", 1, ["a", "b", "c"]),
        ("a", 50, ["b", "c", "a"]),
    ],
)
def test_move_puts_the_activity_at_its_final_index(
    activity: str, position: int, expected: list[str]
) -> None:
    assert lists.move(["a", "b", "c"], activity, position) == expected


def test_drop() -> None:
    assert lists.drop(["a", "b", "c"], "b") == ["a", "c"]


def test_an_activity_not_listed_is_not_found() -> None:
    with pytest.raises(lists.NotListedError):
        lists.move(["a"], "x", 0)
    with pytest.raises(lists.NotListedError):
        lists.drop(["a"], "x")


@pytest.mark.parametrize(
    ("state", "accepted"),
    [(None, True), ("listed", False), ("completed", False), ("removed", False)],
)
def test_mission_planning_adds_each_id_once(
    state: lists.ActivityState | None, accepted: bool
) -> None:
    """BD-53: an ID that is listed, completed or removed is ignored."""
    assert lists.accepts_addition(state) is accepted
