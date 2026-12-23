"""Supporting checks of passplan-ui's screens and live updates (design.md §7, §7.1). Not test
cases: TC-41 to TC-43 are. Ids, attributes and routes the spec leaves open are assumed in
support/ui.py.
"""

from __future__ import annotations

import time
from datetime import timedelta

import httpx
import pytest

from support import config, kafka, names, rf, simtime, ui
from support import executive as ex

SCENARIO_SCID = "101"  # design.md §6.1


def _header_problems(doc: ui.El, where: str) -> list[str]:
    p: list[str] = []
    clock = doc.by_id(ui.ID_CLOCK)
    if clock is None:
        return [f"{where}: no simulated time in the header"]
    sim = ui.time_of(clock, ui.A_SIM_TIME)
    now = simtime.now()
    state = simtime.state()
    if sim is None or abs((sim - now).total_seconds()) > ex.TOL_S + 2 * state.speed:
        p.append(f"{where}: simulated time {clock.get(ui.A_SIM_TIME)!r}, now {simtime.fmt(now)}")
    try:
        if float(str(clock.get(ui.A_SPEED))) != state.speed:
            p.append(f"{where}: speed {clock.get(ui.A_SPEED)!r}, clock {state.speed:g}")
    except ValueError:
        p.append(f"{where}: speed {clock.get(ui.A_SPEED)!r}")
    if clock.get(ui.A_PAUSED) != (ui.TRUE if state.paused else ui.FALSE):
        p.append(f"{where}: paused {clock.get(ui.A_PAUSED)!r}, clock paused {state.paused}")
    picker = doc.by_id(ui.ID_DEMO_USER)
    if picker is None:
        p.append(f"{where}: no demo user and role picker")
    else:
        values = {e.get("value") or e.text() for e in picker.iter()} | {picker.text()}
        for role in ui.ROLES:
            if not any(role in v for v in values if v):
                p.append(f"{where}: the picker doesn't offer {role!r}")
    hrefs = {str(e.get("href")) for e in doc.find_all(lambda e: e.tag == "a" and e.get("href"))}
    for screen in (ui.ACTIVE, ui.UPCOMING, ui.HISTORY):
        if not any(h == screen or h.startswith(f"{screen}?") for h in hrefs):
            p.append(f"{where}: no link to {screen}")
    if not any(h.startswith("/spacecraft") for h in hrefs):
        p.append(f"{where}: no link to a spacecraft screen")
    for ident in (ui.ID_OPEN_PROMPTS, ui.ID_OPEN_ALERTS):
        n = ui.int_of(doc.by_id(ident), ui.A_COUNT)
        if n is None or n < 0:
            p.append(f"{where}: {ident} count {n!r}")
    if not doc.find_all(lambda e: e.get("sse-connect") == ui.EVENTS):
        p.append(f"{where}: no element connects to {ui.EVENTS}")
    return p


@pytest.mark.spec("design §7.1")
@pytest.mark.req("REQ-051", "REQ-054")
def test_every_screen_has_the_header(stack_ready: None) -> None:
    """Each of the four screens is HTML with the header of §7.1: simulated time and speed as
    the clock has them, the picker with both demo roles, links to the screens, the counts of
    open prompts and alerts, and the SSE connection. Its scripts (vendored HTMX and its SSE
    extension) are served by passplan-ui itself."""
    problems: list[str] = []
    scripts: set[str] = set()
    for path in (ui.ACTIVE, ui.UPCOMING, ui.HISTORY, ui.spacecraft(SCENARIO_SCID)):
        p = ui.get(path)
        if not p.ok:
            problems.append(f"{path}: HTTP {p.status} {p.content_type!r}")
            continue
        problems += _header_problems(p.doc, path)
        scripts |= {
            str(e.get("src")) for e in p.doc.find_all(lambda e: e.tag == "script" and e.get("src"))
        }
    if not scripts:
        problems.append("no script is loaded (HTMX is vendored, design.md §7.1)")
    with ui.client() as c:
        for src in sorted(scripts):
            if src.startswith(("http://", "https://", "//")):
                problems.append(f"script {src} is not served by passplan-ui")
            elif c.get(src).status_code != 200:
                problems.append(f"script {src}: not served")
    assert not problems, "\n".join(problems)


