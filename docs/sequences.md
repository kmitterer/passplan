# passplan sequence diagrams

Drawn from the ten sequences (`occurrence def`) in `model/behavior.sysml`. The
model is the source of truth: change it first, then update the diagram here.

**How to read them**
- **Solid arrow:** an event on Kafka, with its full event type (BD-46).
- **Dashed arrow:** an operator request over HTTP, or an update shown in the UI.
- **Asterisk (\*):** the name is proposed in `docs/event-catalog.md` and not yet
  approved. Where passplan-executive reports status, the model has only a generic
  `ContactExecutionStatus`.
- **par / and:** the model sets no order between these branches.
- **loop** repeats, and **opt** happens only if its condition holds.
- **passplan-executive to itself:** `contact.start` and `contact.stop`. Where the contact
  executor runs is still open (O-3).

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
        PA->>PE: passplan-administrator.template.publish.v1 *
    and
        MP->>PA: mission-planning.dynamic-activity.add.v1 *
        PA->>PE: passplan-administrator.dynamic-list.update.v1
    end
    PE->>PE: passplan-executive.contact.start.v1
    Note over MP,CC: Phase 1: AOS activities
    loop Each template activity timed from AOS
        PE->>CC: passplan-executive.task.execute.v1
        CC->>PE: command-control.task-execution.begin.v1
        loop Each step
            CC->>PE: command-control.task-execution.advance.v1
        end
        CC->>PE: command-control.task-execution.finish.v1
        PE->>MP: passplan-executive.task.complete.v1 *
    end
    Note over MP,CC: Phase 2: dynamic activities
    loop While a dynamic activity fits the dynamic window
        PE->>CC: passplan-executive.task.execute.v1
        CC->>PE: command-control.task-execution.begin.v1
        loop Each step
            CC->>PE: command-control.task-execution.advance.v1
        end
        CC->>PE: command-control.task-execution.finish.v1
        PE->>MP: passplan-executive.task.complete.v1 *
        opt Task passed
            PE->>PA: passplan-executive.dynamic-activity.complete.v1 *
        end
    end
    Note over MP,CC: Phase 3: LOS activities
    loop Each template activity timed from LOS
        PE->>CC: passplan-executive.task.execute.v1
        CC->>PE: command-control.task-execution.begin.v1
        loop Each step
            CC->>PE: command-control.task-execution.advance.v1
        end
        CC->>PE: command-control.task-execution.finish.v1
        PE->>MP: passplan-executive.task.complete.v1 *
    end
    PE->>PE: passplan-executive.contact.stop.v1
    PE->>MP: passplan-executive.contact.complete.v1 * (pass)
```

On `dynamic-activity.complete`, passplan-administrator drops the activity from the list
(BD-51).

The model sends passplan-executive's other status messages to Mission Planning. Under
proposal E-5 they would be on a topic that Mission Planning doesn't need to read.

## 2. FailedTask

OS-06, BD-16. The contact will be graded fail, but the next activity still
starts.

```mermaid
sequenceDiagram
    participant MP as mission-planning
    participant PE as passplan-executive
    participant CC as command-control
    actor OP as Operator
    PE->>CC: passplan-executive.task.execute.v1
    CC->>PE: command-control.task-execution.begin.v1
    CC->>PE: command-control.task-execution.finish.v1 (fail)
    par
        PE-->>OP: UI: task failed
        PE->>CC: passplan-executive.task.execute.v1 (next activity)
    and
        PE->>MP: passplan-executive.task.complete.v1 * (fail)
    end
```

## 3. PromptRetry

OS-15, BD-20, BD-34. External automation can answer instead of the operator. If
the answer is cancel, passplan-executive sends `task.cancel` and moves on to the next task.

```mermaid
sequenceDiagram
    actor OP as Operator
    participant PE as passplan-executive
    participant CC as command-control
    CC->>PE: command-control.task-execution.begin.v1
    CC->>PE: command-control.task-execution.prompt.v1
    PE-->>OP: UI: prompt
    OP-->>PE: HTTP: prompt.respond (retry)
    PE->>CC: passplan-executive.task.cancel.v1
    par
        CC->>PE: command-control.task-execution.finish.v1 (cancelled)
    and
        PE->>CC: passplan-executive.task.execute.v1 (new execution)
        CC->>PE: command-control.task-execution.begin.v1 (new execution)
    end
```

## 4. OperatorHold

OS-16, BD-21.

```mermaid
sequenceDiagram
    actor OP as Operator
    participant PE as passplan-executive
    participant CC as command-control
    OP-->>PE: HTTP: contact.hold
    PE-->>OP: UI: contact held
    OP-->>PE: HTTP: activity.cancel *
    PE->>CC: passplan-executive.task.cancel.v1
    CC->>PE: command-control.task-execution.finish.v1 (cancelled)
    OP-->>PE: HTTP: activity.start *
    PE->>CC: passplan-executive.task.execute.v1
    CC->>PE: command-control.task-execution.begin.v1
    CC->>PE: command-control.task-execution.finish.v1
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
    PE->>CC: passplan-executive.task.execute.v1 (task A)
    CC->>PE: command-control.task-execution.begin.v1 (task A)
    Note over PE: Task B's earliest start passes
    CC->>PE: command-control.task-execution.finish.v1 (task A)
    PE->>CC: passplan-executive.task.execute.v1 (task B, late)
    CC->>PE: command-control.task-execution.begin.v1 (task B)
```

## 6. ForcedCancelAtLos

BD-18. The task completes as cancelled with the reason "bound reached".

```mermaid
sequenceDiagram
    actor OP as Operator
    participant PE as passplan-executive
    participant CC as command-control
    PE->>CC: passplan-executive.task.execute.v1
    CC->>PE: command-control.task-execution.begin.v1
    Note over PE: LOS, task still running
    PE->>CC: passplan-executive.task.cancel.v1
    par
        CC->>PE: command-control.task-execution.finish.v1 (cancelled)
    and
        PE-->>OP: UI: task cancelled
    end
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
        PE->>MP: passplan-executive.contact.reject.v1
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
        PE->>CC: passplan-executive.task.execute.v1 (archive-telemetry)
        CC->>PE: command-control.task-execution.finish.v1
        PE->>PE: passplan-executive.contact.stop.v1 (contact 1)
    and Contact 2, AOS phase
        PE->>PE: passplan-executive.contact.start.v1 (contact 2)
        PE->>CC: passplan-executive.task.execute.v1 (gep-check)
        CC->>PE: command-control.task-execution.finish.v1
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
    MP->>PA: mission-planning.dynamic-activity.add.v1 *
    PA->>PE: passplan-administrator.dynamic-list.update.v1 (added at the end)
    OP-->>PA: HTTP: dynamic-list.edit (reorder)
    PA->>PE: passplan-administrator.dynamic-list.update.v1 (reordered)
    OP-->>PE: HTTP: dynamic-list-mode.set (manual)
    OP-->>PE: HTTP: activity.start *
    PE->>CC: passplan-executive.task.execute.v1
    CC->>PE: command-control.task-execution.begin.v1
    CC->>PE: command-control.task-execution.finish.v1 (pass)
    PE->>PA: passplan-executive.dynamic-activity.complete.v1 *
    PA->>PE: passplan-administrator.dynamic-list.update.v1 (activity dropped)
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
    PE->>PE: passplan-executive.contact.stop.v1 (contact 1)
    PE->>MP: passplan-executive.contact.complete.v1 * (skipped)
    OL-->>PE: HTTP: passplan.resume
    PE->>CC: passplan-executive.task.execute.v1 (contact 2, late)
```
