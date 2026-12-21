package PassPlanRequirements {
    doc /* Requirements for passplan and the demo. Every requirement has a stable
         * short name REQ-nnn, never reused; tests that verify it carry the same ID.
         *   REQ-0xx  passplan functional requirements, traced to CONOPS CAP-nn
         *   REQ-7xx  demo environment requirements
         *   REQ-9xx  platform (Kubernetes readiness) requirements
         * Default values quoted here are configurable unless stated otherwise.
         * Times are simulated time. Terms follow the CONOPS glossary (rev. 7);
         * decisions are in docs/behavior-decisions.md.
         * Retired IDs (not to be reused): REQ-034 (skip "after" dependants;
         * superseded by BD-16 and BD-27); REQ-020 (mode check) and REQ-046 (Contingency
         * entry), retired with spacecraft modes (BD-45); REQ-010 (passplan held the waiting SPC
         * load for a template task; superseded by BD-36). Terms follow BD-34 (cancel is the one word
         * for ending a task), BD-35 (procedure, task, task execution) and BD-41
         * (activity: template activity, dynamic activity). */

    private import PassPlanStructure::*;
    private import PassPlanTraceability::*;

    requirement def ServiceRequirement {
        doc /* Base for requirements whose subject is the passplan service. */
        subject service : PassPlanService;
    }

    requirement def DemoRequirement {
        doc /* Base for requirements whose subject is the whole demo deployment. */
        subject demo : DemoSystem;
    }

    // ---------------- Ingest and contact execution building (CAP-01, CAP-02, CAP-12) ----------------

    requirement <'REQ-001'> ingestContactSchedule : ServiceRequirement {
        doc /* passplan shall consume per-spacecraft contact schedules from Mission
             * Planning. Each holds the complete schedule for one spacecraft over the
             * horizon (contact ID, antenna, AOS, LOS and contact type per contact) and
             * supersedes the previous schedule for that spacecraft. */
        @ConopsTrace { refs = "CAP-01"; }
    }

    requirement <'REQ-002'> buildContactExecution : ServiceRequirement {
        doc /* For each scheduled contact within the horizon (default 24 h), passplan
             * shall create a contact execution in state scheduled from the template for
             * its contact type, resolving each template activity's earliest start
             * (AOS +/- t, LOS +/- t) and the dynamic window to times. */
        @ConopsTrace { refs = "CAP-02"; }
    }

    requirement <'REQ-003'> applyScheduleChange : ServiceRequirement {
        doc /* When a newer schedule for a spacecraft changes a contact, passplan shall
             * update its contact execution in place; when it no longer contains a
             * contact, passplan shall cancel the contact execution. A contact execution
             * that is already active shall finish under the schedule it started with. */
        @ConopsTrace { refs = ("CAP-01", "CAP-02"); }
    }

    requirement <'REQ-004'> unknownContactType : ServiceRequirement {
        doc /* If a contact names a contact type with no template in the catalog,
             * passplan shall reject the contact, raise an alert and start no tasks
             * for it. */
        @ConopsTrace { refs = "CAP-02"; }
    }

    requirement <'REQ-005'> ingestDynamicList : ServiceRequirement {
        doc /* passplan shall keep one dynamic list per spacecraft, independent of
             * contacts: a priority-ordered list of independent dynamic activities (activity ID, procedure
             * ID, arguments as user-defined key/value pairs). For a spacecraft in automated DynamicListMode, the latest list from
             * Mission Planning replaces the previous one, and passplan shall mark each
             * activity valid or not (the procedure exists in the catalog). */
        @ConopsTrace { refs = ("CAP-01", "CAP-02"); }
    }

    requirement <'REQ-006'> manualDynamicList : ServiceRequirement {
        doc /* For a spacecraft in manual mode, passplan shall let an Operator or
             * external automation add, remove and reorder dynamic activities in the spacecraft's
             * dynamic list, entering each task's arguments as key/value pairs that
             * passplan stores and passes to command-telemetry unchanged, and shall record, but not apply, dynamic lists from Mission
             * Planning. */
        @ConopsTrace { refs = "CAP-07"; }
    }

    requirement <'REQ-007'> trackCatalog : ServiceRequirement {
        doc /* passplan shall keep a copy of the procedure and template catalog from
             * procedure-manager and, within 5 s of a catalog change (including
             * retirement), re-validate (and for templates re-forecast) the upcoming
             * contact executions and dynamic lists that use the changed item. */
        @ConopsTrace { refs = "CAP-12"; }
    }

    requirement <'REQ-008'> buildPerformance : ServiceRequirement {
        doc /* passplan shall build or rebuild all contact executions for a schedule
             * of up to 1000 contacts within 5 s of receiving it. */
        @ConopsTrace { refs = "CAP-02"; }
    }

    requirement <'REQ-009'> rejectOverlap : ServiceRequirement {
        doc /* passplan shall reject the second contact of any pair of contacts of the
             * same spacecraft where AOS of the second minus LOS of the first is less
             * than the minimum gap (default 0 s), moving its contact execution to
             * rejected and publishing an event with both contact IDs. */
        @ConopsTrace { refs = "CAP-01"; }
    }

    // ---------------- SPC loads (CAP-03) ----------------

    requirement <'REQ-011'> confirmSpcLoad : ServiceRequirement {
        doc /* passplan shall run the spc-load activity that Mission Planning adds to a
             * spacecraft's dynamic list, with the loadfile's absolute path as its
             * argument (BD-37), as a dynamic activity (REQ-035, REQ-037), and shall
             * mark the load active for that spacecraft only when the task passes; the
             * active schedule_version is shown from spacecraft state (BD-36). */
        @ConopsTrace { refs = "CAP-03"; }
    }

    requirement <'REQ-012'> spcLoadAtRisk : ServiceRequirement {
        doc /* If an spc-load activity is still on a spacecraft's dynamic list and no
             * contact for that spacecraft remains before 00:00:00Z of the day the load
             * covers (BD-38), passplan shall raise an alert and publish a contact
             * request (BD-36). */
        @ConopsTrace { refs = ("CAP-03", "CAP-09"); }
    }

    // ---------------- Pre-start checks (CAP-04) ----------------

    requirement <'REQ-021'> checkConstraints : ServiceRequirement {
        doc /* Before starting a task, passplan shall evaluate every constraint against
             * the latest spacecraft state; a constraint on a value older than the
             * staleness limit (default 10 s) counts as false. If any is false, the task
             * shall not start, and passplan shall record the constraint and the value
             * seen. */
        @ConopsTrace { refs = "CAP-04"; }
    }

    requirement <'REQ-022'> checkTimeFit : ServiceRequirement {
        doc /* passplan shall start a task only if now + expected_duration_s + margin
             * (default 5 s) is no later than its bound: LOS for spacecraft template
             * tasks, contact.stop for ground tasks, and the end of the dynamic window
             * for dynamic activities. */
        @ConopsTrace { refs = "CAP-04"; }
    }

    requirement <'REQ-023'> requireApproval : ServiceRequirement {
        doc /* passplan shall request Ops Lead approval for each hazardous task at
             * least the approval lead time (default 15 min) before the contact.start of
             * the contact where it may run (for dynamic activities, the spacecraft's next
             * contact), or at once if that is sooner, and shall start it only with an
             * approval granted. */
        @ConopsTrace { refs = "CAP-04"; }
    }

    requirement <'REQ-024'> failedCheckOutcome : ServiceRequirement {
        doc /* When a pre-start check (REQ-021 to REQ-023, REQ-026) stops a task from
             * starting, passplan shall complete a template activity as cancelled with the
             * check as the reason, and shall leave a dynamic activity on the list
             * without counting it toward the contact's grade. */
        @ConopsTrace { refs = "CAP-04"; }
    }

    requirement <'REQ-026'> checkScope : ServiceRequirement {
        doc /* passplan shall start a spacecraft task only between AOS and LOS, and a
             * ground task only between contact.start and contact.stop. */
        @ConopsTrace { refs = "CAP-04"; }
    }

    // ---------------- Execution (CAP-05, CAP-06, CAP-07) ----------------

    requirement <'REQ-030'> executeTask : ServiceRequirement {
        doc /* passplan shall start a task execution by publishing a task.execute event
             * to command-telemetry with the task ID, a new execution ID (idempotency
             * key), the procedure ID, the arguments and the SCID. */
        @ConopsTrace { refs = "CAP-05"; }
    }

    requirement <'REQ-031'> trackTaskExecution : ServiceRequirement {
        doc /* passplan shall track each task execution from command-telemetry status
             * events (step progress k/N, prompts, final result) to a final result, and
             * shall keep each task's execution history. If a task execution reports no
             * progress, or a started task receives no execution.begin, for the watchdog
             * interval (one global setting, default 30 s), passplan shall mark the task
             * stalled and publish execution.stall once, and when progress resumes shall
             * clear it and publish execution.recover. A stalled task shall not fail
             * (BD-43). */
        @ConopsTrace { refs = "CAP-05"; }
    }

    requirement <'REQ-032'> oneTaskPerContact : ServiceRequirement {
        doc /* In the first version, passplan shall have at most one task running per
             * contact execution at a time. Ground tasks of two contact executions of the
             * same spacecraft whose contact windows overlap may run at the same time. */
        @ConopsTrace { refs = "CAP-05"; }
    }

    requirement <'REQ-033'> templateTaskOrder : ServiceRequirement {
        doc /* passplan shall start template activities in template order, each at its
             * earliest start or when the previous task completes, whichever is later.
             * A task whose earliest start has passed shall start late if it passes
             * REQ-022; otherwise it shall complete as cancelled (reason "no longer
             * fits") without starting. A failed
             * template activity shall not stop the remaining tasks. */
        @ConopsTrace { refs = "CAP-06"; }
    }

    requirement <'REQ-035'> runDynamicList : ServiceRequirement {
        doc /* For a spacecraft in automated mode, during the dynamic window of an
             * active contact execution, whenever no template activity is due or running,
             * passplan shall start a task for the highest-priority dynamic activity on
             * the spacecraft's list that passes REQ-021 to REQ-023 and REQ-026. A failed
             * task shall not stop the next dynamic activity from starting. */
        @ConopsTrace { refs = ("CAP-06", "CAP-07"); }
    }

    requirement <'REQ-036'> contactExecutionLifecycle : ServiceRequirement {
        doc /* passplan shall publish contact.start and move the contact execution from
             * scheduled to active at the contact start offset (default AOS - 2 min),
             * and shall publish contact.stop and move it to complete at the contact
             * stop offset (default LOS + 2 min), using the predicted AOS and LOS from
             * the contact schedule; AOS/LOS reported by the ground shall be recorded
             * but shall not change these times. */
        @ConopsTrace { refs = "CAP-06"; }
    }

    requirement <'REQ-037'> dynamicTaskCompletion : ServiceRequirement {
        doc /* passplan shall remove a dynamic activity from the spacecraft's list once it
             * passes, shall never start the same activity ID again, and shall publish the
             * completion so Mission Planning can omit it from its next list. Tasks that
             * fail or don't run stay on the list. Changes to the list shall not affect
             * a running task. */
        @ConopsTrace { refs = ("CAP-06", "CAP-07"); }
    }

    requirement <'REQ-038'> manualMode : ServiceRequirement {
        doc /* passplan shall keep a DynamicListMode (automated or manual) per
             * spacecraft, which an Operator may set at any time for a selection of
             * spacecraft (one, several or all), applied from the next dynamic activity.
             * In manual, dynamic activities start only on an Operator's request, still
             * subject to the pre-start checks. Template activities run automatically in
             * both (BD-44). */
        @ConopsTrace { refs = "CAP-07"; }
    }

    requirement <'REQ-039'> forcedCancel : ServiceRequirement {
        doc /* passplan shall cancel a running spacecraft template activity at LOS, a
             * running ground task at contact.stop and a running dynamic activity at the end
             * of the dynamic window, by publishing a task.cancel event; the task shall
             * complete as cancelled with reason "bound reached". This also applies to
             * a task that is prompting. */
        @ConopsTrace { refs = ("CAP-05", "CAP-06"); }
    }

    requirement <'REQ-047'> gradeContact : ServiceRequirement {
        doc /* When a contact execution completes, unless it is skipped (REQ-041),
             * passplan shall grade it pass only if every template activity completed
             * as pass, every task that ran passed, and either at least one task ran or
             * its template has no activities; otherwise fail. Dynamic activities that
             * never started do not count (BD-41). */
        @ConopsTrace { refs = "CAP-06"; }
    }

    // ---------------- Pause (CAP-08) ----------------

    requirement <'REQ-040'> pause : ServiceRequirement {
        doc /* passplan shall keep a PassplanMode (operating or paused) per spacecraft,
             * which the Ops Lead may set for a selection of spacecraft (one, several or
             * all) (BD-44). For a paused spacecraft passplan shall start no task, shall keep tracking
             * task executions already in progress, and shall still apply REQ-039 and
             * issue contact.start and contact.stop (BD-42). */
        @ConopsTrace { refs = "CAP-08"; }
    }

    requirement <'REQ-041'> resume : ServiceRequirement {
        doc /* On resume of a spacecraft, for each of its contact executions between contact.start and
             * contact.stop, passplan shall apply the late-start rule of REQ-033 to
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
        doc /* passplan shall publish contact requests to Mission Planning with SCID,
             * reason and the time window in which a contact is needed. */
        @ConopsTrace { refs = "CAP-09"; }
    }

    // ---------------- Intervention (CAP-14) ----------------

    requirement <'REQ-042'> prompt : ServiceRequirement {
        doc /* When command-telemetry reports that a task execution is prompting,
             * passplan shall move the task to prompting, publish the prompt, and start
             * no further task in that contact execution until it is answered. It shall
             * accept one response, retry or cancel, from an Operator or external
             * automation. Retry shall cancel the prompting execution and start a new
             * task execution of the same task. Cancel shall cancel the execution and
             * complete the task as cancelled; passplan then moves on to the next task. */
        @ConopsTrace { refs = "CAP-14"; }
    }

    requirement <'REQ-043'> hold : ServiceRequirement {
        doc /* passplan shall let an Operator hold and resume an active contact
             * execution. While held, passplan shall start no task in it automatically,
             * shall leave a running task running, and shall still apply REQ-039.
             * On resume, REQ-033 applies to planned template activities. */
        @ConopsTrace { refs = "CAP-14"; }
    }

    requirement <'REQ-044'> taskCommands : ServiceRequirement {
        doc /* In a held contact execution, passplan shall let an Operator start a
             * planned template activity or a dynamic activity from the spacecraft's
             * list (subject to the pre-start checks), and cancel the running task
             * (it completes as cancelled) or a planned template activity (it completes
             * as cancelled without a task). */
        @ConopsTrace { refs = "CAP-14"; }
    }

    // ---------------- Situational awareness (CAP-10) ----------------

    requirement <'REQ-050'> upcomingView : ServiceRequirement {
        doc /* passplan shall serve upcoming contact executions, filterable by time range
             * and SCID, with antenna, AOS, LOS, contact type, forecast template activities
             * with scope, hazard markers and approval state, the dynamic activities
             * projected into its dynamic window marked distinctly from template activities,
             * and each spacecraft's current dynamic list (BD-39). */
        @ConopsTrace { refs = "CAP-10"; }
    }

    requirement <'REQ-051'> activeView : ServiceRequirement {
        doc /* For each active contact execution passplan shall serve the contact window,
             * AOS and LOS, tasks with state, result and step progress, the running
             * task, any open prompt, whether it is held, and remaining time to LOS in
             * seconds. */
        @ConopsTrace { refs = "CAP-10"; }
    }

    requirement <'REQ-052'> historyView : ServiceRequirement {
        doc /* passplan shall serve complete contact executions with each task's result
             * and reason and the contact's grade, kept for at least 7 days. */
        @ConopsTrace { refs = "CAP-10"; }
    }

    requirement <'REQ-053'> liveUpdates : ServiceRequirement {
        doc /* passplan shall stream contact execution, task, prompt, hold,
             * DynamicListMode and PassplanMode changes to the UI within 1 s (wall clock) of the change. */
        @ConopsTrace { refs = "CAP-10"; }
    }

    requirement <'REQ-054'> roles : ServiceRequirement {
        doc /* passplan shall allow approvals and PassplanMode changes only for the
             * Ops Lead role; and DynamicListMode changes, dynamic-list edits, holds, task commands
             * and prompt responses for the Operator or Ops Lead role. External
             * automation acts under one of these roles. */
        @ConopsTrace { refs = ("CAP-07", "CAP-08", "CAP-10", "CAP-14"); }
    }

    requirement <'REQ-055'> forecast : ServiceRequirement {
        doc /* passplan shall maintain the passplan: for each future contact execution,
             * forecast start and end times for its template activities (from earliest
             * starts and expected_duration_s) and for the dynamic activities projected
             * into its dynamic window (BD-39, BD-40), recomputed within 5 s of a change
             * to the contact schedule, a template, a dynamic list or a task result; for
             * past ones, the actual times and results. The forecast is provisional and
             * shall be presented as subject to change. */
        @ConopsTrace { refs = ("CAP-02", "CAP-10"); }
    }

    // ---------------- Recording and state (CAP-11) ----------------

    requirement <'REQ-060'> publishStatus : ServiceRequirement {
        doc /* passplan shall publish every contact execution and task state change as
             * an event keyed by SCID, with time, actor and reason. */
        @ConopsTrace { refs = "CAP-11"; }
    }

    requirement <'REQ-061'> outbox : ServiceRequirement {
        doc /* passplan shall commit each state change and its outgoing event atomically
             * (transactional outbox), so they cannot diverge. */
        @ConopsTrace { refs = "CAP-11"; }
    }

    requirement <'REQ-062'> survivesRestart : ServiceRequirement {
        doc /* After a restart passplan shall keep the passplan (scheduled, active and
             * complete contact executions), holds, open prompts, and each
             * spacecraft's DynamicListMode and PassplanMode, and shall reconcile task executions that were in progress
             * with command-telemetry by execution ID. */
        @ConopsTrace { refs = "CAP-11"; }
    }

    requirement <'REQ-063'> publishOperatorActions : ServiceRequirement {
        doc /* passplan shall publish every operator or automation action (DynamicListMode
             * change, dynamic-list edit, hold, resume, task command, prompt response,
             * approval decision, PassplanMode change) as an event with actor, time and
             * reason. */
        @ConopsTrace { refs = ("CAP-11", "CAP-14"); }
    }

    // ---------------- Demo environment (CAP-13) ----------------

    requirement <'REQ-701'> oneCommandDemo : DemoRequirement {
        doc /* The demo shall start with one docker compose command on a laptop and run
             * within 4 CPU cores and 8 GB RAM for all containers. */
        @ConopsTrace { refs = "CAP-13"; }
    }

    requirement <'REQ-702'> simulatedTime : DemoRequirement {
        doc /* Every component shall take time from the shared simulated clock, which
             * supports speeds from 1x to 600x and pause. */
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

    // ---------------- Platform (Kubernetes readiness) ----------------

    requirement <'REQ-901'> liveness : ServiceRequirement {
        doc /* The service shall expose GET /healthz that returns 200 while the
             * process is running, without checking dependencies. */
    }

    requirement <'REQ-902'> readiness : ServiceRequirement {
        doc /* The service shall expose GET /readyz that returns 200 only when it
             * can serve traffic, and 503 otherwise. */
    }

    requirement <'REQ-903'> gracefulShutdown : ServiceRequirement {
        doc /* On SIGTERM the service shall stop accepting new requests, report
             * not-ready, and finish in-flight requests within the configured
             * shutdown timeout. */
    }

    requirement <'REQ-904'> metrics : ServiceRequirement {
        doc /* The service shall expose Prometheus metrics at GET /metrics with
             * request rate, error count and duration per route. */
    }

    requirement <'REQ-905'> structuredLogs : ServiceRequirement {
        doc /* The service shall write structured JSON logs to stdout, each line
             * carrying the request's trace ID when one exists. */
    }
}
