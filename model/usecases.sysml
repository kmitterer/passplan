package PassPlanUseCases {
    doc /* Use cases for passplan. UC-nn traces to CONOPS scenario OS-nn. */

    private import PassPlanStructure::*;
    private import PassPlanTraceability::*;

    use case def <'UC-01'> BuildPassesFromSchedule {
        doc /* Receive a contact schedule version and build a pass for each upcoming
             * contact from its assigned template, resolving start rules and the
             * dynamic window to planned times. */
        @ConopsTrace { refs = "OS-01"; }
        subject passplan : PassPlanService;
        actor missionPlanning : MissionPlanningEmulator;
        actor procedureManager : ProcedureManager;
    }

    use case def <'UC-02'> ManageDynamicList {
        doc /* Keep each spacecraft's dynamic list: replace it from Mission Planning
             * (automated spacecraft) or apply an operator's edits (manual spacecraft),
             * and validate its items. */
        @ConopsTrace { refs = "OS-02"; }
        subject passplan : PassPlanService;
        actor missionPlanning : MissionPlanningEmulator;
        actor operator : SpacecraftOperator;
    }

    use case def <'UC-03'> UploadSpcLoad {
        doc /* Hold the latest SPC load per spacecraft and upload it with the
             * template's spc-load procedure; retry or request a contact on failure. */
        @ConopsTrace { refs = "OS-03"; }
        subject passplan : PassPlanService;
        actor missionPlanning : MissionPlanningEmulator;
        actor commandTelemetry : CommandTelemetryEmulator;
    }

    use case def <'UC-04'> ExecutePassAutomated {
        doc /* Drive a pass from AOS to LOS: run template procedures by start rule,
             * then the spacecraft's dynamic list in the window, checking each procedure
             * first and removing items that succeed. */
        @ConopsTrace { refs = "OS-04"; }
        subject passplan : PassPlanService;
        actor ground : GroundEmulator;
        actor commandTelemetry : CommandTelemetryEmulator;
    }

    use case def <'UC-05'> ExecutePassManual {
        doc /* As UC-04, but the operator manages and starts dynamic-list items. */
        @ConopsTrace { refs = "OS-05"; }
        subject passplan : PassPlanService;
        actor operator : SpacecraftOperator;
        actor commandTelemetry : CommandTelemetryEmulator;
    }

    use case def <'UC-06'> HandleProcedureFailure {
        doc /* Record a failed procedure or failed pre-start check with its reason;
             * skip dependants; failed dynamic items stay in the list. */
        @ConopsTrace { refs = "OS-06"; }
        subject passplan : PassPlanService;
        actor commandTelemetry : CommandTelemetryEmulator;
    }

    use case def <'UC-07'> ApproveHazardousProcedure {
        doc /* Request and enforce Ops Lead approval for hazardous procedures. */
        @ConopsTrace { refs = "OS-07"; }
        subject passplan : PassPlanService;
        actor opsLead : OpsLead;
    }

    use case def <'UC-08'> RespondToModeChange {
        doc /* Re-check upcoming passes when a spacecraft changes mode; alert and
             * request contacts on entry to Contingency. */
        @ConopsTrace { refs = "OS-08"; }
        subject passplan : PassPlanService;
        actor commandTelemetry : CommandTelemetryEmulator;
        actor missionPlanning : MissionPlanningEmulator;
    }

    use case def <'UC-09'> PauseAndResume {
        doc /* Stop passplan starting any procedure, then resume cleanly. */
        @ConopsTrace { refs = "OS-09"; }
        subject passplan : PassPlanService;
        actor opsLead : OpsLead;
    }

    use case def <'UC-10'> ApplyScheduleChange {
        doc /* Update, keep or cancel passes when a revised schedule arrives. */
        @ConopsTrace { refs = "OS-10"; }
        subject passplan : PassPlanService;
        actor missionPlanning : MissionPlanningEmulator;
    }

    use case def <'UC-11'> HandleMissedOrShortContact {
        doc /* Mark passes Missed or Partial; unrun dynamic items stay in the list. */
        @ConopsTrace { refs = "OS-11"; }
        subject passplan : PassPlanService;
        actor ground : GroundEmulator;
    }

    use case def <'UC-12'> ProvideSituationalAwareness {
        doc /* Serve upcoming, active and as-executed pass views to the operator UI. */
        @ConopsTrace { refs = "OS-12"; }
        subject passplan : PassPlanService;
        actor operator : SpacecraftOperator;
        actor ui : PassPlanUi;
    }

    use case def <'UC-13'> TrackCatalogChanges {
        doc /* Keep a copy of the procedure and template catalog and re-validate
             * affected passes when it changes. */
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
}
