package PassPlanRequirements {
    doc /* Requirements for passplan and the demo. Every requirement has a stable
         * short name REQ-nnn, never reused; tests that verify it carry the same ID.
         *   REQ-0xx  passplan-executive functional requirements, traced to CONOPS CAP-nn,
         *            and the interface requirements on command-control and
         *            Mission Planning they rely on (CommandControlRequirement, BD-102;
         *            MissionPlanningRequirement, BD-106)
         *   REQ-1xx  passplan-administrator functional requirements
         *   REQ-7xx  demo environment requirements
         *   REQ-9xx  platform (Kubernetes readiness) requirements, for every
         *            application (PlatformRequirement, BD-110)
         * Default values quoted here are configurable unless stated otherwise.
         * Times are simulated time unless marked wall clock: processing-latency
         * limits (REQ-007, REQ-008, REQ-053, REQ-055, REQ-064) are wall clock, so that they
         * hold at every clock speed (design.md section 3). Terms follow the CONOPS glossary (rev. 8);
         * decisions are in docs/behavior-decisions.md.
         * Retired IDs (not to be reused): REQ-034 (skip "after" dependants;
         * superseded by BD-16 and BD-27); REQ-020 (mode check) and REQ-046 (Contingency
         * entry), retired with spacecraft modes (BD-45); REQ-010 (passplan-executive held the waiting SPC
         * load for a template task; superseded by BD-36); REQ-006 (manual list edits in
         * passplan-executive; moved to passplan-administrator as REQ-103, BD-51). Terms follow BD-34 (cancel is the one word
         * for ending a task), BD-35 (procedure, task, task execution) and BD-41
         * (activity: template activity, dynamic activity). */

    private import PassPlanStructure::*;
    private import PassPlanTraceability::*;

    requirement def ServiceRequirement {
        doc /* Base for requirements whose subject is passplan-executive. */
        subject service : PassPlanExecutive;
    }

    requirement def AdministratorRequirement {
        doc /* Base for requirements whose subject is passplan-administrator. */
        subject administrator : PassPlanAdministrator;
    }

    requirement def DemoRequirement {
        doc /* Base for requirements whose subject is the whole demo deployment. */
        subject demo : DemoSystem;
    }

    requirement def CommandControlRequirement {
        doc /* Base for interface requirements whose subject is command-control: what
             * passplan-executive relies on command-control to do (BD-102). They are
             * numbered with passplan-executive's requirements, whose behavior they
             * support. */
        subject commandControl : CommandControlEmulator;
    }

    requirement def MissionPlanningRequirement {
        doc /* Base for interface requirements whose subject is Mission Planning (the
             * mission-planning emulator in the demo): what passplan-executive relies on
             * Mission Planning to do (BD-106). Numbered with passplan-executive's
             * requirements, like CommandControlRequirement. */
        subject missionPlanning : MissionPlanningEmulator;
    }

    requirement def PlatformRequirement {
        doc /* Base for the platform requirements REQ-901 to REQ-905, whose subject is
             * every application, not only passplan-executive (BD-110): each of the eight
             * applications shall meet each of them. Their IDs are unchanged. */
        subject application : Application;
    }

    // ---------------- Ingest and contact execution building (CAP-01, CAP-02, CAP-12) ----------------

    requirement <'REQ-001'> ingestContactSchedule : ServiceRequirement {
        doc /* passplan-executive shall consume per-spacecraft contact schedules from Mission
             * Planning. Each holds the complete schedule for one spacecraft over the
             * horizon (contact ID, antenna, AOS, LOS and contact type per contact) and
             * supersedes the previous schedule for that spacecraft. */
        @ConopsTrace { refs = "CAP-01"; }
    }

    requirement <'REQ-002'> buildContactExecution : ServiceRequirement {
        doc /* For each scheduled contact within the horizon (default 24 h), passplan-executive
             * shall create a contact execution in state scheduled from the template for
             * its contact type, resolving each template activity's earliest start
             * (AOS +/- t, LOS +/- t) and the dynamic window to times. */
        @ConopsTrace { refs = "CAP-02"; }
    }

    requirement <'REQ-003'> applyScheduleChange : ServiceRequirement {
        doc /* When a newer schedule for a spacecraft changes a contact, passplan-executive shall
             * update its contact execution in place; when it no longer contains a
             * contact, passplan-executive shall cancel the contact execution. A contact execution
             * that is already active shall finish under the schedule it started with.
             * A contact is the same contact when it has the same contact ID (REQ-065);
             * passplan-executive never infers identity from times or antenna.
             * When a newer schedule has again a contact whose execution was cancelled,
             * or changes a contact whose execution was rejected, passplan-executive
             * shall replace that execution with a new scheduled one; the events already
             * published are the record of the old one (BD-105). */
        @ConopsTrace { refs = ("CAP-01", "CAP-02"); }
    }

    requirement <'REQ-065'> contactIdentity : MissionPlanningRequirement {
        doc /* Mission Planning shall give each contact an ID of the form c-<uid>, where
             * <uid> is 16 lowercase hexadecimal characters (^c-[0-9a-f]{16}$), assigned
             * once. The ID shall stay the same in every later schedule version, also
             * when the contact's AOS, LOS, antenna or contact type change, shall not
             * depend on any other contact, and shall never be used for a different
             * contact; a different pass is a new contact with a new ID (BD-106). The
             * demo's mission-planning derives it deterministically, so that two runs of
             * a scenario give the same IDs (REQ-703): the first 16 hexadecimal
             * characters of SHA-256 over scenario, SCID, site and the visibility's AOS
             * (docs/design.md section 6.1). A contact-schedule.update with an ID of
             * another form fails contract validation and is skipped (design.md section
             * 2.4). */
        @ConopsTrace { refs = ("CAP-01", "CAP-02"); }
    }

    requirement <'REQ-004'> unknownContactType : ServiceRequirement {
        doc /* If a contact names a contact type with no template in the catalog,
             * passplan-executive shall reject the contact, raise an alert and start no tasks
             * for it. */
        @ConopsTrace { refs = "CAP-02"; }
    }

    requirement <'REQ-005'> ingestDynamicList : ServiceRequirement {
        doc /* passplan-executive shall hold the one dynamic list allocated to each spacecraft
             * (BD-52), independent of contacts: an ordered list of independent dynamic
             * activities (activity ID, procedure ID, arguments as user-defined
             * key/value pairs) whose order is their priority (BD-53). The latest list from
             * passplan-administrator, its only source (BD-51), replaces the previous one,
             * except that passplan-executive shall ignore an activity it has already completed.
             * passplan-executive shall mark each activity valid or not (the procedure exists in
             * the catalog) and pass its arguments to command-control unchanged. */
        @ConopsTrace { refs = ("CAP-01", "CAP-02"); }
    }

    requirement <'REQ-007'> trackCatalog : ServiceRequirement {
        doc /* passplan-executive shall keep a read-only copy of the procedure and template catalog from
             * passplan-administrator and, within 5 s (wall clock) of a catalog change (including
             * retirement), re-validate (and for templates re-forecast) the upcoming
             * contact executions and dynamic lists that use the changed item. The latest
             * change of an item wins, whatever its version (BD-111). */
        @ConopsTrace { refs = "CAP-12"; }
    }

    requirement <'REQ-008'> buildPerformance : ServiceRequirement {
        doc /* passplan-executive shall build or rebuild all contact executions for a schedule
             * of up to 1000 contacts within 5 s (wall clock) of receiving it. */
        @ConopsTrace { refs = "CAP-02"; }
    }

    requirement <'REQ-009'> rejectOverlap : ServiceRequirement {
        doc /* passplan-executive shall reject the second contact of any pair of contacts of the
             * same spacecraft where AOS of the second minus LOS of the first is less
             * than the minimum gap (default 0 s; a gap equal to the minimum is accepted,
             * so one contact can start at the exact moment the previous one ends), moving its contact execution to
             * rejected and publishing an event with both contact IDs. The rejection
             * shall hold only while the overlap does: after each schedule update and
             * each catalog change, a contact rejected for an overlap that no longer
             * overlaps a scheduled, active or complete contact of its spacecraft, and
             * whose contact.start is still ahead, shall get a new scheduled contact
             * execution (BD-105). */
        @ConopsTrace { refs = "CAP-01"; }
    }

    // ---------------- SPC loads (CAP-03) ----------------

    requirement <'REQ-011'> confirmSpcLoad : ServiceRequirement {
        doc /* passplan-executive shall run the spc-load activity that Mission Planning adds to the
             * dynamic list allocated to a spacecraft, with the loadfile's absolute path as its
             * argument (BD-37), as a dynamic activity (REQ-035, REQ-037). It shall keep
             * two facts per spacecraft (BD-107): the load is uploaded when its task
             * passes, and the active schedule_version is the one spacecraft telemetry
             * reports (BD-36, BA-01). If a state report sampled more than 2 s (one
             * telemetry frame) after the upload passed shows a schedule_version lower
             * than the uploaded one, passplan-executive shall raise the alert
             * load-at-risk, once per uploaded load. */
        @ConopsTrace { refs = "CAP-03"; }
    }

    requirement <'REQ-012'> spcLoadAtRisk : ServiceRequirement {
        doc /* If an spc-load activity is still on the dynamic list allocated to a
             * spacecraft and no contact for that spacecraft remains before 00:00:00Z of the day the load
             * covers (BD-38), passplan-executive shall raise an alert and publish a contact
             * request (BD-36). */
        @ConopsTrace { refs = ("CAP-03", "CAP-09"); }
    }

    // ---------------- Pre-start checks (CAP-04) ----------------

    requirement <'REQ-021'> checkConstraints : ServiceRequirement {
        doc /* Before starting a task, passplan-executive shall evaluate every constraint against
             * the latest spacecraft state; a constraint on a value older than the
             * staleness limit (default 10 s) counts as false. If any is false, the task
             * shall not start, and passplan-executive shall record the constraint and the value
             * seen. */
        @ConopsTrace { refs = "CAP-04"; }
    }

    requirement <'REQ-022'> checkTimeFit : ServiceRequirement {
        doc /* passplan-executive shall start a task only if now + expected_duration_s + margin
             * (default 5 s) is no later than its bound: LOS for spacecraft template
             * tasks, contact.stop for ground tasks, and the end of the dynamic window
             * for dynamic activities. */
        @ConopsTrace { refs = "CAP-04"; }
    }

    requirement <'REQ-023'> requireApproval : ServiceRequirement {
        doc /* passplan-executive shall request Ops Lead approval for each hazardous activity
             * per contact, at the approval lead time (default 15 min) before the
             * contact.start of the contact where it may run, or at once if the contact
             * execution is built later, and shall start its task only with an approval
             * granted for that contact. A grant covers that contact only and lapses at
             * its contact.stop; a retry of the same task needs no new approval (BD-85,
             * BD-101). Without a grant by the deadline it shall raise an alert.
             * For a template activity the deadline is its earliest start; without a
             * grant by then, or on a deny, the activity shall complete as cancelled,
             * even while its contact execution is held or its spacecraft paused.
             * For a dynamic activity a request goes for each contact of its spacecraft,
             * for each hazardous activity on the list at that contact's request time
             * (one listed later waits for the next contact), and the deadline is that
             * contact's contact.start. Without a grant by then, or on a deny, the
             * activity shall stay on the list and not start in that contact (BD-101). */
        @ConopsTrace { refs = "CAP-04"; }
    }

    requirement <'REQ-024'> failedCheckOutcome : ServiceRequirement {
        doc /* When a pre-start check (REQ-021 to REQ-023, REQ-026, REQ-027) stops a task from
             * starting, passplan-executive shall complete a template activity as cancelled with the
             * check as the reason, and shall leave a dynamic activity on the list
             * without counting it toward the contact's grade. */
        @ConopsTrace { refs = "CAP-04"; }
    }

    requirement <'REQ-026'> checkScope : ServiceRequirement {
        doc /* passplan-executive shall start a spacecraft task only between AOS and LOS, and a
             * ground task only between contact.start and contact.stop. */
        @ConopsTrace { refs = "CAP-04"; }
    }

    requirement <'REQ-027'> refuseExpiredLoad : ServiceRequirement {
        doc /* passplan-executive shall not start a task for an spc-load activity once the day its
             * load covers (BD-38) has ended, in either DynamicListMode or during a
             * hold. It shall leave the activity on the list, mark it expired in the
             * views and leave it out of the forecast (BD-54). */
        @ConopsTrace { refs = ("CAP-03", "CAP-04"); }
    }

    requirement <'REQ-028'> oneCommandAuthority : ServiceRequirement {
        doc /* passplan-executive shall have at most one task of scope spacecraft running per
             * spacecraft at a time, across all its contact executions. Such a task counts
             * as running from task.execute until command-control reports that the execution
             * finished, even after contact.stop has completed the task. Meanwhile
             * passplan-executive shall start no other task of scope spacecraft for that
             * spacecraft: a template activity shall wait and start late if it still fits,
             * a dynamic activity shall stay on the list, and an Operator's start shall be
             * refused with the reason. If this holds up a later contact execution,
             * passplan-executive shall raise an alert. Tasks of scope ground are not
             * affected (BD-90). */
        @ConopsTrace { refs = ("CAP-04", "CAP-05"); }
    }

    // ---------------- Execution (CAP-05, CAP-06, CAP-07) ----------------

    requirement <'REQ-030'> executeTask : ServiceRequirement {
        doc /* passplan-executive shall start a task execution by publishing a task.execute event
             * to command-control with the task ID, a new execution ID (idempotency
             * key), the procedure ID, the arguments and the SCID. */
        @ConopsTrace { refs = "CAP-05"; }
    }

    requirement <'REQ-031'> trackTaskExecution : ServiceRequirement {
        doc /* passplan-executive shall track each task execution from command-control status
             * events (step progress k/N, prompts, final result) to a final result, and
             * shall keep each task's execution history. If a task execution reports no
             * progress, a started task receives no task.begin, or a cancel is not
             * confirmed by task.finish (REQ-032), for the watchdog
             * interval (one global setting, default 30 s), passplan-executive shall mark the task
             * stalled and publish task.stall once, with what the task is waiting for
             * (task.begin, progress or task.finish, BD-89), and when progress resumes shall
             * clear it and publish task.recover. A stalled task shall not fail
             * (BD-43). passplan-executive shall ignore a status event whose execution ID is not
             * that of the task's current execution (BD-56). */
        @ConopsTrace { refs = "CAP-05"; }
    }

    requirement <'REQ-032'> oneTaskPerContact : ServiceRequirement {
        doc /* In the first version, passplan-executive shall have at most one task running per
             * contact execution at a time. A task whose execution was sent task.cancel counts
             * as running until command-control reports that execution finished, or until
             * contact.stop (BD-57). If that execution is reported as passed, the task shall
             * complete as pass despite the cancel (BD-60). Ground tasks of two contact executions of the
             * same spacecraft whose contact windows overlap may run at the same time
             * (BD-15); spacecraft tasks may not (REQ-028). */
        @ConopsTrace { refs = "CAP-05"; }
    }

    requirement <'REQ-033'> templateTaskOrder : ServiceRequirement {
        doc /* passplan-executive shall run each contact execution in three phases, in order: the
             * template activities timed from AOS, the dynamic activities, then the
             * template activities timed from LOS (BD-48). In the AOS and LOS phases
             * passplan-executive shall start template activities in template order, each at its
             * earliest start or when the previous task completes, whichever is later;
             * a template activity timed from LOS starts no earlier than the end of the
             * dynamic window.
             * A task whose earliest start has passed shall start late if it passes
             * REQ-022; otherwise it shall complete as cancelled (reason "no longer
             * fits") without starting. A failed
             * template activity shall not stop the remaining tasks. */
        @ConopsTrace { refs = "CAP-06"; }
    }

    requirement <'REQ-035'> runDynamicList : ServiceRequirement {
        doc /* For a spacecraft in automated mode, during the dynamic window of an
             * active contact execution, once every template activity timed from AOS is
             * complete and whenever no task is running, passplan-executive shall start a task for
             * the first dynamic activity, in the order of the list allocated to the
             * spacecraft (BD-53), that passes REQ-021 to REQ-023, REQ-026 and
             * REQ-027. A failed task shall not stop the next dynamic activity from starting.
             * passplan-executive shall not start a dynamic activity again in a contact
             * execution in which its task failed or was cancelled; it may in a later one.
             * An Operator may still start it in the same contact (BD-77). */
        @ConopsTrace { refs = ("CAP-06", "CAP-07"); }
    }

    requirement <'REQ-036'> contactExecutionLifecycle : ServiceRequirement {
        doc /* passplan-executive shall publish contact.start and move the contact execution from
             * scheduled to active at the contact start offset (default AOS - 2 min),
             * and shall publish contact.stop and move it to complete at the contact
             * stop offset (default LOS + 2 min), using the predicted AOS and LOS from
             * the contact schedule; AOS/LOS reported by the ground shall be recorded
             * but shall not change these times. */
        @ConopsTrace { refs = "CAP-06"; }
    }

    requirement <'REQ-037'> dynamicTaskCompletion : ServiceRequirement {
        doc /* passplan-executive shall remove a dynamic activity from its list once its task
             * passes, shall never start the same activity ID again, and shall publish
             * activity.complete once, with the activity ID, for passplan-administrator and
             * Mission Planning (BD-72). Activities whose task fails
             * or that don't run stay on the list. Changes to the list shall not affect
             * a running task. */
        @ConopsTrace { refs = ("CAP-06", "CAP-07"); }
    }

    requirement <'REQ-038'> manualMode : ServiceRequirement {
        doc /* passplan-executive shall keep a DynamicListMode (automated or manual) per
             * spacecraft, which an Operator may set at any time for a selection of
             * spacecraft (one, several or all), applied from the next dynamic activity.
             * In manual, dynamic activities start only on an Operator's request, still
             * subject to the pre-start checks. Template activities run automatically in
             * both (BD-44). The mode shall not affect management of the lists (BD-52). */
        @ConopsTrace { refs = "CAP-07"; }
    }

    requirement <'REQ-039'> forcedCancel : ServiceRequirement {
        doc /* passplan-executive shall cancel a running spacecraft template activity at LOS, a
             * running ground task at contact.stop and a running dynamic activity at the end
             * of the dynamic window, by publishing a task.cancel event; the task shall
             * complete as cancelled with reason "bound reached" once the cancel is
             * confirmed or contact.stop arrives (REQ-032). This also applies to
             * a task that is prompting or has not yet begun. */
        @ConopsTrace { refs = ("CAP-05", "CAP-06"); }
    }

    requirement <'REQ-064'> cancelEndsExecution : CommandControlRequirement {
        doc /* command-control shall finish every task execution it is sent task.cancel
             * for and that has not yet finished, whether requested, running or
             * prompting, by publishing task.finish with result cancelled within 2 s
             * (wall clock) of receiving the cancel, even if the procedure script does
             * not stop. After a restart it shall finish every task execution that was
             * not complete as fail. passplan-executive releases a spacecraft for the
             * next task only on task.finish (SpacecraftCommanding, REQ-028), so this is
             * what keeps a cancel (REQ-039, REQ-042, REQ-044) from holding up later
             * contacts. The demo fault ignore-cancel breaks this on purpose, to test
             * passplan-executive (design.md section 6.7) (BD-102). */
        @ConopsTrace { refs = ("CAP-05", "CAP-06"); }
    }

    requirement <'REQ-047'> gradeContact : ServiceRequirement {
        doc /* When a contact execution completes, unless it is skipped (REQ-041),
             * passplan-executive shall grade it pass only if every template activity completed
             * as pass, every task that ran passed, and either at least one task ran or
             * its template has no activities; otherwise fail. Dynamic activities that
             * never started do not count (BD-41). It shall publish contact.complete
             * with the contact ID, the result, and the result and reason of every
             * template activity, including those that never started (BD-71). */
        @ConopsTrace { refs = "CAP-06"; }
    }

    // ---------------- Pause (CAP-08) ----------------

    requirement <'REQ-040'> pause : ServiceRequirement {
        doc /* passplan-executive shall keep a PassplanMode (operating or paused) per spacecraft,
             * which the Ops Lead may set for a selection of spacecraft (one, several or
             * all) (BD-44). For a paused spacecraft passplan-executive shall start no task,
             * nor a new execution of a task for a retry, shall keep tracking
             * task executions already in progress, and shall still apply REQ-039 and
             * issue contact.start and contact.stop (BD-42). */
        @ConopsTrace { refs = "CAP-08"; }
    }

    requirement <'REQ-041'> resume : ServiceRequirement {
        doc /* On resume of a spacecraft, for each of its contact executions between contact.start and
             * contact.stop, passplan-executive shall apply the late-start rule of REQ-033 to
             * template activities whose earliest start passed while paused. Dynamic
             * activities not started stay on the list. A contact execution whose
             * contact.stop arrives while its spacecraft is paused, with no task run, shall
             * complete as skipped rather than pass or fail at contact.stop, and its
             * planned template activities shall complete as cancelled with reason
             * "paused" (BD-42). */
        @ConopsTrace { refs = "CAP-08"; }
    }

    // ---------------- Contact requests (CAP-09) ----------------

    requirement <'REQ-045'> contactRequest : ServiceRequirement {
        doc /* passplan-executive shall publish contact requests to Mission Planning with SCID,
             * reason and the time window in which a contact is needed. */
        @ConopsTrace { refs = "CAP-09"; }
    }

    // ---------------- Intervention (CAP-14) ----------------

    requirement <'REQ-042'> prompt : ServiceRequirement {
        doc /* When command-control reports that a task execution is prompting,
             * passplan-executive shall move the task to prompting, publish the prompt with its
             * execution ID and any failed step (BD-87), and start
             * no further task in that contact execution until it is answered. It shall
             * accept one response, retry or cancel, from an Operator (BD-80).
             * Retry shall cancel the prompting execution and, only after
             * command-control reports that execution finished, start a new
             * task execution of the same task (BD-56). It shall refuse a retry that fails the
             * pre-start checks (REQ-021 to REQ-023, REQ-026, REQ-027), such as one that
             * cannot finish before the task's bound, tell the Operator why, and leave the
             * prompt open; if the checks fail only once the old execution has finished, it
             * shall complete the task as cancelled. An approval already granted for the
             * task shall hold for its retry (BD-85). Cancel shall cancel the execution and
             * complete the task as cancelled once the cancel is confirmed (REQ-032);
             * passplan-executive then moves on to the next task. */
        @ConopsTrace { refs = "CAP-14"; }
    }

    requirement <'REQ-043'> hold : ServiceRequirement {
        doc /* passplan-executive shall let an Operator hold and resume an active contact
             * execution. While held, passplan-executive shall start no task in it automatically,
             * shall leave a running task running, and shall still apply REQ-039.
             * On resume, REQ-033 applies to planned template activities. */
        @ConopsTrace { refs = "CAP-14"; }
    }

    requirement <'REQ-044'> taskCommands : ServiceRequirement {
        doc /* In a held contact execution, passplan-executive shall let an Operator start a
             * planned template activity or a dynamic activity from the list
             * allocated to the spacecraft (subject to the pre-start checks), and cancel the running task,
             * begun or not (it completes as cancelled once the cancel is confirmed, REQ-032), or a planned template activity (it completes
             * as cancelled without a task). */
        @ConopsTrace { refs = "CAP-14"; }
    }

    // ---------------- Situational awareness (CAP-10) ----------------

    requirement <'REQ-050'> upcomingView : ServiceRequirement {
        doc /* passplan-executive shall serve upcoming contact executions, filterable by time range
             * and SCID, with antenna, AOS, LOS, contact type, forecast template activities
             * with scope, hazard markers and approval state, the dynamic activities
             * projected into its dynamic window marked distinctly from template activities,
             * and the current dynamic list allocated to each spacecraft (BD-39).
             * The UI lists upcoming contacts from the contact schedule and reads the
             * forecast only when an Operator opens a contact (BD-75, BD-76), or for the
             * contacts the contact timeline shows (REQ-066, BD-112). */
        @ConopsTrace { refs = "CAP-10"; }
    }

    requirement <'REQ-051'> activeView : ServiceRequirement {
        doc /* For each active contact execution passplan-executive shall serve the contact window,
             * AOS and LOS, tasks with state, result and step progress, the running
             * task, any open prompt, whether it is held, and remaining time to LOS in
             * seconds. The UI shows this for every active contact by default, and keeps
             * it current from events, without a forecast (BD-75). */
        @ConopsTrace { refs = "CAP-10"; }
    }

    requirement <'REQ-052'> historyView : ServiceRequirement {
        doc /* passplan-executive shall serve complete contact executions with each task's result
             * and reason and the contact's grade, kept for at least 7 days. */
        @ConopsTrace { refs = "CAP-10"; }
    }

    requirement <'REQ-053'> liveUpdates : ServiceRequirement {
        doc /* passplan-executive shall publish contact execution, task, prompt, hold,
             * DynamicListMode and PassplanMode changes as events, which the UI
             * consumes, within 1 s (wall clock) of the change (BD-74). */
        @ConopsTrace { refs = "CAP-10"; }
    }

    requirement <'REQ-054'> roles : ServiceRequirement {
        doc /* passplan-executive shall allow approvals and PassplanMode changes only for the
             * Ops Lead role; and DynamicListMode changes, holds, task commands
             * and prompt responses for the Operator or Ops Lead role. */
        @ConopsTrace { refs = ("CAP-07", "CAP-08", "CAP-10", "CAP-14"); }
    }

    requirement <'REQ-055'> forecast : ServiceRequirement {
        doc /* passplan-executive shall maintain the passplan: for each future contact execution,
             * and for what is left of an active one, forecast start and end times for its template activities (from earliest
             * starts and expected_duration_s) and for the dynamic activities projected
             * into its dynamic window (BD-39, BD-40), recomputed within 5 s (wall clock) of a change
             * to the contact schedule, a template, a dynamic list or a task result; for
             * past ones, the actual times and results. The forecast is provisional and
             * shall be presented as subject to change. It is computed in the background
             * and published, so that it is ready when an Operator asks for it (BD-76). */
        @ConopsTrace { refs = ("CAP-02", "CAP-10"); }
    }

    requirement <'REQ-056'> forecastSeparate : ServiceRequirement {
        doc /* passplan-executive shall publish forecasts, and the results of any simulation,
             * only on topics of their own, never on a topic that carries as-run contact,
             * task or activity events, so that a prediction can't be taken for a result.
             * The UI shall show predictions visibly differently from as-run results
             * (BD-76). */
        @ConopsTrace { refs = ("CAP-10", "CAP-11"); }
    }

    requirement <'REQ-066'> contactTimeline : ServiceRequirement {
        doc /* The UI shall offer a contact timeline, "Active (beta)", for shared
             * situational awareness on a wall display (BD-112). It lists, in one table
             * grouped as completed, active and upcoming, each group in AOS order, the
             * contacts in a window around now: by default those that ended
             * in the last hour and those whose AOS is in the next hour, either side
             * settable in hours or in number of contacts. Every active contact is shown
             * whatever the window; the window limits only the completed and upcoming
             * contacts. A contact keeps its row from scheduled through active to complete,
             * so rows don't appear and vanish as contacts start and end; a line below the
             * active contacts marks now. Each row shows the spacecraft,
             * contact, antenna, AOS and LOS; a state (scheduled, active, paused or
             * complete); the number of activities run or running out of those planned
             * (k/N); its activities as marks on a time track of the contact window, at
             * their actual times where they ran and their forecast times otherwise,
             * marked forecast, running, pass, fail or not run; the running activity's
             * procedure and step (k/N); and once complete its result, with the reason
             * when it is not pass. A fail, cancelled or skipped result and a failed
             * activity are told apart by shape as well as colour. In v1 a held contact
             * and an active contact of a paused spacecraft both show paused (#55). The
             * timeline updates from the same events as the other views (REQ-053) and
             * offers no operator actions. */
        @ConopsTrace { refs = "CAP-10"; }
    }

    // ---------------- Recording and state (CAP-11) ----------------

    requirement <'REQ-060'> publishStatus : ServiceRequirement {
        doc /* passplan-executive shall publish every contact execution and task state change as
             * an event keyed by SCID, with time, actor and reason, except a cancelled
             * contact, which the newer contact schedule already shows (BD-82). */
        @ConopsTrace { refs = "CAP-11"; }
    }

    requirement <'REQ-061'> outbox : ServiceRequirement {
        doc /* passplan-executive shall commit each state change and its outgoing event atomically
             * (transactional outbox), so they cannot diverge. */
        @ConopsTrace { refs = "CAP-11"; }
    }

    requirement <'REQ-062'> survivesRestart : ServiceRequirement {
        doc /* After a restart passplan-executive shall keep the passplan (scheduled, active and
             * complete contact executions), holds, open prompts, and each
             * spacecraft's DynamicListMode and PassplanMode, and shall reconcile task executions that were in progress
             * with command-control by execution ID. It
             * shall restore them from its database, without reading again events it has
             * already handled (ADR 0006). */
        @ConopsTrace { refs = "CAP-11"; }
    }

    requirement <'REQ-063'> publishOperatorActions : ServiceRequirement {
        doc /* passplan-executive shall publish every operator action (DynamicListMode
             * change, hold, resume, task command, prompt response,
             * approval decision, PassplanMode change) as an event with actor, time and
             * reason. */
        @ConopsTrace { refs = ("CAP-11", "CAP-14"); }
    }

    // ---------------- passplan-administrator (CAP-15) ----------------

    requirement <'REQ-101'> ownCatalog : AdministratorRequirement {
        doc /* passplan-administrator shall have sole responsibility for the list and content
             * of procedures (scripts and metadata) and contact templates, shall serve
             * them to the other applications for reading only, and shall publish every
             * addition, change and retirement (BD-50). */
        @ConopsTrace { refs = "CAP-15"; }
    }

    requirement <'REQ-102'> ownDynamicLists : AdministratorRequirement {
        doc /* passplan-administrator shall keep the content of the one dynamic list allocated
             * to each spacecraft and publish the complete list after every change. It
             * shall put each activity Mission Planning adds at the end of the list, once
             * per activity ID, in either DynamicListMode, shall keep the time each
             * activity was added (BD-54), and shall change the order of
             * the list only on an edit under REQ-103 (BD-51 to BD-53). */
        @ConopsTrace { refs = "CAP-15"; }
    }

    requirement <'REQ-103'> editDynamicLists : AdministratorRequirement {
        doc /* At any time and in either DynamicListMode, passplan-administrator shall let an
             * Operator or an Ops Lead add, remove and reorder activities on a dynamic list, entering each
             * added one's arguments as key/value pairs, and shall record every edit
             * with actor, time and reason (BD-32, BD-51 to BD-53). */
        @ConopsTrace { refs = "CAP-15"; }
    }

    requirement <'REQ-104'> dropCompletedActivities : AdministratorRequirement {
        doc /* When passplan-executive publishes activity.complete, passplan-administrator
             * shall remove that activity from its dynamic list (BD-51, BD-72). */
        @ConopsTrace { refs = "CAP-15"; }
    }

    requirement <'REQ-105'> reportRemovedActivity : AdministratorRequirement {
        doc /* When an Operator or an Ops Lead removes an activity from a dynamic
             * list, passplan-administrator shall publish activity.remove with the activity
             * ID, SCID, procedure ID, actor, time and reason, for Mission Planning
             * (BD-73). */
        @ConopsTrace { refs = ("CAP-11", "CAP-15"); }
    }

    // ---------------- Demo environment (CAP-13) ----------------

    requirement <'REQ-701'> oneCommandDemo : DemoRequirement {
        doc /* The demo shall start with one docker compose command on a laptop and run
             * within 4 CPU cores and 8 GB RAM for all containers. */
        @ConopsTrace { refs = "CAP-13"; }
    }

    requirement <'REQ-702'> simulatedTime : DemoRequirement {
        doc /* Every component shall take time from the shared simulated clock, which
             * supports speeds from 1x to 30x and pause (BD-94, BD-99). */
        @ConopsTrace { refs = "CAP-13"; }
    }

    requirement <'REQ-703'> scenarioFiles : DemoRequirement {
        doc /* A scenario file shall define spacecraft count and orbits, ground sites and
             * antennas, initial DynamicListMode and PassplanMode, clock speed and scripted faults; running the same
             * scenario shall produce the same contact results. */
        @ConopsTrace { refs = "CAP-13"; }
    }

    requirement <'REQ-704'> faultInjection : DemoRequirement {
        doc /* The emulators shall support injecting procedure failures, procedure
             * prompts, stalled procedures, command rejections, missed
             * contacts and early LOS, both scripted and on demand. */
        @ConopsTrace { refs = "CAP-13"; }
    }

    requirement <'REQ-705'> resumeWithoutReplay : DemoRequirement {
        doc /* After a restart, every application shall restore its state from its own
             * store (a database or Redis) and continue each topic after the last event it
             * applied, without reading earlier events again. If its Redis data is lost,
             * it shall rebuild it from the source named in docs/redis-keys.md. No
             * application shall read or write another's Redis keys (ADR 0008). Two
             * exceptions (BD-108): a compacted reference topic (procedures, templates,
             * the clock anchor) may be read from the start on every start-up, logged
             * as consumer-replayed; and telemetry an application keeps in Redis may
             * feed its start decisions (constraints, REQ-021), since a value is valid
             * for only 10 s and a lost one counts as false. */
        @ConopsTrace { refs = ("CAP-11", "CAP-13"); }
    }

    requirement <'REQ-706'> centralLogs : DemoRequirement {
        doc /* Deferred: not part of the initial development (BD-93).
             * The logs of every application shall be collected from stdout into one local
             * Elasticsearch, searchable in Kibana by application, trace ID, SCID, contact
             * ID and task ID, in the one format of docs/logging.md. An outage of the
             * logging stack shall not affect any application (ADR 0009). */
        @ConopsTrace { refs = "CAP-13"; }
    }

    // ---------------- Platform (Kubernetes readiness), every application (BD-110) ----------------

    requirement <'REQ-901'> liveness : PlatformRequirement {
        doc /* The service shall expose GET /healthz that returns 200 while the
             * process is running, without checking dependencies. */
    }

    requirement <'REQ-902'> readiness : PlatformRequirement {
        doc /* The service shall expose GET /readyz that returns 200 only when it
             * can serve traffic, and 503 otherwise. */
    }

    requirement <'REQ-903'> gracefulShutdown : PlatformRequirement {
        doc /* On SIGTERM the service shall stop accepting new requests, report
             * not-ready, and finish in-flight requests within the configured
             * shutdown timeout. */
    }

    requirement <'REQ-904'> metrics : PlatformRequirement {
        doc /* The service shall expose Prometheus metrics at GET /metrics with
             * request rate, error count and duration per route. */
    }

    requirement <'REQ-905'> structuredLogs : PlatformRequirement {
        doc /* The service shall write structured JSON logs to stdout, each line
             * in the format of docs/logging.md (Elastic Common Schema field names),
             * carrying the trace ID when one exists, and never a secret, a
             * procedure argument's value or an event body (ADR 0009). */
    }
}
