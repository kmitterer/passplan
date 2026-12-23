package PassPlanUseCases {
    doc /* Use cases for passplan. UC-nn traces to CONOPS scenario OS-nn (rev. 8).
         * Retired IDs (not to be reused): UC-08 (spacecraft mode changes; spacecraft
         * modes are out of scope for v1, BD-45). */

    private import PassPlanStructure::*;
    private import PassPlanTraceability::*;

    use case def <'UC-01'> BuildContactExecutions {
        doc /* Receive a contact schedule, reject overlapping contacts, and create a
             * contact execution for each upcoming contact from the template for its
             * contact type, forecasting its tasks in the passplan. */
        @ConopsTrace { refs = "OS-01"; }
        subject passplanExecutive : PassPlanExecutive;
        actor missionPlanning : MissionPlanningEmulator;
        actor passplanAdministrator : PassPlanAdministrator;
    }

    use case def <'UC-02'> ManageDynamicList {
        doc /* passplan-administrator keeps the dynamic list allocated to each spacecraft: it
             * puts activities from Mission Planning at the end, applies operator edits
             * (add, remove, reorder) at any time, and sends the complete list to
             * passplan-executive, which validates its activities (BD-51 to BD-53). */
        @ConopsTrace { refs = "OS-02"; }
        subject passplanAdministrator : PassPlanAdministrator;
        actor passplanExecutive : PassPlanExecutive;
        actor missionPlanning : MissionPlanningEmulator;
        actor operator : SpacecraftOperator;
    }

    use case def <'UC-03'> UploadSpcLoad {
        doc /* Run the daily spc-load task that Mission Planning adds to the dynamic
             * list, activating its schedule; leave it on the list on failure and
             * request a contact if none remains before the day it covers (BD-36). */
        @ConopsTrace { refs = "OS-03"; }
        subject passplanExecutive : PassPlanExecutive;
        actor missionPlanning : MissionPlanningEmulator;
        actor commandControl : CommandControlEmulator;
    }

    use case def <'UC-04'> ExecuteContactAutomated {
        doc /* Drive a contact execution from contact.start to contact.stop: run
             * template activities in order from their earliest starts, dynamic activities in
             * list order in the dynamic window, check each task first, cancel tasks at
             * their bounds, and grade the contact. */
        @ConopsTrace { refs = "OS-04"; }
        subject passplanExecutive : PassPlanExecutive;
        actor commandControl : CommandControlEmulator;
    }

    use case def <'UC-05'> ExecuteContactManual {
        doc /* As UC-04, but the operator starts the dynamic activities. */
        @ConopsTrace { refs = "OS-05"; }
        subject passplanExecutive : PassPlanExecutive;
        actor operator : SpacecraftOperator;
        actor commandControl : CommandControlEmulator;
    }

    use case def <'UC-06'> HandleTaskFailure {
        doc /* Record a failed task execution or failed pre-start check with its reason
             * and continue the contact; failed dynamic activities stay on the list; raise a
             * watchdog event for a stalled task execution. */
        @ConopsTrace { refs = "OS-06"; }
        subject passplanExecutive : PassPlanExecutive;
        actor commandControl : CommandControlEmulator;
    }

    use case def <'UC-07'> ApproveHazardousProcedure {
        doc /* Request and enforce Ops Lead approval for hazardous tasks. */
        @ConopsTrace { refs = "OS-07"; }
        subject passplanExecutive : PassPlanExecutive;
        actor opsLead : OpsLead;
    }

    use case def <'UC-09'> PauseAndResume {
        doc /* Pause passplan for a selection of spacecraft (no task starts for them),
             * then resume cleanly (BD-44). */
        @ConopsTrace { refs = "OS-09"; }
        subject passplanExecutive : PassPlanExecutive;
        actor opsLead : OpsLead;
    }

    use case def <'UC-10'> ApplyScheduleChange {
        doc /* Update, keep or cancel contact executions when a revised schedule
             * arrives; active ones finish under the old schedule. */
        @ConopsTrace { refs = "OS-10"; }
        subject passplanExecutive : PassPlanExecutive;
        actor missionPlanning : MissionPlanningEmulator;
    }

    use case def <'UC-11'> HandleMissedOrShortContact {
        doc /* Keep to the scheduled times when the link doesn't come up or drops
             * early; record task failures and ground AOS/LOS; grade the contact fail. */
        @ConopsTrace { refs = "OS-11"; }
        subject passplanExecutive : PassPlanExecutive;
        actor ground : GroundEmulator;
    }

    use case def <'UC-12'> ProvideSituationalAwareness {
        doc /* Serve the passplan to the operator UI: upcoming, active and as-executed
             * contact executions, and the contact timeline that shows them together
             * around now (REQ-066). */
        @ConopsTrace { refs = "OS-12"; }
        subject passplanExecutive : PassPlanExecutive;
        actor operator : SpacecraftOperator;
        actor ui : PassPlanUi;
    }

    use case def <'UC-13'> TrackCatalogChanges {
        doc /* Keep a copy of the procedure and template catalog and re-validate
             * affected contact executions when it changes. */
        @ConopsTrace { refs = "OS-13"; }
        subject passplanExecutive : PassPlanExecutive;
        actor passplanAdministrator : PassPlanAdministrator;
    }

    use case def <'UC-14'> RunDemoScenario {
        doc /* Bring up the whole demo with Docker Compose and run a scenario on the
             * simulated clock, with scripted faults. */
        @ConopsTrace { refs = "OS-14"; }
        subject demo : DemoSystem;
        actor demoOperator : DemoOperator;
    }

    use case def <'UC-15'> RespondToPrompt {
        doc /* Publish a procedure's prompt and apply the response (retry or cancel)
             * from an operator; the contact's task sequence
             * waits meanwhile. */
        @ConopsTrace { refs = "OS-15"; }
        subject passplanExecutive : PassPlanExecutive;
        actor commandControl : CommandControlEmulator;
        actor operator : SpacecraftOperator;
    }

    use case def <'UC-16'> HoldContactExecution {
        doc /* Let an operator hold an active contact execution, start or cancel
             * its tasks by hand, and resume automation. */
        @ConopsTrace { refs = "OS-16"; }
        subject passplanExecutive : PassPlanExecutive;
        actor operator : SpacecraftOperator;
        actor commandControl : CommandControlEmulator;
    }
}
