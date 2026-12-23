"""TC-68 (REQ-066): the contact timeline, "Active (beta)" (`/active-beta`), over the default
scenario at 10x, with one task failed by a `fail` fault and one contact held; then with a
window of 2 contacts before and 3 after.

Everything is real, as in TC-23 (support/passes.py): Mission Planning's schedule, the
`nominal` template and the emulators. The test doesn't change the clock: it must already run
at 10x, not paused (test-cases.md §1). Two contacts are picked:

- **F** (the followed contact): the next `nominal` contact of a spacecraft whose transmitter
  is off, with nothing of it before (as TC-23). command-control is told to fail step 3 of
  that spacecraft's next `health-check` (design.md §6.7 `fail-step`, the `fail` fault).
- **H** (the held contact): the next `nominal` contact of another spacecraft that starts
  after the test does. It is held at AOS + 60 s and resumed 90 s later, before `tx-off`
  (LOS - 30 s), so it still ends with the transmitter off. It is always resumed.

From the start until both contacts have stopped, the test reads, about once a second (real),
passplan-executive (`GET /v1/contacts`, `GET /v1/contacts/{id}` for every active or complete
contact near now, `GET /v1/spacecraft/{scid}/forecast`, `GET /v1/spacecraft`), the page
`/active-beta` with no query (default 1 h either side) and passplan-executive again, and
checks (design.md §7.1 names):

1. **Window** (default): every contact passplan-executive lists that ended within the hour
   before now, every active one and every upcoming one with AOS within the hour after now
   has a row `#tl-{contact_id}` in `#timeline-table`; no other contact has one. Contacts within
   30 s (simulated) of a window edge may be either side, and "ended" may be LOS or the
   contact's stop (LOS + 2 min). Cancelled contacts are neither required nor refused.
2. **Order**: complete contacts, then the active (and paused) ones, then `#timeline-now`,
   then the upcoming ones; AOS order within each group.
3. **Each row** matches passplan-executive's contact (and its forecast while upcoming):
   `data-state` (`scheduled`, `active`, `paused` when held or its spacecraft is paused,
   `complete`, `rejected`); `data-result` (the grade once complete, else empty); `data-ran`
   (k: activities with a task) and `data-total` (N: the contact's activities, with any the
   forecast adds while it is active; the forecast's while upcoming); one `i.mark` per activity
   with its `data-procedure` and `data-state` (`running` for a running task; `pass`, `fail`
   for a finished one, a cancelled one `fail` or `notrun`; otherwise `forecast` while the
   forecast still projects it, `notrun` once complete); the running procedure and its step
   `k/N` (the task's `step`/`step_count`) in the contact status (the last cell); the SCID,
   contact ID and antenna in the row's text; no button or form in the table (no operator
   actions).
4. **F keeps its row** `#tl-{F}` from the first read that shows it to the end, with no gap,
   and goes `scheduled` → `active` → `complete`. H likewise, and shows `paused` while held.
5. **The failure**: passplan-executive grades F fail with `health-check` failed at step 3;
   F's row then has `data-result="fail"`, `health-check`'s mark `data-state="fail"`, drawn as
   a cross (not only red: a cross glyph in the mark, or a CSS rule for the failed mark, and
   not for a passed one, that sets its shape), and its status holds `fail` in a box (a CSS
   border or outline) with `health-check` and step 3.
6. **Counted window** (`?before=2&before_unit=n&after=3&after_unit=n`): the 2 contacts that
   completed last (by their stop; fewer if fewer have completed), every active contact, and
   the next 3 upcoming ones by AOS (at most 3); checked as in 2 and 3.

The page and passplan-executive are never read at the same instant, and passplan-ui shows a
change up to about 1 s (real) after passplan-executive (REQ-053). So each read of the page is
compared with three reads of passplan-executive (the one before the previous page read, the
one just before and the one just after), and a check fails only if it fails against all
three, in 3 reads of the page in a row. The CSS checks are heuristics, not a CSS engine.
"""

from __future__ import annotations

import re
import time
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest

from support import config, faults, names, passes, rf, simtime, ui
from support import executive as ex
from support import operator as op

# Runs two real contacts at 10x: about 2 to 3 min real.
pytestmark = [pytest.mark.tc("TC-68"), pytest.mark.req("REQ-066")]

