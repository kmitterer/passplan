# passplan sequence diagrams

Drawn from the nineteen sequences (`occurrence def`) in `model/behavior.sysml`. The
model is the source of truth: change it first, then update the diagram here.
NominalContact is one sequence drawn in three views, so a change to it updates all three.

**How to read them**
- **Solid arrow:** an event on Kafka, with its full event type (BD-46). Events from
  either passplan application start with `passplan` (BD-70); the arrow shows which
  one issues it.
- **Dashed arrow:** anything that isn't on Kafka. The operator acts on the screen, and
  passplan-ui sends the request over HTTP to the application that handles it.
- **Solid arrow into passplan-ui:** an event the UI consumes, and so everything the
  operator sees happen (BD-74). "Shows" marks only what needs the operator's
  attention. Every event the UI consumes is listed in `docs/event-catalog.md` §2.7.
- **par / and:** the model sets no order between these branches.
- **loop** repeats, **opt** happens only if its condition holds, and **alt / else** is one
  or the other.
- **The same event on two arrows in a row:** one event with two consumers. Neither
  waits for the other.
- **passplan-executive to itself:** `contact.start` and `contact.stop`, because the
  contact executor that consumes them runs inside passplan-executive (BD-98).
- **Record of operator actions:** `passplan-executive` also publishes a
  `passplan.operator-action.record.v1` for every operator action it accepts (REQ-063).
  It is drawn only where no other event reports the change.
- **Not drawn:** steps that don't matter to a diagram's subject, such as step progress outside
  NominalContact.

