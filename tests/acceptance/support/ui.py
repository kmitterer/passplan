"""passplan-ui from outside (design.md §7, §7.1; event-catalog.md §2.7): its HTML over HTTP and
its server-sent events, with no browser (§7.1: "Tests check the HTML over HTTP and the SSE
stream"). The UI is on port 8100.

**Everything the spec leaves open is assumed here, in one place,** so it can be aligned
with the builder's report: routes beyond those §7.1 names, element ids and `data-`
attributes (§7.1 asks for stable ones: "state, kind, predicted"), attribute values, and the
SSE details. A test never spells an id, attribute or route itself.

Fixed by the spec (design.md §2.3, §7.1):
- pages `/` (active), `/upcoming?scid=&from=&to=` (default the next 24 h),
  `/upcoming/{contact_id}` (opens one, loads its forecast), `/spacecraft/{scid}`,
  `/history?scid=`; `GET /events` (SSE);
- SSE event names `contact-{contact_id}`, `contacts-active`, `alerts`, `clock`;
- the header: simulated time and speed (paused when the clock is), the demo user and role
  picker (two users, roles `operator` and `ops-lead`), links to the four screens, the
  count of open prompts and alerts;
- the forecast panel is labelled "Predicted" and has a dashed border; dynamic activities in
  it are italic, tinted and labelled "dynamic".

Assumed (see `ASSUMED` below for the list reported to the lead):
- `/history/{contact_id}` opens one completed contact (§7.1: "opening one shows every task's
  result and reason"; the route isn't named).
- Attribute values: times as RFC 3339 UTC with Z and milliseconds (design.md §2.4); booleans
  `"true"`/`"false"`; states, kinds and results in the model's and catalog's words
  (design.md §4.1, §2.4); numbers as decimal text.
- A task row's `data-state` is a TaskStates name of the model (`starting`, `running`,
  `retrying`, `cancelling`, `complete`) or one of their sub-states (`waiting`, `executing`,
  `prompting`, `stalled`).
"""

from __future__ import annotations

import contextlib
import itertools
import re
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from html.parser import HTMLParser
from typing import Any

import httpx

from support import config, simtime

APP = "passplan-ui"
HTTP_TIMEOUT_S = 5.0
LIVE_WITHIN_S = 1.0  # REQ-053, TC-41: changes show within 1 s (real)

# ---- routes (design.md §2.3, §7.1) ----

ACTIVE = "/"
UPCOMING = "/upcoming"
HISTORY = "/history"
EVENTS = "/events"


def upcoming_contact(contact_id: str) -> str:
    return f"/upcoming/{contact_id}"


def spacecraft(scid: str) -> str:
    return f"/spacecraft/{scid}"


def history_contact(contact_id: str) -> str:
    """[assumed] §7.1 doesn't name the route that opens a completed contact."""
    return f"/history/{contact_id}"


# ---- SSE event names (design.md §7.1) ----


def sse_contact(contact_id: str) -> str:
    return f"contact-{contact_id}"


SSE_CONTACTS_ACTIVE = "contacts-active"
SSE_ALERTS = "alerts"
SSE_CLOCK = "clock"

# ---- element ids [assumed] ----

# Header (every page).
ID_CLOCK = "sim-time"  # data-sim-time, data-speed, data-paused
ID_DEMO_USER = "demo-user"  # the user and role picker; holds the two roles' values
ID_OPEN_PROMPTS = "open-prompts"  # data-count
ID_OPEN_ALERTS = "open-alerts"  # data-count
ID_ALERTS = "alerts"  # the latest alerts, below the panels of `/`


def id_contact(contact_id: str) -> str:
    """A contact's panel (`/`, `/history/{id}`)."""
    return f"contact-{contact_id}"


def id_countdown(contact_id: str) -> str:
    """The countdown to LOS in a panel; `data-los` is what the browser counts down to."""
    return f"countdown-{contact_id}"


def id_task(task_id: str) -> str:
    return f"task-{task_id}"