FAILED_ACTIVITY = "health-check"
FAILED_STEP = 3
WINDOW = timedelta(hours=1)  # REQ-066: the default, either side
EDGE_SLACK = timedelta(seconds=30)  # simulated: a contact this near a window edge may go either way
HOLD_AFTER_AOS_S = 60.0
HOLD_FOR_S = 90.0
LEAD_S = 150.0  # F's AOS at least this far ahead
PERSIST = 3  # a check fails only if it fails in this many page reads in a row
COUNTED = {
    ui.Q_BEFORE: "2",
    ui.Q_BEFORE_UNIT: ui.UNIT_CONTACTS,
    ui.Q_AFTER: "3",
    ui.Q_AFTER_UNIT: ui.UNIT_CONTACTS,
}
COUNT_BEFORE, COUNT_AFTER = 2, 3
SPEED = 10.0

Problems = dict[str, str]  # key (stable across reads) -> message


# ---- passplan-executive, read from outside ----


@dataclass
class Exec:
    """One read of passplan-executive."""

    mono: float
    now: datetime
    items: dict[str, dict[str, Any]]  # contact_id -> GET /v1/contacts item
    details: dict[str, dict[str, Any]]  # contact_id -> GET /v1/contacts/{id}
    forecast: dict[str, dict[str, Any]]  # contact_id -> its contact in the spacecraft's forecast
    paused: set[str]  # SCIDs whose passplan is paused

    def aos(self, cid: str) -> datetime:
        return simtime.parse(str(self.items[cid]["aos"]))

    def los(self, cid: str) -> datetime:
        return simtime.parse(str(self.items[cid]["los"]))

    def stop(self, cid: str) -> datetime:
        item = self.items[cid]
        return simtime.parse(str(item["stop_at"])) if item.get("stop_at") else self.los(cid)

    def state(self, cid: str) -> str | None:
        item = self.items.get(cid)
        return None if item is None else item.get("state")

    def of_state(self, *states: str) -> list[str]:
        return [cid for cid, it in self.items.items() if it.get("state") in states]


class ExecReader:
    """Reads passplan-executive; keeps the details of complete contacts (they don't change)."""

    def __init__(self) -> None:
        self.c = httpx.Client(base_url=config.base_url(names.EXECUTIVE), timeout=5.0)
        self.final: dict[str, dict[str, Any]] = {}

    def close(self) -> None:
        self.c.close()

    def _json(self, path: str) -> Any:
        resp = self.c.get(path)
        assert resp.status_code == 200, f"passplan-executive GET {path}: HTTP {resp.status_code}"
        return resp.json()

    def read(self, extra: Iterable[str] = ()) -> Exec:
        mono = time.monotonic()
        now = simtime.now()
        body = self._json("/v1/contacts")
        items = {str(x["contact_id"]): x for x in body.get("contacts", []) if isinstance(x, dict)}
        lo, hi = now - WINDOW - timedelta(minutes=20), now + WINDOW + timedelta(minutes=20)
        near = {
            cid
            for cid, it in items.items()
            if it.get("state") == "active" or lo <= simtime.parse(str(it["aos"])) <= hi
        }
        near |= {cid for cid in extra if cid in items}
        # the last few completed, for the counted window, whenever they ended
        done = sorted(
            (cid for cid, it in items.items() if it.get("state") == "complete"),
            key=lambda cid: str(items[cid].get("stop_at") or items[cid]["los"]),
        )
        near |= set(done[-(COUNT_BEFORE + 2) :])
        details: dict[str, dict[str, Any]] = {}
        scids: set[str] = set()
        for cid in near:
            st = items[cid].get("state")
            if st in ("scheduled", "active"):
                scids.add(str(items[cid]["scid"]))
            if st in ("scheduled", "cancelled"):
                continue  # read below if the forecast lacks it
            if cid in self.final:
                details[cid] = self.final[cid]
                continue
            resp = self.c.get(f"/v1/contacts/{cid}")
            if resp.status_code == 200:
                details[cid] = resp.json()
                if details[cid].get("state") in ("complete", "rejected", "cancelled"):
                    self.final[cid] = details[cid]
        forecast: dict[str, dict[str, Any]] = {}
        for scid in sorted(scids):
            resp = self.c.get(f"/v1/spacecraft/{scid}/forecast")
            if resp.status_code != 200:
                continue
            for fc in resp.json().get("contacts") or []:
                if isinstance(fc, dict):
                    forecast[str(fc.get("contact_id"))] = fc
        for cid in near:
            if items[cid].get("state") == "scheduled" and cid not in forecast:
                resp = self.c.get(f"/v1/contacts/{cid}")
                if resp.status_code == 200:
                    details[cid] = resp.json()
        sc = self._json("/v1/spacecraft")
        paused = {
            str(s.get("scid"))
            for s in sc.get("spacecraft", [])
            if isinstance(s, dict) and (s.get("passplan_mode") == "paused" or s.get("paused"))
        }
        return Exec(mono, now, items, details, forecast, paused)


