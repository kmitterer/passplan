"""Increment 7 (design.md §6.8): scenario faults, restarts, Redis, determinism, footprint and
speed changes, from outside.

**Everything the spec leaves open for increment 7 is assumed here, in one place** (see
`ASSUMED`, reported to the lead), so it can be aligned with the builder's report. A test
never spells one of these routes, fields or log codes itself.

Fixed by the spec (design.md §6.7, §6.8 including "Settled with the verifier", §10.1;
redis-keys.md; test-cases.md; v1-build-log.md D-21, D-22):
- a scenario fault entry is `{at: <RFC 3339 simulated time>, target: command-control |
  ground | spacecraft, fault: {<a §6.7 body>}}`; sim-clock posts `fault` to the target's
  `POST /v1/faults` once simulated time reaches `at`, once per entry; it logs `fault-posted`
  with the target and kind in `details`;
- `POST /v1/scenario/faults` on sim-clock appends one entry and answers 201 with `{index,
  source: added, at, target, fault, state: pending, posted_at: null}`; a bad entry is 422;
  503 until its store has loaded; `GET` answers `{"faults": [...]}` with the same fields,
  `state` `pending`, `posted` or `rejected` (the target refused it), `source` `scenario` or
  `added`; entries can't be removed, so the tests add only entries that fall due within
  seconds and, in teardown, wait until none is pending before clearing the emulators;
- `fault-posted`'s `details`: `{index, target, kind, at, fault_id, posted_at}`;
- every consumer logs `consumer-resumed` at start with `details` `{consumer, offsets}`,
  `offsets` mapping `"<topic>:<partition>"` to the next offset it reads; a consumer that
  re-reads a compacted topic from the start by design (clock followers, the executive's
  catalog) logs `consumer-replayed` instead and is exempt from TC-46's resume check;
  sim-clock consumes no topic;
- Redis keys follow docs/redis-keys.md (pattern, type, TTL; the emulators' `{service}:offset`
  row means the emulators only); each application's ACL user reaches only its own prefix;
  the read-only `inspector` user may only SCAN, TYPE, PTTL, TTL, EXISTS and DBSIZE, so keys
  are listed without reading values;
- `ignore-cancel`: the procedure runs to its natural end and reports its real result;
- determinism is compared on `(contact_id, activity_id, procedure_id, result, grade)`;
- footprint: each container's peak memory and image size against §10.1 (128 MB per
  emulator, 3 GB for the demo); failing only above 4 cores and 8 GB.

Assumed (`ASSUMED`):
- `inspector`'s password is `REDIS_PASSWORD_INSPECTOR` in the compose .env file (builder;
  empty turns the user off); the test reads it on the host and hands it to redis-cli in the
  redis container on stdin.
- "Redis is emptied" (TC-47): every key of passplan-executive and passplan-ui is deleted
  (as each application's own ACL user) while both are stopped; the emulators' keys stay.
- TC-46's 1,000 events are the sum of the end offsets of the stack's topics.
- Each item of `GET /v1/contacts/{id}`'s `tasks` carries `task_id`, `activity_id`,
  `execution_id` and `state`; the hold is `held`.
- Peak memory: the container's cgroup v2 `memory.peak`, read with `docker exec`; the most
  `docker stats` showed over a short sampling where that file can't be read.
"""

from __future__ import annotations

import asyncio
import contextlib
import random
import re
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from aiokafka import AIOKafkaConsumer, TopicPartition

from support import clock, compose, config, kafka, logs, names, simtime
from support import executive as ex
from support import http as web
from support import operator as op

# ---- scenario faults (design.md §6.8) ----

SIM_CLOCK = "sim-clock"
SCENARIO_FAULTS = "/v1/scenario/faults"
FAULTS_FIELD = "faults"  # GET's list
CREATED = 201  # POST answers 201 with the entry
PENDING, POSTED, REJECTED = "pending", "posted", "rejected"
ADDED = "added"  # `source` of an entry added through POST (`scenario`: from the scenario file)
FAULT_POSTED = "fault-posted"
TARGETS = (names.COMMAND_CONTROL, names.GROUND, names.SPACECRAFT)
POSTED_WITHIN_REAL_S = 5.0  # a bound on waiting for an entry that fell due, not a tolerance