def id_prompt(prompt_id: str) -> str:
    return f"prompt-{prompt_id}"


def id_alert(alert_id: str) -> str:
    return f"alert-{alert_id}"


def id_upcoming(contact_id: str) -> str:
    """A row of `/upcoming`."""
    return f"upcoming-{contact_id}"


ID_FORECAST = "forecast"  # the forecast panel of `/upcoming/{id}`


def id_forecast_activity(activity_id: str) -> str:
    return f"forecast-{activity_id}"


def id_spacecraft(scid: str) -> str:
    """The spacecraft's status on `/spacecraft/{scid}`."""
    return f"spacecraft-{scid}"


def id_list_activity(activity_id: str) -> str:
    """A row of the dynamic list on `/spacecraft/{scid}`, in list order."""
    return f"list-activity-{activity_id}"


def id_history(contact_id: str) -> str:
    """A row of `/history`."""
    return f"history-{contact_id}"


def id_activity(activity_id: str) -> str:
    """A template activity's outcome on `/history/{id}` (contact.complete's activities,
    including those that never started, BD-71)."""
    return f"activity-{activity_id}"


# ---- data- attributes [assumed] ----

# Contact panel (`/`) and rows (`/upcoming`, `/history`).
A_SCID = "data-scid"
A_CONTACT_ID = "data-contact-id"
A_ANTENNA = "data-antenna"
A_CONTACT_TYPE = "data-contact-type"
A_START_AT = "data-start-at"  # the contact window: contact.start ...
A_STOP_AT = "data-stop-at"  # ... to contact.stop
A_AOS = "data-aos"  # scheduled
A_LOS = "data-los"  # scheduled; also on the countdown element
A_GROUND_AOS = "data-ground-aos"  # once ground has acquired the signal
A_GROUND_LOS = "data-ground-los"  # once ground has lost it
A_HELD = "data-held"
A_STATE = "data-state"
A_RESULT = "data-result"  # a contact's grade, a task's or activity's result
A_REASON = "data-reason"
# Task row.
A_TASK_ID = "data-task-id"
A_ACTIVITY_ID = "data-activity-id"
A_PROCEDURE_ID = "data-procedure-id"
A_KIND = "data-kind"  # template | dynamic
A_STEP = "data-step"  # k
A_STEP_COUNT = "data-step-count"  # N
A_STALLED = "data-stalled"
A_RUNNING = "data-running"  # the highlighted, running task
A_FAILED_STEP = "data-failed-step"
# Forecast.
A_PREDICTED = "data-predicted"
A_PROJECTED_START = "data-projected-start"
A_PROJECTED_END = "data-projected-end"
A_SCOPE = "data-scope"  # spacecraft | ground (REQ-050)
A_HAZARDOUS = "data-hazardous"  # REQ-050's hazard marker
# Header.
A_SIM_TIME = "data-sim-time"
A_SPEED = "data-speed"
A_PAUSED = "data-paused"
A_COUNT = "data-count"
# Alerts.
A_CODE = "data-code"
A_SEVERITY = "data-severity"
# Spacecraft page.
A_PASSPLAN_MODE = "data-passplan-mode"
A_DYNAMIC_LIST_MODE = "data-dynamic-list-mode"
A_SCHEDULE_VERSION = "data-schedule-version"
# Increment 6 [assumed]: a dynamic-list row of `/spacecraft/{scid}` whose `spc-load` has
# expired (REQ-027: "mark it expired in the views") carries data-expired="true"; others
# "false".
A_EXPIRED = "data-expired"
# Increment 8 (design.md §7, BD-107): the SPC load as two values on the spacecraft's status
# element (`id_spacecraft`). `data-load-state` is the spec's: `none`, `active` (reported >=
# uploaded) or `not-active` (reported < uploaded after the 2 s tolerance). The active version
# stays `A_SCHEDULE_VERSION`. [assumed] the uploaded version is `data-uploaded-schedule-version`
# on the same element ("" or absent before the first upload).
A_LOAD_STATE = "data-load-state"
A_UPLOADED_VERSION = "data-uploaded-schedule-version"
LOAD_NONE, LOAD_ACTIVE, LOAD_NOT_ACTIVE = "none", "active", "not-active"