# ---- the page ----


@dataclass
class Row:
    cid: str
    el: ui.El
    above: bool  # above #timeline-now
    marks: list[ui.El]

    def get(self, name: str) -> str | None:
        return self.el.get(name)

    @property
    def status(self) -> ui.El | None:
        cells = [c for c in self.el.children() if c.tag == "td"]
        return cells[-1] if cells else None

    @property
    def status_text(self) -> str:
        s = self.status
        return "" if s is None else s.text()


@dataclass
class Timeline:
    mono: float
    doc: ui.El
    table: ui.El | None
    has_now: bool
    rows: list[Row] = field(default_factory=list)
    duplicates: list[str] = field(default_factory=list)

    def row(self, cid: str) -> Row | None:
        return next((r for r in self.rows if r.cid == cid), None)


def read_timeline(c: httpx.Client, params: dict[str, str] | None = None) -> Timeline:
    resp = c.get(ui.ACTIVE_BETA, params=params)
    where = f"passplan-ui GET {ui.ACTIVE_BETA} {params or ''}"
    assert resp.status_code == 200, f"{where}: HTTP {resp.status_code}"
    assert resp.headers.get("content-type", "").startswith("text/html"), f"{where}: not HTML"
    mono = time.monotonic()
    doc = ui.parse(resp.text)
    table = doc.by_id(ui.ID_TIMELINE_TABLE)
    tl = Timeline(mono, doc, table, False)
    if table is None:
        return tl
    seen: set[str] = set()
    for el in table.iter():
        if el.id == ui.ID_TIMELINE_NOW:
            tl.has_now = True
        elif el.tag == "tr" and el.id and el.id.startswith(ui.TIMELINE_ROW_PREFIX):
            cid = el.id[len(ui.TIMELINE_ROW_PREFIX) :]
            if cid in seen:
                tl.duplicates.append(cid)
                continue
            seen.add(cid)
            marks = el.find_all(lambda e: e.tag == ui.MARK_TAG and ui.MARK_CLASS in e.classes)
            tl.rows.append(Row(cid, el, not tl.has_now, marks))
    return tl


# ---- what a row should show ----


def want_state(e: Exec, cid: str) -> str | None:
    """The timeline's state for the contact, or None for any (cancelled)."""
    item = e.items[cid]
    st = item.get("state")
    if st == "active":
        held = bool((e.details.get(cid) or {}).get(op.HELD_FIELD))
        return "paused" if held or str(item.get("scid")) in e.paused else "active"
    if st == "cancelled":
        return None
    return str(st)


