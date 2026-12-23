package PassPlanBehavior {
    doc /* Behavior of contact and task execution: the events that drive the system,
         * the state machines that react to them, and the key sequences. Written from
         * docs/behavior-decisions.md (BD-01 to BD-111) and CONOPS rev. 8.
         * Terms (BD-35): a procedure is the static script in command-control (C2);
         * a task is an instance of a procedure call (procedure, arguments,
         * constraints, timing); a task execution is one attempt by C2 to execute a
         * task. Cancel is the one word for ending a task early (BD-34).
         * Events are verbs and states are adjectives (BD-04). Each event is an item
         * that specializes the structure item that carries it, so the event catalog
         * (event, producer, consumers, carrier) can be read from this package.
         * Topics are allocated in docs/event-catalog.md section 3. */

    private import ScalarValues::*;
    private import PassPlanStructure::*;

    // ==================================================================
    // Events
    // ==================================================================

    // ---- Planning inputs (Mission Planning, passplan-administrator) ----

    item def ContactScheduleUpdate :> ContactSchedule {
        doc /* contact-schedule.update: a new contact schedule version for one spacecraft.
             * Producer: Mission Planning. passplan-executive builds, updates or cancels contact
             * executions from it (REQ-002, BD-08), and the UI lists the upcoming contacts
             * from it (BD-75). */
    }
    item def TemplateUpdate :> ContactTemplate {
        doc /* template.update: passplan-administrator created or changed a contact template
             * (BD-61). passplan-executive applies the latest one for a contact type, even
             * if its version is lower than the one it holds (BD-111). */
    }
    item def ProcedureUpdate :> ProcedureCatalogChange {
        doc /* procedure.update: passplan-administrator created or changed a procedure
             * (BD-61). passplan-executive applies the latest one for a procedure, even if
             * its version is lower than the one it holds (BD-111). */
    }
    item def ActivityAdd :> DynamicActivity {
        doc /* activity.add: Mission Planning adds one dynamic activity for one
             * spacecraft. passplan-administrator puts it at the end of the dynamic list
             * allocated to that spacecraft (first in, first out), in either
             * DynamicListMode (BD-52, BD-53, REQ-102). */
    }
    item def ActivityRemove :> ActivityRemoval {
        doc /* activity.remove: passplan-administrator reports that an Operator
             * removed an activity from a dynamic list. Mission Planning logs
             * it (BD-73, REQ-105). Not sent when a completed activity is dropped.
             * On its own topic, passplan-administrator.activity.v1 (BD-103). */
    }
    item def DynamicListUpdate :> DynamicList {
        doc /* dynamic-list.update: the complete dynamic list allocated to one
             * spacecraft, sent by passplan-administrator to passplan-executive and the UI after every change
             * (BD-51, REQ-005, REQ-102). */
    }
    item def DynamicListEdit :> OperatorAction {
        doc /* dynamic-list.edit: an Operator adds, removes or
             * reorders activities on the dynamic list allocated to a spacecraft, at
             * any time and in either DynamicListMode. Handled by passplan-administrator,
             * not passplan-executive (BD-51 to BD-53, REQ-103). */
    }

    // ---- Contact execution ----

    item def ContactStart :> ContactWindowSignal {
        doc /* contact.start: issued by passplan-executive at the contact start offset (default
             * AOS - 2 min, from the predicted AOS, BD-11, BD-30); consumed by the
             * contact executor. */
    }
    item def ContactStop :> ContactWindowSignal {
        doc /* contact.stop: issued by passplan-executive at the contact stop offset (default
             * LOS + 2 min); consumed by the contact executor. */
    }
    item def ForecastUpdate :> Forecast {
        doc /* forecast.update: passplan-executive recomputed, in the background, the
             * forecast of one spacecraft's contacts. The whole forecast is sent and
             * replaces the one before. It has a topic of its own, apart from the as-run
             * results. The UI reads it when an Operator opens a contact, and shows it
             * as a prediction (BD-76, REQ-055, REQ-056). */
    }
    item def ContactReject :> ContactExecutionStatus {
        doc /* contact.reject: the contact is rejected, with a reason:
             * overlap: it overlaps the previous contact of the same spacecraft, that is
             * AOS2 - LOS1 is less than the minimum gap of REQ-009 (default 0 s, so a
             * contact may start at the exact moment the previous one ends) (BD-09,
             * REQ-009); or template-missing: its contact type has no template in the
             * catalog (REQ-004). Either way an alert is raised too (AlertRaise). A
             * rejection holds only while its cause does (BD-105): when a newer schedule
             * or a catalog change removes the overlap, or a template arrives, and the
             * contact's contact.start is still ahead, the rejected contact execution
             * is replaced by a new scheduled one (activities.sysml
             * RecheckOverlapRejection, ApplyScheduledContact). */
    }
    item def ContactComplete :> ContactOutcome {
        doc /* contact.complete: at contact.stop passplan-executive reports the contact's
             * grade to Mission Planning, with the contact ID Mission Planning assigned
             * and the result and reason of every template activity, including those
             * that never started (BD-12, BD-42, BD-68, BD-71, REQ-047). Carried by
             * ActivityOutcomeFeed as well as ContactExecutionFeed (BD-103). */
        attribute result : ContactResult;
    }
    enum def ContactResult {
        doc /* Result of a contact execution (BD-10, BD-28). */
        enum pass;
        enum fail;
        enum skipped;
    }
    item def ContactCancel {
        doc /* contact.cancel: internal to passplan-executive. Mission Planning cancels a
             * contact by leaving it out of a newer contact schedule; passplan-executive
             * derives this from ContactScheduleUpdate (BD-08). Not published, because the
             * schedule already tells every consumer (BD-82). */
    }
    item def ContactHold :> OperatorAction {
        doc /* contact.hold: an Operator switches one active contact execution out of
             * automated task execution (BD-21, BD-34, REQ-043). */
    }
    item def ContactResume :> OperatorAction {
        doc /* contact.resume: the Operator hands a held contact execution back to
             * automation (BD-21). */
    }

    item def ContactHoldNotice :> ContactExecutionStatus {
        doc /* contact.hold: published by passplan-executive once it has held the contact
             * execution, as an Operator asked with ContactHold (BD-21, BD-74). */
    }
    item def ContactResumeNotice :> ContactExecutionStatus {
        doc /* contact.resume: published by passplan-executive once the contact execution
             * is automated again (BD-21, BD-74). */
    }

    // ---- Activities and tasks (passplan-executive) ----

    item def ActivityDue {
        doc /* activity.due: internal to passplan-executive. A template activity reached its
             * earliest start and the task before it has completed (BD-27, BD-41).
             * An activity timed from LOS is due only in the LOS phase (BD-48), and
             * no earlier than the end of the dynamic window (design.md section 4.8).
             * An activity of scope spacecraft is not due while the spacecraft is
             * commanded by an earlier task (SpacecraftCommanding), unless the wait has
             * used up its time; it then fails the fit check (BD-90).
             * While its spacecraft is paused or its contact execution is held, an
             * activity.due is ignored (guards spacecraftOperating and contactAutomated of
             * TemplateActivityStates) and the activity stays planned; activity.due is
             * raised again when the pause or hold ends, and REQ-033's late-start rule
             * applies (BD-28, REQ-041, REQ-043).
             * Pre-start checks run now. */
    }
    item def ActivitySelect {
        doc /* activity.select: internal to passplan-executive, in the dynamic phase only
             * (BD-48). The dynamic activity is the first in list order that fits the
             * dynamic window, passes the pre-start checks (BD-25, BD-39, BD-41,
             * BD-53) and has not already had a task fail or be cancelled in this
             * contact (BD-77). An expired spc-load never passes them (BD-54). One of
             * scope spacecraft is not selected while the spacecraft is commanded by
             * an earlier task (BD-90). Selection happens only while the spacecraft is
             * operating, the contact execution is automated (not held), the
             * spacecraft's DynamicListMode is automated and, for a hazardous
             * activity, an approval is granted for this contact (guards of
             * DynamicActivityStates; REQ-023, REQ-035, REQ-038, REQ-040, REQ-043,
             * BD-101). */
    }
    item def ActivityStartCommand :> OperatorAction {
        doc /* Operator command start: start a planned template activity or a dynamic
             * activity in a held contact execution, or a dynamic activity in manual
             * mode (BD-21, REQ-038, REQ-044). Pre-start checks still apply (BA-06),
             * so an expired spc-load is refused (BD-54), and so is an activity of scope
             * spacecraft while the spacecraft is commanded by an earlier task (BD-90).
             * The command is accepted in an active contact execution whether it is held
             * or not, and in either DynamicListMode: a hold and manual mode stop
             * automation only. A paused spacecraft refuses it (REQ-040), as the
             * operatorStart guards of TemplateActivityStates and DynamicActivityStates
             * say (design.md section 4.9, build log D-35). */
    }
    item def CancelCommand :> OperatorAction {
        doc /* Operator command cancel: cancel the running task, or a planned template
             * activity, of a held contact execution (BD-21, BD-34). passplan-executive also
             * cancels a task internally at its bound (BD-18, REQ-039). */
    }
    item def ActivityDelist {
        doc /* activity.delist: internal to passplan-executive. A new dynamic list from
             * passplan-administrator no longer contains the activity, because an operator
             * removed it (BD-26, BD-51, BD-53, REQ-005). */
    }
    item def ActivityComplete :> ActivityOutcome {
        doc /* activity.complete: published by passplan-executive, once, when a dynamic
             * activity's task passes, with the unique activity ID. passplan-administrator
             * drops the activity from the list; Mission Planning learns that it is
             * done, e.g. that an SPC load is on board (BD-72, REQ-037). Carried by
             * ActivityOutcomeFeed as well as ContactExecutionFeed (BD-103). */
    }
    item def TaskComplete :> ContactExecutionStatus {
        doc /* task.complete: published by passplan-executive, with its other task events, when
             * an activity's task completes; also moves the activity on (BD-58).
             * Tells the UI the result (BD-74), and is the task record for later
             * consumers such as an archive (BD-84); passplan-administrator and
             * Mission Planning use activity.complete instead (BD-72). */
        attribute result : ExecutionResult;
        attribute failedStep : Natural[0..1] {
            doc /* From the task.finish that ended the task (BD-78). */
        }
    }
    item def TaskPromptNotice :> ContactExecutionStatus {
        doc /* task.prompt: published by passplan-executive when it receives
             * command-control's task.prompt, so that the UI can show it to an Operator
             * (BD-20, BD-69, BD-74, REQ-042). Names the execution that prompts, by
             * execution ID (BD-87). Automation could consume it later (BD-80). */
        attribute failedStep : Natural[0..1] {
            doc /* From command-control's task.prompt (BD-87). */
        }
    }
    item def PromptRespond :> OperatorAction {
        doc /* prompt.respond: an Operator answers a prompt with
             * retry or cancel (BD-20, BD-34, REQ-042). */
        attribute choice : PromptChoice;
    }
    enum def PromptChoice {
        doc /* The fixed v1 prompt responses (BD-34). */
        enum retry;
        enum cancel;
    }

    // ---- Task executions (passplan-executive <-> command-control) ----

    item def TaskExecute :> TaskExecuteRequest {
        doc /* task.execute: passplan-executive asks command-control to execute a task (task
             * ID, new execution ID as idempotency key, procedure ID, user-defined
             * arguments, SCID) (BD-23, BD-32, BD-35, REQ-030). Also tells the UI
             * that the task started, and whether its activity is a template or
             * a dynamic one; there is no separate start event (BD-79). */
    }
    item def TaskCancel :> TaskCancelRequest {
        doc /* task.cancel: passplan-executive asks command-control to cancel a task execution
             * (operator cancel, prompt response retry or cancel, or forced cancel at the
             * task's bound) (BD-34, BD-35). */
    }
    item def TaskBegin :> TaskExecutionStatus {
        doc /* task.begin: command-control reports the task execution began,
             * with the step count N (fixed for this execution, BD-13). */
        attribute stepCount : Natural;
    }
    item def TaskAdvance :> TaskExecutionStatus {
        doc /* task.advance: command-control reports step progress k/N. */
        attribute step : Natural;
    }
    item def TaskPrompt :> TaskExecutionStatus {
        doc /* task.prompt: the procedure asks for direction, with the prompt text
             * (BD-20). */
        attribute failedStep : Natural[0..1] {
            doc /* The number of the step whose failure led to the prompt; absent if
                 * no step failed (BD-87). */
        }
    }
    item def TaskFinish :> TaskExecutionStatus {
        doc /* task.finish: the task execution finished with a result and a
             * descriptive message. */
        attribute result : ExecutionResult;
        attribute failedStep : Natural[0..1] {
            doc /* The number of the step that failed, of the N in task.begin. Only for
                 * result fail, and absent if the execution failed before its first
                 * step, e.g. a missing script (BD-78). */
        }
    }
    enum def ExecutionResult {
        doc /* Result of a task execution, and of a task (BD-34). */
        enum pass;
        enum fail;
        enum cancelled;
    }
    item def TaskStall :> ContactExecutionStatus {
        doc /* task.stall: published once by passplan-executive when a task becomes stalled:
             * no progress for 30 s, no task.begin within 30 s, or no
             * confirmation of a cancel within 30 s (BD-43, BD-56, BD-57, REQ-031). */
        attribute waitingFor : StallCause;
    }
    enum def StallCause {
        doc /* What a stalled task is waiting for from command-control (BD-89). */
        enum begin { doc /* task.begin, after task.execute. */ }
        enum advance { doc /* The next step, or the result after the last step. */ }
        enum finish { doc /* task.finish, confirming a task.cancel. */ }
    }
    item def TaskRecover :> ContactExecutionStatus {
        doc /* task.recover: published by passplan-executive when a stalled task makes
             * progress again (BD-43), or when a late confirmation lets a retry go ahead
             * (BD-56). Not published if the task completes instead: task.complete ends
             * the stall. */
    }

    // ---- Approvals and alerts (E-9) ----

    item def ApprovalRequest :> ContactExecutionStatus {
        doc /* approval.request: published by passplan-executive on passplan.contact.v1 when
             * a hazardous activity needs an Ops Lead's approval for one contact, at that
             * contact's contact.start minus the approval lead time (default 15 min), or
             * at once if the contact execution is built later (REQ-023). Approvals are
             * per contact (BD-101): one request per activity and contact. For a template
             * activity, the deadline is the activity's earliest start. For a dynamic
             * activity, a request goes for each contact of its spacecraft, for every
             * hazardous activity on the list at that contact's request time, and the
             * deadline is that contact's contact.start; an activity listed later waits
             * for the next contact. */
        attribute activityId : String;
        attribute deadline : String { doc /* Simulated UTC time by which it must be granted. */ }
    }
    item def ApprovalDecision :> OperatorAction {
        doc /* approval.grant or approval.deny: an Ops Lead answers an approval request over
             * HTTP, before its deadline. Recorded as an operator-action.record; only a
             * granted activity may start (REQ-023, REQ-054). A grant covers the
             * request's contact only, and lapses at that contact's contact.stop if the
             * activity didn't run there; a retry of the same task needs no new approval
             * (BD-85, BD-101). A deny of a template activity cancels it at once
             * (TemplateActivityStates). A deny of a dynamic activity keeps it on the
             * list, but it can't start in that contact (guard approved of
             * DynamicActivityStates); its next contact gets a new request (BD-101). */
        attribute granted : Boolean;
    }
    item def ApprovalDeadline {
        doc /* approval.deadline: internal to passplan-executive. An approval request's
             * deadline passed without a decision (REQ-023, BD-101). An alert
             * approval-missing is raised (AlertRaise). A template activity completes as
             * cancelled with reason approval-missing; a dynamic activity stays on the
             * list, and isn't started in that contact. */
    }
    item def AlertRaise :> Alert {
        doc /* alert.raise: published by passplan-executive on passplan.alert.v1 when an
             * operator should know of something passplan handled or can't handle.
             * Carries a code from the fixed list of design.md section 4.5, a severity
             * and IDs: contact-rejected (overlap, REQ-009), template-missing (REQ-004),
             * activity-invalid (REQ-005, REQ-007), load-at-risk (no contact left
             * before the load's day, REQ-012; or an uploaded load that telemetry
             * doesn't show as active, REQ-011, BD-107),
             * contact-held-up (an earlier contact's task hasn't confirmed its cancel,
             * BD-90, REQ-028) and approval-missing (REQ-023). */
        attribute code : String;
        attribute severity : String;
    }

    // ---- Execution controls ----

    item def PassplanPause :> OperatorAction {
        doc /* passplan.pause: the Ops Lead pauses passplan for a selection of
             * spacecraft (one, several or all); no task starts for them (BD-44,
             * REQ-040). */
        attribute scids : String[1..*];
    }
    item def PassplanResume :> OperatorAction {
        doc /* passplan.resume: the Ops Lead resumes passplan for a selection of
             * spacecraft (BD-28, BD-44, REQ-041). */
        attribute scids : String[1..*];
    }
    item def DynamicListModeSet :> OperatorAction {
        doc /* dynamic-list-mode.set: an Operator sets DynamicListMode to automated or
             * manual for a selection of spacecraft (BD-44, REQ-038). */
        attribute scids : String[1..*];
        attribute manual : Boolean;
    }

    // ---- Internal to command-control ----

    item def ScriptLoad { doc /* The procedure script was fetched; N is known. */ }
    item def ScriptFail { doc /* The procedure script is missing or invalid. */ }
    item def StepVerify { doc /* Telemetry verified a step. */ }
    item def StepFail { doc /* A step's verification failed. */ }
    item def ScriptPrompt {
        doc /* The script called ctx.prompt(text) while no step had failed (BD-104);
             * task.prompt carries no failed_step. */
    }
    item def RunEnd {
        doc /* The script's run returned before step N was verified (BD-104). */
    }
    item def StepOverrun {
        doc /* The script started a step past N, the STEPS it declared (BD-104). */
    }
    item def ScriptError {
        doc /* The script raised an exception other than an uncaught StepFailed
             * (BD-104). */
    }
    item def ExecutorRestart {
        doc /* command-control started again and found the execution not complete; its
             * script can't continue (BD-104, design.md section 6.3). */
    }

    // ==================================================================
    // State machines
    // ==================================================================

    state def ContactExecutionStates {
        doc /* passplan-executive's run of one contact (BD-10). Created in scheduled when the
             * contact first appears in a contact schedule. One instance per contact.
             * Owned by the contact executor, which runs inside passplan-executive
             * (BD-98). Requirements: REQ-004, REQ-009, REQ-036, REQ-041, REQ-043,
             * REQ-047. */

        attribute pausedWithNoTaskRun : Boolean {
            doc /* The contact's spacecraft was paused (PassplanMode) when contact.stop
                 * arrived and no task ran in this contact execution (BD-28, BD-31,
                 * BD-44). */
        }
        attribute gradedPass : Boolean {
            doc /* Grade at contact.stop: every template activity completed as pass
                 * (so a template activity cancelled without a task, by a failed check,
                 * an Operator or contact.stop, makes the grade fail), every task that
                 * ran passed, and at least one task ran or the template has no
                 * activities. Dynamic activities that never started do not count
                 * (BD-12, BD-34, BD-41, REQ-047). */
        }

        entry; then scheduled;

        state scheduled {
            doc /* Built from the contact and the template for its contact type;
                 * template activities and projected dynamic activities are forecast in the passplan. */
        }
        transition overlap first scheduled accept ContactReject then rejected;
        transition removed first scheduled accept ContactCancel then cancelled;
        transition opened first scheduled accept ContactStart then active;

        state active {
            doc /* Between contact.start and contact.stop. A replacement schedule does
                 * not affect an active contact execution (BD-08). contact.start and
                 * contact.stop fire even while paused; pause does not leave this state, it
                 * only stops task starts (BD-42). */
            entry; then automated;

            state automated {
                doc /* Automation starts activities in three phases, in order: AOS
                     * template activities, dynamic activities (unless the spacecraft
                     * is in manual mode), LOS template activities (BD-48). */
            }
            state held {
                doc /* An Operator drives the contact with start and cancel (BD-21).
                     * Automation starts nothing. Hold is the one way to switch a
                     * contact out of automated task execution (BD-34). */
            }
            transition hold first automated accept ContactHold then held;
            transition resume first held accept ContactResume then automated;
        }

        transition closeSkipped first active accept ContactStop
            if pausedWithNoTaskRun then complete.skipped;
        transition closePass first active accept ContactStop
            if not pausedWithNoTaskRun and gradedPass then complete.pass;
        transition closeFail first active accept ContactStop
            if not pausedWithNoTaskRun and not gradedPass then complete.fail;

        state complete {
            doc /* Contact window closed; graded (BD-12), or skipped when passplan is
                 * paused at contact.stop and no task ran (BD-28, BD-42). */
            state pass;
            state fail;
            state skipped;
        }
        state rejected {
            doc /* Overlapped the previous contact of the same spacecraft (BD-09), or
                 * its contact type has no template (REQ-004). No task starts. Final for
                 * this contact execution, but not for the contact: once the overlap or
                 * the missing template is gone, or the contact changes, while its
                 * contact.start is ahead, a new contact execution replaces this one
                 * and starts in scheduled (BD-105). */
        }
        state cancelled {
            doc /* Removed by a newer contact schedule before it started. If a later
                 * schedule has the contact again, a new contact execution replaces
                 * this one (BD-105). */
        }
    }

    state def TemplateActivityStates {
        doc /* One template activity in one contact execution (BD-41). Exists from the
             * moment its contact execution is built and must be resolved by
             * contact.stop. Its result is its task's result, or cancelled if no task
             * ran (counts as fail, BD-34). Requirements: REQ-023, REQ-024, REQ-033,
             * REQ-040, REQ-041, REQ-043, REQ-044, REQ-047. */

        attribute checksPass : Boolean {
            doc /* Pre-start checks pass: constraints, scope bounds and time fit
                 * (REQ-021, REQ-022, REQ-026), including the late-start fit (BD-17); and
                 * for scope spacecraft, SpacecraftCommanding is free (REQ-028). The
                 * approval is the separate guard approved. */
        }
        attribute approved : Boolean {
            doc /* The activity is not hazardous, or an Ops Lead granted its approval for
                 * this contact (REQ-023, BD-101). Without it the activity doesn't start:
                 * automation cancels it at its earliest start, and an Operator's start is
                 * refused with approval-missing (design.md section 4.5, D-30). */
        }
        attribute spacecraftOperating : Boolean {
            doc /* The PassplanMode of the activity's spacecraft is operating. While it
                 * is paused no task starts, whether automation or an Operator asks
                 * (BD-42, REQ-040). */
        }
        attribute contactAutomated : Boolean {
            doc /* The activity's contact execution is in active.automated, not held.
                 * While held, automation starts nothing; an Operator may (BD-21,
                 * REQ-043, REQ-044). */
        }

        entry; then planned;

        state planned {
            doc /* Waiting for its earliest start, for the task before it, for the
                 * spacecraft to be resumed (paused), or for the contact to be resumed
                 * or an Operator to act (held). Shown in the forecast. An activity.due
                 * that arrives while paused or held matches no transition and is
                 * ignored; it is raised again when the pause or hold ends. */
        }
        transition due first planned accept ActivityDue
            if spacecraftOperating and contactAutomated and approved and checksPass
            do action executeOnDue : TaskExecuteAction then executing;
        transition dueFailsChecks first planned accept ActivityDue
            if spacecraftOperating and contactAutomated and not (approved and checksPass)
            then complete.cancelled;
        transition operatorStart first planned accept ActivityStartCommand
            if spacecraftOperating and approved and checksPass
            do action executeOnCommand : TaskExecuteAction then executing;
        transition operatorCancel first planned accept CancelCommand then complete.cancelled;
        // A hazardous activity's approval deadline (its earliest start) is absolute
        // (lead decision, v1-build-log.md D-27): a missing approval or a deny cancels
        // the activity even while its contact execution is held or its spacecraft
        // paused, so these two have no spacecraftOperating or contactAutomated guard.
        // Otherwise a hazardous task could start after a hold or pause on an approval
        // that came too late for the Ops Lead's deadline (REQ-023, BD-101).
        transition approvalMissing first planned accept ApprovalDeadline then complete.cancelled;
        transition approvalDenied first planned accept d : ApprovalDecision
            if not d.granted then complete.cancelled;
        // At contact.stop a planned template activity completes as cancelled, with
        // reason "paused" if passplan is paused then (BD-42).
        transition unresolved first planned accept ContactStop then complete.cancelled;

        state executing {
            doc /* Its task is in progress (TaskStates). */
        }
        transition taskPassed first executing accept c : TaskComplete
            if c.result == ExecutionResult::pass then complete.pass;
        transition taskFailed first executing accept c : TaskComplete
            if c.result == ExecutionResult::fail then complete.fail;
        transition taskCancelled first executing accept c : TaskComplete
            if c.result == ExecutionResult::cancelled then complete.cancelled;

        state complete {
            doc /* Resolved: pass, fail or cancelled, with a reason. */
            state pass;
            state fail;
            state cancelled;
        }
    }

    state def TaskStates {
        doc /* The run of one activity, template or dynamic, in one contact execution
             * (BD-13, BD-35, BD-41). Created when passplan-executive starts the activity, with
             * task.execute already published. The task's execution history is the
             * as-run record. A task has one current execution: the one named in its
             * latest task.execute. Every command-control event below means an event of
             * the current execution; an event with any other execution ID is ignored
             * (BD-56). Requirements: REQ-030, REQ-031, REQ-039, REQ-042. */

        attribute retryChecksPass : Boolean {
            doc /* The pre-start checks pass for a new execution of this task now,
                 * including that it can finish before its bound. An approval already
                 * granted for the task still holds (BD-85). The task's own execution
                 * doesn't count as an earlier one commanding the spacecraft (BD-90).
                 * The spacecraft must be operating: a paused spacecraft starts no new
                 * execution, a retry included (REQ-040, build log D-36). A hold doesn't
                 * count, since a retry is an Operator's request. */
        }

        entry; then starting;

        state starting {
            doc /* task.execute published; waiting for task.begin. */
            entry; then waiting;
            state waiting;
            state stalled {
                doc /* No task.begin within 30 s (BD-43). */
            }
            transition stallStart first waiting accept after 30 [SI::s]
                do action publishStartStall : TaskStallAction then stalled;
        }
        transition begun first starting.waiting accept TaskBegin then running;
        transition begunAfterStall first starting.stalled accept TaskBegin
            do action publishStartRecover : TaskRecoverAction then running;
        transition notBegun first starting accept f : TaskFinish
            if f.result != ExecutionResult::pass then complete.fail;

        state running {
            doc /* A task execution is in progress. */
            entry; then executing;

            state executing {
                doc /* Steps progress k/N. */
            }
            state prompting {
                doc /* The procedure asked for direction. The contact's task sequence
                     * waits; the clock keeps running (BD-20). */
            }
            state stalled {
                doc /* No progress for 30 s. Not a failure (BD-43). */
            }
            transition advance first executing accept TaskAdvance then executing;
            transition watchdog first executing accept after 30 [SI::s]
                do action publishStall : TaskStallAction then stalled;
            transition recover first stalled accept TaskAdvance
                do action publishRecover : TaskRecoverAction then executing;
            transition prompt first executing accept TaskPrompt then prompting;
            transition promptAfterStall first stalled accept TaskPrompt
                do action publishPromptRecover : TaskRecoverAction then prompting;
        }

        // Every cancel of an execution waits for its task.finish in
        // cancelling (BD-57). A task that never began can be cancelled too.
        transition cancelStarting first starting accept CancelCommand
            do action cancelBeforeBegin : TaskCancelAction then cancelling;
        // A retry that fails the checks is refused: the task stays prompting, and
        // the Operator can still answer cancel (BD-85).
        transition retry first running.prompting accept r : PromptRespond
            if r.choice == PromptChoice::retry and retryChecksPass
            do action cancelForRetry : TaskCancelAction then retrying;
        transition cancelResponse first running.prompting accept r : PromptRespond
            if r.choice == PromptChoice::cancel
            do action cancelOnResponse : TaskCancelAction then cancelling;
        transition cancelRunning first running accept CancelCommand
            do action cancelOnCommand : TaskCancelAction then cancelling;
        transition finishPass first running accept f : TaskFinish
            if f.result == ExecutionResult::pass then complete.pass;
        transition finishFail first running accept f : TaskFinish
            if f.result == ExecutionResult::fail then complete.fail;

        state retrying {
            doc /* Prompt answered retry and task.cancel published; waiting for the
                 * current execution's task.finish. The new execution starts
                 * only after it, so a task never has two executions running (BD-56). */
            entry; then waiting;
            state waiting;
            state stalled {
                doc /* The cancel wasn't confirmed within 30 s (BD-43, BD-56). */
            }
            transition stallRetry first waiting accept after 30 [SI::s]
                do action publishRetryStall : TaskStallAction then stalled;
        }
        // Any result confirms that the old execution is over. The checks run again,
        // because the wait may have used up the time the retry needs (BD-85).
        transition retryConfirmed first retrying.waiting accept TaskFinish
            if retryChecksPass do action executeRetry : RetryAction then starting;
        transition retryConfirmedAfterStall first retrying.stalled accept TaskFinish
            if retryChecksPass do action recoverAndRetry : RecoverAndRetryAction then starting;
        transition retryTooLate first retrying accept TaskFinish
            if not retryChecksPass then complete.cancelled;
        // The old execution's task.cancel is already published, so none is sent here.
        transition cancelRetrying first retrying accept CancelCommand then cancelling;

        state cancelling {
            doc /* task.cancel published; waiting for the current execution's
                 * task.finish. The task isn't complete, so nothing else
                 * starts in this contact execution (BD-57). */
            entry; then waiting;
            state waiting;
            state stalled {
                doc /* The cancel wasn't confirmed within 30 s (BD-43, BD-57). */
            }
            transition stallCancel first waiting accept after 30 [SI::s]
                do action publishCancelStall : TaskStallAction then stalled;
        }
        // Any result confirms that the execution is over. If it passed before the
        // cancel took effect, the task passed (BD-60); otherwise it was cancelled.
        transition passedBeforeCancel first cancelling accept f : TaskFinish
            if f.result == ExecutionResult::pass then complete.pass;
        transition cancelConfirmed first cancelling accept f : TaskFinish
            if f.result != ExecutionResult::pass then complete.cancelled;

        // contact.stop ends the wait: no other task of this contact follows (BD-59).
        // It is also the bound of ground tasks (BD-18).
        transition stopStarting first starting accept ContactStop
            do action cancelStartingAtStop : TaskCancelAction then complete.cancelled;
        transition stopRunning first running accept ContactStop
            do action cancelRunningAtStop : TaskCancelAction then complete.cancelled;
        transition stopRetrying first retrying accept ContactStop then complete.cancelled;
        transition stopCancelling first cancelling accept ContactStop then complete.cancelled;

        state complete {
            doc /* Result pass, fail or cancelled, with a reason (the execution's
                 * message, operator cancel, prompt response, or bound reached), and
                 * whether a cancel was left unconfirmed at contact.stop (BD-59).
                 * Cancelled counts as fail in grading (BD-34). Publishes task.complete
                 * to its activity. */
            state pass;
            state fail;
            state cancelled;
        }
    }

    state def TaskExecutionStates {
        doc /* One attempt by command-control to execute a task (BD-35). A retry is a
             * new task execution. A duplicate task.execute with a known execution ID
             * is ignored (REQ-030). Prompt responses don't reach the execution:
             * passplan-executive sends task.cancel for both cancel and retry. On retry it
             * sends a new task.execute only after this execution's
             * task.finish (BD-56). The machine runs in command-control, which owns task
             * executions; passplan-executive keeps a copy of each execution's state,
             * driven by command-control's events (design.md sections 4.1 and 6.3).
             * Every path command-control takes is a transition (BD-104): a prompt with
             * or without a failed step, a run that ends early, too many steps, a script
             * error and a restart. A task.cancel for an execution ID command-control
             * doesn't know creates the machine in requested and fires cancelledEarly at
             * once (message "cancelled before execute"); the ID is kept, so a later
             * task.execute with it is a duplicate and is ignored. */

        attribute lastStep : Boolean { doc /* The verified step was step N. */ }
        attribute recoverable : Boolean { doc /* The procedure can recover from the failed step itself. */ }
        attribute promptDefined : Boolean { doc /* The procedure is written to prompt on this failure. */ }

        entry; then requested;

        state requested {
            doc /* task.execute accepted; fetching the procedure script from
                 * passplan-administrator. Also the first state of an execution that
                 * command-control learns of from a task.cancel (cancelledEarly). */
        }
        transition loaded first requested accept ScriptLoad then running;
        transition unavailable first requested accept ScriptFail then complete.fail;
        transition cancelledEarly first requested accept TaskCancel then complete.cancelled;
        transition interruptedRequested first requested accept ExecutorRestart
            then complete.fail;

        state running {
            entry; then executing;
            state executing {
                doc /* Sending a command and waiting for telemetry to verify it. */
            }
            state prompting {
                doc /* Waiting for passplan-executive to cancel the execution. */
            }
            transition nextStep first executing accept StepVerify
                if not lastStep then executing;
            transition recover first executing accept StepFail
                if recoverable then executing;
            transition prompt first executing accept StepFail
                if not recoverable and promptDefined then prompting;
            transition promptWithoutFailure first executing accept ScriptPrompt
                then prompting;
        }
        transition lastStepVerified first running accept StepVerify
            if lastStep then complete.pass;
        transition failed first running accept StepFail
            if not recoverable and not promptDefined then complete.fail;
        transition endedEarly first running.executing accept RunEnd then complete.fail;
        transition tooManySteps first running.executing accept StepOverrun
            then complete.fail;
        transition scriptError first running.executing accept ScriptError
            then complete.fail;
        transition cancelledRunning first running accept TaskCancel then complete.cancelled;
        transition interruptedRunning first running accept ExecutorRestart
            then complete.fail;

        state complete {
            doc /* task.finish published with pass, fail or cancelled and a message. */
            state pass;
            state fail;
            state cancelled;
        }
    }

    state def DynamicActivityStates {
        doc /* One activity on the dynamic list allocated to a spacecraft (BD-25, BD-26,
             * BD-39, BD-41, BD-52). Tied to no contact; it may be started in several contacts until
             * a task passes. A removal that arrives while its task runs takes effect
             * when the task completes. Requirements: REQ-005, REQ-023, REQ-035,
             * REQ-037, REQ-038, REQ-040, REQ-043. */

        attribute removalRequested : Boolean {
            doc /* An activity.delist arrived while the activity's task was running. */
        }
        attribute spacecraftOperating : Boolean {
            doc /* The PassplanMode of the activity's spacecraft is operating. While it
                 * is paused no task starts, whether automation or an Operator asks
                 * (BD-42, REQ-040). */
        }
        attribute contactAutomated : Boolean {
            doc /* The contact execution in whose dynamic phase the activity is
                 * selected is in active.automated, not held (BD-21, REQ-043). */
        }
        attribute listAutomated : Boolean {
            doc /* The spacecraft's DynamicListMode is automated. In manual, dynamic
                 * activities start only on an Operator's start command (BD-44,
                 * REQ-038). */
        }
        attribute approved : Boolean {
            doc /* The activity is not hazardous, or an Ops Lead granted its approval
                 * for the contact execution in which it would start. Approvals are per
                 * contact: a grant lapses at that contact's contact.stop, and a deny or
                 * a missed deadline keeps the activity from starting in that contact
                 * only. A retry of the same task needs no new approval (BD-85, BD-101,
                 * REQ-023). */
        }

        entry; then listed;

        state listed {
            doc /* On the list; the list order is the priority (BD-53). Projected into
                 * the forecast. After its task fails or is cancelled the activity is
                 * back here, but passplan-executive does not select it again until a later
                 * contact; an Operator may still start it (BD-77). A hazardous activity
                 * whose approval for a contact is denied or missing stays here and isn't
                 * started in that contact: ApprovalDecision and ApprovalDeadline change
                 * only the guard approved, so no transition takes them (BD-101). */
        }
        transition select first listed accept ActivitySelect
            if spacecraftOperating and contactAutomated and listAutomated and approved
            do action executeOnSelect : TaskExecuteAction then executing;
        transition operatorStart first listed accept ActivityStartCommand
            if spacecraftOperating and approved
            do action executeOnCommand : TaskExecuteAction then executing;
        transition removeListed first listed accept ActivityDelist then removed;

        state executing {
            doc /* Its task is in progress (TaskStates). */
        }
        transition removeWhileExecuting first executing accept ActivityDelist
            do action markRemoval : MarkRemovalAction then executing;
        transition passed first executing accept c : TaskComplete
            if c.result == ExecutionResult::pass then removed;
        transition relisted first executing accept c : TaskComplete
            if c.result != ExecutionResult::pass and not removalRequested then listed;
        transition removedAfterTask first executing accept c : TaskComplete
            if c.result != ExecutionResult::pass and removalRequested then removed;

        state removed {
            doc /* Off the list: its task passed (activity.complete is
                 * published, REQ-037, BD-72), or it was removed. */
        }
    }

    state def SpacecraftCommanding {
        doc /* One per spacecraft, across all its contact executions: whether a task
             * execution of scope spacecraft may be commanding it. At most one may at a
             * time (BD-90, REQ-028). Tasks of scope ground are not counted, so ground
             * teardown and setup of two contacts may run at the same time (BD-15). */

        attribute scopeSpacecraft : Boolean {
            doc /* The procedure of the requested execution has scope spacecraft. */
        }
        attribute sameExecution : Boolean {
            doc /* The execution that finished is the one commanding the spacecraft. */
        }

        entry; then free;

        state free {
            doc /* A task of scope spacecraft may start. */
        }
        state commanded {
            doc /* An execution was requested and command-control hasn't reported that it
                 * finished. contact.stop doesn't end this, even though it completes the
                 * task (BD-59): the execution may still be running. */
        }
        transition taken first free accept TaskExecute
            if scopeSpacecraft then commanded;
        transition released first commanded accept TaskFinish
            if sameExecution then free;
    }

    state def PassplanMode {
        doc /* Pause for one spacecraft (BD-22, BD-28, BD-44). One instance per
             * spacecraft; the Ops Lead sets it for a selection of spacecraft, and a
             * transition fires for each selected spacecraft. Running task executions,
             * forced cancels and contact.start/contact.stop are not affected (BD-42).
             * Requirements: REQ-040, REQ-041. */
        entry; then operating;
        state operating { doc /* Tasks may start for this spacecraft. */ }
        state paused { doc /* No task starts for this spacecraft. */ }
        transition pause first operating accept PassplanPause then paused;
        transition resume first paused accept PassplanResume then operating;
    }

    state def DynamicListMode {
        doc /* Who starts one spacecraft's dynamic activities (BD-44, REQ-038). One
             * instance per spacecraft; an Operator sets it for a selection of
             * spacecraft. Template activities run automatically in both. It
             * governs execution only and has no effect on managing the lists in
             * passplan-administrator (BD-52). */
        entry; then automated;
        state automated { doc /* passplan-executive starts dynamic activities itself (skip-ahead). */ }
        state manual { doc /* Dynamic activities start only on an Operator's start command. */ }
        transition toManual first automated accept m : DynamicListModeSet if m.manual then manual;
        transition toAutomated first manual accept m : DynamicListModeSet if not m.manual then automated;
    }

    // ---- Transition effects ----

    action def TaskExecuteAction {
        doc /* Create the activity's task and publish task.execute with a new execution
             * ID. */
        out request : TaskExecute;
    }
    action def TaskCancelAction {
        doc /* Publish task.cancel for the task's current execution. */
        out request : TaskCancel;
    }
    action def RetryAction {
        doc /* The cancelled execution has finished: publish task.execute with a new
             * execution ID for the same task, which becomes its current execution
             * (BD-56). */
        out request : TaskExecute;
    }
    action def RecoverAndRetryAction {
        doc /* As RetryAction, after a stall: publish task.recover, then
             * task.execute. */
        out recovery : TaskRecover;
        out request : TaskExecute;
    }
    action def MarkRemovalAction {
        doc /* Set removalRequested; the running task is not affected (BD-26). */
    }
    action def TaskStallAction {
        doc /* Publish task.stall, once, with what the task is waiting for: begin from
             * starting, advance from running, finish from retrying or cancelling
             * (BD-89). */
        out stall : TaskStall;
    }
    action def TaskRecoverAction {
        doc /* Publish task.recover. */
        out recovery : TaskRecover;
    }

    // ==================================================================
    // Sequences
    // ==================================================================
    // Lifelines are the applications of PassPlanStructure. Kafka and HTTP are
    // the transport and are not shown. contact.start and contact.stop are shown
    // as passplan-executive to passplan-executive because the contact executor that
    // consumes them runs inside passplan-executive (BD-98). passplan-ui consumes the events it needs to show the Operator what is
    // happening, and carries the Operator's requests to the application that handles
    // them (BD-74). One event with several consumers is one message per consumer; a
    // name ending in ForUi is the UI's copy of an event, and has the same trigger as the
    // other copies. A PassplanView message to the Operator marks something that needs
    // their attention; everything else the UI consumes is also available on screen.
    // The UI lists contacts from Mission Planning's schedule and reads a contact's
    // forecast, published in the background on its own topic, only when an Operator opens
    // the contact (BD-76). By default it shows the status of every active contact, from
    // these events and never from a forecast (BD-75).

    occurrence def NominalContact {
        doc /* OS-04: a contact runs without operator action, in three phases (BD-48).
             * It is already scheduled, with its template and dynamic list in place; see
             * UpdateSchedule, UpdateTemplate and AddActivity for those (BD-81).
             * Each phase repeats the same exchange for each of its activities, one at a
             * time; advance repeats for each step. Before or during the contact the Operator may
             * open it in the UI, which then reads its forecast (BD-75, BD-76). */
        part missionPlanning : MissionPlanningEmulator;
        part passplanAdministrator : PassPlanAdministrator;
        part ui : PassPlanUi;
        part passplanExecutive : PassPlanExecutive;
        part commandControl : CommandControlEmulator;
        part operator : SpacecraftOperator;

        message openContact[0..1] of ContactDetailsRequest from operator to ui;
        message forecastForUi[0..1] of ForecastUpdate from passplanExecutive to ui;
        message showForecast[0..1] of PassplanView from ui to operator;
        message open of ContactStart from passplanExecutive to passplanExecutive;
        message openForUi of ContactStart from passplanExecutive to ui;

        occurrence aosPhase {
            doc /* Template activities timed from AOS, in template order. */
            occurrence aosActivity[0..*] {
                message execute of TaskExecute from passplanExecutive to commandControl;
                message executeForUi of TaskExecute from passplanExecutive to ui;
                message begin of TaskBegin from commandControl to passplanExecutive;
                message beginForUi of TaskBegin from commandControl to ui;
                message advance[0..*] of TaskAdvance from commandControl to passplanExecutive;
                message advanceForUi[0..*] of TaskAdvance from commandControl to ui;
                message finish of TaskFinish from commandControl to passplanExecutive;
                message completeForUi of TaskComplete from passplanExecutive to ui;
                first execute then begin;
                first begin then advance;
                first advance then finish;
                first finish then completeForUi;
                first execute then beginForUi;
                first beginForUi then advanceForUi;
            }
        }

        occurrence dynamicPhase {
            doc /* Dynamic activities that fit the dynamic window, in list order
                 * (BD-53). One activity.complete event, sent only when the task
                 * passed, has two consumers: passplan-administrator and Mission Planning
                 * (REQ-037, BD-72). passplan-administrator then sends the shorter list. */
            occurrence dynamicActivity[0..*] {
                message execute of TaskExecute from passplanExecutive to commandControl;
                message executeForUi of TaskExecute from passplanExecutive to ui;
                message begin of TaskBegin from commandControl to passplanExecutive;
                message beginForUi of TaskBegin from commandControl to ui;
                message advance[0..*] of TaskAdvance from commandControl to passplanExecutive;
                message advanceForUi[0..*] of TaskAdvance from commandControl to ui;
                message finish of TaskFinish from commandControl to passplanExecutive;
                message completeForUi of TaskComplete from passplanExecutive to ui;
                message completeForList[0..1] of ActivityComplete from passplanExecutive to passplanAdministrator;
                message completeForPlanning[0..1] of ActivityComplete from passplanExecutive to missionPlanning;
                message shorterList[0..1] of DynamicListUpdate from passplanAdministrator to passplanExecutive;
                message shorterListForUi[0..1] of DynamicListUpdate from passplanAdministrator to ui;
                first execute then begin;
                first begin then advance;
                first advance then finish;
                first finish then completeForUi;
                first execute then beginForUi;
                first beginForUi then advanceForUi;
                first finish then completeForList;
                first completeForList then shorterList;
                first finish then completeForPlanning;
                first completeForList then shorterListForUi;
            }
        }

        occurrence losPhase {
            doc /* Template activities timed from LOS, in template order. */
            occurrence losActivity[0..*] {
                message execute of TaskExecute from passplanExecutive to commandControl;
                message executeForUi of TaskExecute from passplanExecutive to ui;
                message begin of TaskBegin from commandControl to passplanExecutive;
                message beginForUi of TaskBegin from commandControl to ui;
                message advance[0..*] of TaskAdvance from commandControl to passplanExecutive;
                message advanceForUi[0..*] of TaskAdvance from commandControl to ui;
                message finish of TaskFinish from commandControl to passplanExecutive;
                message completeForUi of TaskComplete from passplanExecutive to ui;
                first execute then begin;
                first begin then advance;
                first advance then finish;
                first finish then completeForUi;
                first execute then beginForUi;
                first beginForUi then advanceForUi;
            }
        }

        message close of ContactStop from passplanExecutive to passplanExecutive;
        message closeForUi of ContactStop from passplanExecutive to ui;
        message grade of ContactComplete from passplanExecutive to missionPlanning;
        message gradeForUi of ContactComplete from passplanExecutive to ui;

        // The forecast is published in the background whenever it changes, not
        // because the Operator opened the contact; the UI shows the latest one it has.
        first openContact then showForecast;
        first forecastForUi then showForecast;
        first open then aosPhase;
        first aosPhase then dynamicPhase;
        first dynamicPhase then losPhase;
        first losPhase then close;
        first close then grade;
        first losPhase then closeForUi;
        first close then gradeForUi;
    }

    occurrence def FailedTask {
        doc /* OS-06: a template activity's task fails; the next template activity still starts and
             * the contact will be graded fail (BD-16). */
        part operator : SpacecraftOperator;
        part ui : PassPlanUi;
        part passplanExecutive : PassPlanExecutive;
        part commandControl : CommandControlEmulator;

        message executeTask of TaskExecute from passplanExecutive to commandControl;
        message executeForUi of TaskExecute from passplanExecutive to ui;
        message begin of TaskBegin from commandControl to passplanExecutive;
        message beginForUi of TaskBegin from commandControl to ui;
        message finishFail of TaskFinish from commandControl to passplanExecutive;
        message failedForUi of TaskComplete from passplanExecutive to ui;
        message showFailed of PassplanView from ui to operator;
        message executeNextTask of TaskExecute from passplanExecutive to commandControl;
        message executeNextForUi of TaskExecute from passplanExecutive to ui;

        first executeTask then begin;
        first begin then finishFail;
        first finishFail then failedForUi;
        first failedForUi then showFailed;
        first executeTask then beginForUi;
        first failedForUi then executeNextTask;
        first failedForUi then executeNextForUi;
    }

    occurrence def PromptRetry {
        doc /* OS-15: a procedure prompts and an Operator answers retry. The new
             * execution starts only after command-control reports that the old one
             * finished (BD-56). Answered with
             * cancel instead, passplan-executive sends task.cancel, the task completes as
             * cancelled when the execution finishes, and passplan-executive moves on to the
             * next task (BD-34, BD-57). The prompt
             * goes to the UI, which shows it to the Operator, who answers with
             * prompt.respond (BD-69, BD-80). */
        part operator : SpacecraftOperator;
        part ui : PassPlanUi;
        part passplanExecutive : PassPlanExecutive;
        part commandControl : CommandControlEmulator;

        message begin of TaskBegin from commandControl to passplanExecutive;
        message beginForUi of TaskBegin from commandControl to ui;
        message prompt of TaskPrompt from commandControl to passplanExecutive;
        message promptForUi of TaskPromptNotice from passplanExecutive to ui;
        message showPrompt of PassplanView from ui to operator;
        message answer of PromptRespond from operator to ui;
        message respond of PromptRespond from ui to passplanExecutive;
        message cancelExecution of TaskCancel from passplanExecutive to commandControl;
        message cancelForUi of TaskCancel from passplanExecutive to ui;
        message cancelled of TaskFinish from commandControl to passplanExecutive;
        message retryExecution of TaskExecute from passplanExecutive to commandControl;
        message retryForUi of TaskExecute from passplanExecutive to ui;
        message newBegin of TaskBegin from commandControl to passplanExecutive;
        message newBeginForUi of TaskBegin from commandControl to ui;

        first begin then prompt;
        first prompt then promptForUi;
        first promptForUi then showPrompt;
        first showPrompt then answer;
        first answer then respond;
        first respond then cancelExecution;
        first cancelExecution then cancelled;
        first cancelled then retryExecution;
        first retryExecution then newBegin;
        first respond then cancelForUi;
        first cancelled then retryForUi;
        first retryExecution then newBeginForUi;
    }

    occurrence def OperatorHold {
        doc /* OS-16: an Operator holds a contact execution, cancels the running task,
             * starts a dynamic activity, then resumes. If the dynamic activity's task
             * passes, activity.complete follows as in NominalContact (REQ-037). */
        part missionPlanning : MissionPlanningEmulator;
        part passplanAdministrator : PassPlanAdministrator;
        part operator : SpacecraftOperator;
        part ui : PassPlanUi;
        part passplanExecutive : PassPlanExecutive;
        part commandControl : CommandControlEmulator;

        message askHold of ContactHold from operator to ui;
        message hold of ContactHold from ui to passplanExecutive;
        message heldForUi of ContactHoldNotice from passplanExecutive to ui;
        message showHeld of PassplanView from ui to operator;
        message askCancel of CancelCommand from operator to ui;
        message cancelCommand of CancelCommand from ui to passplanExecutive;
        message cancelExecution of TaskCancel from passplanExecutive to commandControl;
        message cancelForUi of TaskCancel from passplanExecutive to ui;
        message cancelled of TaskFinish from commandControl to passplanExecutive;
        message cancelledForUi of TaskComplete from passplanExecutive to ui;
        message showCancelled of PassplanView from ui to operator;
        message askStart of ActivityStartCommand from operator to ui;
        message startCommand of ActivityStartCommand from ui to passplanExecutive;
        message executeTask of TaskExecute from passplanExecutive to commandControl;
        message executeForUi of TaskExecute from passplanExecutive to ui;
        message begin of TaskBegin from commandControl to passplanExecutive;
        message beginForUi of TaskBegin from commandControl to ui;
        message finish of TaskFinish from commandControl to passplanExecutive;
        message completeForUi of TaskComplete from passplanExecutive to ui;
        message completeForList[0..1] of ActivityComplete from passplanExecutive to passplanAdministrator;
        message completeForPlanning[0..1] of ActivityComplete from passplanExecutive to missionPlanning;
        message shorterList[0..1] of DynamicListUpdate from passplanAdministrator to passplanExecutive;
        message shorterListForUi[0..1] of DynamicListUpdate from passplanAdministrator to ui;
        message askResume of ContactResume from operator to ui;
        message resume of ContactResume from ui to passplanExecutive;
        message automatedForUi of ContactResumeNotice from passplanExecutive to ui;
        message showAutomated of PassplanView from ui to operator;

        first askHold then hold;
        first hold then heldForUi;
        first heldForUi then showHeld;
        first showHeld then askCancel;
        first askCancel then cancelCommand;
        first cancelCommand then cancelExecution;
        first cancelExecution then cancelled;
        first cancelled then cancelledForUi;
        first cancelledForUi then showCancelled;
        first showCancelled then askStart;
        first cancelCommand then cancelForUi;
        first askStart then startCommand;
        first startCommand then executeTask;
        first executeTask then begin;
        first begin then finish;
        first finish then completeForUi;
        first completeForUi then askResume;
        first finish then completeForList;
        first finish then completeForPlanning;
        first completeForList then shorterList;
        first completeForList then shorterListForUi;
        first startCommand then executeForUi;
        first executeTask then beginForUi;
        first askResume then resume;
        first resume then automatedForUi;
        first automatedForUi then showAutomated;
    }

    occurrence def LateStart {
        doc /* BD-17: task B's earliest start passes while task A runs. When A
             * finishes, B starts late because it still fits before its bound. Had B
             * not fit, it would complete as cancelled (reason "no longer fits") without
             * a task.execute. The next forecast shows that it no longer fits, and
             * contact.complete reports it as a result (BD-71, BD-76). */
        part ui : PassPlanUi;
        part passplanExecutive : PassPlanExecutive;
        part commandControl : CommandControlEmulator;

        message executeA of TaskExecute from passplanExecutive to commandControl;
        message executeAForUi of TaskExecute from passplanExecutive to ui;
        message beginA of TaskBegin from commandControl to passplanExecutive;
        message beginAForUi of TaskBegin from commandControl to ui;
        message finishA of TaskFinish from commandControl to passplanExecutive;
        message completeAForUi of TaskComplete from passplanExecutive to ui;
        message executeLate of TaskExecute from passplanExecutive to commandControl;
        message executeLateForUi of TaskExecute from passplanExecutive to ui;
        message beginB of TaskBegin from commandControl to passplanExecutive;
        message beginBForUi of TaskBegin from commandControl to ui;

        first executeA then beginA;
        first beginA then finishA;
        first finishA then completeAForUi;
        first executeA then beginAForUi;
        first completeAForUi then executeLate;
        first executeLate then beginB;
        first completeAForUi then executeLateForUi;
        first executeLate then beginBForUi;
    }

    occurrence def ForcedCancelAtLos {
        doc /* BD-18: a spacecraft task is still running at LOS. passplan-executive cancels it;
             * once command-control reports the execution finished, the task completes as
             * cancelled with reason "bound reached" (BD-57). */
        part operator : SpacecraftOperator;
        part ui : PassPlanUi;
        part passplanExecutive : PassPlanExecutive;
        part commandControl : CommandControlEmulator;

        message executeTask of TaskExecute from passplanExecutive to commandControl;
        message executeForUi of TaskExecute from passplanExecutive to ui;
        message begin of TaskBegin from commandControl to passplanExecutive;
        message beginForUi of TaskBegin from commandControl to ui;
        message cancelAtLos of TaskCancel from passplanExecutive to commandControl;
        message cancelForUi of TaskCancel from passplanExecutive to ui;
        message cancelled of TaskFinish from commandControl to passplanExecutive;
        message cancelledForUi of TaskComplete from passplanExecutive to ui;
        message showCancelled of PassplanView from ui to operator;

        first executeTask then begin;
        first begin then cancelAtLos;
        first cancelAtLos then cancelled;
        first cancelled then cancelledForUi;
        first cancelledForUi then showCancelled;
        first executeTask then beginForUi;
        first begin then cancelForUi;
    }

    occurrence def OverlapRejection {
        doc /* BD-09: a contact schedule has two overlapping contacts for one
             * spacecraft. passplan-executive builds the first and rejects the second. */
        part missionPlanning : MissionPlanningEmulator;
        part operator : SpacecraftOperator;
        part ui : PassPlanUi;
        part passplanExecutive : PassPlanExecutive;

        message schedule of ContactScheduleUpdate from missionPlanning to passplanExecutive;
        message scheduleForUi of ContactScheduleUpdate from missionPlanning to ui;
        message reject of ContactReject from passplanExecutive to missionPlanning;
        message rejectForUi of ContactReject from passplanExecutive to ui;
        message alertForUi of AlertRaise from passplanExecutive to ui;
        message showRejected of PassplanView from ui to operator;

        first schedule then reject;
        first schedule then rejectForUi;
        first schedule then alertForUi;
        first rejectForUi then showRejected;
    }

    occurrence def OverlappingContactWindows {
        doc /* BD-15: contacts 1 and 2 of one spacecraft don't overlap, but their contact
             * windows do. Contact 1's ground teardown (archive-telemetry at LOS) and
             * contact 2's ground setup (gep-check at AOS - 30 s) may run at the same
             * time: the two task.execute messages are not ordered. */
        part ui : PassPlanUi;
        part passplanExecutive : PassPlanExecutive;
        part commandControl : CommandControlEmulator;

        message executeTeardown1 of TaskExecute from passplanExecutive to commandControl;
        message executeTeardown1ForUi of TaskExecute from passplanExecutive to ui;
        message finishTeardown1 of TaskFinish from commandControl to passplanExecutive;
        message completeTeardown1ForUi of TaskComplete from passplanExecutive to ui;
        message close1 of ContactStop from passplanExecutive to passplanExecutive;
        message close1ForUi of ContactStop from passplanExecutive to ui;
        message open2 of ContactStart from passplanExecutive to passplanExecutive;
        message open2ForUi of ContactStart from passplanExecutive to ui;
        message executeSetup2 of TaskExecute from passplanExecutive to commandControl;
        message executeSetup2ForUi of TaskExecute from passplanExecutive to ui;
        message finishSetup2 of TaskFinish from commandControl to passplanExecutive;
        message completeSetup2ForUi of TaskComplete from passplanExecutive to ui;

        first executeTeardown1 then finishTeardown1;
        first finishTeardown1 then completeTeardown1ForUi;
        first completeTeardown1ForUi then close1;
        first completeTeardown1ForUi then close1ForUi;
        first open2 then executeSetup2;
        first executeSetup2 then finishSetup2;
        first finishSetup2 then completeSetup2ForUi;
        first open2 then executeSetup2ForUi;
    }

    occurrence def ManualDynamicList {
        doc /* OS-02, OS-05, BD-51 to BD-53: Mission Planning adds an activity to the end
             * of the dynamic list allocated to a spacecraft; an Operator reorders the
             * list in passplan-administrator, sets manual mode in passplan-executive and starts an
             * activity. The edit doesn't depend on the mode, so the model sets no
             * order between them. */
        part operator : SpacecraftOperator;
        part ui : PassPlanUi;
        part missionPlanning : MissionPlanningEmulator;
        part passplanAdministrator : PassPlanAdministrator;
        part passplanExecutive : PassPlanExecutive;
        part commandControl : CommandControlEmulator;

        message addActivity of ActivityAdd from missionPlanning to passplanAdministrator;
        message longerList of DynamicListUpdate from passplanAdministrator to passplanExecutive;
        message longerListForUi of DynamicListUpdate from passplanAdministrator to ui;
        message askEdit of DynamicListEdit from operator to ui;
        message edit of DynamicListEdit from ui to passplanAdministrator;
        message reorderedList of DynamicListUpdate from passplanAdministrator to passplanExecutive;
        message reorderedListForUi of DynamicListUpdate from passplanAdministrator to ui;
        message askManual of DynamicListModeSet from operator to ui;
        message setManual of DynamicListModeSet from ui to passplanExecutive;
        message manualForUi of OperatorActionRecord from passplanExecutive to ui;
        message askStart of ActivityStartCommand from operator to ui;
        message startCommand of ActivityStartCommand from ui to passplanExecutive;
        message executeTask of TaskExecute from passplanExecutive to commandControl;
        message executeForUi of TaskExecute from passplanExecutive to ui;
        message begin of TaskBegin from commandControl to passplanExecutive;
        message beginForUi of TaskBegin from commandControl to ui;
        message finish of TaskFinish from commandControl to passplanExecutive;
        message completeForUi of TaskComplete from passplanExecutive to ui;
        message completeForList of ActivityComplete from passplanExecutive to passplanAdministrator;
        message completeForPlanning of ActivityComplete from passplanExecutive to missionPlanning;
        message shorterList of DynamicListUpdate from passplanAdministrator to passplanExecutive;
        message shorterListForUi of DynamicListUpdate from passplanAdministrator to ui;

        first addActivity then longerList;
        first addActivity then longerListForUi;
        first longerListForUi then askEdit;
        first askEdit then edit;
        first edit then reorderedList;
        first edit then reorderedListForUi;
        first reorderedListForUi then askStart;
        first askManual then setManual;
        first setManual then manualForUi;
        first manualForUi then askStart;
        first askStart then startCommand;
        first startCommand then executeTask;
        first executeTask then begin;
        first begin then finish;
        first finish then completeForUi;
        first startCommand then executeForUi;
        first executeTask then beginForUi;
        first finish then completeForList;
        first completeForList then shorterList;
        first finish then completeForPlanning;
        first completeForList then shorterListForUi;
    }

    occurrence def RemoveActivity {
        doc /* OS-02, BD-73: an Operator removes an activity that Mission Planning added,
             * before it runs. passplan-administrator tells Mission Planning, which logs it,
             * and sends the shorter list to passplan-executive and the UI. */
        part operator : SpacecraftOperator;
        part ui : PassPlanUi;
        part missionPlanning : MissionPlanningEmulator;
        part passplanAdministrator : PassPlanAdministrator;
        part passplanExecutive : PassPlanExecutive;

        message addActivity of ActivityAdd from missionPlanning to passplanAdministrator;
        message longerList of DynamicListUpdate from passplanAdministrator to passplanExecutive;
        message longerListForUi of DynamicListUpdate from passplanAdministrator to ui;
        message askEdit of DynamicListEdit from operator to ui;
        message edit of DynamicListEdit from ui to passplanAdministrator;
        message removed of ActivityRemove from passplanAdministrator to missionPlanning;
        message shorterList of DynamicListUpdate from passplanAdministrator to passplanExecutive;
        message shorterListForUi of DynamicListUpdate from passplanAdministrator to ui;

        first addActivity then longerList;
        first addActivity then longerListForUi;
        first longerListForUi then askEdit;
        first askEdit then edit;
        first edit then removed;
        first edit then shorterList;
        first edit then shorterListForUi;
    }

    occurrence def PauseAndResume {
        doc /* OS-09, BD-28, BD-44: the Ops Lead pauses passplan for the selected
             * spacecraft (here, the spacecraft of contacts 1 and 2). Contact 1's window ends during
             * the pause with no task run, so it completes skipped. Contact 2 is in
             * progress at resume; its planned template activities follow the late-start
             * rule. */
        part opsLead : OpsLead;
        part ui : PassPlanUi;
        part passplanExecutive : PassPlanExecutive;
        part commandControl : CommandControlEmulator;
        part missionPlanning : MissionPlanningEmulator;

        message askPause of PassplanPause from opsLead to ui;
        message pause of PassplanPause from ui to passplanExecutive;
        message pausedForUi of OperatorActionRecord from passplanExecutive to ui;
        message close1 of ContactStop from passplanExecutive to passplanExecutive;
        message close1ForUi of ContactStop from passplanExecutive to ui;
        message skipped1 of ContactComplete from passplanExecutive to missionPlanning;
        message skipped1ForUi of ContactComplete from passplanExecutive to ui;
        message askResume of PassplanResume from opsLead to ui;
        message resume of PassplanResume from ui to passplanExecutive;
        message resumedForUi of OperatorActionRecord from passplanExecutive to ui;
        message executeLate2 of TaskExecute from passplanExecutive to commandControl;
        message executeLate2ForUi of TaskExecute from passplanExecutive to ui;

        first askPause then pause;
        first pause then pausedForUi;
        first pause then close1;
        first close1 then skipped1;
        first skipped1 then askResume;
        first pause then close1ForUi;
        first close1 then skipped1ForUi;
        first askResume then resume;
        first resume then resumedForUi;
        first resume then executeLate2;
        first resume then executeLate2ForUi;
    }

    occurrence def UpdateSchedule {
        doc /* OS-01, BD-08, BD-81, BD-82: Mission Planning publishes a new contact schedule
             * for one spacecraft, the first of the day or a replan. passplan-executive builds
             * a contact execution for each new contact, updates changed ones and cancels
             * those no longer in the schedule. A contact in progress finishes under the
             * schedule it started with. An overlap is rejected as in OverlapRejection. */
        part missionPlanning : MissionPlanningEmulator;
        part ground : GroundEmulator;
        part ui : PassPlanUi;
        part passplanExecutive : PassPlanExecutive;

        message schedule of ContactScheduleUpdate from missionPlanning to passplanExecutive;
        message scheduleForGround of ContactScheduleUpdate from missionPlanning to ground;
        message scheduleForUi of ContactScheduleUpdate from missionPlanning to ui;
        message forecastForUi of ForecastUpdate from passplanExecutive to ui;

        first schedule then forecastForUi;
    }

    occurrence def UpdateTemplate {
        doc /* OS-13, BD-61, BD-81: a contact template changes in passplan-administrator.
             * passplan-executive re-validates and re-forecasts the upcoming contacts of that
             * contact type (REQ-007); a contact in progress keeps the template it started
             * with. Mission Planning uses the catalog to choose contact types. */
        part missionPlanning : MissionPlanningEmulator;
        part passplanAdministrator : PassPlanAdministrator;
        part ui : PassPlanUi;
        part passplanExecutive : PassPlanExecutive;

        message template of TemplateUpdate from passplanAdministrator to passplanExecutive;
        message templateForPlanning of TemplateUpdate from passplanAdministrator to missionPlanning;
        message forecastForUi of ForecastUpdate from passplanExecutive to ui;

        first template then forecastForUi;
    }

    occurrence def AddActivity {
        doc /* OS-02, BD-51 to BD-53, BD-81: an activity is added to the dynamic list
             * allocated to a spacecraft, by Mission Planning (at the end of the list) or by
             * an Operator (anywhere in it): one of the two, not both. Either way
             * passplan-administrator then publishes the complete list. Mission Planning is
             * not told of an Operator's addition (BD-83). */
        part operator : SpacecraftOperator;
        part ui : PassPlanUi;
        part missionPlanning : MissionPlanningEmulator;
        part passplanAdministrator : PassPlanAdministrator;
        part passplanExecutive : PassPlanExecutive;

        message addActivity[0..1] of ActivityAdd from missionPlanning to passplanAdministrator;
        message askEdit[0..1] of DynamicListEdit from operator to ui;
        message edit[0..1] of DynamicListEdit from ui to passplanAdministrator;
        message longerList of DynamicListUpdate from passplanAdministrator to passplanExecutive;
        message longerListForUi of DynamicListUpdate from passplanAdministrator to ui;
        message forecastForUi of ForecastUpdate from passplanExecutive to ui;

        first askEdit then edit;
        first addActivity then longerList;
        first edit then longerList;
        first addActivity then longerListForUi;
        first edit then longerListForUi;
        first longerList then forecastForUi;
    }

    occurrence def StalledTask {
        doc /* OS-06, BD-43, BD-88, BD-89: a running task makes no progress for 30 s, so
             * passplan-executive publishes task.stall once and the UI warns the Operator.
             * Then the next step completes, passplan-executive publishes task.recover, and
             * the task passes. A stall by itself changes nothing else: the task doesn't
             * fail and nothing is cancelled. */
        part operator : SpacecraftOperator;
        part ui : PassPlanUi;
        part passplanExecutive : PassPlanExecutive;
        part commandControl : CommandControlEmulator;

        message begin of TaskBegin from commandControl to passplanExecutive;
        message beginForUi of TaskBegin from commandControl to ui;
        message stallForUi of TaskStall from passplanExecutive to ui;
        message showStalled of PassplanView from ui to operator;
        message advance of TaskAdvance from commandControl to passplanExecutive;
        message advanceForUi of TaskAdvance from commandControl to ui;
        message recoverForUi of TaskRecover from passplanExecutive to ui;
        message finish of TaskFinish from commandControl to passplanExecutive;
        message completeForUi of TaskComplete from passplanExecutive to ui;

        first begin then stallForUi;
        first stallForUi then showStalled;
        first stallForUi then advance;
        first stallForUi then advanceForUi;
        first advance then recoverForUi;
        first advance then finish;
        first recoverForUi then completeForUi;
        first finish then completeForUi;
    }

    occurrence def ApproveHazardousActivity {
        doc /* OS-07, UC-07, BD-101: approvals are per contact (REQ-023). Contact 1 has a
             * hazardous template activity: passplan-executive requests approval at contact
             * 1's contact.start minus the approval lead time (15 min), the Ops Lead grants
             * it before the deadline (the activity's earliest start), and the activity
             * starts when it falls due. Contact 2 is the spacecraft's next contact, with a
             * hazardous dynamic activity listed: its request gets no decision by contact 2's
             * contact.start, so an alert approval-missing is raised and the activity stays
             * on the list without starting in contact 2; contact 3 gets a new request. A
             * deny would cancel a template activity at once, and keep a dynamic one from
             * starting in that contact (design.md section 4.5). */
        part opsLead : OpsLead;
        part ui : PassPlanUi;
        part passplanExecutive : PassPlanExecutive;
        part commandControl : CommandControlEmulator;

        message request1ForUi of ApprovalRequest from passplanExecutive to ui;
        message showRequest1 of PassplanView from ui to opsLead;
        message askGrant1 of ApprovalDecision from opsLead to ui;
        message grant1 of ApprovalDecision from ui to passplanExecutive;
        message grantedForUi of OperatorActionRecord from passplanExecutive to ui;
        message open1 of ContactStart from passplanExecutive to passplanExecutive;
        message due1 of ActivityDue from passplanExecutive to passplanExecutive;
        message execute1 of TaskExecute from passplanExecutive to commandControl;
        message execute1ForUi of TaskExecute from passplanExecutive to ui;
        message request2ForUi of ApprovalRequest from passplanExecutive to ui;
        message deadline2 of ApprovalDeadline from passplanExecutive to passplanExecutive;
        message alert2ForUi of AlertRaise from passplanExecutive to ui;
        message showAlert2 of PassplanView from ui to opsLead;

        first request1ForUi then showRequest1;
        first showRequest1 then askGrant1;
        first askGrant1 then grant1;
        first grant1 then grantedForUi;
        first grant1 then open1;
        first open1 then due1;
        first due1 then execute1;
        first due1 then execute1ForUi;
        first execute1 then request2ForUi;
        first request2ForUi then deadline2;
        first deadline2 then alert2ForUi;
        first alert2ForUi then showAlert2;
    }

    occurrence def SpcLoadAtRisk {
        doc /* OS-03, UC-03, BD-36, BD-38, BD-107: Mission Planning adds the daily spc-load
             * to the list. Its task fails in the spacecraft's last contact before the day
             * the load covers, so once that contact has stopped, passplan-executive raises
             * load-at-risk and asks Mission Planning for a contact (REQ-012, REQ-045). A
             * new schedule adds one; the load runs there and passes, so it is uploaded and
             * leaves the list, and Mission Planning learns of it from activity.complete.
             * Optionally, the spacecraft then reports the older schedule_version, so the
             * uploaded load isn't active: a second load-at-risk (REQ-011). */
        part operator : SpacecraftOperator;
        part ui : PassPlanUi;
        part missionPlanning : MissionPlanningEmulator;
        part passplanAdministrator : PassPlanAdministrator;
        part passplanExecutive : PassPlanExecutive;
        part commandControl : CommandControlEmulator;

        message addLoad of ActivityAdd from missionPlanning to passplanAdministrator;
        message loadListed of DynamicListUpdate from passplanAdministrator to passplanExecutive;
        message listForUi of DynamicListUpdate from passplanAdministrator to ui;
        message execute1 of TaskExecute from passplanExecutive to commandControl;
        message finish1 of TaskFinish from commandControl to passplanExecutive;
        message failed1ForUi of TaskComplete from passplanExecutive to ui;
        message close1 of ContactStop from passplanExecutive to passplanExecutive;
        message atRiskForUi of AlertRaise from passplanExecutive to ui;
        message showAtRisk of PassplanView from ui to operator;
        message contactRequest of ContactRequest from passplanExecutive to missionPlanning;
        message schedule of ContactScheduleUpdate from missionPlanning to passplanExecutive;
        message open2 of ContactStart from passplanExecutive to passplanExecutive;
        message execute2 of TaskExecute from passplanExecutive to commandControl;
        message finish2 of TaskFinish from commandControl to passplanExecutive;
        message passed2ForUi of TaskComplete from passplanExecutive to ui;
        message uploaded of ActivityComplete from passplanExecutive to missionPlanning;
        message uploadedForAdministrator of ActivityComplete from passplanExecutive to passplanAdministrator;
        message olderVersion[0..1] of SpacecraftState from commandControl to passplanExecutive;
        message notActiveForUi[0..1] of AlertRaise from passplanExecutive to ui;

        first addLoad then loadListed;
        first addLoad then listForUi;
        first loadListed then execute1;
        first execute1 then finish1;
        first finish1 then failed1ForUi;
        first finish1 then close1;
        first close1 then atRiskForUi;
        first atRiskForUi then showAtRisk;
        first close1 then contactRequest;
        first contactRequest then schedule;
        first schedule then open2;
        first open2 then execute2;
        first execute2 then finish2;
        first finish2 then passed2ForUi;
        first finish2 then uploaded;
        first finish2 then uploadedForAdministrator;
        first finish2 then olderVersion;
        first olderVersion then notActiveForUi;
    }

    occurrence def MissedOrShortContact {
        doc /* OS-11, UC-11, BD-30: the link drops before LOS (the ground fault
             * drop-early). passplan-executive keeps to the scheduled times: the ground's
             * AOS and LOS are recorded and shown, not acted on. The spacecraft task
             * running when the link drops fails when its command isn't verified within
             * 30 s; later spacecraft tasks fail the same way or are cancelled at LOS
             * (REQ-039); ground tasks still run. At contact.stop the contact is graded
             * fail (REQ-047). With no link at all (no-link) there is no
             * signal.acquire or signal.lose and every spacecraft task fails. */
        part operator : SpacecraftOperator;
        part ui : PassPlanUi;
        part missionPlanning : MissionPlanningEmulator;
        part ground : GroundEmulator;
        part passplanExecutive : PassPlanExecutive;
        part commandControl : CommandControlEmulator;

        message open of ContactStart from passplanExecutive to passplanExecutive;
        message acquire of ContactStatus from ground to passplanExecutive;
        message acquireForUi of ContactStatus from ground to ui;
        message execute of TaskExecute from passplanExecutive to commandControl;
        message executeForUi of TaskExecute from passplanExecutive to ui;
        message lose of ContactStatus from ground to passplanExecutive;
        message loseForUi of ContactStatus from ground to ui;
        message finishFail of TaskFinish from commandControl to passplanExecutive;
        message failedForUi of TaskComplete from passplanExecutive to ui;
        message showFailed of PassplanView from ui to operator;
        message close of ContactStop from passplanExecutive to passplanExecutive;
        message graded of ContactComplete from passplanExecutive to missionPlanning;
        message gradedForUi of ContactComplete from passplanExecutive to ui;

        first open then acquire;
        first open then acquireForUi;
        first acquire then execute;
        first acquire then executeForUi;
        first execute then lose;
        first execute then loseForUi;
        first lose then finishFail;
        first finishFail then failedForUi;
        first failedForUi then showFailed;
        first finishFail then close;
        first close then graded;
        first close then gradedForUi;
    }

    occurrence def RestartReconciliation {
        doc /* REQ-062, REQ-705, CAP-11: passplan-executive restarts while a task
             * execution is open. It reloads its state from PostgreSQL, continues each
             * topic from its saved position, applies contact times that passed while it
             * was down, and asks command-control for each execution it still thinks open
             * (GET /v1/executions/{id} over ExecutionQueryApi). One that finished while it
             * was down is applied as its task.finish: the task completes, and the
             * spacecraft's next task can start. One still running stays open; its events
             * arrive from Kafka as usual, and applying one again changes nothing. If
             * command-control doesn't answer, the execution stays open and the watchdog
             * covers it (REQ-031). */
        part ui : PassPlanUi;
        part passplanExecutive : PassPlanExecutive;
        part commandControl : CommandControlEmulator;

        message executionRecord of TaskExecutionRecord from commandControl to passplanExecutive;
        message completeForUi[0..1] of TaskComplete from passplanExecutive to ui;
        message executeNext[0..1] of TaskExecute from passplanExecutive to commandControl;
        message executeNextForUi[0..1] of TaskExecute from passplanExecutive to ui;
        message finish[0..1] of TaskFinish from commandControl to passplanExecutive;
        message finishedForUi[0..1] of TaskComplete from passplanExecutive to ui;

        first executionRecord then completeForUi;
        first completeForUi then executeNext;
        first completeForUi then executeNextForUi;
        first executionRecord then finish;
        first finish then finishedForUi;
    }
}