@pytest.mark.spec("design §7.1")
@pytest.mark.req("REQ-053")
def test_clock_changes_reach_the_page_within_1_s(
    stack_ready: None, restore_clock: tuple[float, bool]
) -> None:
    """A speed change, then a pause: once each has taken effect (design.md §3), an SSE event
    `clock` within 1 s (real), and the header shows the new speed and pause state within 1 s.
    """
    simtime.set_speed(10)
    problems: list[str] = []
    with ui.SseListener() as sse, ui.PagePoller(ui.ACTIVE) as poller:
        time.sleep(0.5)
        for speed, paused in ((5.0, False), (5.0, True)):  # D-34: was 20x
            simtime.set_speed(speed, paused)
            effect = time.monotonic()

            def shows(doc: ui.El, speed: float = speed, paused: bool = paused) -> bool:
                el = doc.by_id(ui.ID_CLOCK)
                try:
                    return (
                        el is not None
                        and float(str(el.get(ui.A_SPEED))) == speed
                        and el.get(ui.A_PAUSED) == (ui.TRUE if paused else ui.FALSE)
                    )
                except ValueError:
                    return False

            time.sleep(ui.LIVE_WITHIN_S + 0.3)
            what = f"speed {speed:g}, paused {paused}"
            problems += ui.lag_problem(f"{what} by SSE", sse.lag(ui.SSE_CLOCK, effect, 0.3))
            problems += ui.lag_problem(f"{what} in the header", poller.lag(effect, shows))
    assert not problems, "\n".join(problems)


@pytest.mark.spec("design §7.1")
@pytest.mark.req("REQ-051", "REQ-053")
def test_alerts_show_on_the_active_screen_within_1_s(
    stack_ready: None, standins: list[rf.StandIn]
) -> None:
    """A contact of a type with no template is rejected with a `template-missing` alert
    (REQ-004). Within 1 s (real) of the `alert.raise`: the alert below the panels of `/`,
    with its code and severity, an SSE event `alerts`, and at least one open alert counted
    in the header."""
    s = rf.StandIn("uialert")
    standins.append(s)
    aos = simtime.now() + timedelta(hours=1)
    c = s.contact(aos, aos + timedelta(minutes=5))
    problems: list[str] = []
    with (
        kafka.Tap(names.ALERT_TOPIC) as tap,
        ui.SseListener() as sse,
        ui.PagePoller(ui.ACTIVE) as poller,
    ):
        s.publish([c])
        alert = tap.first(lambda r: r.key == s.scid and r.type == names.ALERT_RAISE, 15.0)
        assert alert is not None, f"{c.contact_id}: no alert.raise"
        time.sleep(ui.LIVE_WITHIN_S + 0.5)
        ident = ui.id_alert(str(alert.data.get("alert_id")))
        t0 = alert.received_mono
        problems += ui.lag_problem("alert on /", poller.lag(t0, ui.has(ident)))
        problems += ui.lag_problem("alert by SSE", sse.lag(ui.SSE_ALERTS, t0))
        doc = ui.page(ui.ACTIVE)
        section = doc.by_id(ui.ID_ALERTS)
        el = section.by_id(ident) if section is not None else None
        problems += ui.attrs_problems(
            el,
            f"/ alerts {ident}",
            {
                ui.A_CODE: alert.data.get("code"),
                ui.A_SEVERITY: alert.data.get("severity"),
                ui.A_SCID: s.scid,
            },
        )
        count = ui.int_of(doc.by_id(ui.ID_OPEN_ALERTS), ui.A_COUNT)
        if count is None or count < 1:
            problems.append(f"header: open alerts {count!r}, expected at least 1")
    assert not problems, "\n".join(problems)


