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
         * superseded by BD-16 and BD-27). */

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
             * its contact type, resolving each template task's earliest start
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
             * contacts: a priority-ordered list of independent tasks (item ID, procedure
             * ID, arguments as user-defined key/value pairs). For a spacecraft in automated mode, the latest list from
             * Mission Planning replaces the previous one, and passplan shall mark each
             * task valid or not (the procedure exists and applies to the spacecraft's
             * mode). */
        @ConopsTrace { refs = ("CAP-01", "CAP-02"); }
    }

    requirement <'REQ-006'> manualDynamicList : ServiceRequirement {
        doc /* For a spacecraft in manual mode, passplan shall let an Operator or
             * external automation add, remove and reorder tasks in the spacecraft's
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

    requirement <'REQ-010'> holdSpcLoad : ServiceRequirement {
        doc /* passplan shall hold at most one waiting SPC load per spacecraft; a newer
             * load replaces an older one still waiting. The template's spc-load task
             * shall receive the waiting load's reference and schedule_version as
             * arguments, and shall be skipped with reason "no load waiting" when there
             * is none. A load that Mission Planning retracts shall be dropped if it is
             * still waiting. */
        @ConopsTrace { refs = "CAP-03"; }
    }

    requirement <'REQ-011'> confirmSpcLoad : ServiceRequirement {
        doc /* passplan shall mark a load uploaded and its schedule_version active only
             * when the spc-load task passes; otherwise the load stays waiting for the
             * next contact. */
        @ConopsTrace { refs = "CAP-03"; }
    }

    requirement <'REQ-012'> spcLoadAtRisk : ServiceRequirement {
        doc /* If no contact for the spacecraft becomes active before a waiting load's
             * first timed action, passplan shall raise an alert and publish a contact
             * request. */
        @ConopsTrace { refs = ("CAP-03", "CAP-09"); }
    }

    // ---------------- Pre-start checks (CAP-04) ----------------

    requirement <'REQ-020'> checkMode : ServiceRequirement {
        doc /* Before starting a task, passplan shall verify the spacecraft's current
             * mode is in the procedure's modes; otherwise the task shall not start,
             * with the mode as the reason. */
        @ConopsTrace { refs = "CAP-04"; }
    }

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
             * for dynamic tasks. */
        @ConopsTrace { refs = "CAP-04"; }
    }

    requirement <'REQ-023'> requireApproval : ServiceRequirement {
        doc /* passplan shall request Ops Lead approval for each hazardous task at
             * least the approval lead time (default 15 min) before the contact.start of
             * the contact where it may run (for dynamic tasks, the spacecraft's next
             * contact), or at once if that is sooner, and shall start it only with an
             * approval granted. */
        @ConopsTrace { refs = "CAP-04"; }
    }

    requirement <'REQ-024'> failedCheckOutcome : ServiceRequirement {
        doc /* When a pre-start check (REQ-020 to REQ-023, REQ-026) stops a task from
             * starting, passplan shall skip a template task, completing it as fail
             * with the check as the reason, and shall leave a dynamic task on the list
             * without counting it toward the contact's grade. */
        @ConopsTrace { refs = "CAP-04"; }
    }

    requirement <'REQ-026'> checkScope : ServiceRequirement {
        doc /* passplan shall start a spacecraft task only between AOS and LOS, and a
             * ground task only between contact.start and contact.stop. */
        @ConopsTrace { refs = "CAP-04"; }
    }

    // ---------------- Execution (CAP-05, CAP-06, CAP-07) ----------------

    requirement <'REQ-030'> startProcedure : ServiceRequirement {
        doc /* passplan shall start a task's procedure by publishing a procedure start
             * event to command-telemetry with the procedure ID, arguments, SCID and a
             * run ID derived from the task ID as idempotency key. */
        @ConopsTrace { refs = "CAP-05"; }
    }

    requirement <'REQ-031'> trackProcedure : ServiceRequirement {
        doc /* passplan shall track each procedure run from command-telemetry status
             * events (step progress k/N, prompts, final result) to a final result. If a
             * running procedure reports no progress for the watchdog interval (default
             * 30 s), passplan shall publish a watchdog event and shall not change the
             * task's state. */
        @ConopsTrace { refs = "CAP-05"; }
    }

    requirement <'REQ-032'> oneTaskPerContact : ServiceRequirement {
        doc /* In the first version, passplan shall have at most one task running per
             * contact execution at a time. Ground tasks of two contact executions of the
             * same spacecraft whose contact windows overlap may run at the same time. */
        @ConopsTrace { refs = "CAP-05"; }
    }

    requirement <'REQ-033'> templateTaskOrder : ServiceRequirement {
        doc /* passplan shall start template tasks in template order, each at its
             * earliest start or when the previous task completes, whichever is later.
             * A task whose earliest start has passed shall start late if it passes
             * REQ-022; otherwise it shall be skipped and complete as fail. A failed
             * template task shall not stop the remaining tasks. */
        @ConopsTrace { refs = "CAP-06"; }
    }

    requirement <'REQ-035'> runDynamicList : ServiceRequirement {
        doc /* For a spacecraft in automated mode, during the dynamic window of an
             * active contact execution, whenever no template task is due or running,
             * passplan shall start the highest-priority task on the spacecraft's
             * dynamic list that passes REQ-020 to REQ-023 and REQ-026. A failed dynamic
             * task shall not stop the next one from starting. */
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
        doc /* passplan shall remove a dynamic task from the spacecraft's list once it
             * passes, shall never start the same item ID again, and shall publish the
             * completion so Mission Planning can omit it from its next list. Tasks that
             * fail or don't run stay on the list. Changes to the list shall not affect
             * a running task. */
        @ConopsTrace { refs = ("CAP-06", "CAP-07"); }
    }

    requirement <'REQ-038'> manualMode : ServiceRequirement {
        doc /* passplan shall keep a manual mode (on or off) per spacecraft, changeable
             * by an Operator at any time and applied from the next dynamic task. In
             * manual mode, dynamic tasks start only on an Operator's request, still
             * subject to the pre-start checks. Template tasks run automatically in both
             * modes. */
        @ConopsTrace { refs = "CAP-07"; }
    }

    requirement <'REQ-039'> forcedCancel : ServiceRequirement {
        doc /* passplan shall cancel a running spacecraft template task at LOS, a
             * running ground task at contact.stop and a running dynamic task at the end
             * of the dynamic window, by publishing a procedure cancel event; the task
             * shall complete as fail with reason "bound reached". This also applies to
             * a task that is prompting. */
        @ConopsTrace { refs = ("CAP-05", "CAP-06"); }
    }

    requirement <'REQ-047'> gradeContact : ServiceRequirement {
        doc /* When a contact execution completes, unless it is skipped (REQ-041),
             * passplan shall grade it pass only if
             * every task that ran passed, no template task was skipped, and either at
             * least one task ran or its template has no tasks; otherwise fail. Dynamic
             * tasks that didn't start do not count. */
        @ConopsTrace { refs = "CAP-06"; }
    }

    // ---------------- Pause (CAP-08) ----------------

    requirement <'REQ-040'> pause : ServiceRequirement {
        doc /* passplan shall let the Ops Lead pause and resume execution. While paused,
             * passplan shall start no task for any spacecraft, shall keep tracking
             * procedure runs already in progress, and shall still apply REQ-039. */
        @ConopsTrace { refs = "CAP-08"; }
    }

    requirement <'REQ-041'> resume : ServiceRequirement {
        doc /* On resume, for each contact execution between contact.start and
             * contact.stop, passplan shall apply the late-start rule of REQ-033 to
             * template tasks whose earliest start passed while paused. A contact
             * execution whose contact.stop passed while paused, with no task run,
             * shall complete as skipped rather than pass or fail. Dynamic tasks not
             * started stay on the list. */
        @ConopsTrace { refs = "CAP-08"; }
    }

    // ---------------- Contact requests (CAP-09) ----------------

    requirement <'REQ-045'> contactRequest : ServiceRequirement {
        doc /* passplan shall publish contact requests to Mission Planning with SCID,
             * reason and the time window in which a contact is needed. */
        @ConopsTrace { refs = "CAP-09"; }
    }

    requirement <'REQ-046'> contingencyEntry : ServiceRequirement {
        doc /* When a spacecraft enters Contingency mode, passplan shall alert operators,
             * re-check its upcoming contact executions against the new mode, and publish
             * a contact request. */
        @ConopsTrace { refs = ("CAP-04", "CAP-09"); }
    }

    // ---------------- Intervention (CAP-14) ----------------

    requirement <'REQ-042'> prompt : ServiceRequirement {
        doc /* When command-telemetry reports that a procedure run is prompting, passplan
             * shall move the task to prompting, publish the prompt, and start no further
             * task in that contact execution until it is answered. It shall accept one
             * response, retry, skip or abort, from an Operator or external automation:
             * retry starts a new procedure run for the task; skip completes the task as
             * fail and continues; abort completes the task as fail and starts no more
             * tasks in that contact execution. */
        @ConopsTrace { refs = "CAP-14"; }
    }

    requirement <'REQ-043'> hold : ServiceRequirement {
        doc /* passplan shall let an Operator hold and resume an active contact
             * execution. While held, passplan shall start no task in it automatically,
             * shall leave a running procedure running, and shall still apply REQ-039.
             * On resume, REQ-033 applies to pending template tasks. */
        @ConopsTrace { refs = "CAP-14"; }
    }

    requirement <'REQ-044'> taskCommands : ServiceRequirement {
        doc /* In a held contact execution, passplan shall let an Operator start a
             * pending template task or a task from the spacecraft's dynamic list
             * (subject to the pre-start checks), cancel the running task (completes as
             * fail) and skip a pending task (a template task completes as fail; a
             * dynamic task stays on the list). */
        @ConopsTrace { refs = "CAP-14"; }
    }

    // ---------------- Situational awareness (CAP-10) ----------------

    requirement <'REQ-050'> upcomingView : ServiceRequirement {
        doc /* passplan shall serve upcoming contact executions, filterable by time range
             * and SCID, with antenna, AOS, LOS, contact type, forecast template tasks
             * with scope, hazard markers and approval state, and each spacecraft's
             * current dynamic list. */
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
        doc /* passplan shall stream contact execution, task, prompt, hold, mode and
             * pause changes to the UI within 1 s (wall clock) of the change. */
        @ConopsTrace { refs = "CAP-10"; }
    }

    requirement <'REQ-054'> roles : ServiceRequirement {
        doc /* passplan shall allow approvals and pause/resume only for the Ops Lead
             * role; and manual-mode changes, dynamic-list edits, holds, task commands
             * and prompt responses for the Operator or Ops Lead role. External
             * automation acts under one of these roles. */
        @ConopsTrace { refs = ("CAP-07", "CAP-08", "CAP-10", "CAP-14"); }
    }

    requirement <'REQ-055'> forecast : ServiceRequirement {
        doc /* passplan shall maintain the passplan: for each future contact execution,
             * forecast task start and end times from earliest starts and
             * expected_duration_s, recomputed within 5 s of a change to the contact
             * schedule, a template, a dynamic list or a task result; for past ones, the
             * actual times and results. */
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
             * complete contact executions), holds, open prompts, manual modes and the
             * pause state, and shall reconcile procedure runs that were in progress
             * with command-telemetry by run ID. */
        @ConopsTrace { refs = "CAP-11"; }
    }

    requirement <'REQ-063'> publishOperatorActions : ServiceRequirement {
        doc /* passplan shall publish every operator or automation action (manual-mode
             * change, dynamic-list edit, hold, resume, task command, prompt response,
             * approval decision, pause, resume) as an event with actor, time and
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
             * antennas, initial modes, clock speed and scripted faults; running the same
             * scenario shall produce the same contact results. */
        @ConopsTrace { refs = "CAP-13"; }
    }

    requirement <'REQ-704'> faultInjection : DemoRequirement {
        doc /* The emulators shall support injecting procedure failures, procedure
             * prompts, stalled procedures, command rejections, mode changes, missed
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
