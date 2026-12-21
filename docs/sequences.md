# passplan sequence diagrams

Drawn from the nine sequences (`occurrence def`) in `model/behavior.sysml`. The
model is the source of truth: change it first, then update the diagram here.

**How to read them**
- **Solid arrow:** an event on Kafka, with its full event type (BD-46).
- **Dashed arrow:** an operator request over HTTP, or an update shown in the UI.
- **Asterisk (\*):** the name is proposed in `docs/event-catalog.md` and not yet
  approved. Where passplan reports status, the model has only a generic
  `ContactExecutionStatus`.
- **par / and:** the model sets no order between these branches.
- **passplan to itself:** `contact.start` and `contact.stop`. Where the contact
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
| 9 | [PauseAndResume](#9-pauseandresume) | The Ops Lead pauses a spacecraft, then resumes it |

## 1. NominalContact

OS-04. One template activity and one dynamic activity are shown; the others
repeat the same pattern.

```mermaid
sequenceDiagram
    participant PM as procedure-manager
    participant MP as mission-planning
    participant PP as passplan
    participant CC as command-control
    par
        MP->>PP: mission-planning.contact-schedule.update.v1
        PM->>PP: procedure-manager.template.publish.v1 *
    and
        MP->>PP: mission-planning.dynamic-list.update.v1
    end
    PP->>PP: passplan.contact.start.v1
    Note over PP,CC: Template activity
    PP->>CC: passplan.task.execute.v1
    CC->>PP: command-control.execution.begin.v1
    CC->>PP: command-control.execution.advance.v1
    CC->>PP: command-control.execution.finish.v1 (pass)
    PP->>MP: passplan.task.complete.v1 *
    Note over PP,CC: Dynamic activity
    PP->>CC: passplan.task.execute.v1
    CC->>PP: command-control.execution.begin.v1
    CC->>PP: command-control.execution.finish.v1 (pass)
    PP->>MP: passplan.dynamic-activity.complete.v1 *
    PP->>PP: passplan.contact.stop.v1
    PP->>MP: passplan.contact.complete.v1 * (pass)
```

The model sends all three status messages to Mission Planning. Under proposal
E-5, only `dynamic-activity.complete` would go there; the other two would be on
a topic that Mission Planning doesn't need to read.

## 2. FailedTask

OS-06, BD-16. The contact will be graded fail, but the next activity still
starts.

```mermaid
sequenceDiagram
    participant MP as mission-planning
    participant PP as passplan
    participant CC as command-control
    actor OP as Operator
    PP->>CC: passplan.task.execute.v1
    CC->>PP: command-control.execution.begin.v1
    CC->>PP: command-control.execution.finish.v1 (fail)
    par
        PP-->>OP: UI: task failed
        PP->>CC: passplan.task.execute.v1 (next activity)
    and
        PP->>MP: passplan.task.complete.v1 * (fail)
    end
```

## 3. PromptRetry

OS-15, BD-20, BD-34. External automation can answer instead of the operator. If
the answer is cancel, passplan sends `task.cancel` and moves on to the next task.

```mermaid
sequenceDiagram
    actor OP as Operator
    participant PP as passplan
    participant CC as command-control
    CC->>PP: command-control.execution.begin.v1
    CC->>PP: command-control.execution.prompt.v1
    PP-->>OP: UI: prompt
    OP-->>PP: HTTP: prompt.respond (retry)
    PP->>CC: passplan.task.cancel.v1
    par
        CC->>PP: command-control.execution.finish.v1 (cancelled)
    and
        PP->>CC: passplan.task.execute.v1 (new execution)
        CC->>PP: command-control.execution.begin.v1 (new execution)
    end
```

## 4. OperatorHold

OS-16, BD-21.

```mermaid
sequenceDiagram
    actor OP as Operator
    participant PP as passplan
    participant CC as command-control
    OP-->>PP: HTTP: contact.hold
    PP-->>OP: UI: contact held
    OP-->>PP: HTTP: activity.cancel *
    PP->>CC: passplan.task.cancel.v1
    CC->>PP: command-control.execution.finish.v1 (cancelled)
    OP-->>PP: HTTP: activity.start *
    PP->>CC: passplan.task.execute.v1
    CC->>PP: command-control.execution.begin.v1
    CC->>PP: command-control.execution.finish.v1
    OP-->>PP: HTTP: contact.resume
    PP-->>OP: UI: contact automated
```

## 5. LateStart

BD-17. Task B's earliest start passes while task A runs. B still fits before its
bound, so it starts late. If it didn't fit, it would complete as cancelled ("no
longer fits") with no `task.execute`.

```mermaid
sequenceDiagram
    participant PP as passplan
    participant CC as command-control
    PP->>CC: passplan.task.execute.v1 (task A)
    CC->>PP: command-control.execution.begin.v1 (task A)
    Note over PP: Task B's earliest start passes
    CC->>PP: command-control.execution.finish.v1 (task A)
    PP->>CC: passplan.task.execute.v1 (task B, late)
    CC->>PP: command-control.execution.begin.v1 (task B)
```

## 6. ForcedCancelAtLos

BD-18. The task completes as cancelled with the reason "bound reached".

```mermaid
sequenceDiagram
    actor OP as Operator
    participant PP as passplan
    participant CC as command-control
    PP->>CC: passplan.task.execute.v1
    CC->>PP: command-control.execution.begin.v1
    Note over PP: LOS, task still running
    PP->>CC: passplan.task.cancel.v1
    par
        CC->>PP: command-control.execution.finish.v1 (cancelled)
    and
        PP-->>OP: UI: task cancelled
    end
```

## 7. OverlapRejection

BD-09. passplan builds the first contact and rejects the second.

```mermaid
sequenceDiagram
    participant MP as mission-planning
    participant PP as passplan
    actor OP as Operator
    MP->>PP: mission-planning.contact-schedule.update.v1
    par
        PP->>MP: passplan.contact.reject.v1
    and
        PP-->>OP: UI: contact rejected
    end
```

## 8. OverlappingContactWindows

BD-15. The two contacts don't overlap, but their contact windows do. Contact 1's
teardown and contact 2's setup may run at the same time.

```mermaid
sequenceDiagram
    participant PP as passplan
    participant CC as command-control
    par Contact 1 teardown
        PP->>CC: passplan.task.execute.v1 (archive-telemetry)
        CC->>PP: command-control.execution.finish.v1
        PP->>PP: passplan.contact.stop.v1 (contact 1)
    and Contact 2 setup
        PP->>PP: passplan.contact.start.v1 (contact 2)
        PP->>CC: passplan.task.execute.v1 (gep-check)
        CC->>PP: command-control.execution.finish.v1
    end
```

## 9. PauseAndResume

OS-09, BD-28, BD-42, BD-44. Both contacts belong to the paused spacecraft.
Contact 1's window ends during the pause with no task run, so it is skipped.
Contact 2 is in progress at resume and follows the late-start rule.

```mermaid
sequenceDiagram
    actor OL as Ops Lead
    participant PP as passplan
    participant CC as command-control
    participant MP as mission-planning
    OL-->>PP: HTTP: passplan.pause (selected spacecraft)
    PP->>PP: passplan.contact.stop.v1 (contact 1)
    PP->>MP: passplan.contact.complete.v1 * (skipped)
    OL-->>PP: HTTP: passplan.resume
    PP->>CC: passplan.task.execute.v1 (contact 2, late)
```
