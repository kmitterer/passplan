package PassPlanRequirements {
    doc /* Requirements for passplan and the demo. Every requirement has a stable
         * short name REQ-nnn, never reused; tests that verify it carry the same ID.
         *   REQ-0xx  passplan functional requirements, traced to CONOPS CAP-nn
         *   REQ-7xx  demo environment requirements
         *   REQ-9xx  platform (Kubernetes readiness) requirements
         * Default values quoted here are configurable unless stated otherwise.
         * Times are simulated time. */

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

    // ---------------- Ingest and pass building (CAP-01, CAP-02, CAP-12) ----------------

    requirement <'REQ-001'> ingestContactSchedule : ServiceRequirement {
        doc /* passplan shall consume per-spacecraft contact schedules from Mission
             * Planning. Each holds the complete schedule for one spacecraft over the
             * horizon (contact ID, antenna, AOS, LOS and template name per contact) and
             * supersedes the previous schedule for that spacecraft. */
        @ConopsTrace { refs = "CAP-01"; }
    }

    requirement <'REQ-002'> buildPass : ServiceRequirement {
        doc /* For each scheduled contact within the horizon (default 24 h), passplan
             * shall build a pass from the assigned template, resolving every start rule
             * (AOS + t, LOS - t, after P) and the dynamic window to planned times. */
        @ConopsTrace { refs = "CAP-02"; }
    }

    requirement <'REQ-003'> applyScheduleChange : ServiceRequirement {
        doc /* When a newer schedule for a spacecraft changes a contact, passplan shall
             * update its pass in place; when it no longer contains a contact, passplan
             * shall cancel the pass unless the pass is Active. */
        @ConopsTrace { refs = ("CAP-01", "CAP-02"); }
    }

    requirement <'REQ-004'> unknownTemplate : ServiceRequirement {
        doc /* If a contact names a template not in the catalog, passplan shall mark the
             * pass invalid, raise an alert and start no procedures for it. */
        @ConopsTrace { refs = "CAP-02"; }
    }

    requirement <'REQ-005'> ingestDynamicList : ServiceRequirement {
        doc /* passplan shall keep one dynamic list per spacecraft, independent of
             * contacts: an ordered list of items (item ID, procedure ID, arguments). For
             * a spacecraft in automated mode, the latest list from Mission Planning
             * replaces the previous one, and passplan shall mark each item valid or not
             * (the procedure exists and applies to the spacecraft's mode). */
        @ConopsTrace { refs = ("CAP-01", "CAP-02"); }
    }

    requirement <'REQ-006'> manualDynamicList : ServiceRequirement {
        doc /* For a spacecraft in manual mode, passplan shall let an Operator add, remove
             * and reorder items in the spacecraft's dynamic list, and shall record, but
             * not apply, dynamic lists from Mission Planning. */
        @ConopsTrace { refs = "CAP-07"; }
    }

    requirement <'REQ-007'> trackCatalog : ServiceRequirement {
        doc /* passplan shall keep a copy of the procedure and template catalog from
             * procedure-manager and, within 5 s of a catalog change (including
             * retirement), re-validate (and for templates rebuild) the upcoming passes
             * and dynamic lists that use the changed item. */
        @ConopsTrace { refs = "CAP-12"; }
    }

    requirement <'REQ-008'> buildPerformance : ServiceRequirement {
        doc /* passplan shall build or rebuild all passes for a schedule version of up
             * to 1000 contacts within 5 s of receiving it. */
        @ConopsTrace { refs = "CAP-02"; }
    }

    // ---------------- SPC loads (CAP-03) ----------------

    requirement <'REQ-010'> holdSpcLoad : ServiceRequirement {
        doc /* passplan shall hold at most one waiting SPC load per spacecraft; a newer
             * load replaces an older one still waiting. The template's spc-load procedure
             * shall receive the waiting load's reference as an argument, and shall be
             * skipped with reason "no load waiting" when there is none. A load that
             * Mission Planning retracts shall be dropped if it is still waiting. */
        @ConopsTrace { refs = "CAP-03"; }
    }

    requirement <'REQ-011'> confirmSpcLoad : ServiceRequirement {
        doc /* passplan shall mark a load uploaded only when command-telemetry reports the
             * spc-load procedure succeeded; otherwise the load stays waiting for the
             * next pass. */
        @ConopsTrace { refs = "CAP-03"; }
    }

    requirement <'REQ-012'> spcLoadAtRisk : ServiceRequirement {
        doc /* If no pass for the spacecraft starts before a waiting load's first timed
             * action, passplan shall raise an alert and publish a contact request. */
        @ConopsTrace { refs = ("CAP-03", "CAP-09"); }
    }

    // ---------------- Pre-start checks (CAP-04) ----------------

    requirement <'REQ-020'> checkMode : ServiceRequirement {
        doc /* Before starting a procedure, passplan shall verify the spacecraft's current
             * mode is in the procedure's modes; otherwise it shall skip the activity with
             * the mode as the reason. */
        @ConopsTrace { refs = "CAP-04"; }
    }

    requirement <'REQ-021'> checkConstraints : ServiceRequirement {
        doc /* Before starting a procedure, passplan shall evaluate every constraint
             * against the latest spacecraft state; a constraint on a value older than the
             * staleness limit (default 10 s) counts as false. If any is false, passplan
             * shall skip the activity, recording the constraint and the value seen. */
        @ConopsTrace { refs = "CAP-04"; }
    }

    requirement <'REQ-022'> checkTimeFit : ServiceRequirement {
        doc /* passplan shall start a procedure only if now + expected_duration_s + margin
             * (default 5 s) is no later than LOS for template procedures, or the dynamic
             * window end for dynamic items. */
        @ConopsTrace { refs = "CAP-04"; }
    }

    requirement <'REQ-023'> requireApproval : ServiceRequirement {
        doc /* passplan shall request Ops Lead approval for each hazardous activity at
             * least the approval lead time (default 15 min) before the AOS of the pass
             * where it may run (for dynamic items, the spacecraft's next pass), or at
             * once if that is sooner, and shall start it only with an approval granted.
             * Without one, a template activity is skipped and a dynamic item stays in
             * the list. */
        @ConopsTrace { refs = "CAP-04"; }
    }

    // ---------------- Execution (CAP-05, CAP-06, CAP-07) ----------------

    requirement <'REQ-030'> startProcedure : ServiceRequirement {
        doc /* passplan shall start a procedure by calling command-telemetry with the
             * procedure ID, arguments, SCID and the activity ID as idempotency key. */
        @ConopsTrace { refs = "CAP-05"; }
    }

    requirement <'REQ-031'> trackProcedure : ServiceRequirement {
        doc /* passplan shall track each run to a terminal state from command-telemetry
             * events; if none arrives by expected_duration_s + run timeout (default 30 s),
             * it shall query the run and mark it failed if still unresolved. */
        @ConopsTrace { refs = "CAP-05"; }
    }

    requirement <'REQ-032'> sequentialPerSpacecraft : ServiceRequirement {
        doc /* In the first version, passplan shall have at most one procedure running
             * per spacecraft at a time. */
        @ConopsTrace { refs = "CAP-05"; }
    }

    requirement <'REQ-033'> templateStartRules : ServiceRequirement {
        doc /* passplan shall start each template procedure when its start rule fires.
             * If another procedure is running then, it shall start as soon as that one
             * ends, subject to REQ-022. */
        @ConopsTrace { refs = "CAP-06"; }
    }

    requirement <'REQ-034'> skipDependants : ServiceRequirement {
        doc /* If a procedure does not succeed, passplan shall skip every template
             * procedure whose start rule is "after" it, directly or transitively. */
        @ConopsTrace { refs = "CAP-06"; }
    }

    requirement <'REQ-035'> runDynamicList : ServiceRequirement {
        doc /* For a spacecraft in automated mode, passplan shall start the spacecraft's
             * dynamic-list items in order during the dynamic window of any of its passes,
             * while no template procedure is due or running and the next item fits the
             * remaining window (REQ-022). If the next item does not fit, dynamic
             * execution stops for that window. */
        @ConopsTrace { refs = ("CAP-06", "CAP-07"); }
    }

    requirement <'REQ-036'> passLifecycle : ServiceRequirement {
        doc /* passplan shall move a pass to Ready at the ready lead time (default 2 min)
             * before AOS, to Active on AOS, and to Missed if no AOS arrives within the
             * AOS tolerance (default 60 s). At LOS it shall close the pass as Completed
             * (all activities succeeded), Failed (none succeeded) or Partial (otherwise). */
        @ConopsTrace { refs = "CAP-06"; }
    }

    requirement <'REQ-037'> dynamicItemCompletion : ServiceRequirement {
        doc /* passplan shall remove a dynamic item from the spacecraft's list once it
             * succeeds, shall never start the same item ID again, and shall publish the
             * completion so Mission Planning can omit it from its next list. Items that
             * fail or do not run stay in the list in their position. */
        @ConopsTrace { refs = ("CAP-06", "CAP-07"); }
    }

    requirement <'REQ-038'> executionMode : ServiceRequirement {
        doc /* passplan shall keep an execution mode (automated or manual) per spacecraft,
             * changeable by an Operator at any time and applied from the next dynamic
             * item. In manual mode, dynamic items start only on an Operator's request,
             * still subject to REQ-020 to REQ-023. Template procedures run automatically
             * in both modes. */
        @ConopsTrace { refs = "CAP-07"; }
    }

    // ---------------- Pause (CAP-08) ----------------

    requirement <'REQ-040'> pause : ServiceRequirement {
        doc /* passplan shall let the Ops Lead pause and resume execution. While paused,
             * passplan shall start no procedure for any spacecraft, and shall keep
             * tracking runs already in progress. */
        @ConopsTrace { refs = "CAP-08"; }
    }

    requirement <'REQ-041'> resume : ServiceRequirement {
        doc /* On resume, passplan shall skip template activities whose start time passed
             * while paused, with reason "paused". Dynamic items not started stay in the
             * list. */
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
             * re-check its upcoming passes against the new mode, and publish a contact
             * request. */
        @ConopsTrace { refs = ("CAP-04", "CAP-09"); }
    }

    // ---------------- Situational awareness (CAP-10) ----------------

    requirement <'REQ-050'> upcomingView : ServiceRequirement {
        doc /* passplan shall serve upcoming passes, filterable by time range and SCID,
             * with antenna, AOS, LOS, template, planned template activities, hazard
             * markers and approval state, and each spacecraft's current dynamic list. */
        @ConopsTrace { refs = "CAP-10"; }
    }

    requirement <'REQ-051'> activeView : ServiceRequirement {
        doc /* For each active pass passplan shall serve start and stop time, activities
             * with status, the current activity, and remaining contact time in seconds. */
        @ConopsTrace { refs = "CAP-10"; }
    }

    requirement <'REQ-052'> historyView : ServiceRequirement {
        doc /* passplan shall serve as-executed passes with each activity's final status
             * and reason and the pass result, kept for at least 7 days. */
        @ConopsTrace { refs = "CAP-10"; }
    }

    requirement <'REQ-053'> liveUpdates : ServiceRequirement {
        doc /* passplan shall stream pass, activity, mode and pause changes to the UI
             * within 1 s (wall clock) of the change. */
        @ConopsTrace { refs = "CAP-10"; }
    }

    requirement <'REQ-054'> roles : ServiceRequirement {
        doc /* passplan shall allow approvals and pause/resume only for the Ops Lead role,
             * and execution-mode changes, dynamic-list edits and manual starts for the
             * Operator or Ops Lead role. */
        @ConopsTrace { refs = ("CAP-07", "CAP-08", "CAP-10"); }
    }

    // ---------------- Recording and state (CAP-11) ----------------

    requirement <'REQ-060'> publishStatus : ServiceRequirement {
        doc /* passplan shall publish every pass and activity state change as an event
             * keyed by SCID, with time, actor and reason. */
        @ConopsTrace { refs = "CAP-11"; }
    }

    requirement <'REQ-063'> publishOperatorActions : ServiceRequirement {
        doc /* passplan shall publish every operator action (execution mode change,
             * dynamic-list edit, manual start, approval decision, pause, resume) as an
             * event with actor, time and reason. */
        @ConopsTrace { refs = "CAP-11"; }
    }

    requirement <'REQ-061'> outbox : ServiceRequirement {
        doc /* passplan shall commit each state change and its outgoing event atomically
             * (transactional outbox), so they cannot diverge. */
        @ConopsTrace { refs = "CAP-11"; }
    }

    requirement <'REQ-062'> survivesRestart : ServiceRequirement {
        doc /* After a restart passplan shall keep all planned and as-executed passes, the
             * execution modes and the pause state, and shall reconcile runs that were in
             * progress with command-telemetry by idempotency key. */
        @ConopsTrace { refs = "CAP-11"; }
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
             * scenario shall produce the same pass results. */
        @ConopsTrace { refs = "CAP-13"; }
    }

    requirement <'REQ-704'> faultInjection : DemoRequirement {
        doc /* The emulators shall support injecting procedure failures, command
             * rejections, mode changes, missed contacts and early LOS, both scripted and
             * on demand. */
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