def entry(at: datetime, target: str, fault: dict[str, Any]) -> dict[str, Any]:
    return {"at": simtime.fmt(at), "target": target, "fault": dict(fault)}


def post_scenario_fault(body: dict[str, Any]) -> httpx.Response:
    with httpx.Client(base_url=config.base_url(SIM_CLOCK), timeout=5.0) as c:
        return c.post(SCENARIO_FAULTS, json=body)


def scenario_faults() -> list[dict[str, Any]]:
    with httpx.Client(base_url=config.base_url(SIM_CLOCK), timeout=5.0) as c:
        resp = c.get(SCENARIO_FAULTS)
    assert resp.status_code == 200, f"GET {SCENARIO_FAULTS}: HTTP {resp.status_code}"
    body = resp.json()
    items = body.get(FAULTS_FIELD) if isinstance(body, dict) else body
    assert isinstance(items, list), f"GET {SCENARIO_FAULTS}: no {FAULTS_FIELD!r} list"
    return [x for x in items if isinstance(x, dict)]


def _same_time(a: Any, b: Any) -> bool:
    try:
        return simtime.parse(str(a)) == simtime.parse(str(b))
    except ValueError:
        return False


def same_entry(listed: dict[str, Any], sent: dict[str, Any]) -> bool:
    return (
        _same_time(listed.get("at"), sent["at"])
        and listed.get("target") == sent["target"]
        and listed.get("fault") == sent["fault"]
    )


