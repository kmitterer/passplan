"""TC-42 (REQ-050, REQ-056): the operator opens an upcoming contact. Forecast shown, clearly
marked as predicted. Dynamic activities look different from template ones. No forecast is
loaded before it is opened.

**Stand-in:** a spacecraft of the tests' own, a template of the tests' own (`gnd` ground at
AOS - 30 s, `sc1` spacecraft at AOS + 30 s, `arch` ground at LOS; window AOS + 60 s to
LOS - 60 s) and two dynamic activities on its list, `d1` (10 s) and `d2` (20 s)
(support/executive.py). Contact `c`, 600 s, AOS an hour ahead, and `later`, AOS three hours
after `c`'s LOS; both within the default 24 h of `/upcoming`.

1. passplan-executive's forecast for `c`, with `d1` and `d2` projected, is waited for on
   `passplan.forecast.v1`, so the UI could have it.
2. **Listing** (`/upcoming`, by SCID and by default): `c` with antenna, AOS, LOS, contact
   type and state `scheduled`, in AOS order with `later`. `from`/`to` that end before
   `later` list `c` only, both in the UI and in passplan-executive's
   `GET /v1/contacts?view=upcoming&scid=&from=&to=` (REQ-050). **No forecast** on the list:
   no forecast panel, no predicted element, no projected time. passplan-ui doesn't ask
   passplan-executive's `GET /v1/spacecraft/{scid}/forecast` while listing (its request
   count in `/metrics` is unchanged; reading the topic instead is allowed, event-catalog.md
   §2.7, so this check can only catch an early API call).
3. **Opening** (`/upcoming/{contact_id}`): the forecast panel is marked predicted, labelled
   "Predicted" and has a dashed border (design.md §7.1). It holds a row per template
   activity (`template`, with scope and hazard marker, REQ-050) and per projected dynamic
   activity (`dynamic`, labelled "dynamic", italic, and styled differently from the
   template rows), each with the projected start and end of the forecast event. No as-run
   result appears in it (REQ-056).

What "no forecast is loaded before it is opened" means inside passplan-ui (its Redis cache)
is not visible from outside; the test checks what is (test-cases.md §1).
"""

from __future__ import annotations

import time
from datetime import timedelta

import httpx
import pytest

from support import config, kafka, metrics, names, rf, simtime, ui
from support import executive as ex
from support import forecast as fc

pytestmark = [pytest.mark.tc("TC-42"), pytest.mark.req("REQ-050", "REQ-056")]

FORECAST_ROUTE = "/v1/spacecraft/{scid}/forecast"
FORECAST_WAIT_S = 15.0


def _forecast_requests() -> float:
    _, samples = metrics.scrape(names.EXECUTIVE)
    return metrics.select(samples, "http_requests_total", route=FORECAST_ROUTE)


def _row_problems(
    row: ui.El | None, where: str, want: dict[str, object], kind: str, scope: str | None
) -> list[str]:
    if row is None:
        return [f"{where}: not in the forecast panel"]
    p: list[str] = []
    if row.get(ui.A_KIND) != kind:
        p.append(f"{where}: kind {row.get(ui.A_KIND)!r}, expected {kind!r}")
    for attr, key in (
        (ui.A_PROJECTED_START, "projected_start"),
        (ui.A_PROJECTED_END, "projected_end"),
    ):
        expected = want.get(key)
        got = ui.time_of(row, attr)
        off = None if expected is None or got is None else got - simtime.parse(str(expected))
        if off is None or abs(off.total_seconds()) > 0.5:
            p.append(f"{where}: {attr} {row.get(attr)!r}, forecast {expected!r}")
    if scope is not None:
        if row.get(ui.A_SCOPE) != scope:
            p.append(f"{where}: scope {row.get(ui.A_SCOPE)!r}, expected {scope!r}")
        if row.get(ui.A_HAZARDOUS) != ui.FALSE:
            p.append(f"{where}: hazard marker {row.get(ui.A_HAZARDOUS)!r}, expected 'false'")
    return p


def test_tc42_opening_an_upcoming_contact_shows_its_forecast_as_predicted(
    stack_ready: None,
    at_10x: None,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    list_cleanup: list[tuple[str, str]],
) -> None:
    t = ex.add_template(
        ex_templates,
        "tc42",
        [
            ex.Act("gnd", ex_procs["gnd"], "aos", -30),
            ex.Act("sc1", ex_procs["sc"], "aos", 30),
            ex.Act("arch", ex_procs["gnd"], "los", 0),
        ],
    )
    s = rf.StandIn("tc42")
    standins.append(s)
    d1 = ex.add_dynamic(s.scid, ex_procs["sc"], {}, list_cleanup)
    d2 = ex.add_dynamic(s.scid, ex_procs["sc20"], {}, list_cleanup)
    ex.wait_listed(s.scid, [d1, d2])
    c = ex.soon(s, t, 600, lead_s=3600)
    later = s.contact(
        c.los + timedelta(hours=3),
        c.los + timedelta(hours=3, minutes=10),
        "SVB-2",
        t.contact_type,
    )
    problems: list[str] = []

    # 1. The forecast exists. The tap stays open: the forecast shown must be the latest.
    tap = kafka.Tap(names.FORECAST_TOPIC)
    tap.start()
    try:
        s.publish([c, later])
        rec = tap.first(
            lambda r: (
                r.key == s.scid
                and all(
                    fc.start(fc.activity(fc.contact(r.data, c.contact_id), a)) is not None
                    for a in ("gnd", "sc1", "arch", d1, d2)
                )
            ),
            FORECAST_WAIT_S,
        )
        assert rec is not None, f"no forecast for {c.contact_id} with every activity projected"
        time.sleep(ex.SETTLE_REAL_S)
        problems += _list_and_open(s, c, later, d1, d2, tap)
    finally:
        tap.close()
    assert not problems, "\n".join(problems)