@pytest.mark.spec("design §7.1")
@pytest.mark.req("REQ-050")
def test_upcoming_lists_rejected_contacts_with_their_reason(
    stack_ready: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
) -> None:
    """Two contacts of one spacecraft, the second's AOS 1 s before the first's LOS: the
    second is rejected (BD-09). `/upcoming?scid=` lists both by AOS: the first `scheduled`,
    the second `rejected` with a reason."""
    t = ex.add_template(ex_templates, "uiup", [ex.Act("gnd", ex_procs["gnd"], "aos", -30)])
    s = rf.StandIn("uiup")
    standins.append(s)
    aos = simtime.now() + timedelta(hours=1)
    c1 = s.contact(aos, aos + timedelta(minutes=5), contact_type=t.contact_type)
    c2 = s.contact(
        c1.los - timedelta(seconds=1), c1.los + timedelta(minutes=5), "SVB-2", t.contact_type
    )
    with kafka.Tap(names.CONTACT_TOPIC) as tap:
        s.publish([c1, c2])
        rej = tap.first(lambda r: r.key == s.scid and r.type == names.CONTACT_REJECT, 15.0)
    assert rej is not None, f"{c2.contact_id}: not rejected"
    time.sleep(ui.LIVE_WITHIN_S)
    doc = ui.page(ui.UPCOMING, {"scid": s.scid})
    problems = ui.attrs_problems(
        doc.by_id(ui.id_upcoming(c1.contact_id)), c1.contact_id, {ui.A_STATE: "scheduled"}
    )
    row = doc.by_id(ui.id_upcoming(c2.contact_id))
    problems += ui.attrs_problems(row, c2.contact_id, {ui.A_STATE: "rejected"})
    if row is not None and not (row.get(ui.A_REASON) or "").strip():
        problems.append(f"{c2.contact_id}: rejected without a reason")
    ids = [ui.id_upcoming(c1.contact_id), ui.id_upcoming(c2.contact_id)]
    if ui.order_of(doc, ids) != ids:
        problems.append(f"/upcoming: {ui.order_of(doc, ids)}, expected {ids} (by AOS)")
    assert not problems, "\n".join(problems)


@pytest.mark.spec("design §7.1")
@pytest.mark.req("REQ-050")
def test_spacecraft_screen_shows_its_list_and_modes(
    stack_ready: None,
    ex_procs: ex.ExecProcedures,
    list_cleanup: list[tuple[str, str]],
) -> None:
    """`/spacecraft/{scid}`: a stand-in spacecraft's dynamic list in list order (two
    activities, the second added at the top); for a scenario spacecraft, PassplanMode,
    DynamicListMode and the active `schedule_version` as passplan-executive's
    `GET /v1/spacecraft` has them."""
    scid = rf.StandIn("uisc").scid
    d1 = ex.add_dynamic(scid, ex_procs["sc"], {}, list_cleanup)
    d2 = ex.add_dynamic(scid, ex_procs["sc"], {}, list_cleanup, position=0)
    ex.wait_listed(scid, [d2, d1])
    time.sleep(ui.LIVE_WITHIN_S)
    doc = ui.page(ui.spacecraft(scid))
    ids = [ui.id_list_activity(d2), ui.id_list_activity(d1)]
    problems = []
    if ui.order_of(doc, ids) != ids:
        problems.append(f"/spacecraft/{scid}: {ui.order_of(doc, ids)}, expected {ids}")

    with httpx.Client(base_url=config.base_url(names.EXECUTIVE), timeout=5.0) as c:
        resp = c.get("/v1/spacecraft")
    assert resp.status_code == 200, f"passplan-executive GET /v1/spacecraft: {resp.status_code}"
    body = resp.json()
    items = body.get("spacecraft", []) if isinstance(body, dict) else body
    mine = next((x for x in items if str(x.get("scid")) == SCENARIO_SCID), None)
    assert mine is not None, f"passplan-executive doesn't list {SCENARIO_SCID}"
    doc = ui.page(ui.spacecraft(SCENARIO_SCID))
    want = {
        ui.A_PASSPLAN_MODE: mine.get("passplan_mode"),
        ui.A_DYNAMIC_LIST_MODE: mine.get("dynamic_list_mode"),
    }
    if mine.get("schedule_version") is not None:
        want[ui.A_SCHEDULE_VERSION] = mine.get("schedule_version")
    problems += ui.attrs_problems(
        doc.by_id(ui.id_spacecraft(SCENARIO_SCID)), f"/spacecraft/{SCENARIO_SCID}", want
    )
    assert not problems, "\n".join(problems)


