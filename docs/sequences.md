# passplan sequence diagrams

Drawn from the eleven sequences (`occurrence def`) in `model/behavior.sysml`. The
model is the source of truth: change it first, then update the diagram here.

**How to read them**
- **Solid arrow:** an event on Kafka, with its full event type (BD-46). Events from
  either passplan application start with `passplan` (BD-70); the arrow shows which
  one issues it.
- **Dashed arrow:** an operator request over HTTP, or an update shown in the UI.
- **Asterisk (\*):** the name is proposed in `docs/event-catalog.md` and not yet
  approved. Where passplan-executive reports status, the model has only a generic
  `ContactExecutionStatus`.
- **par / and:** the model sets no order between these branches.
- **loop** repeats, and **opt** happens only if its condition holds.
- **Two arrows with the same event** in a par block: one event with two consumers.
- **passplan-executive to itself:** `contact.start` and `contact.stop` (where the contact
  executor runs is still open, O-3), and `task.complete`, which moves the activity on
  and is also the task record for the archive and observers.

| # | Sequence | Shows |
|---|---|---|
| 1 | [NominalContact](#1-nominalcontact) | A contact runs without operator action |
| 2 | [FailedTask](#2-failedtask) | A task fails and the contact carries on |
| 3 | [PromptRetry](#3-promptretry) | A procedure asks for direction; the operator answers retry |
| 4 | [OperatorHold](#4-operatorhold) | The operator takes over a contact, then hands it back |
| 5 | [LateStart](#5-latestart) | A task starts late because the one before it overran |
| 6 | [ForcedCancelAtLos](#6-forcedcancelatlos) | A task still running at LOS is cancelled |
| 7 | [OverlapRejection](#7-overlaprejection) | The second of two overlapping contacts is rejected |
| 8 | [OverlappingContactWindows](#8-overlappingcontactwindows) | Teardown of one contact overlaps setup of the next |
| 9 | [ManualDynamicList](#9-manualdynamiclist) | Mission Planning adds an activity; the operator reorders the list and starts an activity from it |
| 10 | [PauseAndResume](#10-pauseandresume) | The Ops Lead pauses a spacecraft, then resumes it |
| 11 | [RemoveActivity](#11-removeactivity) | The operator removes an activity Mission Planning added |

## 1. NominalContact

OS-04, BD-48. A contact runs in three phases, in order. Each phase loops over
its own activities, one at a time, with the same exchange for each:

| Phase | Loops over | Order | Nominal example |
|---|---|---|---|
| 1. AOS | Template activities timed from AOS | Template order | gep-check, tx-on, no-operation, health-check |
| 2. Dynamic | Dynamic activities that fit the dynamic window | List order (BD-53) | spc-load, when one is listed |
| 3. LOS | Template activities timed from LOS | Template order | tx-off, archive-telemetry |

```mermaid
sequenceDiagram
    participant MP as mission-planning
    participant PA as passplan-administrator
    participant PE as passplan-executive
    participant CC as command-control
    par
        MP->>PE: mission-planning.contact-schedule.update.v1
        PA->>PE: passplan.template.update.v1
    and
        MP->>PA: mission-planning.activity.add.v1
        PA->>PE: passplan.dynamic-list.update.v1
    end
    PE->>PE: passplan.contact.start.v1
    Note over MP,CC: Phase 1: AOS activities
    loop Each template activity timed from AOS
        PE->>CC: passplan.task.execute.v1
        CC->>PE: command-control.task.begin.v1
        loop Each step
            CC->>PE: command-control.task.advance.v1
        end
        CC->>PE: command-control.task.finish.v1
        PE->>PE: passplan.task.complete.v1
    end
    Note over MP,CC: Phase 2: dynamic activities
    loop While a dynamic activity fits the dynamic window
        PE->>CC: passplan.task.execute.v1
        CC->>PE: command-control.task.begin.v1
        loop Each step
            CC->>PE: command-control.task.advance.v1
        end
        CC->>PE: command-control.task.finish.v1
        PE->>PE: passplan.task.complete.v1
        opt Task passed
            par
                PE->>PA: passplan.activity.complete.v1
            and
                PE->>MP: passplan.activity.complete.v1
            end
        end
    end
    Note over MP,CC: Phase 3: LOS activities
    loop Each template activity timed from LOS
        PE->>CC: passplan.task.execute.v1
        CC->>PE: command-control.task.begin.v1
        loop Each step
            CC->>PE: command-control.task.advance.v1
        end
        CC->>PE: command-control.task.finish.v1
        PE->>PE: passplan.task.complete.v1
    end
    PE->>PE: passplan.contact.stop.v1
    PE->>MP: passplan.contact.complete.v1 (pass)
```

Only passplan-executive knows which task ran which activity, so it reports a completed
dynamic activity itself, by activity ID (BD-72). passplan-administrator drops the
activity from the list, and Mission Planning learns that it is done, for example
that an SPC load is on board. If the task doesn't pass, nothing is sent and the
activity stays on the list.

`contact.complete` gives Mission Planning the grade and the result of every
template activity, with the contact ID Mission Planning assigned (BD-71).

## 2. FailedTask

OS-06, BD-16. The contact will be graded fail, but the next activity still
starts. Mission Planning sees the failure in `contact.complete` at the end of the
contact (BD-71).

```mermaid
sequenceDiagram
    participant PE as passplan-executive
    participant CC as command-control
    actor OP as Operator
    PE->>CC: passplan.task.execute.v1
    CC->>PE: command-control.task.begin.v1
    CC->>PE: command-control.task.finish.v1 (fail)
    par
        PE-->>OP: UI: task failed
        PE->>CC: passplan.task.execute.v1 (next activity)
    and
        PE->>PE: passplan.task.complete.v1 (fail)
    end
```

## 3. PromptRetry

OS-15, BD-20, BD-34, BD-56, BD-69. The prompt goes to the operator and to external
automation, and either can answer. The new execution starts only after command-control reports that the
old one finished. If the answer is cancel, passplan-executive sends `task.cancel`
and moves on to the next task once the execution has finished (BD-57).

```mermaid
sequenceDiagram
    actor OP as Operator
    participant PE as passplan-executive
    participant CC as command-control
    participant EA as external automation
    CC->>PE: command-control.task.begin.v1
    CC->>PE: command-control.task.prompt.v1
    par
        PE-->>OP: UI: prompt
    and
        PE->>EA: passplan.task.prompt.v1
    end
    Note over OP,EA: Either can answer over HTTP. Here the operator does.
    OP-->>PE: HTTP: prompt.respond (retry)
    PE->>CC: passplan.task.cancel.v1
    CC->>PE: command-control.task.finish.v1 (cancelled)
    PE->>CC: passplan.task.execute.v1 (new execution)
    CC->>PE: command-control.task.begin.v1 (new execution)
```

## 4. OperatorHold

OS-16, BD-21, BD-57. The operator's next activity can start only after the
cancelled task's execution has finished.

```mermaid
sequenceDiagram
    actor OP as Operator
    participant PE as passplan-executive
    participant CC as command-control
    OP-->>PE: HTTP: contact.hold
    PE-->>OP: UI: contact held
    OP-->>PE: HTTP: activity.cancel *
    PE->>CC: passplan.task.cancel.v1
    CC->>PE: command-control.task.finish.v1 (cancelled)
    OP-->>PE: HTTP: activity.start *
    PE->>CC: passplan.task.execute.v1
    CC->>PE: command-control.task.begin.v1
    CC->>PE: command-control.task.finish.v1
    OP-->>PE: HTTP: contact.resume
    PE-->>OP: UI: contact automated
```

## 5. LateStart

BD-17. Task B's earliest start passes while task A runs. B still fits before its
bound, so it starts late. If it didn't fit, it would complete as cancelled ("no
longer fits") with no `task.execute`.

```mermaid
sequenceDiagram
    participant PE as passplan-executive
    participant CC as command-control
    PE->>CC: passplan.task.execute.v1 (task A)
    CC->>PE: command-control.task.begin.v1 (task A)
    Note over PE: Task B's earliest start passes
    CC->>PE: command-control.task.finish.v1 (task A)
    PE->>CC: passplan.task.execute.v1 (task B, late)
    CC->>PE: command-control.task.begin.v1 (task B)
```

## 6. ForcedCancelAtLos

BD-18, BD-57, BD-60. Once command-control reports that the execution finished, the task
completes as cancelled with the reason "bound reached". If the execution passed
before the cancel took effect, the task completes as pass instead.

```mermaid
sequenceDiagram
    actor OP as Operator
    participant PE as passplan-executive
    participant CC as command-control
    PE->>CC: passplan.task.execute.v1
    CC->>PE: command-control.task.begin.v1
    Note over PE: LOS, task still running
    PE->>CC: passplan.task.cancel.v1
    CC->>PE: command-control.task.finish.v1 (cancelled)
    PE-->>OP: UI: task cancelled
```

## 7. OverlapRejection

BD-09. passplan-executive builds the first contact and rejects the second.

```mermaid
sequenceDiagram
    participant MP as mission-planning
    participant PE as passplan-executive
    actor OP as Operator
    MP->>PE: mission-planning.contact-schedule.update.v1
    par
        PE->>MP: passplan.contact.reject.v1
    and
        PE-->>OP: UI: contact rejected
    end
```

## 8. OverlappingContactWindows

BD-15. The two contacts don't overlap, but their contact windows do. Contact 1's
teardown and contact 2's setup may run at the same time.

```mermaid
sequenceDiagram
    participant PE as passplan-executive
    participant CC as command-control
    par Contact 1, LOS phase
        PE->>CC: passplan.task.execute.v1 (archive-telemetry)
        CC->>PE: command-control.task.finish.v1
        PE->>PE: passplan.contact.stop.v1 (contact 1)
    and Contact 2, AOS phase
        PE->>PE: passplan.contact.start.v1 (contact 2)
        PE->>CC: passplan.task.execute.v1 (gep-check)
        CC->>PE: command-control.task.finish.v1
    end
```

## 9. ManualDynamicList

OS-02, OS-05, BD-51 to BD-53. The list is managed in passplan-administrator and its
activities are started in passplan-executive. Mission Planning's activity goes at the end
of the list, and the operator then orders it. The edit comes before manual mode
here to show that it doesn't depend on the mode; the model sets no order between
them.

```mermaid
sequenceDiagram
    actor OP as Operator
    participant MP as mission-planning
    participant PA as passplan-administrator
    participant PE as passplan-executive
    participant CC as command-control
    MP->>PA: mission-planning.activity.add.v1
    PA->>PE: passplan.dynamic-list.update.v1 (added at the end)
    OP-->>PA: HTTP: dynamic-list.edit (reorder)
    PA->>PE: passplan.dynamic-list.update.v1 (reordered)
    OP-->>PE: HTTP: dynamic-list-mode.set (manual)
    OP-->>PE: HTTP: activity.start *
    PE->>CC: passplan.task.execute.v1
    CC->>PE: command-control.task.begin.v1
    CC->>PE: command-control.task.finish.v1 (pass)
    PE->>PE: passplan.task.complete.v1 (pass)
    par
        PE->>PA: passplan.activity.complete.v1
    and
        PE->>MP: passplan.activity.complete.v1
    end
    PA->>PE: passplan.dynamic-list.update.v1 (activity dropped)
```

## 10. PauseAndResume

OS-09, BD-28, BD-42, BD-44. Both contacts belong to the paused spacecraft.
Contact 1's window ends during the pause with no task run, so it is skipped.
Contact 2 is in progress at resume and follows the late-start rule.

```mermaid
sequenceDiagram
    actor OL as Ops Lead
    participant PE as passplan-executive
    participant CC as command-control
    participant MP as mission-planning
    OL-->>PE: HTTP: passplan.pause (selected spacecraft)
    PE->>PE: passplan.contact.stop.v1 (contact 1)
    PE->>MP: passplan.contact.complete.v1 (skipped)
    OL-->>PE: HTTP: passplan.resume
    PE->>CC: passplan.task.execute.v1 (contact 2, late)
```

## 11. RemoveActivity

OS-02, BD-73. The operator removes an activity before it runs.
passplan-administrator, which owns the list, tells Mission Planning, and Mission
Planning logs it. If the activity's task is already running, it carries on, and a
pass is still reported with `activity.complete`.

```mermaid
sequenceDiagram
    actor OP as Operator
    participant MP as mission-planning
    participant PA as passplan-administrator
    participant PE as passplan-executive
    MP->>PA: mission-planning.activity.add.v1
    PA->>PE: passplan.dynamic-list.update.v1 (added at the end)
    OP-->>PA: HTTP: dynamic-list.edit (remove)
    par
        PA->>MP: passplan.activity.remove.v1
    and
        PA->>PE: passplan.dynamic-list.update.v1 (activity removed)
    end
```
