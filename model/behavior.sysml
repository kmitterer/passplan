package PassPlanBehavior {
    doc /* Behavior of contact and task execution: the events that drive the system,
         * the state machines that react to them, and the key sequences. Written from
         * docs/behavior-decisions.md (BD-01 to BD-55) and CONOPS rev. 7.
         * Terms (BD-35): a procedure is the static script in command-control (C2);
         * a task is an instance of a procedure call (procedure, arguments,
         * constraints, timing); a task execution is one attempt by C2 to execute a
         * task. Cancel is the one word for ending a task early (BD-34).
         * Events are verbs and states are adjectives (BD-04). Each event is an item
         * that specializes the structure item that carries it, so the event catalog
         * (event, producer, consumers, carrier) can be read from this package.
         * Which events share a Kafka topic is decided after the catalog. */

    private import ScalarValues::*;
    private import PassPlanStructure::*;

    // ==================================================================
    // Events
    // ==================================================================

    // ---- Planning inputs (Mission Planning, passplan-administrator) ----

    item def ContactScheduleUpdate :> ContactSchedule {
        doc /* contact-schedule.update: a new contact schedule version for one spacecraft.
             * Producer: Mission Planning. passplan-executive builds, updates or cancels contact
             * executions from it (REQ-002, BD-08). */
    }
    item def TemplateUpdate :> ContactTemplate {
        doc /* template.update: passplan-administrator created or changed a contact template
             * (BD-61). */
    }
    item def ProcedureUpdate :> ProcedureCatalogChange {
        doc /* procedure.update: passplan-administrator created or changed a procedure
             * (BD-61). */
    }
    item def ActivityAdd :> DynamicActivity {
        doc /* activity.add: Mission Planning adds one dynamic activity for one
             * spacecraft. passplan-administrator puts it at the end of the dynamic list
             * allocated to that spacecraft (first in, first out), in either
             * DynamicListMode (BD-52, BD-53, REQ-102). */
    }
    item def ActivityRemove :> ActivityRemoval {
        doc /* activity.remove: passplan-administrator reports that an Operator or external
             * automation removed an activity from a dynamic list. Mission Planning logs
             * it (BD-73, REQ-105). Not sent when a completed activity is dropped. */
    }
    item def DynamicListUpdate :> DynamicList {
        doc /* dynamic-list.update: the complete dynamic list allocated to one
             * spacecraft, sent by passplan-administrator to passplan-executive after every change
             * (BD-51, REQ-005, REQ-102). */
    }
    item def DynamicListEdit :> OperatorAction {
        doc /* dynamic-list.edit: an Operator or external automation adds, removes or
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
    item def ContactReject :> ContactExecutionStatus {
        doc /* contact.reject: the contact overlaps the previous contact of the same
             * spacecraft (AOS2 - LOS1 < minimum gap) and is rejected (BD-09, REQ-009). */
    }
    item def ContactComplete :> ContactExecutionStatus {
        doc /* contact.complete: at contact.stop passplan-executive reports the contact's
             * grade to Mission Planning, with the contact ID Mission Planning assigned
             * and the result and reason of every template activity, including those
             * that never started (BD-12, BD-42, BD-68, BD-71, REQ-047). */
        attribute result : ContactResult;
    }
    enum def ContactResult {
        doc /* Result of a contact execution (BD-10, BD-28). */
        enum pass;
        enum fail;
        enum skipped;
    }
    item def ContactCancel :> ContactSchedule {
        doc /* contact.cancel: a newer contact schedule no longer contains a scheduled
             * contact. Derived by passplan-executive from ContactScheduleUpdate (BD-08). */
    }
    item def ContactHold :> OperatorAction {
        doc /* contact.hold: an Operator switches one active contact execution out of
             * automated task execution (BD-21, BD-34, REQ-043). */
    }
    item def ContactResume :> OperatorAction {
        doc /* contact.resume: the Operator hands a held contact execution back to
             * automation (BD-21). */
    }

    // ---- Activities and tasks (passplan-executive) ----

    item def ActivityDue {
        doc /* activity.due: internal to passplan-executive. A template activity reached its
             * earliest start and the task before it has completed (BD-27, BD-41).
             * An activity timed from LOS is due only in the LOS phase (BD-48).
             * Pre-start checks run now. */
    }
    item def ActivitySelect {
        doc /* activity.select: internal to passplan-executive, in the dynamic phase only
             * (BD-48). The dynamic activity is the first in list order that fits the
             * dynamic window and passes the pre-start checks (BD-25, BD-39, BD-41,
             * BD-53). An expired spc-load never passes them (BD-54). */
    }
    item def ActivityStartCommand :> OperatorAction {
        doc /* Operator command start: start a planned template activity or a dynamic
             * activity in a held contact execution, or a dynamic activity in manual
             * mode (BD-21, REQ-038, REQ-044). Pre-start checks still apply (BA-06),
             * so an expired spc-load is refused (BD-54). */
    }
    item def CancelCommand :> OperatorAction {
        doc /* Operator command cancel: cancel the running task, or a planned template
             * activity, of a held contact execution (BD-21, BD-34). passplan-executive also
             * cancels a task internally at its bound (BD-18, REQ-039). */
    }
    item def ActivityDelist {
        doc /* activity.delist: internal to passplan-executive. A new dynamic list from
             * passplan-administrator no longer contains the activity, because an operator
             * or automation removed it (BD-26, BD-51, BD-53, REQ-005). */
    }
    item def ActivityComplete :> ContactExecutionStatus {
        doc /* activity.complete: published by passplan-executive, once, when a dynamic
             * activity's task passes, with the unique activity ID. passplan-administrator
             * drops the activity from the list; Mission Planning learns that it is
             * done, e.g. that an SPC load is on board (BD-72, REQ-037). */
    }
    item def TaskComplete :> ContactExecutionStatus {
        doc /* task.complete: published by passplan-executive, with its other task events, when
             * an activity's task completes; also moves the activity on (BD-58).
             * The task record for the archive and observers; passplan-administrator and
             * Mission Planning use activity.complete instead (BD-72). */
        attribute result : ExecutionResult;
    }
    item def TaskPromptNotice :> ContactExecutionStatus {
        doc /* task.prompt: published by passplan-executive when it receives
             * command-control's task.prompt, so that external automation can answer
             * (BD-20, BD-69, REQ-042). */
    }
    item def PromptRespond :> OperatorAction {
        doc /* prompt.respond: an Operator or external automation answers a prompt with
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
             * arguments, SCID) (BD-23, BD-32, BD-35, REQ-030). */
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
    }
    item def TaskFinish :> TaskExecutionStatus {
        doc /* task.finish: the task execution finished with a result and a
             * descriptive message. */
        attribute result : ExecutionResult;
    }
    enum def ExecutionResult {
        doc /* Result of a task execution, and of a task (BD-34). */
        enum pass;
        enum fail;
        enum cancelled;
    }
    item def ExecutionStall :> ContactExecutionStatus {
        doc /* execution.stall: published once by passplan-executive when a task becomes stalled:
             * no progress for 30 s, no task.begin within 30 s, or no
             * confirmation of a cancel within 30 s (BD-43, BD-56, BD-57, REQ-031). */
    }
    item def ExecutionRecover :> ContactExecutionStatus {
        doc /* execution.recover: published by passplan-executive when a stalled task makes
             * progress again (BD-43), or when a late confirmation lets a retry go ahead
             * (BD-56). */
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

    // ==================================================================
    // State machines
    // ==================================================================

    state def ContactExecutionStates {
        doc /* passplan-executive's run of one contact (BD-10). Created in scheduled when the
             * contact first appears in a contact schedule. One instance per contact.
             * Owned by the contact executor in passplan-executive (where it runs is O-3).
             * Requirements: REQ-009, REQ-036, REQ-041, REQ-043, REQ-047. */

        attribute pausedWithNoTaskRun : Boolean {
            doc /* The contact's spacecraft was paused (PassplanMode) when contact.stop
                 * arrived and no task ran in this contact execution (BD-28, BD-31,
                 * BD-44). */
        }
        attribute gradedPass : Boolean {
            doc /* Grade at contact.stop: every task that ran passed, no task completed
                 * as cancelled, and at least one task ran or the template has no tasks
                 * (BD-12, BD-34, REQ-047). */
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
            doc /* Overlapped the previous contact of the same spacecraft (BD-09). */
        }
        state cancelled {
            doc /* Removed by a newer contact schedule before it started. */
        }
    }

    state def TemplateActivityStates {
        doc /* One template activity in one contact execution (BD-41). Exists from the
             * moment its contact execution is built and must be resolved by
             * contact.stop. Its result is its task's result, or cancelled if no task
             * ran (counts as fail, BD-34). Requirements: REQ-024, REQ-033, REQ-041,
             * REQ-044, REQ-047. */

        attribute checksPass : Boolean {
            doc /* Pre-start checks pass: constraints, approval, scope bounds and
                 * time fit (REQ-021 to REQ-023, REQ-026), including the late-start fit
                 * (BD-17). */
        }

        entry; then planned;

        state planned {
            doc /* Waiting for its earliest start, for the task before it, or (when the
                 * contact is held) for an Operator. Shown in the forecast. */
        }
        transition due first planned accept ActivityDue
            if checksPass do action executeOnDue : TaskExecuteAction then executing;
        transition dueFailsChecks first planned accept ActivityDue
            if not checksPass then complete.cancelled;
        transition operatorStart first planned accept ActivityStartCommand
            if checksPass do action executeOnCommand : TaskExecuteAction then executing;
        transition operatorCancel first planned accept CancelCommand then complete.cancelled;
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

        entry; then starting;

        state starting {
            doc /* task.execute published; waiting for task.begin. */
            entry; then waiting;
            state waiting;
            state stalled {
                doc /* No task.begin within 30 s (BD-43). */
            }
            transition stallStart first waiting accept after 30 [SI::s]
                do action publishStartStall : ExecutionStallAction then stalled;
        }
        transition begun first starting.waiting accept TaskBegin then running;
        transition begunAfterStall first starting.stalled accept TaskBegin
            do action publishStartRecover : ExecutionRecoverAction then running;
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
                do action publishStall : ExecutionStallAction then stalled;
            transition recover first stalled accept TaskAdvance
                do action publishRecover : ExecutionRecoverAction then executing;
            transition prompt first executing accept TaskPrompt then prompting;
            transition promptAfterStall first stalled accept TaskPrompt
                do action publishPromptRecover : ExecutionRecoverAction then prompting;
        }

        // Every cancel of an execution waits for its task.finish in
        // cancelling (BD-57). A task that never began can be cancelled too.
        transition cancelStarting first starting accept CancelCommand
            do action cancelBeforeBegin : TaskCancelAction then cancelling;
        transition retry first running.prompting accept r : PromptRespond
            if r.choice == PromptChoice::retry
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
                do action publishRetryStall : ExecutionStallAction then stalled;
        }
        // Any result confirms that the old execution is over.
        transition retryConfirmed first retrying.waiting accept TaskFinish
            do action executeRetry : RetryAction then starting;
        transition retryConfirmedAfterStall first retrying.stalled accept TaskFinish
            do action recoverAndRetry : RecoverAndRetryAction then starting;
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
                do action publishCancelStall : ExecutionStallAction then stalled;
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
             * task.finish (BD-56). */

        attribute lastStep : Boolean { doc /* The verified step was step N. */ }
        attribute recoverable : Boolean { doc /* The procedure can recover from the failed step itself. */ }
        attribute promptDefined : Boolean { doc /* The procedure is written to prompt on this failure. */ }

        entry; then requested;

        state requested {
            doc /* task.execute accepted; fetching the procedure script from
                 * passplan-administrator. */
        }
        transition loaded first requested accept ScriptLoad then running;
        transition unavailable first requested accept ScriptFail then complete.fail;
        transition cancelledEarly first requested accept TaskCancel then complete.cancelled;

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
        }
        transition lastStepVerified first running accept StepVerify
            if lastStep then complete.pass;
        transition failed first running accept StepFail
            if not recoverable and not promptDefined then complete.fail;
        transition cancelledRunning first running accept TaskCancel then complete.cancelled;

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
             * when the task completes. Requirements: REQ-005, REQ-035,
             * REQ-037. */

        attribute removalRequested : Boolean {
            doc /* An activity.delist arrived while the activity's task was running. */
        }

        entry; then listed;

        state listed {
            doc /* On the list; the list order is the priority (BD-53). Projected into
                 * the forecast. */
        }
        transition select first listed accept ActivitySelect
            do action executeOnSelect : TaskExecuteAction then executing;
        transition operatorStart first listed accept ActivityStartCommand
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
        doc /* As RetryAction, after a stall: publish execution.recover, then
             * task.execute. */
        out recovery : ExecutionRecover;
        out request : TaskExecute;
    }
    action def MarkRemovalAction {
        doc /* Set removalRequested; the running task is not affected (BD-26). */
    }
    action def ExecutionStallAction {
        doc /* Publish execution.stall. */
        out stall : ExecutionStall;
    }
    action def ExecutionRecoverAction {
        doc /* Publish execution.recover. */
        out recovery : ExecutionRecover;
    }

    // ==================================================================
    // Sequences
    // ==================================================================
    // Lifelines are the applications of PassPlanStructure. Kafka and HTTP are
    // the transport and are not shown. contact.start and contact.stop are shown
    // as passplan-executive to passplan-executive because the contact executor's location is open
    // (O-3). Status events from passplan-executive are shown to Mission Planning and the
    // operator (via the UI) where they matter.

    occurrence def NominalContact {
        doc /* OS-04: a contact runs without operator action, in three phases (BD-48).
             * Each phase repeats the same exchange for each of its activities, one at a
             * time; advance repeats for each step. */
        part missionPlanning : MissionPlanningEmulator;
        part passplanAdministrator : PassPlanAdministrator;
        part passplanExecutive : PassPlanExecutive;
        part commandControl : CommandControlEmulator;

        message schedule of ContactScheduleUpdate from missionPlanning to passplanExecutive;
        message template of TemplateUpdate from passplanAdministrator to passplanExecutive;
        message addActivity of ActivityAdd from missionPlanning to passplanAdministrator;
        message dynamicList of DynamicListUpdate from passplanAdministrator to passplanExecutive;
        message open of ContactStart from passplanExecutive to passplanExecutive;

        occurrence aosPhase {
            doc /* Template activities timed from AOS, in template order. */
            occurrence aosActivity[0..*] {
                message execute of TaskExecute from passplanExecutive to commandControl;
                message begin of TaskBegin from commandControl to passplanExecutive;
                message advance[0..*] of TaskAdvance from commandControl to passplanExecutive;
                message finish of TaskFinish from commandControl to passplanExecutive;
                message taskStatus of TaskComplete from passplanExecutive to passplanExecutive;
                first execute then begin;
                first begin then advance;
                first advance then finish;
                first finish then taskStatus;
            }
        }

        occurrence dynamicPhase {
            doc /* Dynamic activities that fit the dynamic window, in list order
                 * (BD-53). One activity.complete event, sent only when the task
                 * passed, has two consumers: passplan-administrator and Mission Planning
                 * (REQ-037, BD-72). */
            occurrence dynamicActivity[0..*] {
                message execute of TaskExecute from passplanExecutive to commandControl;
                message begin of TaskBegin from commandControl to passplanExecutive;
                message advance[0..*] of TaskAdvance from commandControl to passplanExecutive;
                message finish of TaskFinish from commandControl to passplanExecutive;
                message taskStatus of TaskComplete from passplanExecutive to passplanExecutive;
                message completeForList[0..1] of ActivityComplete from passplanExecutive to passplanAdministrator;
                message completeForPlanning[0..1] of ActivityComplete from passplanExecutive to missionPlanning;
                first execute then begin;
                first begin then advance;
                first advance then finish;
                first finish then taskStatus;
                first taskStatus then completeForList;
                first taskStatus then completeForPlanning;
            }
        }

        occurrence losPhase {
            doc /* Template activities timed from LOS, in template order. */
            occurrence losActivity[0..*] {
                message execute of TaskExecute from passplanExecutive to commandControl;
                message begin of TaskBegin from commandControl to passplanExecutive;
                message advance[0..*] of TaskAdvance from commandControl to passplanExecutive;
                message finish of TaskFinish from commandControl to passplanExecutive;
                message taskStatus of TaskComplete from passplanExecutive to passplanExecutive;
                first execute then begin;
                first begin then advance;
                first advance then finish;
                first finish then taskStatus;
            }
        }

        message close of ContactStop from passplanExecutive to passplanExecutive;
        message grade of ContactComplete from passplanExecutive to missionPlanning;

        first schedule then template;
        first template then open;
        first addActivity then dynamicList;
        first dynamicList then open;
        first open then aosPhase;
        first aosPhase then dynamicPhase;
        first dynamicPhase then losPhase;
        first losPhase then close;
        first close then grade;
    }

    occurrence def FailedTask {
        doc /* OS-06: a template activity's task fails; the next template activity still starts and
             * the contact will be graded fail (BD-16). */
        part passplanExecutive : PassPlanExecutive;
        part commandControl : CommandControlEmulator;
        part operator : SpacecraftOperator;

        message executeTask of TaskExecute from passplanExecutive to commandControl;
        message begin of TaskBegin from commandControl to passplanExecutive;
        message finishFail of TaskFinish from commandControl to passplanExecutive;
        message taskFailed of ContactExecutionStatus from passplanExecutive to operator;
        message taskFailedRecord of TaskComplete from passplanExecutive to passplanExecutive;
        message executeNextTask of TaskExecute from passplanExecutive to commandControl;

        first executeTask then begin;
        first begin then finishFail;
        first finishFail then taskFailed;
        first finishFail then taskFailedRecord;
        first taskFailed then executeNextTask;
    }

    occurrence def PromptRetry {
        doc /* OS-15: a procedure prompts and an Operator answers retry. The new
             * execution starts only after command-control reports that the old one
             * finished (BD-56). Answered with
             * cancel instead, passplan-executive sends task.cancel, the task completes as
             * cancelled when the execution finishes, and passplan-executive moves on to the
             * next task (BD-34, BD-57). The prompt
             * goes to the Operator and to external automation, and either may answer
             * with prompt.respond (BD-69); here the Operator does. */
        part automation : ExternalAutomation;
        part passplanExecutive : PassPlanExecutive;
        part commandControl : CommandControlEmulator;
        part operator : SpacecraftOperator;

        message begin of TaskBegin from commandControl to passplanExecutive;
        message prompt of TaskPrompt from commandControl to passplanExecutive;
        message showPrompt of ContactExecutionStatus from passplanExecutive to operator;
        message publishPrompt of TaskPromptNotice from passplanExecutive to automation;
        message respond of PromptRespond from operator to passplanExecutive;
        message cancelExecution of TaskCancel from passplanExecutive to commandControl;
        message cancelled of TaskFinish from commandControl to passplanExecutive;
        message retryExecution of TaskExecute from passplanExecutive to commandControl;
        message newBegin of TaskBegin from commandControl to passplanExecutive;

        first begin then prompt;
        first prompt then showPrompt;
        first prompt then publishPrompt;
        first showPrompt then respond;
        first respond then cancelExecution;
        first cancelExecution then cancelled;
        first cancelled then retryExecution;
        first retryExecution then newBegin;
    }

    occurrence def OperatorHold {
        doc /* OS-16: an Operator holds a contact execution, cancels the running task,
             * starts a dynamic activity, then resumes. */
        part passplanExecutive : PassPlanExecutive;
        part commandControl : CommandControlEmulator;
        part operator : SpacecraftOperator;

        message hold of ContactHold from operator to passplanExecutive;
        message heldStatus of ContactExecutionStatus from passplanExecutive to operator;
        message cancelCommand of CancelCommand from operator to passplanExecutive;
        message cancelExecution of TaskCancel from passplanExecutive to commandControl;
        message cancelled of TaskFinish from commandControl to passplanExecutive;
        message startCommand of ActivityStartCommand from operator to passplanExecutive;
        message executeTask of TaskExecute from passplanExecutive to commandControl;
        message begin of TaskBegin from commandControl to passplanExecutive;
        message finish of TaskFinish from commandControl to passplanExecutive;
        message resume of ContactResume from operator to passplanExecutive;
        message automatedStatus of ContactExecutionStatus from passplanExecutive to operator;

        first hold then heldStatus;
        first heldStatus then cancelCommand;
        first cancelCommand then cancelExecution;
        first cancelExecution then cancelled;
        first cancelled then startCommand;
        first startCommand then executeTask;
        first executeTask then begin;
        first begin then finish;
        first finish then resume;
        first resume then automatedStatus;
    }

    occurrence def LateStart {
        doc /* BD-17: task B's earliest start passes while task A runs. When A
             * finishes, B starts late because it still fits before its bound. Had it
             * not fit, B would complete as cancelled (reason "no longer fits") without
             * a task.execute. */
        part passplanExecutive : PassPlanExecutive;
        part commandControl : CommandControlEmulator;

        message executeA of TaskExecute from passplanExecutive to commandControl;
        message beginA of TaskBegin from commandControl to passplanExecutive;
        message finishA of TaskFinish from commandControl to passplanExecutive;
        message executeLate of TaskExecute from passplanExecutive to commandControl;
        message beginB of TaskBegin from commandControl to passplanExecutive;

        first executeA then beginA;
        first beginA then finishA;
        first finishA then executeLate;
        first executeLate then beginB;
    }

    occurrence def ForcedCancelAtLos {
        doc /* BD-18: a spacecraft task is still running at LOS. passplan-executive cancels it;
             * once command-control reports the execution finished, the task completes as
             * cancelled with reason "bound reached" (BD-57). */
        part passplanExecutive : PassPlanExecutive;
        part commandControl : CommandControlEmulator;
        part operator : SpacecraftOperator;

        message executeTask of TaskExecute from passplanExecutive to commandControl;
        message begin of TaskBegin from commandControl to passplanExecutive;
        message cancelAtLos of TaskCancel from passplanExecutive to commandControl;
        message cancelled of TaskFinish from commandControl to passplanExecutive;
        message taskCancelled of ContactExecutionStatus from passplanExecutive to operator;

        first executeTask then begin;
        first begin then cancelAtLos;
        first cancelAtLos then cancelled;
        first cancelled then taskCancelled;
    }

    occurrence def OverlapRejection {
        doc /* BD-09: a contact schedule has two overlapping contacts for one
             * spacecraft. passplan-executive builds the first and rejects the second. */
        part missionPlanning : MissionPlanningEmulator;
        part passplanExecutive : PassPlanExecutive;
        part operator : SpacecraftOperator;

        message schedule of ContactScheduleUpdate from missionPlanning to passplanExecutive;
        message reject of ContactReject from passplanExecutive to missionPlanning;
        message rejectShown of ContactReject from passplanExecutive to operator;

        first schedule then reject;
        first schedule then rejectShown;
    }

    occurrence def OverlappingContactWindows {
        doc /* BD-15: contacts 1 and 2 of one spacecraft don't overlap, but their contact
             * windows do. Contact 1's ground teardown (archive-telemetry at LOS) and
             * contact 2's ground setup (gep-check at AOS - 30 s) may run at the same
             * time: the two task.execute messages are not ordered. */
        part passplanExecutive : PassPlanExecutive;
        part commandControl : CommandControlEmulator;

        message open2 of ContactStart from passplanExecutive to passplanExecutive;
        message executeTeardown1 of TaskExecute from passplanExecutive to commandControl;
        message executeSetup2 of TaskExecute from passplanExecutive to commandControl;
        message finishTeardown1 of TaskFinish from commandControl to passplanExecutive;
        message finishSetup2 of TaskFinish from commandControl to passplanExecutive;
        message close1 of ContactStop from passplanExecutive to passplanExecutive;

        first open2 then executeSetup2;
        first executeTeardown1 then finishTeardown1;
        first executeSetup2 then finishSetup2;
        first finishTeardown1 then close1;
    }

    occurrence def ManualDynamicList {
        doc /* OS-02, OS-05, BD-51 to BD-53: Mission Planning adds an activity to the end
             * of the dynamic list allocated to a spacecraft; an Operator reorders the
             * list in passplan-administrator, sets manual mode in passplan-executive and starts an
             * activity. The edit doesn't depend on the mode, so the model sets no
             * order between them. */
        part operator : SpacecraftOperator;
        part missionPlanning : MissionPlanningEmulator;
        part passplanAdministrator : PassPlanAdministrator;
        part passplanExecutive : PassPlanExecutive;
        part commandControl : CommandControlEmulator;

        message addActivity of ActivityAdd from missionPlanning to passplanAdministrator;
        message longerList of DynamicListUpdate from passplanAdministrator to passplanExecutive;
        message edit of DynamicListEdit from operator to passplanAdministrator;
        message reorderedList of DynamicListUpdate from passplanAdministrator to passplanExecutive;
        message setManual of DynamicListModeSet from operator to passplanExecutive;
        message startCommand of ActivityStartCommand from operator to passplanExecutive;
        message executeTask of TaskExecute from passplanExecutive to commandControl;
        message begin of TaskBegin from commandControl to passplanExecutive;
        message finish of TaskFinish from commandControl to passplanExecutive;
        message taskStatus of TaskComplete from passplanExecutive to passplanExecutive;
        message completeForList of ActivityComplete from passplanExecutive to passplanAdministrator;
        message completeForPlanning of ActivityComplete from passplanExecutive to missionPlanning;
        message shorterList of DynamicListUpdate from passplanAdministrator to passplanExecutive;

        first addActivity then longerList;
        first longerList then edit;
        first edit then reorderedList;
        first reorderedList then startCommand;
        first setManual then startCommand;
        first startCommand then executeTask;
        first executeTask then begin;
        first begin then finish;
        first finish then taskStatus;
        first taskStatus then completeForList;
        first taskStatus then completeForPlanning;
        first completeForList then shorterList;
    }

    occurrence def RemoveActivity {
        doc /* OS-02, BD-73: an Operator removes an activity that Mission Planning added,
             * before it runs. passplan-administrator tells Mission Planning, which logs it,
             * and sends the shorter list to passplan-executive. */
        part operator : SpacecraftOperator;
        part missionPlanning : MissionPlanningEmulator;
        part passplanAdministrator : PassPlanAdministrator;
        part passplanExecutive : PassPlanExecutive;

        message addActivity of ActivityAdd from missionPlanning to passplanAdministrator;
        message longerList of DynamicListUpdate from passplanAdministrator to passplanExecutive;
        message edit of DynamicListEdit from operator to passplanAdministrator;
        message removed of ActivityRemove from passplanAdministrator to missionPlanning;
        message shorterList of DynamicListUpdate from passplanAdministrator to passplanExecutive;

        first addActivity then longerList;
        first longerList then edit;
        first edit then removed;
        first edit then shorterList;
    }

    occurrence def PauseAndResume {
        doc /* OS-09, BD-28, BD-44: the Ops Lead pauses passplan for the selected
             * spacecraft (here, the spacecraft of contacts 1 and 2). Contact 1's window ends during
             * the pause with no task run, so it completes skipped. Contact 2 is in
             * progress at resume; its planned template activities follow the late-start
             * rule. */
        part opsLead : OpsLead;
        part passplanExecutive : PassPlanExecutive;
        part commandControl : CommandControlEmulator;
        part missionPlanning : MissionPlanningEmulator;

        message pause of PassplanPause from opsLead to passplanExecutive;
        message close1 of ContactStop from passplanExecutive to passplanExecutive;
        message skipped1 of ContactComplete from passplanExecutive to missionPlanning;
        message resume of PassplanResume from opsLead to passplanExecutive;
        message executeLate2 of TaskExecute from passplanExecutive to commandControl;

        first pause then close1;
        first close1 then skipped1;
        first skipped1 then resume;
        first resume then executeLate2;
    }
}