# ---- Active (beta), the contact timeline (design.md §7.1, REQ-066, BD-112) ----
# Fixed by design.md §7.1: the route and its query, the fragment, the SSE event, the table and
# now line ids, the row id and its data- attributes, the marks and their states.
ACTIVE_BETA = "/active-beta"
FRAGMENT_TIMELINE = "/fragments/timeline"
SSE_TIMELINE = "timeline"
Q_BEFORE, Q_BEFORE_UNIT, Q_AFTER, Q_AFTER_UNIT = "before", "before_unit", "after", "after_unit"
UNIT_HOURS, UNIT_CONTACTS = "h", "n"
ID_TIMELINE_TABLE = "timeline-table"
ID_TIMELINE_NOW = "timeline-now"
TIMELINE_ROW_PREFIX = "tl-"


def id_timeline_row(contact_id: str) -> str:
    return f"{TIMELINE_ROW_PREFIX}{contact_id}"


A_GROUP = "data-group"  # a row's group; §7.1 names it but not its values
A_RAN = "data-ran"  # k of k/N: procedures run or running
A_TOTAL = "data-total"  # N: planned
A_PROCEDURE = "data-procedure"  # on a mark
MARK_TAG, MARK_CLASS = "i", "mark"  # `i.mark`
MARK_STATES = {"forecast", "running", "pass", "fail", "notrun"}
TIMELINE_STATES = {"scheduled", "active", "paused", "complete", "rejected"}

TRUE, FALSE = "true", "false"
KINDS = {"template", "dynamic"}
TASK_STATES = {
    "starting",
    "running",
    "retrying",
    "cancelling",
    "complete",
    "waiting",
    "executing",
    "prompting",
    "stalled",
}
RUNNING_STATES = TASK_STATES - {"complete"}
ROLES = ("operator", "ops-lead")  # design.md §2.3, §7.1
PREDICTED_LABEL = "Predicted"  # §7.1
DYNAMIC_LABEL = "dynamic"  # §7.1

# passplan-executive's remaining time to LOS (REQ-051: "remaining time to LOS in seconds")
# on an active contact of `GET /v1/contacts/{contact_id}`. [assumed name, §2.4 `_s`]
EXEC_REMAINING_FIELD = "los_remaining_s"

ASSUMED = (
    "route /history/{contact_id}",
    "element ids and data- attributes of support/ui.py",
    f"passplan-executive's {EXEC_REMAINING_FIELD}",
    f"increment 6: {A_EXPIRED} on a dynamic-list row of /spacecraft/{{scid}}",
    f"increment 6: {A_SCHEDULE_VERSION} on {id_spacecraft('{scid}')} is the active version",
    f"increment 8: {A_LOAD_STATE} and {A_UPLOADED_VERSION} on {id_spacecraft('{scid}')}",
)


# ---- a small DOM (stdlib only) ----

_VOID = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "source",
    "track",
    "wbr",
}


