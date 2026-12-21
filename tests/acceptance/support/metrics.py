"""Reading Prometheus /metrics (design.md §9: `http_requests_total`,
`http_request_duration_seconds`, by route)."""

from __future__ import annotations

from dataclasses import dataclass

import httpx
from prometheus_client.parser import text_string_to_metric_families

from support import config

# design.md §9 names the metrics but not their labels. These are the usual names; the test
# accepts any of them and reports which one it found.
ROUTE_LABELS = ("route", "handler", "path", "endpoint", "http_route")
METHOD_LABELS = ("method", "http_method", "http_request_method")
STATUS_LABELS = ("status", "status_code", "code", "http_status", "http_response_status_code")


@dataclass(frozen=True)
class Sample:
    name: str
    labels: tuple[tuple[str, str], ...]
    value: float

    def label(self, *names: str) -> str | None:
        d = dict(self.labels)
        for n in names:
            if n in d:
                return d[n]
        return None


def scrape(app: str) -> tuple[str, list[Sample]]:
    with httpx.Client(base_url=config.base_url(app), timeout=config.HTTP_TIMEOUT_S) as c:
        resp = c.get("/metrics")
    resp.raise_for_status()
    samples: list[Sample] = []
    for family in text_string_to_metric_families(resp.text):
        for s in family.samples:
            samples.append(Sample(s.name, tuple(sorted(s.labels.items())), float(s.value)))
    return resp.headers.get("content-type", ""), samples


def select(
    samples: list[Sample],
    name: str,
    route: str | None = None,
    method: str | None = None,
    status: str | None = None,
    status_class: str | None = None,
) -> float:
    """Sum of the samples called `name` whose labels match."""
    total = 0.0
    for s in samples:
        if s.name != name:
            continue
        if route is not None and s.label(*ROUTE_LABELS) != route:
            continue
        if method is not None and (s.label(*METHOD_LABELS) or "").upper() != method:
            continue
        st = s.label(*STATUS_LABELS)
        if status is not None and st != status:
            continue
        if status_class is not None and not (st and st.startswith(status_class[0])):
            continue
        total += s.value
    return total


def label_values(samples: list[Sample]) -> set[str]:
    return {v for s in samples for _, v in s.labels}
