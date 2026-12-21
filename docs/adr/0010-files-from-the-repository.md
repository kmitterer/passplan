# ADR 0010: Files are mounted from the repository; dynamic lists go in PostgreSQL

- Status: Accepted
- Date: 2026-12-21
- Closes: O-4, O-5

## Context

Procedures, contact templates, scenarios and load files need a home. The owner asked for the
simplest option. Dynamic lists are different: operators and Mission Planning change them while
the demo runs, and an edit must survive a restart.

## Decision

- **Procedures, templates and scenarios** are files in the repository under `content/`,
  mounted read-only into the containers that own them. passplan-administrator mounts the
  procedures and templates. Other applications still get them from its API, so it stays the
  only owner (BD-50). v1 has no editor for them.
- **Changes** are found by checking the folder every 2 s (real). File change notifications
  aren't reliable through Docker Desktop mounts on Windows.
- **Load files** are written while the demo runs, so they go in `data/loads/`, a local folder
  that git ignores. It is mounted at the same path in mission-planning (read-write) and
  command-control (read-only), so the absolute path in the `spc-load` argument works in both.
- **Dynamic lists** go in passplan-administrator's own database, on the PostgreSQL server that
  already runs for passplan-executive. Each application has its own user and can't reach the
  other's database.
- **An edit is one change (add, remove or move), never a whole new list.** Changes to one
  spacecraft's list are applied one at a time to the list as it is at that moment. An
  operator's edit therefore can't wipe out an activity Mission Planning has just added.

## Alternatives considered

- **Object store in Docker**: closer to production, but one more container and more memory.
- **Dynamic lists in files**: no database needed, but safe writes, ordering and publishing
  the matching event would all have to be written by hand.

## Consequences

- No new container.
- A production system would probably keep load files in S3. Only the two applications that
  read and write them would change.