@dataclass
class El:
    tag: str
    attrs: dict[str, str]
    parent: El | None = None
    contents: list[El | str] = field(default_factory=list)

    def get(self, name: str) -> str | None:
        return self.attrs.get(name)

    @property
    def id(self) -> str | None:
        return self.attrs.get("id")

    @property
    def classes(self) -> set[str]:
        return set((self.attrs.get("class") or "").split())

    def children(self) -> list[El]:
        return [c for c in self.contents if isinstance(c, El)]

    def iter(self) -> Iterator[El]:
        """This element and every element below it, in document order."""
        yield self
        for c in self.contents:
            if isinstance(c, El):
                yield from c.iter()

    def text(self) -> str:
        parts: list[str] = []
        for c in self.contents:
            parts.append(c if isinstance(c, str) else c.text())
        return " ".join(" ".join(parts).split())

    def find_all(self, pred: Callable[[El], bool]) -> list[El]:
        return [e for e in self.iter() if pred(e)]

    def by_id(self, ident: str) -> El | None:
        for e in self.iter():
            if e.attrs.get("id") == ident:
                return e
        return None

    def ids_with_prefix(self, prefix: str) -> list[str]:
        return [str(e.id) for e in self.iter() if e.id and e.id.startswith(prefix)]

    def with_attr(self, name: str) -> list[El]:
        return [e for e in self.iter() if name in e.attrs]

    def ancestors(self) -> Iterator[El]:
        p = self.parent
        while p is not None:
            yield p
            p = p.parent

    def describe(self) -> str:
        shown = {k: v for k, v in self.attrs.items() if k == "id" or k.startswith("data-")}
        return f"<{self.tag} {shown}>"


class _Builder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = El("#document", {})
        self.stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        el = El(tag, {k: (v if v is not None else "") for k, v in attrs}, self.stack[-1])
        self.stack[-1].contents.append(el)
        if tag not in _VOID:
            self.stack.append(el)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        el = El(tag, {k: (v if v is not None else "") for k, v in attrs}, self.stack[-1])
        self.stack[-1].contents.append(el)

    def handle_endtag(self, tag: str) -> None:
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data: str) -> None:
        if data.strip():
            self.stack[-1].contents.append(data)


def parse(html: str) -> El:
    b = _Builder()
    b.feed(html)
    b.close()
    return b.root


# ---- HTTP ----


def client(cookies: dict[str, str] | None = None) -> httpx.Client:
    """A fresh client: no cookie, so no selection or role carried over (REQ-051: "without
    any selection")."""
    return httpx.Client(base_url=config.base_url(APP), timeout=HTTP_TIMEOUT_S, cookies=cookies)


@dataclass
class Page:
    status: int
    content_type: str
    html: str
    doc: El

    @property
    def ok(self) -> bool:
        return self.status == 200 and self.content_type.startswith("text/html")


def get(path: str, params: dict[str, str] | None = None, c: httpx.Client | None = None) -> Page:
    if c is None:
        with client() as fresh:
            resp = fresh.get(path, params=params)
    else:
        resp = c.get(path, params=params)
    text = resp.text
    return Page(resp.status_code, resp.headers.get("content-type", ""), text, parse(text))


def page(path: str, params: dict[str, str] | None = None) -> El:
    """GET a page; it must be HTML with status 200."""
    p = get(path, params)
    assert p.ok, f"passplan-ui GET {path} {params or ''}: HTTP {p.status} {p.content_type!r}"
    return p.doc


# ---- reading values ----


def time_of(el: El | None, attr: str) -> datetime | None:
    if el is None:
        return None
    text = el.get(attr)
    if not text:
        return None
    try:
        return simtime.parse(text)
    except ValueError:
        return None


def int_of(el: El | None, attr: str) -> int | None:
    if el is None:
        return None
    text = el.get(attr)
    try:
        return int(str(text))
    except ValueError:
        return None


def flag(el: El | None, attr: str) -> bool | None:
    if el is None:
        return None
    v = el.get(attr)
    return True if v == TRUE else False if v == FALSE else None


def same_time(a: datetime | None, b: datetime, tol_s: float = 0.001) -> bool:
    return a is not None and abs((a - b).total_seconds()) <= tol_s


# ---- styles (§7.1: dashed border, italic) ----


def stylesheets(doc: El) -> str:
    """The text of every stylesheet the page links, and its <style> elements."""
    out: list[str] = []
    with client() as c:
        for link in doc.find_all(lambda e: e.tag == "link"):
            if "stylesheet" in (link.get("rel") or "").split() and link.get("href"):
                resp = c.get(str(link.get("href")))
                if resp.status_code == 200:
                    out.append(resp.text)
    out += [e.text() for e in doc.find_all(lambda e: e.tag == "style")]
    return "\n".join(out)


_RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")


def styled(el: El, css: str, needle: str) -> bool:
    """Whether `needle` (such as `dashed`) is in the element's inline style, or in a CSS rule
    whose selector names its id or one of its classes. A heuristic, not a CSS engine."""
    if needle in (el.get("style") or ""):
        return True
    names = {f"#{el.id}"} if el.id else set()
    names |= {f".{c}" for c in el.classes}
    for m in _RULE.finditer(css):
        selector, body = m.group(1), m.group(2)
        tokens = set(re.findall(r"[#.][A-Za-z0-9_-]+", selector))
        if names & tokens and needle in body:
            return True
    return False


# ---- SSE (design.md §7.1) ----


@dataclass(frozen=True)
class Sse:
    name: str
    data: str
    received_mono: float


class SseListener:
    """Listens to `GET /events` in a background thread and keeps every event with the host
    time it arrived. Start it before the change it should see."""

    def __init__(self, path: str = EVENTS) -> None:
        self.path = path
        self.status: int | None = None
        self.content_type = ""
        self._events: list[Sse] = []
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._error: BaseException | None = None
        self._client: httpx.Client | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self) -> SseListener:
        self._thread.start()
        if not self._ready.wait(15):
            self.close()
            raise AssertionError(f"passplan-ui GET {self.path}: no response within 15 s")
        if self._error is not None:
            raise AssertionError(f"passplan-ui GET {self.path} failed: {self._error!r}")
        ok = self.status == 200 and self.content_type.startswith("text/event-stream")
        assert ok, (
            f"passplan-ui GET {self.path}: HTTP {self.status} {self.content_type!r}, "
            "expected 200 text/event-stream"
        )
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._stop.set()
        if self._client is not None:
            with contextlib.suppress(Exception):  # closing from another thread may race
                self._client.close()
        self._thread.join(timeout=5)

    def _run(self) -> None:
        timeout = httpx.Timeout(HTTP_TIMEOUT_S, read=None)
        self._client = httpx.Client(base_url=config.base_url(APP), timeout=timeout)
        try:
            with self._client.stream("GET", self.path) as resp:
                self.status = resp.status_code
                self.content_type = resp.headers.get("content-type", "")
                self._ready.set()
                if resp.status_code != 200:
                    return
                name, data = "message", []
                for line in resp.iter_lines():
                    if self._stop.is_set():
                        return
                    if line == "":
                        if data or name != "message":
                            with self._lock:
                                self._events.append(Sse(name, "\n".join(data), time.monotonic()))
                        name, data = "message", []
                    elif line.startswith(":"):
                        continue
                    elif line.startswith("event:"):
                        name = line[6:].strip()
                    elif line.startswith("data:"):
                        data.append(line[5:].removeprefix(" "))
        except BaseException as exc:  # reported in __enter__, or ignored after close()
            if not self._stop.is_set():
                self._error = exc
            self._ready.set()

    def events(self, name: str | None = None) -> list[Sse]:
        with self._lock:
            evs = list(self._events)
        return [e for e in evs if name is None or e.name == name]

    def first_after(self, name: str, after_mono: float) -> Sse | None:
        for e in self.events(name):
            if e.received_mono >= after_mono:
                return e
        return None

    def lag(self, name: str, trigger_mono: float, early_s: float = 0.5) -> float | None:
        """Seconds from `trigger_mono` (when the test saw the change's event on Kafka) to the
        first SSE event `name` that arrived from `early_s` before it on (passplan-ui may see
        the Kafka event a little before the test does). None if none has arrived."""
        e = self.first_after(name, trigger_mono - early_s)
        return None if e is None else max(e.received_mono - trigger_mono, 0.0)


# ---- watching a page ----


@dataclass(frozen=True)
class Sample:
    sent_mono: float
    received_mono: float
    status: int
    doc: El | None


