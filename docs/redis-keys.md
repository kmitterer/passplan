# Redis key catalog

- Status: approved
- Decision: [ADR 0008](adr/0008-redis-for-restart-state.md)

## 1. Naming

Pattern: `<service>:<entity>:<id>[:<attribute>]`, from general to specific.

- **`<service>` is the application that owns the key**: `passplan-executive`, `passplan-ui`
  and so on, not `passplan`. Three applications are part of passplan, and each may reach
  only its own prefix (`~passplan-executive:*`).
- Lowercase, singular nouns, `-` inside a name and `:` between parts. IDs keep their case.
  Index sets are the exception and are plural: `contacts:active`.
- **IDs come from events and requests, so they are checked before use:** letters, digits,
  `-`, `_` and `.`, at most 64 characters. Anything else is rejected.
- **The `inspector` user** (for tests and operators; off unless `REDIS_PASSWORD_INSPECTOR`
  is set) may only list keys and read their type and TTL (`SCAN`, `TYPE`, `PTTL`, `TTL`,
  `EXISTS`, `DBSIZE`), never a value. The applications never use it.
- No personal data or secrets in keys. No environment name: each environment has its own
  Redis.
- **Keys are built only in one module,** `libs/service-kit/src/service_kit/redis_keys.py`.
  A pattern goes in this catalog before it goes in that module.

## 2. Rules

- **Never `KEYS`,** and no `SCAN` in application code. Lookups go through an index, such as
  `passplan-executive:contacts:active`.
- **Cached values carry a format version** (`cache:v1:`). A new format gets a new version,
  and old entries expire.
- **TTLs are in real time.** At 30x, a 5-minute TTL is 2.5 simulated hours. Caches get up to
  10% random extra time so that they don't all expire at once.
- **An index and what it points to change in the same `MULTI`/`EXEC`.**
- **Each application holds at most 20 connections** (`service_kit.redis_store`), from a
  blocking pool: when all are in use, a command waits up to 5 s for one to come free, then
  fails with a `RedisError` (issue #40). redis-py's default is 100 per client, opened on
  demand.
- **Redis Cluster isn't used in v1.** It would need hash tags on keys written together,
  such as `passplan-ui:{42}:...` by SCID. The key module is the only place to change.

`{id}` below is a placeholder, not a hash tag. "None" means the owner deletes the key.

## 3. passplan-executive

A cache in front of PostgreSQL, except where the last column says otherwise.

| Pattern | Type | TTL | Written by | If lost |
|---|---|---|---|---|
| `passplan-executive:contact:{contact_id}` | hash: one contact execution | 1 h once complete, rejected or cancelled | outbox relay | Reload from PostgreSQL |
| `passplan-executive:contact:{contact_id}:tasks` | sorted set: task IDs by start time | 1 h once complete, rejected or cancelled | outbox relay | Reload from PostgreSQL |
| `passplan-executive:task:{task_id}` | hash: state, step progress, result | 1 h once its contact is complete, rejected or cancelled | outbox relay | Reload from PostgreSQL |
| `passplan-executive:contacts:active` | set: contact IDs | None | outbox relay | Reload from PostgreSQL |
| `passplan-executive:spacecraft:{scid}:dynamic-list` | sorted set: activity IDs in priority order | None | outbox relay | Reload from PostgreSQL |
| `passplan-executive:spacecraft:{scid}:state` | hash: latest telemetry values and their times | None | spacecraft-state consumer | Read the compacted topic |
| `passplan-executive:cache:v1:forecast:{scid}` | string (JSON): the spacecraft's forecast | 5 min + jitter | forecaster | Recompute |
| `passplan-executive:offset:{topic}:{partition}` | string: last event applied to a key above that has no PostgreSQL copy | None | spacecraft-state consumer | Read the compacted topic |
| `passplan-executive:lock:contact:{contact_id}` | string | 30 s | contact worker | Another worker may acquire it |

The lock is **reserved**. It is needed only if contacts run in separate workers (O-3).

## 4. passplan-ui

Its only store. Everything here can be rebuilt. Hash fields hold one JSON value each, as
passplan-executive's API returns them. Contact and task events make passplan-ui read the
contact again from passplan-executive's API (the executive publishes after it commits, so
the API is never behind the event); command-control's `task.begin` and `task.advance` update
step k of N directly (increment 5).

At start-up passplan-ui fixes the event consumer's position (saved offsets, else the end of
each partition), then loads the spacecraft, upcoming and active contacts from
passplan-executive's API; events wait until that load is done, and `/readyz` reports not
ready until then. The dynamic-list consumer starts at the saved offsets, else the beginning
of the compacted topic.