def _list_and_open(
    s: rf.StandIn,
    c: rf.Contact,
    later: rf.Contact,
    d1: str,
    d2: str,
    tap: kafka.Tap,
) -> list[str]:
    problems: list[str] = []

    # 2. Listing: no forecast.
    before = _forecast_requests()
    listed = ui.page(ui.UPCOMING, {"scid": s.scid})
    by_default = ui.page(ui.UPCOMING)
    to = simtime.fmt(c.aos + timedelta(minutes=1))
    window = {"scid": s.scid, "from": simtime.fmt(simtime.now()), "to": to}
    narrowed = ui.page(ui.UPCOMING, window)
    after = _forecast_requests()
    row = listed.by_id(ui.id_upcoming(c.contact_id))
    problems += ui.attrs_problems(
        row,
        f"/upcoming {c.contact_id}",
        {
            ui.A_SCID: s.scid,
            ui.A_ANTENNA: c.antenna,
            ui.A_AOS: c.aos,
            ui.A_LOS: c.los,
            ui.A_CONTACT_TYPE: c.contact_type,
            ui.A_STATE: "scheduled",
        },
    )
    ids = [ui.id_upcoming(c.contact_id), ui.id_upcoming(later.contact_id)]
    if ui.order_of(listed, ids) != ids:
        problems.append(f"/upcoming?scid=: {ui.order_of(listed, ids)}, expected {ids} (by AOS)")
    if ui.order_of(by_default, ids) != ids:
        problems.append(f"/upcoming (next 24 h): {ui.order_of(by_default, ids)}, expected {ids}")
    if ui.order_of(narrowed, ids) != ids[:1]:
        problems.append(f"/upcoming {window}: {ui.order_of(narrowed, ids)}, expected {ids[:1]}")
    for name, doc in (("/upcoming?scid=", listed), ("/upcoming", by_default)):
        early = (
            doc.with_attr(ui.A_PREDICTED)
            + doc.with_attr(ui.A_PROJECTED_START)
            + doc.with_attr(ui.A_PROJECTED_END)
        )
        if doc.by_id(ui.ID_FORECAST) is not None or early:
            problems.append(f"{name}: a forecast is on the list before the contact is opened")
    if after != before:
        problems.append(
            f"passplan-ui asked GET {FORECAST_ROUTE} {after - before:g} times while listing"
        )
    with httpx.Client(base_url=config.base_url(names.EXECUTIVE), timeout=5.0) as cl:
        resp = cl.get("/v1/contacts", params={"view": "upcoming", **window})
    got = [x.get("contact_id") for x in resp.json().get("contacts", [])] if resp.is_success else []
    if got != [c.contact_id]:
        problems.append(f"passplan-executive upcoming {window}: {got}, expected {[c.contact_id]}")

    # 3. Opening: the forecast, marked as predicted.
    opened = ui.page(ui.upcoming_contact(c.contact_id))
    forecast = fc.contact(fc.of(tap, s.scid)[-1].data, c.contact_id) or {}
    panel = opened.by_id(ui.ID_FORECAST)
    assert panel is not None, f"/upcoming/{c.contact_id}: no forecast panel"
    css = ui.stylesheets(opened)
    if panel.get(ui.A_PREDICTED) != ui.TRUE:
        problems.append(f"forecast panel: {ui.A_PREDICTED} {panel.get(ui.A_PREDICTED)!r}")
    if ui.PREDICTED_LABEL not in panel.text():
        problems.append(f"forecast panel: not labelled {ui.PREDICTED_LABEL!r}")
    if not ui.styled(panel, css, "dashed"):
        problems.append("forecast panel: no dashed border")
    if panel.with_attr(ui.A_RESULT):
        problems.append("forecast panel: as-run results in it (REQ-056)")
    scopes = {"gnd": "ground", "sc1": "spacecraft", "arch": "ground"}
    template_rows: list[ui.El] = []
    for act, scope in scopes.items():
        r = panel.by_id(ui.id_forecast_activity(act))
        want = fc.activity(forecast, act) or {}
        problems += _row_problems(r, f"forecast {act}", want, "template", scope)
        if r is not None:
            template_rows.append(r)
    for act in (d1, d2):
        r = panel.by_id(ui.id_forecast_activity(act))
        want = fc.activity(forecast, act) or {}
        problems += _row_problems(r, f"forecast dynamic {act}", want, "dynamic", None)
        if r is None:
            continue
        if ui.DYNAMIC_LABEL not in r.text().lower():
            problems.append(f"forecast dynamic {act}: not labelled {ui.DYNAMIC_LABEL!r}")
        if not ui.styled(r, css, "italic"):
            problems.append(f"forecast dynamic {act}: not italic")
        style = (r.get("class"), r.get("style"))
        if any((tr.get("class"), tr.get("style")) == style for tr in template_rows):
            problems.append(f"forecast dynamic {act}: styled like a template activity")
    return problems