class PagePoller:
    """GETs a page every `period_s` (real) in a background thread and keeps each response,
    parsed, with the host times the request was sent and answered. Used to measure how soon a
    change shows (REQ-053): the first response that shows it, by its answer time, minus the
    time the test saw the change's event on Kafka. That is an upper bound on the page's lag
    except for the time the test's own Kafka consumer takes, which makes it slightly
    lenient."""

    def __init__(self, path: str, period_s: float = 0.1) -> None:
        self.path = path
        self.period = period_s
        self._samples: list[Sample] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self) -> PagePoller:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=10)

    def _run(self) -> None:
        with client() as c:
            while not self._stop.is_set():
                sent = time.monotonic()
                try:
                    resp = c.get(self.path)
                    doc = parse(resp.text) if resp.status_code == 200 else None
                    sample = Sample(sent, time.monotonic(), resp.status_code, doc)
                except httpx.HTTPError:
                    sample = Sample(sent, time.monotonic(), 0, None)
                with self._lock:
                    self._samples.append(sample)
                left = self.period - (time.monotonic() - sent)
                if left > 0:
                    self._stop.wait(left)

    def samples(self) -> list[Sample]:
        with self._lock:
            return list(self._samples)

    def lag(self, trigger_mono: float, shows: Callable[[El], bool]) -> float | None:
        """Seconds from `trigger_mono` to the first response answered at or after it whose
        page `shows` the change; None if none does."""
        for s in self.samples():
            if s.received_mono >= trigger_mono and s.doc is not None and shows(s.doc):
                return s.received_mono - trigger_mono
        return None

    def gaps(self) -> float:
        """The longest time (real) between two answered requests: if it is long, the poller
        couldn't see a change within 1 s however fast the UI was."""
        ss = self.samples()
        return max(
            (b.received_mono - a.received_mono for a, b in itertools.pairwise(ss)),
            default=0.0,
        )


def lag_problem(what: str, lag: float | None, within_s: float = LIVE_WITHIN_S) -> list[str]:
    if lag is None:
        return [f"{what}: never shown"]
    if lag > within_s:
        return [f"{what}: shown after {lag:.2f} s (real), more than {within_s:.0f} s"]
    return []


def has(ident: str) -> Callable[[El], bool]:
    return lambda doc: doc.by_id(ident) is not None


def lacks(ident: str) -> Callable[[El], bool]:
    return lambda doc: doc.by_id(ident) is None


def attr_is(ident: str, name: str, value: str) -> Callable[[El], bool]:
    def shows(doc: El) -> bool:
        el = doc.by_id(ident)
        return el is not None and el.get(name) == value

    return shows


def attr_at_least(ident: str, name: str, value: int) -> Callable[[El], bool]:
    def shows(doc: El) -> bool:
        n = int_of(doc.by_id(ident), name)
        return n is not None and n >= value

    return shows


def text_has(ident: str, text: str) -> Callable[[El], bool]:
    def shows(doc: El) -> bool:
        el = doc.by_id(ident)
        return el is not None and text in el.text()

    return shows


def inside(el: El, ident: str) -> El | None:
    """The element with id `ident` below `el`."""
    return el.by_id(ident)


def order_of(doc: El, ids: list[str]) -> list[str]:
    """The ids of `ids` present in `doc`, in document order."""
    wanted = set(ids)
    return [str(e.id) for e in doc.iter() if e.id in wanted]


def attrs_problems(el: El | None, where: str, expected: dict[str, Any]) -> list[str]:
    """Problems if `el` is missing or an attribute differs. Datetime values are compared as
    times (to the millisecond), others as text."""
    if el is None:
        return [f"{where}: not on the page"]
    p: list[str] = []
    for name, want in expected.items():
        if isinstance(want, datetime):
            if not same_time(time_of(el, name), want):
                p.append(f"{where}: {name}={el.get(name)!r}, expected {simtime.fmt(want)}")
        elif el.get(name) != str(want):
            p.append(f"{where}: {name}={el.get(name)!r}, expected {want!r}")
    return p
