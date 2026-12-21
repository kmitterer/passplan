package PassPlanBehavior {
    doc /* Behavior of contact and task execution: the events that drive the system,
         * the state machines that react to them, and the key sequences. Written from
         * docs/behavior-decisions.md (BD-01 to BD-45) and CONOPS rev. 7.
         * Terms (BD-35): a procedure is the static script in command-telemetry (C2);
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

    // ---- Planning inputs (Mission Planning) ----

    item def ScheduleReceive :> ContactSchedule {
        doc /* schedule.receive: a new contact schedule version for one spacecraft.
             * Producer: Mission Planning. passplan builds, updates or cancels contact
             * executions from it (REQ-002, BD-08). */
    }
    item def DynamicListReceive :> DynamicList {
        doc /* dynamiclist.receive: a new dynamic list for one spacecraft. Producer:
             * Mission Planning (applied in automated mode only, REQ-005, REQ-006). */
    }

    // ---- Contact execution ----

    item def ContactStart :> ContactWindowSignal {
        doc /* contact.start: issued by passplan at the contact start offset (default
             * AOS - 2 min, from the predicted AOS, BD-11, BD-30); consumed by the
             * contact executor. */
    }
    item def ContactStop :> ContactWindowSignal {
        doc /* contact.stop: issued by passplan at the contact stop offset (default
             * LOS + 2 min); consumed by the contact executor. */
    }
    item def ContactReject :> ContactExecutionStatus {
        doc /* contact.reject: the contact overlaps the previous contact of the same
             * spacecraft (AOS2 - LOS1 < minimum gap) and is rejected (BD-09, REQ-009). */
    }
    item def ContactCancel :> ContactSchedule {
        doc /* contact.cancel: a newer contact schedule no longer contains a scheduled
             * contact. Derived by passplan from ScheduleReceive (BD-08). */
    }
    item def ContactHold :> OperatorAction {
        doc /* contact.hold: an Operator switches one active contact execution out of
             * automated task execution (BD-21, BD-34, REQ-043). */
    }
    item def ContactResume :> OperatorAction {
        doc /* contact.resume: the Operator hands a held contact execution back to
             * automation (BD-21). */
    }

    // ---- Activities and tasks (passplan) ----

    item def ActivityDue {
        doc /* activity.due: internal to passplan. A template activity reached its
             * earliest start and the task before it has completed (BD-27, BD-41).
             * Pre-start checks run now. */
    }
    item def ActivitySelect {
        doc /* activity.select: internal to passplan. A dynamic activity is the
             * highest-priority one that fits the dynamic window and passes the
             * pre-start checks (BD-25, BD-39, BD-41). */
    }
    item def ActivityStartCommand :> OperatorAction {
        doc /* Operator command start: start a planned template activity or a dynamic
             * activity in a held contact execution, or a dynamic activity in manual
             * mode (BD-21, REQ-038, REQ-044). Pre-start checks still apply (BA-06). */
    }
    item def CancelCommand :> OperatorAction {
        doc /* Operator command cancel: cancel the running task, or a planned template
             * activity, of a held contact execution (BD-21, BD-34). passplan also
             * cancels a task internally at its bound (BD-18, REQ-039). */
    }
    item def ActivityRemove {
        doc /* activity.remove: an Operator or external automation removed a dynamic
             * activity, or a new Mission Planning list (automated mode) no longer
             * contains it (BD-26, REQ-005, REQ-006). */
    }
    item def TaskComplete {
        doc /* task.complete: internal to passplan. An activity's task completed. */
        attribute result : ExecutionResult;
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

    // ---- Task executions (passplan <-> command-telemetry) ----

    item def TaskExecute :> TaskExecuteRequest {
        doc /* task.execute: passplan asks command-telemetry to execute a task (task
             * ID, new execution ID as idempotency key, procedure ID, user-defined
             * arguments, SCID) (BD-23, BD-32, BD-35, REQ-030). */
    }
    item def TaskCancel :> TaskCancelRequest {
        doc /* task.cancel: passplan asks command-telemetry to cancel a task execution
             * (operator cancel, prompt response retry or cancel, or forced cancel at the
             * task's bound) (BD-34, BD-35). */
    }
    item def ExecutionBegin :> TaskExecutionStatus {
        doc /* execution.begin: command-telemetry reports the task execution began,
             * with the step count N (fixed for this execution, BD-13). */
        attribute stepCount : Natural;
    }
    item def ExecutionAdvance :> TaskExecutionStatus {
        doc /* execution.advance: command-telemetry reports step progress k/N. */
        attribute step : Natural;
    }
    item def ExecutionPrompt :> TaskExecutionStatus {
        doc /* execution.prompt: the procedure asks for direction, with the prompt text
             * (BD-20). */
    }
    item def ExecutionFinish :> TaskExecutionStatus {
        doc /* execution.finish: the task execution finished with a result and a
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
        doc /* execution.stall: published once by passplan when a task becomes stalled:
             * no progress for 30 s, or no execution.begin within 30 s (BD-43, REQ-031). */
    }
    item def ExecutionRecover :> ContactExecutionStatus {
        doc /* execution.recover: published by passplan when a stalled task makes
             * progress again (BD-43). */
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
        doc /* dynamiclistmode.set: an Operator sets DynamicListMode to automated or
             * manual for a selection of spacecraft (BD-44, REQ-038). */
        attribute scids : String[1..*];
        attribute manual : Boolean;
    }

    // ---- Internal to command-telemetry ----

    item def ScriptLoad { doc /* The procedure script was fetched; N is known. */ }
    item def ScriptFail { doc /* The procedure script is missing or invalid. */ }
    item def StepVerify { doc /* Telemetry verified a step. */ }
    item def StepFail { doc /* A step's verification failed. */ }

    // ==================================================================
    // State machines
    // ==================================================================

    state def ContactExecutionStates {
        doc /* passplan's run of one contact (BD-10). Created in scheduled when the
             * contact first appears in a contact schedule. One instance per contact.
             * Owned by the contact executor in passplan (where it runs is O-3).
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
                doc /* Automation starts template activities, and dynamic activities unless the
                     * spacecraft is in manual mode. */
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
             * (BD-13, BD-35, BD-41). Created when passplan starts the activity, with
             * task.execute already published. The task's execution history is the
             * as-run record. Requirements: REQ-030, REQ-031, REQ-039, REQ-042. */

        entry; then starting;

        state starting {
            doc /* task.execute published; waiting for execution.begin. */
            entry; then waiting;
            state waiting;
            state stalled {
                doc /* No execution.begin within 30 s (BD-43). */
            }
            transition stallStart first waiting accept after 30 [SI::s]
                do action publishStartStall : ExecutionStallAction then stalled;
        }
        transition begun first starting.waiting accept ExecutionBegin then running;
        transition begunAfterStall first starting.stalled accept ExecutionBegin
            do action publishStartRecover : ExecutionRecoverAction then running;
        transition notBegun first starting accept f : ExecutionFinish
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
            transition advance first executing accept ExecutionAdvance then executing;
            transition watchdog first executing accept after 30 [SI::s]
                do action publishStall : ExecutionStallAction then stalled;
            transition recover first stalled accept ExecutionAdvance
                do action publishRecover : ExecutionRecoverAction then executing;
            transition prompt first executing accept ExecutionPrompt then prompting;
            transition promptAfterStall first stalled accept ExecutionPrompt
                do action publishPromptRecover : ExecutionRecoverAction then prompting;
        }

        transition retry first running.prompting accept r : PromptRespond
            if r.choice == PromptChoice::retry
            do action cancelAndRetry : CancelAndRetryAction then starting;
        transition cancelResponse first running.prompting accept r : PromptRespond
            if r.choice == PromptChoice::cancel
            do action cancelOnResponse : TaskCancelAction then complete.cancelled;
        transition cancelRunning first running accept CancelCommand
            do action cancelOnCommand : TaskCancelAction then complete.cancelled;
        transition finishPass first running accept f : ExecutionFinish
            if f.result == ExecutionResult::pass then complete.pass;
        transition finishFail first running accept f : ExecutionFinish
            if f.result == ExecutionResult::fail then complete.fail;

        state complete {
            doc /* Result pass, fail or cancelled, with a reason (the execution's
                 * message, operator cancel, prompt response, or bound reached).
                 * Cancelled counts as fail in grading (BD-34). Publishes task.complete
                 * to its activity. */
            state pass;
            state fail;
            state cancelled;
        }
    }

    state def TaskExecutionStates {
        doc /* One attempt by command-telemetry to execute a task (BD-35). A retry is a
             * new task execution. A duplicate task.execute with a known execution ID
             * is ignored (REQ-030). Prompt responses don't reach the execution:
             * passplan sends task.cancel (cancel), or task.cancel then a new
             * task.execute (retry). */

        attribute lastStep : Boolean { doc /* The verified step was step N. */ }
        attribute recoverable : Boolean { doc /* The procedure can recover from the failed step itself. */ }
        attribute promptDefined : Boolean { doc /* The procedure is written to prompt on this failure. */ }

        entry; then requested;

        state requested {
            doc /* task.execute accepted; fetching the procedure script from
                 * procedure-manager. */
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
                doc /* Waiting for passplan to cancel the execution. */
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
            doc /* execution.finish published with pass, fail or cancelled and a message. */
            state pass;
            state fail;
            state cancelled;
        }
    }

    state def DynamicActivityStates {
        doc /* One dynamic activity on a spacecraft's dynamic list (BD-25, BD-26, BD-39,
             * BD-41). Tied to no contact; it may be started in several contacts until
             * a task passes. A removal that arrives while its task runs takes effect
             * when the task completes. Requirements: REQ-005, REQ-006, REQ-035,
             * REQ-037. */

        attribute removalRequested : Boolean {
            doc /* An activity.remove arrived while the activity's task was running. */
        }

        entry; then listed;

        state listed {
            doc /* On the list, in priority order; projected into the forecast. */
        }
        transition select first listed accept ActivitySelect
            do action executeOnSelect : TaskExecuteAction then executing;
        transition operatorStart first listed accept ActivityStartCommand
            do action executeOnCommand : TaskExecuteAction then executing;
        transition removeListed first listed accept ActivityRemove then removed;

        state executing {
            doc /* Its task is in progress (TaskStates). */
        }
        transition removeWhileExecuting first executing accept ActivityRemove
            do action markRemoval : MarkRemovalAction then executing;
        transition passed first executing accept c : TaskComplete
            if c.result == ExecutionResult::pass then removed;
        transition relisted first executing accept c : TaskComplete
            if c.result != ExecutionResult::pass and not removalRequested then listed;
        transition removedAfterTask first executing accept c : TaskComplete
            if c.result != ExecutionResult::pass and removalRequested then removed;

        state removed {
            doc /* Off the list: its task passed (completion published so Mission
                 * Planning omits it, REQ-037), or it was removed. */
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
             * spacecraft. Template activities run automatically in both. */
        entry; then automated;
        state automated { doc /* passplan starts dynamic activities itself (skip-ahead). */ }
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
    action def CancelAndRetryAction {
        doc /* Prompt answered retry: publish task.cancel for the current execution,
             * then task.execute with a new execution ID for the same task. */
        out cancelRequest : TaskCancel;
        out executeRequest : TaskExecute;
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
    // as passplan to passplan because the contact executor's location is open
    // (O-3). Status events from passplan are shown to Mission Planning and the
    // operator (via the UI) where they matter.

    occurrence def NominalContact {
        doc /* OS-04: a contact runs without operator action. One template activity and
             * one dynamic activity shown; the others repeat the same pattern. */
        part missionPlanning : MissionPlanningEmulator;
        part procedureManager : ProcedureManager;
        part passplan : PassPlanService;
        part commandTelemetry : CommandTelemetryEmulator;

        message schedule of ScheduleReceive from missionPlanning to passplan;
        message template of ContactTemplate from procedureManager to passplan;
        message dynamicList of DynamicListReceive from missionPlanning to passplan;
        message open of ContactStart from passplan to passplan;
        message executeTemplateTask of TaskExecute from passplan to commandTelemetry;
        message templateBegin of ExecutionBegin from commandTelemetry to passplan;
        message templateAdvance of ExecutionAdvance from commandTelemetry to passplan;
        message templateFinish of ExecutionFinish from commandTelemetry to passplan;
        message templateTaskStatus of ContactExecutionStatus from passplan to missionPlanning;
        message executeDynamicTask of TaskExecute from passplan to commandTelemetry;
        message dynamicBegin of ExecutionBegin from commandTelemetry to passplan;
        message dynamicFinish of ExecutionFinish from commandTelemetry to passplan;
        message dynamicTaskStatus of ContactExecutionStatus from passplan to missionPlanning;
        message close of ContactStop from passplan to passplan;
        message grade of ContactExecutionStatus from passplan to missionPlanning;

        first schedule then template;
        first template then open;
        first dynamicList then open;
        first open then executeTemplateTask;
        first executeTemplateTask then templateBegin;
        first templateBegin then templateAdvance;
        first templateAdvance then templateFinish;
        first templateFinish then templateTaskStatus;
        first templateTaskStatus then executeDynamicTask;
        first executeDynamicTask then dynamicBegin;
        first dynamicBegin then dynamicFinish;
        first dynamicFinish then dynamicTaskStatus;
        first dynamicTaskStatus then close;
        first close then grade;
    }

    occurrence def FailedTask {
        doc /* OS-06: a template activity's task fails; the next template activity still starts and
             * the contact will be graded fail (BD-16). */
        part missionPlanning : MissionPlanningEmulator;
        part passplan : PassPlanService;
        part commandTelemetry : CommandTelemetryEmulator;
        part operator : SpacecraftOperator;

        message executeTask of TaskExecute from passplan to commandTelemetry;
        message begin of ExecutionBegin from commandTelemetry to passplan;
        message finishFail of ExecutionFinish from commandTelemetry to passplan;
        message taskFailed of ContactExecutionStatus from passplan to operator;
        message taskFailedRecord of ContactExecutionStatus from passplan to missionPlanning;
        message executeNextTask of TaskExecute from passplan to commandTelemetry;

        first executeTask then begin;
        first begin then finishFail;
        first finishFail then taskFailed;
        first finishFail then taskFailedRecord;
        first taskFailed then executeNextTask;
    }

    occurrence def PromptRetry {
        doc /* OS-15: a procedure prompts and an Operator answers retry. Answered with
             * cancel instead, passplan sends task.cancel, the task completes as
             * cancelled, and passplan moves on to the next task (BD-34). The responder
             * may be external automation instead of the Operator. */
        part passplan : PassPlanService;
        part commandTelemetry : CommandTelemetryEmulator;
        part operator : SpacecraftOperator;

        message begin of ExecutionBegin from commandTelemetry to passplan;
        message prompt of ExecutionPrompt from commandTelemetry to passplan;
        message showPrompt of ContactExecutionStatus from passplan to operator;
        message respond of PromptRespond from operator to passplan;
        message cancelExecution of TaskCancel from passplan to commandTelemetry;
        message cancelled of ExecutionFinish from commandTelemetry to passplan;
        message retryExecution of TaskExecute from passplan to commandTelemetry;
        message newBegin of ExecutionBegin from commandTelemetry to passplan;

        first begin then prompt;
        first prompt then showPrompt;
        first showPrompt then respond;
        first respond then cancelExecution;
        first cancelExecution then cancelled;
        first cancelExecution then retryExecution;
        first retryExecution then newBegin;
    }

    occurrence def OperatorHold {
        doc /* OS-16: an Operator holds a contact execution, cancels the running task,
             * starts a dynamic activity, then resumes. */
        part passplan : PassPlanService;
        part commandTelemetry : CommandTelemetryEmulator;
        part operator : SpacecraftOperator;

        message hold of ContactHold from operator to passplan;
        message heldStatus of ContactExecutionStatus from passplan to operator;
        message cancelCommand of CancelCommand from operator to passplan;
        message cancelExecution of TaskCancel from passplan to commandTelemetry;
        message cancelled of ExecutionFinish from commandTelemetry to passplan;
        message startCommand of ActivityStartCommand from operator to passplan;
        message executeTask of TaskExecute from passplan to commandTelemetry;
        message begin of ExecutionBegin from commandTelemetry to passplan;
        message finish of ExecutionFinish from commandTelemetry to passplan;
        message resume of ContactResume from operator to passplan;
        message automatedStatus of ContactExecutionStatus from passplan to operator;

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
        part passplan : PassPlanService;
        part commandTelemetry : CommandTelemetryEmulator;

        message executeA of TaskExecute from passplan to commandTelemetry;
        message beginA of ExecutionBegin from commandTelemetry to passplan;
        message finishA of ExecutionFinish from commandTelemetry to passplan;
        message executeLate of TaskExecute from passplan to commandTelemetry;
        message beginB of ExecutionBegin from commandTelemetry to passplan;

        first executeA then beginA;
        first beginA then finishA;
        first finishA then executeLate;
        first executeLate then beginB;
    }

    occurrence def ForcedCancelAtLos {
        doc /* BD-18: a spacecraft task is still running at LOS. passplan cancels it;
             * the task completes as cancelled with reason "bound reached". */
        part passplan : PassPlanService;
        part commandTelemetry : CommandTelemetryEmulator;
        part operator : SpacecraftOperator;

        message executeTask of TaskExecute from passplan to commandTelemetry;
        message begin of ExecutionBegin from commandTelemetry to passplan;
        message cancelAtLos of TaskCancel from passplan to commandTelemetry;
        message cancelled of ExecutionFinish from commandTelemetry to passplan;
        message taskCancelled of ContactExecutionStatus from passplan to operator;

        first executeTask then begin;
        first begin then cancelAtLos;
        first cancelAtLos then cancelled;
        first cancelAtLos then taskCancelled;
    }

    occurrence def OverlapRejection {
        doc /* BD-09: a contact schedule has two overlapping contacts for one
             * spacecraft. passplan builds the first and rejects the second. */
        part missionPlanning : MissionPlanningEmulator;
        part passplan : PassPlanService;
        part operator : SpacecraftOperator;

        message schedule of ScheduleReceive from missionPlanning to passplan;
        message reject of ContactReject from passplan to missionPlanning;
        message rejectShown of ContactReject from passplan to operator;

        first schedule then reject;
        first schedule then rejectShown;
    }

    occurrence def OverlappingContactWindows {
        doc /* BD-15: contacts 1 and 2 of one spacecraft don't overlap, but their contact
             * windows do. Contact 1's ground teardown (archive-telemetry at LOS) and
             * contact 2's ground setup (gep-check at AOS - 30 s) may run at the same
             * time: the two task.execute messages are not ordered. */
        part passplan : PassPlanService;
        part commandTelemetry : CommandTelemetryEmulator;

        message open2 of ContactStart from passplan to passplan;
        message executeTeardown1 of TaskExecute from passplan to commandTelemetry;
        message executeSetup2 of TaskExecute from passplan to commandTelemetry;
        message finishTeardown1 of ExecutionFinish from commandTelemetry to passplan;
        message finishSetup2 of ExecutionFinish from commandTelemetry to passplan;
        message close1 of ContactStop from passplan to passplan;

        first open2 then executeSetup2;
        first executeTeardown1 then finishTeardown1;
        first executeSetup2 then finishSetup2;
        first finishTeardown1 then close1;
    }

    occurrence def PauseAndResume {
        doc /* OS-09, BD-28, BD-44: the Ops Lead pauses passplan for the selected
             * spacecraft (here, the spacecraft of contacts 1 and 2). Contact 1's window ends during
             * the pause with no task run, so it completes skipped. Contact 2 is in
             * progress at resume; its planned template activities follow the late-start
             * rule. */
        part opsLead : OpsLead;
        part passplan : PassPlanService;
        part commandTelemetry : CommandTelemetryEmulator;
        part missionPlanning : MissionPlanningEmulator;

        message pause of PassplanPause from opsLead to passplan;
        message close1 of ContactStop from passplan to passplan;
        message skipped1 of ContactExecutionStatus from passplan to missionPlanning;
        message resume of PassplanResume from opsLead to passplan;
        message executeLate2 of TaskExecute from passplan to commandTelemetry;

        first pause then close1;
        first close1 then skipped1;
        first skipped1 then resume;
        first resume then executeLate2;
    }
}