| Pattern | Type | TTL | Written by | If lost |
|---|---|---|---|---|
| `passplan-ui:contact:{contact_id}` | hash: schedule details and status, ground AOS and LOS, `held`, its activities (with approvals) and refusals, for the operator controls | 1 h once complete or cancelled; a rejected one 1 h after it leaves the upcoming list | contact and task consumers | passplan-executive's API |
| `passplan-ui:contact:{contact_id}:tasks` | sorted set: task IDs in start order | 1 h once complete, rejected or cancelled | contact and task consumers | passplan-executive's API |
| `passplan-ui:task:{task_id}` | hash: state, step k of N, result, stall, open prompt, `contact_id` | 1 h once its contact is complete, rejected or cancelled | contact and task consumers | passplan-executive's API |
| `passplan-ui:contacts:active` | set: contact IDs | None | contact consumer | passplan-executive's API |
| `passplan-ui:spacecraft:{scid}:contacts` | sorted set: upcoming (scheduled and rejected) contact IDs by AOS | None | schedule and forecast consumers (they read passplan-executive's API) | passplan-executive's API |
| `passplan-ui:spacecraft:{scid}:dynamic-list` | string (JSON): the list; never replaced by an older `list_version` (an edit's answer may arrive before the topic's update) | None | list consumer | Read the compacted topic |
| `passplan-ui:spacecraft:{scid}:status` | hash: PassplanMode, DynamicListMode, active `schedule_version` | None | schedule and forecast consumers (they read passplan-executive's API) | passplan-executive's API |
| `passplan-ui:scids` | set: SCIDs seen | None | every consumer | passplan-executive's API |
| `passplan-ui:prompt:{prompt_id}` | hash: an open prompt | None | task consumer | passplan-executive's API |
| `passplan-ui:prompts:open` | set: prompt IDs | None | task consumer | passplan-executive's API |
| `passplan-ui:alerts:recent` | list: the last 200 alerts | None | alert consumer | Lost: without saved offsets the consumer starts from now |
| `passplan-ui:cache:v1:forecast:{scid}` | string (JSON) | 5 min + jitter | written when a contact is opened; the forecast consumer replaces one that is cached | passplan-executive's API |
| `passplan-ui:offset:{topic}:{partition}` | string: last event applied | None | every consumer | Rebuild as above, then continue from now |

## 5. passplan-administrator

None in v1. Dynamic lists must not be lost, so they go in a database, and a restart reads
them from there (ADR 0010).

## 6. Emulators

They have no database, so Redis is their only store. If it is lost, the scenario has to be
restarted, except where stated.

| Pattern | Type | TTL | Written by | If lost |
|---|---|---|---|---|
| `command-control:execution:{execution_id}` | hash: task, SCID, procedure, arguments, step k of N, state, result, prompt, log; one JSON value per field | None while it runs; 24 h once finished (design.md §6.3) | procedure runner | Execution can't be reported; the watchdog flags it; a repeated `task.execute` with its ID would run again |
| `command-control:executions:active` | set: execution IDs whose `task.finish` isn't published yet | None | procedure runner | As above |
| `command-control:spacecraft:{scid}:state` | hash: `sampled_at` and `values` (JSON) of the latest frame | None | telemetry decoder | Rebuilt from the next telemetry |
| `mission-planning:spacecraft:{scid}:schedule` | string (JSON): latest schedule, its version and the daily-cycle step that published it | None | scheduler | Rebuilt from the visibility files; the cycle starts again |
| `mission-planning:spacecraft:{scid}:activities` | set: activity IDs it issued (BD-83) | None | scheduler | Restart the scenario |
| `mission-planning:spacecraft:{scid}:outcomes` | hash: activity ID → what became of it (`completed` or `removed`, JSON with time and IDs) | None | activity consumer | Lost; later outcomes are still recorded |
| `spacecraft:vehicle:{scid}` | hash: telemetry values and the time they hold for, effects under way, acknowledgements not yet sent, frame sequence, next frame time; one JSON value per field | None | vehicle model | Restart the scenario |
| `ground:schedules` | hash: SCID → latest contact schedule (JSON) | None | schedule consumer | Read the compacted topic again |
| `ground:contact:{contact_id}` | hash: SCID, antenna, AOS, LOS and when the signal was acquired and lost | 1 h once lost | link model | A signal may be published again |
| `ground:contacts:acquired` | set: contact IDs acquired and not yet lost | None | link model | A lose signal may be missed after a restart |
| `sim-clock:clock:anchor` | hash: epoch, wall-clock anchor, speed, paused | None | clock | Read again at start from the compacted clock topic (its latest anchor), so time continues |
| `sim-clock:faults:posted` | set: indices of the scenario runner's entries posted (a 2xx from the target) | None | scenario runner | Entries already due are posted again at the next start |
| `sim-clock:faults:posted-at` | hash: entry index → when it was posted (simulated, RFC 3339) | None | scenario runner, with the set above in one `MULTI`/`EXEC` | `posted_at` left out of `GET /v1/scenario/faults` |
| `sim-clock:faults:rejected` | set: indices of entries the target refused with a 4xx (not retried) | None | scenario runner | Posted (and refused) again at the next start |
| `sim-clock:faults:added` | list: entries added with `POST /v1/scenario/faults`, JSON `{at, target, fault}`, in order | None | sim-clock API | Lost: only the scenario file's entries remain |
| `{service}:offset:{topic}:{partition}` | string: last event applied | None | every consumer | Read compacted topics again; continue others from now |

A Python procedure can't resume halfway through. When command-control restarts, it
publishes `task.finish` with result fail and message "interrupted by restart" (design.md
§6.3) for every execution in `executions:active` that isn't complete. That also confirms any
cancel passplan-executive is waiting for. An execution's final state is saved before its
`task.finish` is published, and its ID leaves `executions:active` only after that, so a
complete one still in the set had its finish saved but perhaps not published: the restart
publishes it as recorded (at least once).

The scenario runner numbers its entries: the scenario file's from 0, then the added ones in
the order they were added (design.md §6.8). It reads the four `faults` keys only at start and
keeps them in memory while it runs.

Each emulator saves the offset of every partition it consumes (`{service}:offset:...`) in the
same `MULTI`/`EXEC` as the state the event changed (ground's gates save it after forwarding), and starts after it: command-control for
`passplan.task.v1` and `ground.downlink.v1`, spacecraft for `ground.space-uplink.v1`, ground
for `mission-planning.contact-schedule.v1`, `command-control.uplink.v1` and
`spacecraft.space-downlink.v1`. A partition without a saved offset starts at the end, except
ground's schedule topic, which is compacted and read from its start.