@pytest.mark.spec("design §7.1")
@pytest.mark.req("REQ-051", "REQ-053")
def test_active_panel_shows_the_window_and_ground_signals(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
) -> None:
    """A stand-in contact, 240 s (`gnd` at AOS - 30 s and at LOS). Its panel on `/` shows
    the SCID, contact ID, antenna, contact window (`contact.start` to `contact.stop`) and
    held (`false`); ground's AOS and LOS within 1 s (real) of `signal.acquire` and
    `signal.lose` (ground follows the stand-in's schedule too, design.md §6.5)."""
    t = ex.add_template(
        ex_templates,
        "uipanel",
        [ex.Act("gnd", ex_procs["gnd"], "aos", -30), ex.Act("arch", ex_procs["gnd"], "los", 0)],
    )
    s = rf.StandIn("uipanel")
    standins.append(s)
    c = ex.soon(s, t, 240)
    ident = ui.id_contact(c.contact_id)
    problems: list[str] = []
    with (
        kafka.Tap(names.CONTACT_TOPIC, names.CONTACT_STATUS_TOPIC) as tap,
        ui.PagePoller(ui.ACTIVE) as poller,
    ):
        s.publish([c])
        start = tap.first(lambda r: r.key == s.scid and r.type == names.CONTACT_START, 30.0)
        assert start is not None, f"{c.contact_id}: no contact.start"
        time.sleep(ui.LIVE_WITHIN_S + 0.5)
        doc = ui.page(ui.ACTIVE)
        panel = doc.by_id(ident)
        problems += ui.attrs_problems(
            panel,
            f"/ {c.contact_id}",
            {
                ui.A_SCID: s.scid,
                ui.A_CONTACT_ID: c.contact_id,
                ui.A_ANTENNA: c.antenna,
                ui.A_START_AT: ex.start_at(c),
                ui.A_STOP_AT: ex.stop_at(c),
                ui.A_HELD: ui.FALSE,
            },
        )
        if panel is not None:
            for shown in (s.scid, c.contact_id, c.antenna):
                if shown not in panel.text():
                    problems.append(f"/ {c.contact_id}: {shown!r} isn't shown as text")
        ex.run_until(c.los + timedelta(seconds=10))
        time.sleep(ui.LIVE_WITHIN_S + 0.5)
        for type_, attr in (
            (names.SIGNAL_ACQUIRE, ui.A_GROUND_AOS),
            (names.SIGNAL_LOSE, ui.A_GROUND_LOS),
        ):
            sig = tap.first(lambda r, ty=type_: r.key == s.scid and r.type == ty, 1.0)
            if sig is None:
                problems.append(f"{c.contact_id}: no {type_} from ground")
                continue
            when = simtime.parse(str(sig.data.get("time")))

            def shows(d: ui.El, attr: str = attr, when=when) -> bool:
                return ui.same_time(ui.time_of(d.by_id(ident), attr), when)

            problems += ui.lag_problem(f"{attr} on /", poller.lag(sig.received_mono, shows))
    assert not problems, "\n".join(problems)
