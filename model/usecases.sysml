package PassPlanUseCases {
    doc /* Use cases for passplan. UC-nn traces to CONOPS scenario OS-nn (rev. 7). */

    private import PassPlanStructure::*;
    private import PassPlanTraceability::*;

    use case def <'UC-01'> BuildContactExecutions {
        doc /* Receive a contact schedule, reject overlapping contacts, and create a
             * contact execution for each upcoming contact from the template for its
             * contact type, forecasting its tasks in the passplan. */
        @ConopsTrace { refs = "OS-01"; }
        subject passplan : PassPlanService;
        actor missionPlanning : MissionPlanningEmulator;
        actor procedureManager : ProcedureManager;
    }

    use case def <'UC-02'> ManageDynamicList {
        doc /* Keep each spacecraft's priority-ordered dynamic list: replace it from
             * Mission Planning (automated spacecraft) or apply an operator's edits
             * (manual spacecraft), and validate its tasks. */
        @ConopsTrace { refs = "OS-02"; }
        subject passplan : PassPlanService;
        actor missionPlanning : MissionPlanningEmulator;
        actor operator : SpacecraftOperator;
    }

    use case def <'UC-03'> UploadSpcLoad {
        doc /* Hold the latest SPC load per spacecraft and upload it with the
             * template's spc-load task, activating its schedule; retry or request a
             * contact on failure. */
        @ConopsTrace { refs = "OS-03"; }
        subject passplan : PassPlanService;
        actor missionPlanning : MissionPlanningEmulator;
        actor commandTelemetry : CommandTelemetryEmulator;
    }

    use case def <'UC-04'> ExecuteContactAutomated {
        doc /* Drive a contact execution from contact.start to contact.stop: run
             * template tasks in order from their earliest starts, dynamic tasks by
             * priority in the dynamic window, check each task first, cancel tasks at
             * their bounds, and grade the contact. */
        @ConopsTrace { refs = "OS-04"; }
        subject passplan : PassPlanService;
        actor commandTelemetry : CommandTelemetryEmulator;
    }

    use case def <'UC-05'> ExecuteContactManual {
        doc /* As UC-04, but the operator manages and starts dynamic tasks. */
        @ConopsTrace { refs = "OS-05"; }
        subject passplan : PassPlanService;
        actor operator : SpacecraftOperator;
        actor commandTelemetry : CommandTelemetryEmulator;
    }

    use case def <'UC-06'> HandleTaskFailure {
        doc /* Record a failed procedure run or failed pre-start check with its reason
             * and continue the contact; failed dynamic tasks stay on the list; raise a
             * watchdog event for a stalled run. */
        @ConopsTrace { refs = "OS-06"; }
        subject passplan : PassPlanService;
        actor commandTelemetry : CommandTelemetryEmulator;
    }

    use case def <'UC-07'> ApproveHazardousProcedure {
        doc /* Request and enforce Ops Lead approval for hazardous tasks. */
        @ConopsTrace { refs = "OS-07"; }
        subject passplan : PassPlanService;
        actor opsLead : OpsLead;
    }

    use case def <'UC-08'> RespondToModeChange {
        doc /* Re-check upcoming contact executions when a spacecraft changes mode;
             * alert and request contacts on entry to Contingency. */
        @ConopsTrace { refs = "OS-08"; }
        subject passplan : PassPlanService;
        actor commandTelemetry : CommandTelemetryEmulator;
        actor missionPlanning : MissionPlanningEmulator;
    }

    use case def <'UC-09'> PauseAndResume {
        doc /* Stop passplan starting any task, then resume cleanly. */
        @ConopsTrace { refs = "OS-09"; }
        subject passplan : PassPlanService;
        actor opsLead : OpsLead;
    }

    use case def <'UC-10'> ApplyScheduleChange {
        doc /* Update, keep or cancel contact executions when a revised schedule
             * arrives; active ones finish under the old schedule. */
        @ConopsTrace { refs = "OS-10"; }
        subject passplan : PassPlanService;
        actor missionPlanning : MissionPlanningEmulator;
    }

    use case def <'UC-11'> HandleMissedOrShortContact {
        doc /* Keep to the scheduled times when the link doesn't come up or drops
             * early; record task failures and ground AOS/LOS; grade the contact fail. */
        @ConopsTrace { refs = "OS-11"; }
        subject passplan : PassPlanService;
        actor ground : GroundEmulator;
    }

    use case def <'UC-12'> ProvideSituationalAwareness {
        doc /* Serve the passplan to the operator UI: upcoming, active and as-executed
             * contact executions. */
        @ConopsTrace { refs = "OS-12"; }
        subject passplan : PassPlanService;
        actor operator : SpacecraftOperator;
        actor ui : PassPlanUi;
    }

    use case def <'UC-13'> TrackCatalogChanges {
        doc /* Keep a copy of the procedure and template catalog and re-validate
             * affected contact executions when it changes. */
        @ConopsTrace { refs = "OS-13"; }
        subject passplan : PassPlanService;
        actor procedureManager : ProcedureManager;
    }

    use case def <'UC-14'> RunDemoScenario {
        doc /* Bring up the whole demo with Docker Compose and run a scenario on the
             * simulated clock, with scripted faults. */
        @ConopsTrace { refs = "OS-14"; }
        subject demo : DemoSystem;
        actor demoOperator : DemoOperator;
    }

    use case def <'UC-15'> RespondToPrompt {
        doc /* Publish a procedure's prompt and apply the response (retry, skip, abort)
             * from an operator or external automation; the contact's task sequence
             * waits meanwhile. */
        @ConopsTrace { refs = "OS-15"; }
        subject passplan : PassPlanService;
        actor commandTelemetry : CommandTelemetryEmulator;
        actor operator : SpacecraftOperator;
        actor automation : ExternalAutomation;
    }

    use case def <'UC-16'> HoldContactExecution {
        doc /* Let an operator hold an active contact execution, start, cancel or skip
             * its tasks by hand, and resume automation. */
        @ConopsTrace { refs = "OS-16"; }
        subject passplan : PassPlanService;
        actor operator : SpacecraftOperator;
        actor commandTelemetry : CommandTelemetryEmulator;
    }
}