def _tasks_by_activity(detail: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for t in detail.get("tasks") or []:
        if isinstance(t, dict):
            out[str(t.get("activity_id"))] = t  # the last task of an activity
    return out


def expected_marks(e: Exec, cid: str) -> tuple[list[tuple[str, set[str]]], int] | None:
    """(procedure, acceptable mark states) per activity, and k; None if unknown."""
    st = e.state(cid)
    detail = e.details.get(cid)
    fc = e.forecast.get(cid)
    fc_acts = {
        str(a.get("activity_id")): a
        for a in (fc or {}).get("activities") or []
        if isinstance(a, dict)
    }
    if st == "scheduled":
        if fc is not None:
            out = []
            for a in fc_acts.values():
                projected = a.get("projected_start") and not a.get("reason")
                out.append(
                    (
                        str(a.get("procedure_id")),
                        {"forecast"} if projected else {"forecast", "notrun"},
                    )
                )
            return out, 0
        if detail is None:
            return None
        return [(str(a.get("procedure_id")), {"forecast"}) for a in detail["activities"]], 0
    if st not in ("active", "complete") or detail is None:
        return None
    tasks = _tasks_by_activity(detail)
    acts = {str(a.get("activity_id")): a for a in detail.get("activities") or []}
    if st == "active":
        for aid, a in fc_acts.items():
            acts.setdefault(aid, a)
    out = []
    for aid, a in acts.items():
        proc = str(a.get("procedure_id"))
        t = tasks.get(aid)
        if t is not None:
            if t.get("state") != "complete":
                ok = {"running"}
            else:
                ok = {"pass": {"pass"}, "fail": {"fail"}}.get(
                    str(t.get("result")), {"fail", "notrun"}
                )
        elif st == "complete":
            ok = {"notrun"}
        else:
            f = fc_acts.get(aid)
            projected = f is not None and f.get("projected_start") and not f.get("reason")
            ok = {"forecast"} if projected else {"forecast", "notrun"}
        out.append((proc, ok))
    return out, len(tasks)


def marks_problem(row: Row, want: list[tuple[str, set[str]]]) -> str | None:
    shown: dict[str, list[str]] = {}
    for m in row.marks:
        shown.setdefault(str(m.get(ui.A_PROCEDURE)), []).append(str(m.get(ui.A_STATE)))
    wanted: dict[str, list[set[str]]] = {}
    for proc, ok in want:
        wanted.setdefault(proc, []).append(ok)
    bad = []
    for proc in sorted(set(shown) | set(wanted)):
        got = sorted(shown.get(proc, []))
        oks = sorted(wanted.get(proc, []), key=len)
        if len(got) != len(oks):
            bad.append(f"{proc}: {len(got)} marks {got}, expected {len(oks)}")
            continue
        left = list(got)
        for ok in oks:  # the most constrained first
            hit = next((s for s in left if s in ok), None)
            if hit is None:
                bad.append(f"{proc}: marks {got}, expected {[sorted(o) for o in oks]}")
                break
            left.remove(hit)
    return "; ".join(bad) if bad else None


def row_problems(row: Row, e: Exec) -> Problems:
    cid = row.cid
    k = f"row {cid}"
    item = e.items.get(cid)
    if item is None:
        return {f"{k} unknown": f"{k}: a contact passplan-executive doesn't list"}
    p: Problems = {}
    state = want_state(e, cid)
    got = row.get(ui.A_STATE)
    if got not in ui.TIMELINE_STATES:
        p[f"{k} state name"] = (
            f"{k}: {ui.A_STATE}={got!r} is not one of {sorted(ui.TIMELINE_STATES)}"
        )
    if state is not None and got != state:
        p[f"{k} state"] = f"{k}: {ui.A_STATE}={got!r}, passplan-executive: {state!r}"
    result = item.get("result") if item.get("state") == "complete" else None
    if (row.get(ui.A_RESULT) or "") != (result or ""):
        p[f"{k} result"] = f"{k}: {ui.A_RESULT}={row.get(ui.A_RESULT)!r}, expected {result or ''!r}"
    text = row.el.text()
    for what in ("scid", "contact_id", "antenna"):
        if str(item.get(what)) not in text:
            p[f"{k} {what}"] = f"{k}: {what} {item.get(what)!r} not in the row's text {text!r}"
    em = expected_marks(e, cid)
    if em is not None:
        want, ran = em
        if ui.int_of(row.el, ui.A_RAN) != ran or ui.int_of(row.el, ui.A_TOTAL) != len(want):
            p[f"{k} k/N"] = (
                f"{k}: {ui.A_RAN}/{ui.A_TOTAL} {row.get(ui.A_RAN)}/{row.get(ui.A_TOTAL)}, "
                f"passplan-executive: {ran}/{len(want)}"
            )
        mp = marks_problem(row, want)
        if mp:
            p[f"{k} marks"] = f"{k} ({item.get('state')}): marks {mp}"
    if item.get("state") == "active" and cid in e.details:
        running = [
            t for t in _tasks_by_activity(e.details[cid]).values() if t.get("state") != "complete"
        ]
        if running:
            status = row.status_text
            shows = []
            for t in running:
                n = t.get("step_count")
                step = f"{t.get('step')}/{n}" if isinstance(n, int) else ""
                shows.append(f"{t.get('procedure_id')} {step}".strip())
                if str(t.get("procedure_id")) in status and step in status:
                    break
            else:
                p[f"{k} running"] = (
                    f"{k}: status {status!r}, expected the running procedure and step: "
                    f"{' or '.join(shows)}"
                )
    return p


# ---- which rows, in which order ----


def default_window_problems(tl: Timeline, e: Exec) -> Problems:
    p: Problems = {}
    shown = {r.cid for r in tl.rows}
    past_from = e.now - WINDOW
    ahead_to = e.now + WINDOW
    for cid, item in e.items.items():
        st = item.get("state")
        if st == "active":
            need, refuse = True, False
        elif st == "complete":
            need = e.los(cid) >= past_from + EDGE_SLACK
            refuse = e.stop(cid) < past_from - EDGE_SLACK
        elif st == "scheduled":
            need = e.aos(cid) <= ahead_to - EDGE_SLACK
            refuse = e.aos(cid) > ahead_to + EDGE_SLACK
        else:  # rejected or cancelled: shown or not
            need, refuse = False, False
        if need and cid not in shown:
            p[f"missing {cid}"] = (
                f"{st} contact {cid} (AOS {item['aos']}, LOS {item['los']}) has no row "
                f"(now {simtime.fmt(e.now)})"
            )
        if refuse and cid in shown:
            p[f"extra {cid}"] = (
                f"{st} contact {cid} (AOS {item['aos']}, LOS {item['los']}) has a row, "
                f"outside the default window (now {simtime.fmt(e.now)})"
            )
    return p


def counted_window_problems(tl: Timeline, e: Exec) -> Problems:
    p: Problems = {}
    shown = {r.cid for r in tl.rows}
    done = sorted(e.of_state("complete"), key=lambda c: e.stop(c), reverse=True)
    if len(done) > COUNT_BEFORE:  # contacts that stopped together at the edge go either way
        edge = e.stop(done[COUNT_BEFORE - 1])
        ok_past = {c for c in done if e.stop(c) >= edge - timedelta(seconds=2)}
        need_past = {c for c in done[:COUNT_BEFORE] if e.stop(c) > e.stop(done[COUNT_BEFORE])}
    else:
        ok_past = need_past = set(done)
    upcoming = sorted(e.of_state("scheduled"), key=lambda c: (e.aos(c), c))
    want_up = upcoming[:COUNT_AFTER]
    active = set(e.of_state("active"))
    for cid in sorted(need_past - shown):
        p[f"missing past {cid}"] = f"completed contact {cid} (one of the last 2) has no row"
    for cid in sorted(active - shown):
        p[f"missing active {cid}"] = f"active contact {cid} has no row"
    for cid in want_up:
        if cid not in shown:
            p[f"missing up {cid}"] = (
                f"upcoming contact {cid} (AOS {e.items[cid]['aos']}, one of the next 3) has no row"
            )
    rejected_or_cancelled = set(e.of_state("rejected", "cancelled"))
    extra = shown - ok_past - active - set(want_up) - rejected_or_cancelled
    for cid in sorted(extra):
        st = e.state(cid)
        p[f"extra {cid}"] = f"{st} contact {cid} has a row, outside a window of 2 before, 3 after"
    up_rows = [r for r in tl.rows if not r.above]
    if len(up_rows) > COUNT_AFTER:
        p["too many upcoming"] = f"{len(up_rows)} rows below the now line, at most 3 expected"
    past_rows = [r for r in tl.rows if e.state(r.cid) == "complete"]
    if len(past_rows) > COUNT_BEFORE:
        p["too many past"] = f"{len(past_rows)} complete contacts shown, at most 2 expected"
    return p


def order_problems(tl: Timeline, e: Exec) -> Problems:
    p: Problems = {}
    if tl.table is None:
        return {"table": f"no #{ui.ID_TIMELINE_TABLE} on the page"}
    if not tl.has_now:
        p["now"] = f"no #{ui.ID_TIMELINE_NOW} in #{ui.ID_TIMELINE_TABLE}"
    for cid in tl.duplicates:
        p[f"dup {cid}"] = f"contact {cid} has more than one row"
    if tl.table.find_all(lambda x: x.tag in ("button", "form")):
        p["actions"] = "the timeline table has a button or form (REQ-066: no operator actions)"
    rank = {"complete": 0, "active": 1}
    seq = []
    for r in tl.rows:
        st = e.state(r.cid)
        if st is None or st in ("rejected", "cancelled"):
            continue
        if r.above and st == "scheduled":
            p[f"above {r.cid}"] = f"scheduled contact {r.cid} is above the now line"
        if not r.above and st in ("active", "complete"):
            p[f"below {r.cid}"] = f"{st} contact {r.cid} is below the now line"
        if r.above:
            seq.append((rank.get(st, 1), e.aos(r.cid), r.cid, st))
    if seq != sorted(seq, key=lambda x: (x[0], x[1])):
        p["order above"] = (
            "above the now line, not complete then active, each in AOS order: "
            + ", ".join(f"{cid} {st} {simtime.fmt(aos)}" for _, aos, cid, st in seq)
        )
    below = [(e.aos(r.cid), r.cid) for r in tl.rows if not r.above and r.cid in e.items]
    if below != sorted(below, key=lambda x: x[0]):
        p["order below"] = "below the now line, not in AOS order: " + ", ".join(
            f"{cid} {simtime.fmt(aos)}" for aos, cid in below
        )
    return p


def page_problems(tl: Timeline, e: Exec, window: Callable[[Timeline, Exec], Problems]) -> Problems:
    p = window(tl, e)
    p.update(order_problems(tl, e))
    for r in tl.rows:
        p.update(row_problems(r, e))
    return p


class Persistent:
    """Keeps a problem only if it fails against every read of passplan-executive around a page
    read, in PERSIST page reads in a row."""

    def __init__(self) -> None:
        self.streak: Counter[str] = Counter()
        self.found: Problems = {}

    def add(self, results: list[Problems]) -> None:
        keys = set(results[0]).intersection(*results[1:]) if results else set()
        for key in list(self.streak):
            if key not in keys:
                del self.streak[key]
        for key in keys:
            self.streak[key] += 1
            if self.streak[key] >= PERSIST and key not in self.found:
                self.found[key] = results[-1][key]

    @property
    def settled(self) -> bool:
        return not self.streak


# ---- CSS heuristics (the cross, the box) ----

_RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")
_PSEUDO = re.compile(r"::?[A-Za-z-]+(\([^)]*\))?")
_ATTR = re.compile(r"\[([A-Za-z0-9_-]+)(?:([~|^$*]?=)\"?([^\"\]]*)\"?)?\]")
# heavy and light multiplication x, ballot x, multiplication sign, diagonal cross; and as CSS
_CROSS_GLYPHS = (
    "\u2715",
    "\u2716",
    "\u2717",
    "\u2718",
    "\u00d7",
    "\u2573",
    "\\2715",
    "\\2716",
    "\\2717",
    "\\d7",
    "\\00d7",
)
_SHAPE = re.compile(r"(^|;|\s)(content|clip-path|transform|mask[a-z-]*|background-image)\s*:")
_BOXED = re.compile(r"(^|;|\s)(border|outline)\s*:(?!\s*(none|0)\s*(;|$))")  # all sides


def _rules(css: str) -> list[tuple[str, str]]:
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    css = re.sub(r"@media[^{]*\{", "", css)  # flatten media queries (a heuristic)
    out = []
    for m in _RULE.finditer(css):
        for sel in m.group(1).split(","):
            out.append((sel.strip(), m.group(2)))
    return out


def _matches(selector: str, el: ui.El) -> bool:
    """Whether the selector's last compound selects `el` (tag, id, classes, attributes;
    pseudo-classes and pseudo-elements ignored)."""
    last = re.split(r"\s*[>+~]\s*|\s+", _PSEUDO.sub("", selector).strip())[-1]
    if not last:
        return False
    for name, op_, value in _ATTR.findall(last):
        have = el.get(name)
        if have is None or (op_ == "=" and have != value):
            return False
    last = _ATTR.sub("", last)
    tag = re.match(r"^[A-Za-z][A-Za-z0-9]*", last)
    if tag and tag.group(0).lower() != el.tag:
        return False
    classes = set(re.findall(r"\.([A-Za-z0-9_-]+)", last))
    ids = set(re.findall(r"#([A-Za-z0-9_-]+)", last))
    if not classes.issubset(el.classes) or (ids and el.id not in ids):
        return False
    return bool(tag or classes or ids or _ATTR.search(_PSEUDO.sub("", selector)))


def _like(el: ui.El, old: str, new: str) -> ui.El:
    attrs = {
        k: (v.replace(old, new) if k in ("class", ui.A_STATE) else v) for k, v in el.attrs.items()
    }
    return ui.El(el.tag, attrs, el.parent, el.contents)


def is_cross(mark: ui.El, css: str) -> bool:
    if any(g in mark.text() for g in _CROSS_GLYPHS) or mark.text().strip() in ("x", "X"):
        return True
    passed = _like(mark, "fail", "pass")
    for sel, body in _rules(css):
        shaped = _SHAPE.search(body) or any(g in body for g in _CROSS_GLYPHS)
        if shaped and _matches(sel, mark) and not _matches(sel, passed):
            return True
    return False


def is_boxed(el: ui.El, css: str) -> bool:
    if _BOXED.search(el.get("style") or ""):
        return True
    return any(_matches(sel, el) and _BOXED.search(body) for sel, body in _rules(css))


def failure_problems(row: Row | None, doc: ui.El, failed_step_count: int | None) -> list[str]:
    if row is None:
        return ["F has no row once complete"]
    p = []
    css = ui.stylesheets(doc)
    hc = [m for m in row.marks if m.get(ui.A_PROCEDURE) == FAILED_ACTIVITY]
    if len(hc) != 1:
        p.append(f"F: {len(hc)} marks of {FAILED_ACTIVITY}, expected one")
    else:
        m = hc[0]
        if m.get(ui.A_STATE) != "fail":
            p.append(
                f"F: {FAILED_ACTIVITY}'s mark {ui.A_STATE}={m.get(ui.A_STATE)!r}, expected fail"
            )
        elif not is_cross(m, css):
            p.append(
                f"F: {FAILED_ACTIVITY}'s failed mark {m.describe()} isn't drawn as a cross: no "
                "cross glyph in it, and no CSS rule for it (and not for a passed mark) sets a shape"
            )
    status = row.status
    text = row.status_text
    if status is None:
        return [*p, "F: its row has no cells"]
    if not ex.contains(text, "fail", FAILED_ACTIVITY) or not re.search(
        rf"step\s*{FAILED_STEP}\b", text
    ):
        want = f"{FAILED_STEP}/{failed_step_count}" if failed_step_count else str(FAILED_STEP)
        p.append(
            f"F: status {text!r} doesn't show the result fail with {FAILED_ACTIVITY} and its "
            f"failed step (e.g. '{FAILED_ACTIVITY} failed at step {want}')"
        )
    boxes = [
        e
        for e in status.iter()
        if e.tag not in ("td", "tr") and "fail" in e.text().lower() and is_boxed(e, css)
    ]
    if not boxes:
        p.append(
            f"F: no element of its status {text!r} that holds 'fail' is boxed (border/outline)"
        )
    return p


# ---- the run ----


def _pick_held(f: rf.Contact, now: datetime) -> rf.Contact:
    """The next nominal contact of another spacecraft that starts after now."""
    for c in rf.real_contacts():
        if (
            c.contact_type == "nominal"
            and c.scid != f.scid
            and ex.start_at(c) >= now + timedelta(seconds=30)
            and c.length_s >= HOLD_AFTER_AOS_S + HOLD_FOR_S + 120
        ):
            return c
    raise AssertionError("no nominal contact ahead to hold")


def _sequence_problems(name: str, cid: str, states: list[str | None], want: list[str]) -> list[str]:
    first = next((i for i, s in enumerate(states) if s is not None), None)
    if first is None:
        return [f"{name} {cid}: never had a row"]
    p = []
    gaps = [i for i, s in enumerate(states[first:], first) if s is None]
    if gaps:
        p.append(f"{name} {cid}: its row was missing in {len(gaps)} reads after it first showed")
    seen: list[str] = []
    for s in states:
        if s is not None and (not seen or seen[-1] != s):
            seen.append(s)
    if seen != want:
        p.append(f"{name} {cid}: its row went {' -> '.join(seen)}, expected {' -> '.join(want)}")
    return p


def test_tc68_contact_timeline(
    stack_ready: None,
    fault_injector: faults.Injector,
    report: list[str],
) -> None:
    clk = simtime.state()
    if clk.paused or clk.speed != SPEED:
        pytest.fail(
            f"TC-68 runs over the default scenario at 10x: the clock is at {clk.speed}x"
            f"{' (paused)' if clk.paused else ''}; the test doesn't change it"
        )
    now = simtime.now()
    f = passes.pick_nominal(now, lead_s=LEAD_S)
    h = _pick_held(f, now)
    passes.storage_ok(f, report, "TC-68")
    passes.storage_ok(h, report, "TC-68")
    fault_injector.fail_step(f.scid, FAILED_ACTIVITY, FAILED_STEP)

    hold_at = h.aos + timedelta(seconds=HOLD_AFTER_AOS_S)
    resume_at = hold_at + timedelta(seconds=HOLD_FOR_S)
    end = max(ex.stop_at(f), ex.stop_at(h)) + timedelta(seconds=15)
    deadline = time.monotonic() + (end - now).total_seconds() / SPEED + 90

    problems: list[str] = []
    default = Persistent()
    f_states: list[str | None] = []
    h_states: list[str | None] = []
    paused_while_held = False
    held = resumed = False
    reads = 0
    reader = ExecReader()
    ui_client = ui.client()
    try:
        prev = reader.read([f.contact_id, h.contact_id])
        while simtime.now() < end:
            assert time.monotonic() < deadline, f"the run didn't reach {simtime.fmt(end)} in time"
            t = simtime.now()
            if not held and t >= hold_at:
                problems += op.ok_problems(op.hold(h.contact_id), f"hold H {h.contact_id}")
                held = True
            if held and not resumed and t >= resume_at:
                problems += op.ok_problems(op.resume(h.contact_id), f"resume H {h.contact_id}")
                resumed = True
            before = reader.read([f.contact_id, h.contact_id])
            tl = read_timeline(ui_client)
            after = reader.read([f.contact_id, h.contact_id])
            reads += 1
            default.add(
                [page_problems(tl, e, default_window_problems) for e in (prev, before, after)]
            )
            prev = after
            fr, hr = tl.row(f.contact_id), tl.row(h.contact_id)
            f_states.append(None if fr is None else fr.get(ui.A_STATE))
            h_states.append(None if hr is None else hr.get(ui.A_STATE))
            if held and not resumed and hr is not None and hr.get(ui.A_STATE) == "paused":
                paused_while_held = True
            time.sleep(0.5)
    finally:
        if held and not resumed:
            op.resume(h.contact_id, reason="acceptance-test cleanup")
        ui_client.close()

    try:
        problems += [f"default window: {m}" for m in default.found.values()]
        problems += _sequence_problems(
            "F", f.contact_id, f_states, ["scheduled", "active", "complete"]
        )
        problems += _sequence_problems(
            "H", h.contact_id, h_states, ["scheduled", "active", "paused", "active", "complete"]
        )
        if not paused_while_held:
            problems.append(f"H {h.contact_id}: never showed paused while held")

        # The failure, as passplan-executive has it and as the timeline shows it.
        body = ex.contact(f.contact_id) or {}
        hc = _tasks_by_activity(body).get(FAILED_ACTIVITY) or {}
        if body.get("state") != "complete" or body.get("result") != "fail":
            problems.append(
                f"passplan-executive: F {body.get('state')!r} {body.get('result')!r}, expected "
                "complete fail"
            )
        if hc.get("result") != "fail" or hc.get("failed_step") != FAILED_STEP:
            problems.append(
                f"passplan-executive: F's {FAILED_ACTIVITY} {hc.get('result')!r} at step "
                f"{hc.get('failed_step')!r}, expected fail at step {FAILED_STEP}"
            )
        with ui.client() as c:
            tl = read_timeline(c)
        problems += [
            f"F once complete: {m}"
            for m in failure_problems(tl.row(f.contact_id), tl.doc, hc.get("step_count"))
        ]

        # The counted window: 2 contacts before, 3 after.
        counted = Persistent()
        with ui.client() as c:
            prev = reader.read()
            for _ in range(PERSIST + 3):
                before = reader.read()
                tl = read_timeline(c, COUNTED)
                after = reader.read()
                counted.add(
                    [page_problems(tl, e, counted_window_problems) for e in (prev, before, after)]
                )
                prev = after
                if counted.settled:
                    break
                time.sleep(0.5)
        problems += [f"window 2 before, 3 after: {m}" for m in counted.found.values()]
    finally:
        reader.close()

    report.append(
        f"TC-68: F {f.contact_id} ({f.scid}), H {h.contact_id} ({h.scid}), {reads} reads of "
        f"{ui.ACTIVE_BETA}"
    )
    assert not problems, "\n".join(problems)