def find(sent: dict[str, Any], listed: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
    """The listed entry with the `index` POST answered (and the same at, target and fault)."""
    found = [
        x
        for x in (listed if listed is not None else scenario_faults())
        if x.get("index") == sent.get("index") and same_entry(x, sent)
    ]
    return found[-1] if found else None


class ScenarioFaults:
    """Entries a test added to sim-clock's scenario runner. `settle` (fixture
    `scenario_faults`) waits until each is posted, so that none falls due in a later test."""

    def __init__(self) -> None:
        self.added: list[dict[str, Any]] = []
        self.targets: set[str] = set()

    def add(self, at: datetime, target: str, fault: dict[str, Any]) -> dict[str, Any]:
        body = entry(at, target, fault)
        resp = post_scenario_fault(body)
        assert resp.status_code == CREATED, (
            f"POST {SCENARIO_FAULTS} {fault.get('kind')}: HTTP {resp.status_code} "
            f"{resp.text[:200]!r}, expected {CREATED} (design.md §6.8)"
        )
        answered = resp.json()
        assert isinstance(answered, dict), f"POST {SCENARIO_FAULTS}: the answer isn't an object"
        assert same_entry(answered, body), (
            f"POST {SCENARIO_FAULTS} {fault.get('kind')}: the answer isn't the entry: "
            f"{resp.text[:200]!r}"
        )
        new = {k: answered.get(k) for k in ("index", "source", "state", "posted_at")}
        expected = {"source": ADDED, "state": PENDING, "posted_at": None}
        wrong = [f"{k} {new[k]!r}, expected {v!r}" for k, v in expected.items() if new[k] != v]
        if not isinstance(new["index"], int) or isinstance(new["index"], bool):
            wrong.append(f"index {new['index']!r}, expected an integer")
        assert not wrong, f"POST {SCENARIO_FAULTS} {fault.get('kind')}: " + "; ".join(wrong)
        body = {**body, "index": new["index"]}
        self.added.append(body)
        self.targets.add(target)
        return body

    def wait_posted(self, sent: dict[str, Any], timeout_real_s: float) -> dict[str, Any] | None:
        """The listed entry once it is no longer `pending` (`posted`, or `rejected` when the
        target refused it), or None."""
        deadline = time.monotonic() + timeout_real_s
        while True:
            listed = find(sent)
            if listed is not None and listed.get("state") in (POSTED, REJECTED):
                return listed
            if time.monotonic() > deadline:
                return None
            time.sleep(0.1)

    def settle(self) -> list[str]:
        """Wait (the clock running) until no added entry is pending. Returns those that still
        are, for the teardown to report."""
        left: list[str] = []
        for sent in self.added:
            due = simtime.parse(sent["at"])
            lag = max((due - simtime.now()).total_seconds(), 0.0)
            wait = simtime.real_s(lag, max(simtime.state().speed, 1.0)) + POSTED_WITHIN_REAL_S
            if self.wait_posted(sent, wait) is None:
                left.append(f"{sent['target']} {sent['fault'].get('kind')} at {sent['at']}")
        return left


def entry_problems(listed: dict[str, Any] | None, sent: dict[str, Any]) -> list[str]:
    """A posted entry as `GET /v1/scenario/faults` shows it: state posted, posted_at at or
    after `at` (simulated)."""
    what = f"scenario fault {sent['target']} {sent['fault'].get('kind')}"
    if listed is None:
        return [f"{what}: not listed by GET {SCENARIO_FAULTS}, or not posted"]
    p: list[str] = []
    if listed.get("state") != POSTED:
        p.append(f"{what}: state {listed.get('state')!r}, expected {POSTED!r}")
    try:
        posted_at = simtime.parse(str(listed.get("posted_at")))
    except ValueError:
        return [*p, f"{what}: posted_at {listed.get('posted_at')!r} is not a time"]
    if posted_at < simtime.parse(sent["at"]) - timedelta(seconds=simtime.TOLERANCE_SIM_S):
        p.append(f"{what}: posted at {listed.get('posted_at')}, before its time {sent['at']}")
    return p


def fault_posted_lines(
    lines: list[dict[str, Any]], target: str, kind: str, index: int | None = None
) -> list[dict]:
    """sim-clock's `fault-posted` log lines for this target and kind (and entry index):
    `details` `{index, target, kind, at, fault_id, posted_at}`."""
    out = []
    for f in logs.with_code(lines, FAULT_POSTED):
        details = f.get("details") if isinstance(f.get("details"), dict) else {}
        if details.get("target") != target or details.get("kind") != kind:
            continue
        if index is None or details.get("index") == index:
            out.append(f)
    return out


# ---- consumer positions (design.md §6.8, TC-46) ----

CONSUMER_RESUMED = "consumer-resumed"
# A consumer that re-reads a compacted topic from the start by design (clock followers, the
# executive's catalog) logs this instead, with the same details; TC-46 exempts it.
CONSUMER_REPLAYED = "consumer-replayed"
# sim-clock consumes no topic (design.md §6.8); every other application has consumers.
CONSUMERS = [a for a in config.APPS if a != SIM_CLOCK]
Partition = tuple[str, int]
Position = tuple[str, str, int]  # consumer (details.consumer), topic, partition


def offsets_of(details: Any) -> dict[Partition, int]:
    """`details.offsets` of a `consumer-resumed` line: `{"<topic>:<partition>": next offset}`
    (design.md §6.8). Anything else in it is left out, so a test finds no position."""
    raw = details.get("offsets") if isinstance(details, dict) else None
    out: dict[Partition, int] = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            topic, _, p = str(k).rpartition(":")
            if topic and p.isdigit() and isinstance(v, int) and not isinstance(v, bool):
                out[(topic, int(p))] = v
    return out


def resumed_lines(
    lines: list[dict[str, Any]], code: str = CONSUMER_RESUMED
) -> list[dict[Position, int]]:
    """The offsets of every `consumer-resumed` (or `code`) line, in log order, by consumer
    (`details.consumer`), topic and partition."""
    out = []
    for f in logs.with_code(lines, code):
        details = f.get("details")
        consumer = str(details.get("consumer", "")) if isinstance(details, dict) else ""
        out.append({(consumer, t, p): off for (t, p), off in offsets_of(details).items()})
    return out


def first_positions(resumed: list[dict[Position, int]]) -> dict[Position, int]:
    """Each position's offset at the first line that names it."""
    out: dict[Position, int] = {}
    for offs in resumed:
        for key, off in offs.items():
            out.setdefault(key, off)
    return out


def merged(resumed: list[dict[Position, int]]) -> dict[Position, int]:
    """Each position's offset at the last line that names it."""
    out: dict[Position, int] = {}
    for offs in resumed:
        out.update(offs)
    return out


async def _end_offsets(topics: list[str] | None) -> dict[Partition, int]:
    consumer = AIOKafkaConsumer(
        bootstrap_servers=config.KAFKA_BOOTSTRAP, group_id=None, enable_auto_commit=False
    )
    await consumer.start()
    try:
        cluster = await consumer._client.fetch_all_metadata()
        wanted = topics if topics is not None else sorted(cluster.topics())
        tps = [
            TopicPartition(t, p)
            for t in wanted
            if not t.startswith("__")
            for p in sorted(cluster.partitions_for_topic(t) or ())
        ]
        if not tps:
            return {}
        end = await consumer.end_offsets(tps)
        return {(tp.topic, tp.partition): int(off) for tp, off in end.items()}
    finally:
        await consumer.stop()


def end_offsets(topics: list[str] | None = None) -> dict[Partition, int]:
    """The end offset of every partition of these topics (all the stack's topics if None)."""
    return asyncio.run(_end_offsets(topics))


def total_events() -> int:
    """Every event the stack's topics hold or held (the sum of their end offsets)."""
    return sum(end_offsets().values())


# ---- restarts ----


@dataclass(frozen=True)
class Started:
    restart_count: int
    started_at: str


def started() -> dict[str, Started]:
    """Every running container's restart count and start time (TC-62: "no restart")."""
    out: dict[str, Started] = {}
    for service, st in compose.ps().items():
        if st.state != "running":
            continue
        info = compose.inspect(st.container_id)
        out[service] = Started(
            int(info.get("RestartCount") or 0), str(info.get("State", {}).get("StartedAt"))
        )
    return out


def restart_problems(before: dict[str, Started], after: dict[str, Started]) -> list[str]:
    p = []
    for service, b in sorted(before.items()):
        a = after.get(service)
        if a is None:
            p.append(f"{service}: no longer running")
        elif a != b:
            p.append(f"{service}: restarted (count {b.restart_count} -> {a.restart_count})")
    return p


def kill_and_start(service: str, down_real_s: float = 0.0) -> None:
    """SIGKILL, wait `down_real_s`, start again and wait until every application is ready."""
    compose.kill(service, "SIGKILL")
    if down_real_s:
        time.sleep(down_real_s)
    compose.start(service)
    statuses = web.wait_until_ready(config.APPS, timeout=config.RECOVERY_S)
    assert web.all_ready(statuses), f"after restarting {service}: /readyz {statuses}"


@contextlib.contextmanager
def running_again(*services: str) -> Iterator[None]:
    """Whatever happens in the test, these services are started again afterwards."""
    try:
        yield
    finally:
        states = compose.ps()
        for service in services:
            st = states.get(service)
            if st is None or st.state != "running":
                compose.start(service)
        web.wait_until_ready(config.APPS, timeout=config.RECOVERY_S)


def logs_between(service: str, since: str, until: str | None = None) -> list[str]:
    """A service's log lines written in [since, until) (RFC 3339 UTC, real time)."""
    args = ["logs", "--no-color", "--no-log-prefix", "--since", since]
    if until is not None:
        args += ["--until", until]
    return [line for line in compose.run(*args, service, timeout=120.0).stdout.splitlines() if line]


def utc_now_text() -> str:
    """The host's real UTC time for `docker compose logs --since`."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# [assumed] each item of `GET /v1/contacts/{contact_id}`'s `tasks` carries these.
TASK_FIELDS = ("task_id", "activity_id", "execution_id", "state")


def contact_state(contact_id: str) -> dict[str, Any]:
    """What passplan-executive's API shows of a contact that a restart must keep: its state,
    contact execution, hold, activities (state, result) and tasks."""
    body = ex.contact(contact_id) or {}
    acts = sorted(
        (str(a.get("activity_id")), str(a.get("state")), str(a.get("result")))
        for a in body.get("activities") or []
        if isinstance(a, dict)
    )
    tasks = sorted(
        tuple(str(t.get(k)) for k in TASK_FIELDS)
        for t in body.get("tasks") or []
        if isinstance(t, dict)
    )
    return {
        "state": body.get("state"),
        "contact_execution_id": body.get("contact_execution_id"),
        "held": body.get(op.HELD_FIELD),
        "activities": acts,
        "tasks": tasks,
    }


def state_differences(before: dict[str, Any], after: dict[str, Any], what: str) -> list[str]:
    return [
        f"{what}: {k} was {before.get(k)!r}, now {after.get(k)!r}"
        for k in sorted(set(before) | set(after))
        if before.get(k) != after.get(k)
    ]


# ---- Redis (docs/redis-keys.md) ----

DOCS = config.REPO_ROOT / "docs"
REDIS_KEYS_DOC = DOCS / "redis-keys.md"
ID_RE = r"[A-Za-z0-9._-]{1,64}"  # redis-keys.md §1
TYPES = {"hash": "hash", "sorted set": "zset", "set": "set", "string": "string", "list": "list"}
JITTER = 1.10  # "up to 10% random extra time"

# The read-only `inspector` ACL user (design.md §6.8): SCAN, TYPE, PTTL, TTL, EXISTS and DBSIZE
# on all keys, no values. Its password is read from the compose .env file on the host and
# handed to redis-cli in the container on stdin, never on a command line.
INSPECTOR = "inspector"
INSPECTOR_PASSWORD_VAR = "REDIS_PASSWORD_INSPECTOR"  # empty: the user is off
_INSPECT = r"""
IFS= read -r REDISCLI_AUTH
export REDISCLI_AUTH
c() { redis-cli --no-auth-warning --user inspector "$@" </dev/null; }
if [ "$#" -gt 0 ]; then
  c "$@"
  exit
fi
c --scan | while IFS= read -r k; do
  printf '%s\t%s\t%s\n' "$k" "$(c type "$k")" "$(c pttl "$k")"
done
"""


def env_file() -> Path:
    if config.COMPOSE_ENV_FILE:
        return Path(config.COMPOSE_ENV_FILE)
    return config.COMPOSE_FILE.parent / ".env"


def inspector_password() -> str:
    """From the compose .env file (`make up` creates it from .env.example). Never printed."""
    path = env_file()
    assert path.is_file(), f"no {path.name} next to the compose file: run make up first"
    for line in path.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.strip().partition("=")
        if sep and name.strip() == INSPECTOR_PASSWORD_VAR:
            password = value.strip().strip("'\"")
            assert password, f"{INSPECTOR_PASSWORD_VAR} is empty in {path.name}: inspector is off"
            return password
    raise AssertionError(
        f"{INSPECTOR_PASSWORD_VAR} is not in {path.name}: copy its line from .env.example"
    )


def as_inspector(*args: str) -> str:
    """Run redis-cli in the redis container as `inspector`: with `args`, one command;
    without, every key as `name<TAB>type<TAB>pttl` lines. Returns the output."""
    proc = compose.run(
        "exec", "-T", config.REDIS_SERVICE, "sh", "-c", _INSPECT, "sh", *args,
        input_text=inspector_password() + "\n",
        timeout=300.0,
        check=False,
    )  # fmt: skip
    if not args and proc.returncode != 0:
        raise compose.ComposeError(f"listing Redis keys as {INSPECTOR} exited {proc.returncode}")
    return (proc.stdout + proc.stderr).strip()


# Runs inside the redis container as one application's ACL user. The password stays in the
# container: only the variable's name is on the command line.
_AS_APP = r"""
app="$1"; shift
var="REDIS_PASSWORD_$(echo "$app" | tr 'a-z-' 'A-Z_')"
eval "REDISCLI_AUTH=\"\${$var:-}\""
export REDISCLI_AUTH
if [ "$#" -eq 0 ]; then
  exec xargs -r -n 100 redis-cli --no-auth-warning --user "$app" DEL
fi
exec redis-cli --no-auth-warning --user "$app" "$@"
"""


@dataclass(frozen=True)
class RedisKey:
    name: str
    type: str
    pttl_ms: int  # -1: no expiry


def redis_keys() -> list[RedisKey]:
    """Every key in Redis now, with its type and PTTL, listed by `inspector`. A key that SCAN
    listed but that was gone by the time TYPE and PTTL were asked (type `none`, PTTL -2:
    deleted or expired meanwhile; listing thousands of keys takes minutes) is left out: it no
    longer exists, so there is nothing to check."""
    out = []
    for line in as_inspector().splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[2].lstrip("-").isdigit():
            if parts[1] == "none" and parts[2] == "-2":
                continue
            out.append(RedisKey(parts[0], parts[1], int(parts[2])))
    return out


def key_names(prefix: str) -> list[str]:
    """The names of the keys that start with `prefix`, listed by `inspector` with one SCAN
    (seconds, where `redis_keys`, which asks each key's type and PTTL, takes minutes on a
    stack with thousands of keys)."""
    lines = [
        line for line in as_inspector("--scan", "--pattern", f"{prefix}*").splitlines() if line
    ]
    other = [line for line in lines if not line.startswith(prefix)]
    assert not other, f"listing keys as {INSPECTOR}: {other[0][:200]!r}"
    return sorted(set(lines))


def as_app(app: str, *args: str, keys: list[str] | None = None) -> str:
    """Run redis-cli in the redis container as `app`'s ACL user: with `args`, one command;
    with `keys` (and no args), DEL them in batches. Returns the output."""
    proc = compose.run(
        "exec", "-T", config.REDIS_SERVICE, "sh", "-c", _AS_APP, "sh", app, *args,
        input_text=None if keys is None else "\n".join(keys) + "\n",
        timeout=120.0,
        check=False,
    )  # fmt: skip
    return (proc.stdout + proc.stderr).strip()


@dataclass(frozen=True)
class CatalogRow:
    pattern: str
    regex: re.Pattern[str]
    type: str  # TYPE's answer: hash, zset, set, string, list
    ttl: str  # the TTL column as written
    must_expire: bool  # a TTL that always applies (a lock, a cache)
    may_expire: bool  # "1 h once complete", "None while it runs; 24 h once finished"
    max_ttl_s: float | None  # the longest TTL the row allows, jitter included

    def ttl_problem(self, k: RedisKey) -> str | None:
        if k.pttl_ms == -1:
            return f"{k.name}: no expiry, expected {self.ttl}" if self.must_expire else None
        if not (self.must_expire or self.may_expire):
            return f"{k.name}: expires in {k.pttl_ms / 1000:.0f} s, expected no expiry"
        if self.max_ttl_s is not None and k.pttl_ms / 1000 > self.max_ttl_s:
            return f"{k.name}: expires in {k.pttl_ms / 1000:.0f} s, more than {self.ttl}"
        return None


_DURATION = re.compile(r"(\d+(?:\.\d+)?)\s*(s|min|h)\b")
_UNIT = {"s": 1.0, "min": 60.0, "h": 3600.0}


def _ttl_rule(text: str) -> tuple[bool, bool, float | None]:
    plain = text.strip().lower()
    if plain == "none":
        return False, False, None
    longest = max((float(n) * _UNIT[u] for n, u in _DURATION.findall(plain)), default=None)
    conditional = "once" in plain or "while" in plain
    limit = None if longest is None else longest * (JITTER if "jitter" in plain else 1.0)
    return not conditional, conditional, limit


def _type_of(text: str) -> str:
    low = text.strip().lower()
    for name in sorted(TYPES, key=len, reverse=True):
        if low.startswith(name):
            return TYPES[name]
    return low.split(":")[0]


def _regex(pattern: str) -> re.Pattern[str]:
    parts = re.split(r"(\{[a-z_]+\})", pattern)
    out = []
    for part in parts:
        if part == "{service}":
            # Only the emulators' table uses {service}: their offsets (redis-keys.md §6).
            out.append("(" + "|".join(re.escape(e) for e in config.EMULATORS) + ")")
        elif part.startswith("{") and part.endswith("}"):
            out.append(ID_RE)
        else:
            out.append(re.escape(part))
    return re.compile("^" + "".join(out) + "$")


def catalog(path: Path = REDIS_KEYS_DOC) -> list[CatalogRow]:
    """Every pattern of redis-keys.md's tables, as the document is now."""
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 3 or not cells[0].startswith("`") or not cells[0].endswith("`"):
            continue
        pattern = cells[0].strip("`")
        must, may, limit = _ttl_rule(cells[2])
        rows.append(
            CatalogRow(pattern, _regex(pattern), _type_of(cells[1]), cells[2], must, may, limit)
        )
    return rows


def key_problems(keys: list[RedisKey], rows: list[CatalogRow]) -> list[str]:
    """Each key matches exactly one pattern, with the pattern's type and expiry."""
    p = []
    for k in keys:
        matches = [r for r in rows if r.regex.match(k.name)]
        if len(matches) != 1:
            p.append(
                f"{k.name}: matches {len(matches)} patterns of redis-keys.md "
                f"({', '.join(r.pattern for r in matches) or 'none'})"
            )
            continue
        row = matches[0]
        if k.type != row.type:
            p.append(f"{k.name}: type {k.type}, expected {row.type} ({row.pattern})")
        problem = row.ttl_problem(k)
        if problem:
            p.append(f"{problem} ({row.pattern})")
    return p


# ---- determinism (design.md §6.8, TC-51, TC-62) ----

Outcome = tuple[str, str, str, str, str]  # contact_id, activity_id, procedure_id, result, grade


def outcomes(records: list[kafka.Record], contact_ids: set[str]) -> list[Outcome]:
    """The compared tuples of these contacts, from passplan-executive's contact and task
    events: one per task (with its result) and one per template activity that never became
    a task (with its result in `contact.complete`), each with the contact's grade; and one
    `(contact_id, "", "", "", grade)` per contact. Sorted, repeated tuples kept."""
    recs = sorted(records, key=lambda r: (r.topic, r.partition, r.offset))
    complete: dict[str, kafka.Record] = {}
    contact_of: dict[str, str] = {}  # contact_execution_id -> contact_id
    for r in recs:
        if r.type == names.CONTACT_START and r.data.get("contact_id") in contact_ids:
            contact_of[str(r.data.get("contact_execution_id"))] = str(r.data["contact_id"])
        if r.type == names.CONTACT_COMPLETE and r.data.get("contact_id") in contact_ids:
            complete.setdefault(str(r.data["contact_id"]), r)
            ce = r.data.get("contact_execution_id")
            if ce:
                contact_of[str(ce)] = str(r.data["contact_id"])
    task_result: dict[str, str] = {}
    for r in recs:
        if r.type == names.TASK_COMPLETE:
            task_result.setdefault(str(r.data.get("task_id")), str(r.data.get("result")))
    out: list[Outcome] = []
    tasked: set[tuple[str, str]] = set()
    for r in recs:
        if r.type != names.TASK_EXECUTE:
            continue
        cid = contact_of.get(str(r.data.get("contact_execution_id")))
        if cid is None:
            continue
        grade = str(complete[cid].data.get("result")) if cid in complete else ""
        aid = str(r.data.get("activity_id"))
        tasked.add((cid, aid))
        result = task_result.get(str(r.data.get("task_id")), "")
        out.append((cid, aid, str(r.data.get("procedure_id")), result, grade))
    for cid in sorted(contact_ids):
        done = complete.get(cid)
        grade = str(done.data.get("result")) if done else ""
        out.append((cid, "", "", "", grade))
        if done is None:
            continue
        for a in done.data.get("activities") or []:
            if isinstance(a, dict) and (cid, str(a.get("activity_id"))) not in tasked:
                out.append(
                    (cid, str(a.get("activity_id")), str(a.get("procedure_id") or ""),
                     str(a.get("result")), grade)
                )  # fmt: skip
    return sorted(out)


def differences(a: list[Outcome], b: list[Outcome], name_a: str, name_b: str) -> list[str]:
    only_a = [x for x in a if x not in b]
    only_b = [x for x in b if x not in a]
    if len(a) != len(b) and not only_a and not only_b:
        return [f"{name_a} has {len(a)} tuples, {name_b} {len(b)} (a task ran more often)"]
    return [f"only in {name_a}: {x}" for x in only_a] + [f"only in {name_b}: {x}" for x in only_b]


# ---- footprint (design.md §10.1, TC-49) ----

MIB = 1024**2
GIB = 1024**3
EMULATOR_MEMORY_TARGET = 128 * MIB  # §10.1, per emulator (sim-clock included)
DEMO_MEMORY_TARGET = 3 * GIB  # §10.1, the whole demo
LAPTOP_MEMORY = 8 * GIB  # REQ-701: the only memory limit TC-49 fails on
LAPTOP_CORES = 4  # REQ-701: the only CPU limit TC-49 fails on
PEAK_FILE = "/sys/fs/cgroup/memory.peak"


def peak_memory(container_id: str) -> int | None:
    """The container's peak memory since it started (cgroup v2), or None."""
    try:
        out = compose.docker("exec", container_id, "cat", PEAK_FILE, timeout=30.0).stdout
    except compose.ComposeError:
        return None
    text = out.strip()
    return int(text) if text.isdigit() else None


def sampled_memory(container_ids: list[str], samples: int = 5) -> dict[str, tuple[int, float]]:
    """container name -> (highest memory, highest CPU %) over a few `docker stats` samples."""
    out: dict[str, tuple[int, float]] = {}
    for _ in range(samples):
        for row in compose.stats(container_ids):
            mem, cpu = out.get(row.name, (0, 0.0))
            out[row.name] = (max(mem, row.mem_bytes), max(cpu, row.cpu_percent))
    return out


# ---- clean runs (TC-51) ----

UP_TIMEOUT_S = 600.0
DOWN_TIMEOUT_S = 300.0
HEALTHY_WAIT_S = 300.0


def clean_up(env: dict[str, str] | None = None) -> float:
    """`make clean` then `make up`: the stack and its volumes removed, then started again and
    waited for until every application is ready. `env` is added to Compose's environment
    (TC-67: `PASSPLAN_SCENARIO`). Returns the real seconds it took."""
    t0 = time.monotonic()
    compose.run("down", "-v", timeout=DOWN_TIMEOUT_S, env=env)
    compose.run("up", "-d", timeout=UP_TIMEOUT_S, env=env)
    statuses = web.wait_until_ready(config.APPS, timeout=HEALTHY_WAIT_S)
    assert web.all_ready(statuses), f"not ready {HEALTHY_WAIT_S:.0f} s after up: {statuses}"
    return time.monotonic() - t0


# ---- speed changes (TC-62) ----

MIN_SPEED = 1.0


@dataclass
class SpeedPlan:
    """Speed changes at simulated moments, from a seed (test-cases.md §1: random values only
    in TC-62, from a recorded seed). `points` are (simulated time, speed), in order."""

    seed: int
    points: list[tuple[datetime, float]]

    @classmethod
    def make(
        cls,
        seed: int,
        start: datetime,
        end: datetime,
        moments: list[datetime],
        mean_gap_s: float = 20.0,
    ) -> SpeedPlan:
        """Changes at random moments between `start` and `end` (gaps of 3 to 2 x `mean_gap_s`
        simulated seconds) and, around each of `moments` (AOS, LOS, a pending cancel), one a
        few seconds before and one a few seconds after."""
        rng = random.Random(seed)

        def speed() -> float:
            return round(rng.uniform(MIN_SPEED, config.MAX_TEST_SPEED), 1)

        points: list[tuple[datetime, float]] = []
        t = start
        while True:
            t += timedelta(seconds=rng.uniform(3.0, 2 * mean_gap_s))
            if t >= end:
                break
            points.append((t, speed()))
        for m in moments:
            points.append((m - timedelta(seconds=rng.uniform(0.5, 6.0)), speed()))
            points.append((m + timedelta(seconds=rng.uniform(0.0, 3.0)), speed()))
        points.sort()
        return cls(seed, points)


class SpeedDriver:
    """Applies a `SpeedPlan` in a background thread: when simulated time passes a point, it
    sets that speed (`PUT /v1/clock`, without waiting for it to take effect)."""

    def __init__(self, plan: SpeedPlan) -> None:
        self.plan = plan
        self.applied: list[tuple[str, float]] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._error: BaseException | None = None

    def __enter__(self) -> SpeedDriver:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=10)
        if self._error is not None and exc[0] is None:
            raise AssertionError(f"changing the clock speed failed: {self._error!r}")

    def _run(self) -> None:
        todo = list(self.plan.points)
        try:
            while todo and not self._stop.is_set():
                now = simtime.now()
                while todo and todo[0][0] <= now:
                    _, speed = todo.pop(0)
                    resp = clock.put_clock(speed, False)
                    if not resp.is_success:
                        raise RuntimeError(f"PUT /v1/clock {speed}: HTTP {resp.status_code}")
                    self.applied.append((simtime.fmt(now), speed))
                self._stop.wait(0.02)
        except BaseException as exc:  # reported in __exit__
            self._error = exc


@dataclass
class Window:
    """Real-time window of a test whose log lines another test checks (TC-56 after TC-62)."""

    since: str = ""
    until: str = ""
    seeds: list[int] = field(default_factory=list)


TC62_WINDOW = Window()  # filled by TC-62, read by the TC-56 and TC-59 checks after it

ASSUMED = (
    "TC-47 empties passplan-executive's and passplan-ui's keys, not the emulators'",
    "TC-46's 1,000 events are counted over all the stack's topics",
    f"GET /v1/contacts/{{id}}'s tasks items carry {', '.join(TASK_FIELDS)}; the hold is "
    f"{op.HELD_FIELD!r}",
    f"peak memory is cgroup v2 {PEAK_FILE}, else the highest of a few docker stats samples",
)