| # | Sequence | Shows |
|---|---|---|
| 1 | [NominalContact](#1-nominalcontact) | A contact runs without operator action. Drawn in three views: automation, operator and combined |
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

The numbers follow this document's reading order. In `behavior.sysml`, RemoveActivity is
defined before PauseAndResume; the order there has no meaning.
| 12 | [UpdateSchedule](#12-updateschedule) | Mission Planning publishes a new schedule, which can add, change or cancel contacts |
| 13 | [UpdateTemplate](#13-updatetemplate) | A contact template changes |
| 14 | [AddActivity](#14-addactivity) | Mission Planning or the operator adds an activity to a dynamic list |
| 15 | [StalledTask](#15-stalledtask) | A task goes quiet, the operator is warned, and the task recovers |
| 16 | [ApproveHazardousActivity](#16-approvehazardousactivity) | The Ops Lead approves a hazardous activity for one contact; a missed deadline keeps another from starting |
| 17 | [SpcLoadAtRisk](#17-spcloadatrisk) | The daily load fails in the last contact before its day; an alert and a contact request follow, and the load is uploaded in the new contact |
| 18 | [MissedOrShortContact](#18-missedorshortcontact) | The link drops before LOS; passplan keeps to the schedule and grades the contact fail |
| 19 | [RestartReconciliation](#19-restartreconciliation) | passplan-executive restarts and asks command-control what became of an open execution |

## 1. NominalContact

OS-04, BD-48. A contact runs in three phases, in order. Each phase loops over
its own activities, one at a time, with the same exchange for each:

| Phase | Loops over | Order | Nominal example |
|---|---|---|---|
| 1. AOS | Template activities timed from AOS | Template order | gep-check, tx-on, no-operation, health-check |
| 2. Dynamic | Dynamic activities that fit the dynamic window | List order (BD-53) | spc-load, when one is listed |
| 3. LOS | Template activities timed from LOS | Template order | tx-off, archive-telemetry |

The contact is already scheduled, with its template and dynamic list in place. How
they got there is in [UpdateSchedule](#12-updateschedule),
[UpdateTemplate](#13-updatetemplate) and [AddActivity](#14-addactivity) (BD-81).

The same sequence is drawn in three views:

| View | Shows |
|---|---|
| [Automation](#automation-view) | How the applications run the contact. Leaves out passplan-ui and the operator |
| [Operator](#operator-view) | What the operator sees and does through passplan-ui, and nothing else |
| [Combined](#combined-view) | Both, in one diagram |

### Automation view

```mermaid
sequenceDiagram
    participant MP as mission-planning
    participant PA as passplan-administrator
    participant PE as passplan-executive
    participant CC as command-control
    PE->>PE: passplan.contact.start.v1
    Note over MP,CC: Phase 1: AOS activities
    loop Each template activity timed from AOS
        PE->>CC: passplan.task.execute.v1
        CC->>PE: command-control.task.begin.v1
        loop Each step
            CC->>PE: command-control.task.advance.v1
        end
        CC->>PE: command-control.task.finish.v1
    end
    Note over MP,CC: Phase 2: dynamic activities
    loop While a dynamic activity fits the dynamic window
        PE->>CC: passplan.task.execute.v1
        CC->>PE: command-control.task.begin.v1
        loop Each step
            CC->>PE: command-control.task.advance.v1
        end
        CC->>PE: command-control.task.finish.v1
        opt Task passed
            PE->>PA: passplan.activity.complete.v1
            PE->>MP: passplan.activity.complete.v1
            PA->>PE: passplan.dynamic-list.update.v1 (activity dropped)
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

`task.complete` isn't in this view, because no application here consumes it: it goes to
passplan-ui only.

### Operator view

The operator does only one thing in a nominal contact: open it, if they want to see its
forecast. The three phases look the same on screen, so they are one loop here.

```mermaid
sequenceDiagram
    actor OP as Operator
    participant UI as passplan-ui
    participant PA as passplan-administrator
    participant PE as passplan-executive
    participant CC as command-control
    Note over OP,UI: Upcoming contact
    PE->>UI: passplan.forecast.update.v1 (in the background, whenever it changes)
    opt Operator opens the contact (before or during it)
        OP-->>UI: open contact
        UI-->>OP: shows the latest forecast activities, marked as predicted
    end
    Note over OP,UI: Contact in progress
    PE->>UI: passplan.contact.start.v1
    loop Each activity: AOS, then dynamic, then LOS
        PE->>UI: passplan.task.execute.v1
        CC->>UI: command-control.task.begin.v1
        loop Each step
            CC->>UI: command-control.task.advance.v1
        end
        PE->>UI: passplan.task.complete.v1
        opt Dynamic activity passed
            PA->>UI: passplan.dynamic-list.update.v1 (activity dropped)
        end
    end
    PE->>UI: passplan.contact.stop.v1
    Note over OP,UI: Contact graded
    PE->>UI: passplan.contact.complete.v1 (pass)
```

The UI shows more as the contact goes on (BD-75):
1. **Upcoming:** the contacts in Mission Planning's schedule, with antenna, AOS, LOS and
   contact type. Nothing is asked of passplan-executive.
2. **Opened by the operator:** the contact's forecast activities, marked as predicted.
   passplan-executive computes forecasts in the background and publishes them on their
   own topic; the UI reads the latest one when the operator asks (BD-76). This can
   happen at any time, and doesn't change the contact.
3. **In progress:** each task as it starts, its steps (k of N, from command-control)
   and its result, as the events arrive. By default this shows for every active
   contact, and none of it needs a forecast.
4. **Graded:** the contact's result, and the result of every template activity.

### Combined view

```mermaid
sequenceDiagram
    participant MP as mission-planning
    participant PA as passplan-administrator
    actor OP as Operator
    participant UI as passplan-ui
    participant PE as passplan-executive
    participant CC as command-control
    PE->>UI: passplan.forecast.update.v1 (in the background, whenever it changes)
    opt Operator opens the contact (before or during it, drawn here before it)
        OP-->>UI: open contact
        UI-->>OP: shows the latest forecast activities, marked as predicted
    end
    PE->>PE: passplan.contact.start.v1
    PE->>UI: passplan.contact.start.v1
    Note over MP,CC: Phase 1: AOS activities
    loop Each template activity timed from AOS
        PE->>CC: passplan.task.execute.v1
        PE->>UI: passplan.task.execute.v1
        CC->>PE: command-control.task.begin.v1
        CC->>UI: command-control.task.begin.v1
        loop Each step
            CC->>PE: command-control.task.advance.v1
            CC->>UI: command-control.task.advance.v1
        end
        CC->>PE: command-control.task.finish.v1
        PE->>UI: passplan.task.complete.v1
    end
    Note over MP,CC: Phase 2: dynamic activities
    loop While a dynamic activity fits the dynamic window
        PE->>CC: passplan.task.execute.v1
        PE->>UI: passplan.task.execute.v1
        CC->>PE: command-control.task.begin.v1
        CC->>UI: command-control.task.begin.v1
        loop Each step
            CC->>PE: command-control.task.advance.v1
            CC->>UI: command-control.task.advance.v1
        end
        CC->>PE: command-control.task.finish.v1
        PE->>UI: passplan.task.complete.v1
        opt Task passed
            PE->>PA: passplan.activity.complete.v1
            PE->>MP: passplan.activity.complete.v1
            PA->>PE: passplan.dynamic-list.update.v1 (activity dropped)
            PA->>UI: passplan.dynamic-list.update.v1 (activity dropped)
        end
    end
    Note over MP,CC: Phase 3: LOS activities
    loop Each template activity timed from LOS
        PE->>CC: passplan.task.execute.v1
        PE->>UI: passplan.task.execute.v1
        CC->>PE: command-control.task.begin.v1
        CC->>UI: command-control.task.begin.v1
        loop Each step
            CC->>PE: command-control.task.advance.v1
            CC->>UI: command-control.task.advance.v1
        end
        CC->>PE: command-control.task.finish.v1
        PE->>UI: passplan.task.complete.v1
    end
    PE->>PE: passplan.contact.stop.v1
    PE->>UI: passplan.contact.stop.v1
    PE->>MP: passplan.contact.complete.v1 (pass)
    PE->>UI: passplan.contact.complete.v1 (pass)
```

## 2. FailedTask

OS-06, BD-16. The contact will be graded fail, but the next activity still
starts, without waiting for the operator. passplan-ui learns of the failure from
`task.complete`, which carries the final result, the failed step and the reason (BD-78), and marks it for the
operator. Mission Planning sees the failure in `contact.complete` at the end of the
contact (BD-71).

```mermaid
sequenceDiagram
    actor OP as Operator
    participant UI as passplan-ui
    participant PE as passplan-executive
    participant CC as command-control
    PE->>CC: passplan.task.execute.v1
    PE->>UI: passplan.task.execute.v1
    CC->>PE: command-control.task.begin.v1
    CC->>UI: command-control.task.begin.v1
    CC->>PE: command-control.task.finish.v1 (fail)
    PE->>UI: passplan.task.complete.v1 (fail)
    par
        UI-->>OP: shows task failed
    and
        PE->>CC: passplan.task.execute.v1 (next activity)
        PE->>UI: passplan.task.execute.v1 (next activity)
    end
```

## 3. PromptRetry

OS-15, BD-20, BD-34, BD-56, BD-69, BD-80, BD-85, BD-87. The operator answers the prompt in the UI.
The new execution starts only after command-control reports that the old one finished. If the answer is cancel, passplan-executive sends `task.cancel`
and moves on to the next task once the execution has finished (BD-57).

```mermaid
sequenceDiagram
    actor OP as Operator
    participant UI as passplan-ui
    participant PE as passplan-executive
    participant CC as command-control
    CC->>PE: command-control.task.begin.v1
    CC->>UI: command-control.task.begin.v1
    CC->>PE: command-control.task.prompt.v1
    PE->>UI: passplan.task.prompt.v1
    UI-->>OP: shows prompt
    OP-->>UI: prompt.respond (retry)
    UI-->>PE: HTTP: prompt.respond (retry)
    PE->>CC: passplan.task.cancel.v1
    PE->>UI: passplan.task.cancel.v1
    CC->>PE: command-control.task.finish.v1 (cancelled)
    PE->>CC: passplan.task.execute.v1 (new execution)
    PE->>UI: passplan.task.execute.v1 (new execution)
    CC->>PE: command-control.task.begin.v1 (new execution)
    CC->>UI: command-control.task.begin.v1 (new execution)
```

The prompt names the execution that is asking and, if a step failed, its number (BD-87).

passplan-executive refuses a retry that fails the pre-start checks, such as one that can't
finish before the task's bound. The prompt then stays open, and the operator can still
answer cancel. If the time runs out while the old execution is still being cancelled, the
task completes as cancelled (BD-85).

The failure and prompt events are on `passplan.task.v1` and `command-control.task.v1`,
where later software could use them to automate responses and recovery (v2 or later,
BD-80).

## 4. OperatorHold

OS-16, BD-21, BD-57. The operator's next activity can start only after the
cancelled task's execution has finished. The operator starts a dynamic activity; if its
task passes, `activity.complete` follows (REQ-037).

```mermaid
sequenceDiagram
    participant MP as mission-planning
    participant PA as passplan-administrator
    actor OP as Operator
    participant UI as passplan-ui
    participant PE as passplan-executive
    participant CC as command-control
    OP-->>UI: contact.hold
    UI-->>PE: HTTP: contact.hold
    PE->>UI: passplan.contact.hold.v1
    UI-->>OP: shows contact held
    OP-->>UI: activity.cancel
    UI-->>PE: HTTP: activity.cancel
    PE->>CC: passplan.task.cancel.v1
    PE->>UI: passplan.task.cancel.v1
    CC->>PE: command-control.task.finish.v1 (cancelled)
    PE->>UI: passplan.task.complete.v1 (cancelled)
    UI-->>OP: shows task cancelled
    OP-->>UI: activity.start
    UI-->>PE: HTTP: activity.start
    PE->>CC: passplan.task.execute.v1
    PE->>UI: passplan.task.execute.v1
    CC->>PE: command-control.task.begin.v1
    CC->>UI: command-control.task.begin.v1
    CC->>PE: command-control.task.finish.v1
    PE->>UI: passplan.task.complete.v1
    opt The dynamic activity's task passed
        PE->>PA: passplan.activity.complete.v1
        PE->>MP: passplan.activity.complete.v1
        PA->>PE: passplan.dynamic-list.update.v1 (activity dropped)
        PA->>UI: passplan.dynamic-list.update.v1 (activity dropped)
    end
    OP-->>UI: contact.resume
    UI-->>PE: HTTP: contact.resume
    PE->>UI: passplan.contact.resume.v1
    UI-->>OP: shows contact automated
```

## 5. LateStart

BD-17. Task B's earliest start passes while task A runs. B still fits before its
bound, so it starts late. If it didn't fit, it would complete as cancelled ("no
longer fits") with no `task.execute`. The next forecast would show that it no longer
fits, and `contact.complete` would report it as a result at the end of the contact.

```mermaid
sequenceDiagram
    participant UI as passplan-ui
    participant PE as passplan-executive
    participant CC as command-control
    PE->>CC: passplan.task.execute.v1 (task A)
    PE->>UI: passplan.task.execute.v1 (task A)
    CC->>PE: command-control.task.begin.v1 (task A)
    CC->>UI: command-control.task.begin.v1 (task A)
    Note over PE: Task B's earliest start passes
    CC->>PE: command-control.task.finish.v1 (task A)
    PE->>UI: passplan.task.complete.v1 (task A)
    PE->>CC: passplan.task.execute.v1 (task B, late)
    PE->>UI: passplan.task.execute.v1 (task B, late)
    CC->>PE: command-control.task.begin.v1 (task B)
    CC->>UI: command-control.task.begin.v1 (task B)
```

## 6. ForcedCancelAtLos

BD-18, BD-57, BD-60. Once command-control reports that the execution finished, the task
completes as cancelled with the reason "bound reached". If the execution passed
before the cancel took effect, the task completes as pass instead.

```mermaid
sequenceDiagram
    actor OP as Operator
    participant UI as passplan-ui
    participant PE as passplan-executive
    participant CC as command-control
    PE->>CC: passplan.task.execute.v1
    PE->>UI: passplan.task.execute.v1
    CC->>PE: command-control.task.begin.v1
    CC->>UI: command-control.task.begin.v1
    Note over PE: LOS, task still running
    PE->>CC: passplan.task.cancel.v1
    PE->>UI: passplan.task.cancel.v1
    CC->>PE: command-control.task.finish.v1 (cancelled)
    PE->>UI: passplan.task.complete.v1 (cancelled)
    UI-->>OP: shows task cancelled
```

## 7. OverlapRejection

BD-09. passplan-executive builds the first contact and rejects the second. The UI lists
both from the schedule, then marks the second one rejected.

```mermaid
sequenceDiagram
    participant MP as mission-planning
    actor OP as Operator
    participant UI as passplan-ui
    participant PE as passplan-executive
    MP->>PE: mission-planning.contact-schedule.update.v1
    MP->>UI: mission-planning.contact-schedule.update.v1
    PE->>MP: passplan.contact.reject.v1 (second contact)
    PE->>UI: passplan.contact.reject.v1 (second contact)
    PE->>UI: passplan.alert.raise.v1 (contact-rejected)
    UI-->>OP: shows contact rejected
```

## 8. OverlappingContactWindows

BD-15, BD-90, BD-91. The two contacts don't overlap, but their contact windows do. Contact 1's
teardown and contact 2's setup may run at the same time, and neither waits for the other,
because both are ground tasks and don't command the spacecraft.

Spacecraft tasks are different: only one may command a spacecraft at a time, across all its
contacts. If a spacecraft task cancelled at contact 1's LOS isn't confirmed as finished,
contact 2's spacecraft tasks wait for it, and passplan-executive raises an alert. Contact
2's ground tasks still run.

Two contacts on the same antenna never get this close: Mission Planning keeps their contact
windows from overlapping, so one contact's teardown can't conflict with the next one's
setup (BD-91).

```mermaid
sequenceDiagram
    participant UI as passplan-ui
    participant PE as passplan-executive
    participant CC as command-control
    par Contact 1, LOS phase
        PE->>CC: passplan.task.execute.v1 (archive-telemetry)
        PE->>UI: passplan.task.execute.v1 (archive-telemetry)
        CC->>PE: command-control.task.finish.v1
        PE->>UI: passplan.task.complete.v1
        PE->>PE: passplan.contact.stop.v1 (contact 1)
        PE->>UI: passplan.contact.stop.v1 (contact 1)
    and Contact 2, AOS phase
        PE->>PE: passplan.contact.start.v1 (contact 2)
        PE->>UI: passplan.contact.start.v1 (contact 2)
        PE->>CC: passplan.task.execute.v1 (gep-check)
        PE->>UI: passplan.task.execute.v1 (gep-check)
        CC->>PE: command-control.task.finish.v1
        PE->>UI: passplan.task.complete.v1
    end
```

## 9. ManualDynamicList

OS-02, OS-05, BD-51 to BD-53. The list is managed in passplan-administrator and its
activities are started in passplan-executive. Mission Planning's activity goes at the end
of the list, and the operator then orders it. The model sets no order between the
list changes and the mode change, so they are drawn in parallel: an edit doesn't depend
on the mode. A mode change has no event of its own, so the UI learns of it from the
operator action's record, which also shows it to other operators.

```mermaid
sequenceDiagram
    actor OP as Operator
    participant UI as passplan-ui
    participant MP as mission-planning
    participant PA as passplan-administrator
    participant PE as passplan-executive
    participant CC as command-control
    par List changes
        MP->>PA: mission-planning.activity.add.v1
        PA->>PE: passplan.dynamic-list.update.v1 (added at the end)
        PA->>UI: passplan.dynamic-list.update.v1 (added at the end)
        OP-->>UI: dynamic-list.edit (reorder)
        UI-->>PA: HTTP: dynamic-list.edit (reorder)
        PA->>PE: passplan.dynamic-list.update.v1 (reordered)
        PA->>UI: passplan.dynamic-list.update.v1 (reordered)
    and Mode change
        OP-->>UI: dynamic-list-mode.set (manual)
        UI-->>PE: HTTP: dynamic-list-mode.set (manual)
        PE->>UI: passplan.operator-action.record.v1 (manual)
    end
    OP-->>UI: activity.start
    UI-->>PE: HTTP: activity.start
    PE->>CC: passplan.task.execute.v1
    PE->>UI: passplan.task.execute.v1
    CC->>PE: command-control.task.begin.v1
    CC->>UI: command-control.task.begin.v1
    CC->>PE: command-control.task.finish.v1 (pass)
    PE->>UI: passplan.task.complete.v1 (pass)
    PE->>PA: passplan.activity.complete.v1
    PE->>MP: passplan.activity.complete.v1
    PA->>PE: passplan.dynamic-list.update.v1 (activity dropped)
    PA->>UI: passplan.dynamic-list.update.v1 (activity dropped)
```

## 10. PauseAndResume

OS-09, BD-28, BD-42, BD-44. Both contacts belong to the paused spacecraft.
Contact 1's window ends during the pause with no task run, so it is skipped.
Contact 2 is in progress at resume and follows the late-start rule. The UI learns
of the pause and the resume from the operator action's record.

```mermaid
sequenceDiagram
    actor OL as Ops Lead
    participant UI as passplan-ui
    participant PE as passplan-executive
    participant CC as command-control
    participant MP as mission-planning
    OL-->>UI: passplan.pause (selected spacecraft)
    UI-->>PE: HTTP: passplan.pause (selected spacecraft)
    PE->>UI: passplan.operator-action.record.v1 (paused)
    PE->>PE: passplan.contact.stop.v1 (contact 1)
    PE->>UI: passplan.contact.stop.v1 (contact 1)
    PE->>MP: passplan.contact.complete.v1 (skipped)
    PE->>UI: passplan.contact.complete.v1 (skipped)
    OL-->>UI: passplan.resume
    UI-->>PE: HTTP: passplan.resume
    PE->>UI: passplan.operator-action.record.v1 (resumed)
    PE->>CC: passplan.task.execute.v1 (contact 2, late)
    PE->>UI: passplan.task.execute.v1 (contact 2, late)
```

## 11. RemoveActivity

OS-02, BD-73. The operator removes an activity before it runs.
passplan-administrator, which owns the list, tells Mission Planning on its own topic,
`passplan-administrator.activity.v1` (BD-103), and Mission
Planning logs it. If the activity's task is already running, it carries on, and a
pass is still reported with `activity.complete`.

```mermaid
sequenceDiagram
    actor OP as Operator
    participant UI as passplan-ui
    participant MP as mission-planning
    participant PA as passplan-administrator
    participant PE as passplan-executive
    MP->>PA: mission-planning.activity.add.v1
    PA->>PE: passplan.dynamic-list.update.v1 (added at the end)
    PA->>UI: passplan.dynamic-list.update.v1 (added at the end)
    OP-->>UI: dynamic-list.edit (remove)
    UI-->>PA: HTTP: dynamic-list.edit (remove)
    par
        PA->>MP: passplan-administrator.activity.remove.v1
    and
        PA->>PE: passplan.dynamic-list.update.v1 (activity removed)
        PA->>UI: passplan.dynamic-list.update.v1 (activity removed)
    end
```

## 12. UpdateSchedule

OS-01, BD-08, BD-81, BD-82. Each schedule is the complete one for a spacecraft and
replaces the one before, whether it is the first of the day or a replan. Mission
Planning cancels a contact by leaving it out; there is no separate cancel event.

```mermaid
sequenceDiagram
    participant MP as mission-planning
    participant GR as ground
    participant UI as passplan-ui
    participant PE as passplan-executive
    MP->>PE: mission-planning.contact-schedule.update.v1
    MP->>GR: mission-planning.contact-schedule.update.v1
    MP->>UI: mission-planning.contact-schedule.update.v1
    Note over UI,PE: Adds, changes or cancels contacts to match
    PE->>UI: passplan.forecast.update.v1
```

- **The UI** replaces its list of upcoming contacts, so a dropped contact disappears from it.
- **A contact in progress** finishes under the schedule it started with, even if the new
  one leaves it out. The UI keeps showing it until `contact.complete`.
- **Overlapping contacts** are rejected as in [OverlapRejection](#7-overlaprejection).
- **The forecast** is published in the background, here and in the next two diagrams.
  The UI reads it when the operator opens a contact (BD-76).

## 13. UpdateTemplate

OS-13, BD-61, BD-81. passplan-executive checks the upcoming contacts of that contact type
against the new template and forecasts them again. A contact in progress keeps the
template it started with. Mission Planning uses the catalog to choose contact types.

```mermaid
sequenceDiagram
    participant MP as mission-planning
    participant PA as passplan-administrator
    participant UI as passplan-ui
    participant PE as passplan-executive
    Note over PA: A contact template is created or changed
    PA->>PE: passplan.template.update.v1
    PA->>MP: passplan.template.update.v1
    Note over PE: Re-validates upcoming contacts of that type
    PE->>UI: passplan.forecast.update.v1
```

## 14. AddActivity

OS-02, BD-51 to BD-53, BD-81. An activity from Mission Planning goes at the end of the
list. An operator can add one anywhere in it. Either way passplan-administrator
publishes the complete list.

Mission Planning isn't told when an operator adds an activity. If it later gets
`activity.complete` or `activity.remove` for an activity ID it didn't issue, it ignores
the event (BD-83).

```mermaid
sequenceDiagram
    actor OP as Operator
    participant UI as passplan-ui
    participant MP as mission-planning
    participant PA as passplan-administrator
    participant PE as passplan-executive
    alt Mission Planning adds it
        MP->>PA: mission-planning.activity.add.v1
    else The operator adds it
        OP-->>UI: dynamic-list.edit (add)
        UI-->>PA: HTTP: dynamic-list.edit (add)
    end
    PA->>PE: passplan.dynamic-list.update.v1
    PA->>UI: passplan.dynamic-list.update.v1
    PE->>UI: passplan.forecast.update.v1
```

## 15. StalledTask

OS-06, BD-43, BD-88, BD-89. If command-control reports nothing for 30 s,
passplan-executive warns the operator once. The warning says what the task is waiting for:

| `waiting_for` | passplan-executive expects | After |
|---|---|---|
| `begin` | `command-control.task.begin.v1` | `passplan.task.execute.v1` |
| `advance` | The next step, or the result after the last step | the last `begin` or `advance` |
| `finish` | `command-control.task.finish.v1` | `passplan.task.cancel.v1` |

The diagram shows `advance`. A stall by itself doesn't fail or cancel the task. While it
lasts, the operator can hold the contact and cancel the task (BD-21). If the task ends
instead of recovering, `task.complete` ends the stall and there is no `task.recover`. A
prompt waiting for an answer never stalls.

```mermaid
sequenceDiagram
    actor OP as Operator
    participant UI as passplan-ui
    participant PE as passplan-executive
    participant CC as command-control
    CC->>PE: command-control.task.begin.v1
    CC->>UI: command-control.task.begin.v1
    Note over PE,CC: 30 s with no progress
    PE->>UI: passplan.task.stall.v1 (advance)
    UI-->>OP: shows task stalled
    CC->>PE: command-control.task.advance.v1
    CC->>UI: command-control.task.advance.v1
    PE->>UI: passplan.task.recover.v1
    CC->>PE: command-control.task.finish.v1 (pass)
    PE->>UI: passplan.task.complete.v1 (pass)
```

## 16. ApproveHazardousActivity

OS-07, UC-07, REQ-023, BD-101. Approvals are per contact. Contact 1 has a hazardous
template activity; contact 2, the spacecraft's next contact, has a hazardous dynamic
activity on the list.

| | Request goes at | Deadline | No grant by then, or a deny |
|---|---|---|---|
| Template activity | its contact's `contact.start` − 15 min | its earliest start | the activity completes cancelled (`approval-missing` or `approval-denied`), even while held or paused (D-27) |
| Dynamic activity | each contact's `contact.start` − 15 min | that contact's `contact.start` | it stays on the list and doesn't start in that contact; the next contact gets a new request |

A grant covers its contact only and lapses at that contact's `contact.stop`; a retry of the
same task needs no new approval (BD-85). A decision after the deadline, or a second one, is
refused (409 `approval-closed`). An operator start without a valid grant is refused (409
`approval-missing`).

```mermaid
sequenceDiagram
    actor OL as Ops Lead
    participant UI as passplan-ui
    participant PE as passplan-executive
    participant CC as command-control
    Note over PE: contact 1's contact.start − 15 min
    PE->>UI: passplan.approval.request.v1 (contact 1, template activity)
    UI-->>OL: shows approval to give
    OL-->>UI: approval.grant
    UI-->>PE: HTTP: approval.grant
    PE->>UI: passplan.operator-action.record.v1 (granted)
    PE->>PE: passplan.contact.start.v1 (contact 1)
    Note over PE: activity due (its earliest start)
    PE->>CC: passplan.task.execute.v1 (contact 1)
    PE->>UI: passplan.task.execute.v1 (contact 1)
    Note over PE: contact 2's contact.start − 15 min
    PE->>UI: passplan.approval.request.v1 (contact 2, dynamic activity)
    Note over PE: no decision by contact 2's contact.start
    PE->>UI: passplan.alert.raise.v1 (approval-missing)
    UI-->>OL: shows alert
    Note over PE: the activity stays listed, and contact 3 gets a new request
```

## 17. SpcLoadAtRisk

OS-03, UC-03, REQ-011, REQ-012, REQ-045, BD-36, BD-38, BD-107. The daily `spc-load` fails
in the spacecraft's last contact before the day the load covers. Once that contact has
stopped with the load still listed, passplan-executive raises `load-at-risk` and asks
Mission Planning for a contact, with the load's day start as the end of the window. In
the new contact the load passes: it is **uploaded** and leaves the list. It is **active**
once the spacecraft reports its `schedule_version`; if a report sampled more than 2 s after
the pass shows an older one, a second `load-at-risk` follows (design §4.5). Once the
load's day has ended it is expired and never starts (BD-54).

```mermaid
sequenceDiagram
    actor OP as Operator
    participant UI as passplan-ui
    participant MP as mission-planning
    participant PA as passplan-administrator
    participant PE as passplan-executive
    participant CC as command-control
    MP->>PA: mission-planning.activity.add.v1 (spc-load)
    PA->>PE: passplan.dynamic-list.update.v1
    PA->>UI: passplan.dynamic-list.update.v1
    Note over PE: last contact before the load's day
    PE->>CC: passplan.task.execute.v1 (spc-load)
    CC->>PE: command-control.task.finish.v1 (fail)
    PE->>UI: passplan.task.complete.v1 (fail, the load stays listed)
    PE->>PE: passplan.contact.stop.v1
    par
        PE->>UI: passplan.alert.raise.v1 (load-at-risk)
        UI-->>OP: shows alert
    and
        PE->>MP: passplan.contact.request.v1
        MP->>PE: mission-planning.contact-schedule.update.v1 (a new contact)
    end
    PE->>PE: passplan.contact.start.v1 (new contact)
    PE->>CC: passplan.task.execute.v1 (spc-load)
    CC->>PE: command-control.task.finish.v1 (pass)
    PE->>UI: passplan.task.complete.v1 (pass, uploaded)
    PE->>MP: passplan.activity.complete.v1
    PE->>PA: passplan.activity.complete.v1
    opt the spacecraft reports the older schedule_version after the pass
        CC->>PE: command-control.spacecraft-state.report.v1
        PE->>UI: passplan.alert.raise.v1 (load-at-risk: uploaded, not active)
    end
```

## 18. MissedOrShortContact

OS-11, UC-11, REQ-039, REQ-047, BD-30. The link drops before LOS (ground fault
`drop-early`). passplan-executive keeps to the scheduled times; the ground's AOS and LOS
are recorded and shown, never acted on. The spacecraft task running when the link drops
fails when its command isn't verified within 30 s; later spacecraft tasks fail the same
way or are cancelled at LOS, and ground tasks still run. The contact is graded fail. With
no link at all (`no-link`), there is no `signal.acquire` or `signal.lose`, and every
spacecraft task fails. A dynamic activity that didn't pass stays listed; an `spc-load` that
wasn't uploaded falls under SpcLoadAtRisk.

```mermaid
sequenceDiagram
    actor OP as Operator
    participant UI as passplan-ui
    participant MP as mission-planning
    participant GR as ground
    participant PE as passplan-executive
    participant CC as command-control
    PE->>PE: passplan.contact.start.v1
    GR->>PE: ground.signal.acquire.v1
    GR->>UI: ground.signal.acquire.v1
    PE->>CC: passplan.task.execute.v1 (spacecraft task)
    PE->>UI: passplan.task.execute.v1 (spacecraft task)
    GR->>PE: ground.signal.lose.v1 (before LOS)
    GR->>UI: ground.signal.lose.v1 (before LOS)
    Note over CC: command not verified within 30 s
    CC->>PE: command-control.task.finish.v1 (fail)
    PE->>UI: passplan.task.complete.v1 (fail)
    UI-->>OP: shows task failed
    Note over PE: later spacecraft tasks fail or are cancelled at LOS, ground tasks run
    PE->>PE: passplan.contact.stop.v1
    PE->>MP: passplan.contact.complete.v1 (fail)
    PE->>UI: passplan.contact.complete.v1 (fail)
```

## 19. RestartReconciliation

REQ-062, REQ-705, CAP-11. passplan-executive restarts while a task execution is open. It
reloads its state from PostgreSQL, continues each topic from its saved position (the
catalog topics from the start, BD-108), applies contact times that passed while it was
down, and asks command-control about every execution it still thinks open, over
`ExecutionQueryApi`. If command-control doesn't answer, the execution stays open and the
watchdog covers it (REQ-031).

```mermaid
sequenceDiagram
    participant UI as passplan-ui
    participant PE as passplan-executive
    participant CC as command-control
    Note over PE: restarted, state reloaded from PostgreSQL
    PE-->>CC: HTTP: GET /v1/executions/{execution_id}
    CC-->>PE: the execution (state, step, result)
    alt it finished while passplan-executive was down
        PE->>UI: passplan.task.complete.v1 (as its task.finish)
        PE->>CC: passplan.task.execute.v1 (the spacecraft's next task)
        PE->>UI: passplan.task.execute.v1 (the spacecraft's next task)
    else it is still running
        Note over PE: stays open, events from Kafka move it on, a repeated one changes nothing
        CC->>PE: command-control.task.finish.v1
        PE->>UI: passplan.task.complete.v1
    end
```
