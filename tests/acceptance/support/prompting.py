"""The prompt scenario of TC-26, TC-27 and TC-30 (design.md §4.9, BD-56, BD-57).

A spacecraft and template of the tests' own (support/executive.py): `ask` (spacecraft, the
`slowc` procedure: one step after 1 s; a cancel takes 5 s simulated to unwind) at AOS, and
`next` (ground, 5 s) at AOS + 5 s, which waits for `ask`. A command-control fault
(design.md §6.7 `prompt`, step 1) makes `ask`'s first execution prompt; a retry's execution
doesn't (the fault applies once).
"""

from __future__ import annotations

from dataclasses import dataclass

from support import executive as ex
from support import faults, kafka, names, rf, simtime
from support import operator as op

LENGTH_S = 300
PROMPT_WITHIN_REAL_S = 15.0  # after AOS (simulated) has been reached
DONE_WITHIN_REAL_S = 30.0


@dataclass
class Scenario:
    s: rf.StandIn
    t: ex.Template
    c: rf.Contact

    def prompt(self, seen: ex.Seen) -> kafka.Record:
        """Wait for `ask`'s prompt (published by passplan-executive) and return it."""
        lead = (self.c.aos - simtime.now()).total_seconds()
        notice = op.wait_prompt(
            seen, "ask", simtime.real_s(max(lead, 0), 10) + PROMPT_WITHIN_REAL_S
        )
        assert notice is not None, "ask: no passplan.task.prompt"
        return notice


def scenario(
    label: str,
    ex_procs: ex.ExecProcedures,
    ex_templates: list[str],
    standins: list[rf.StandIn],
    injector: faults.Injector,
    ask_sleep_s: float = 1,
) -> Scenario:
    t = ex.add_template(
        ex_templates,
        label,
        [
            ex.Act("ask", ex_procs["slowc"], "aos", 0, {"sleep_s": ask_sleep_s}),
            ex.Act("next", ex_procs["gnd"], "aos", 5, {"sleep_s": 5}),
        ],
    )
    s = rf.StandIn(label)
    standins.append(s)
    injector.prompt(s.scid, ex_procs["slowc"], 1, faults.PROMPT_TEXT)
    return Scenario(s, t, ex.soon(s, t, LENGTH_S))


def executions(seen: ex.Seen, ce_id: str, activity_id: str) -> list[kafka.Record]:
    return seen.execute_of(ce_id, activity_id)


def finish_of(seen: ex.Seen, execution_id: str) -> kafka.Record | None:
    found = seen.of(names.TASK_FINISH, execution_id=execution_id)
    return found[0] if found else None


def wait_complete(seen: ex.Seen, task_id: str) -> kafka.Record | None:
    found = seen.wait(names.TASK_COMPLETE, DONE_WITHIN_REAL_S, task_id=task_id)
    return found[0] if found else None


def after(rec: kafka.Record, ref: kafka.Record) -> bool:
    """`rec` was published at or after `ref`, by simulated time."""
    return ex.at(rec) >= ex.at(ref)


def executions_count(complete: kafka.Record) -> int | None:
    """`task.complete`'s `executions`: a count or a list of executions (the catalog doesn't
    say which) [assumed either]."""
    v = complete.data.get("executions")
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, list):
        return len(v)
    return None
