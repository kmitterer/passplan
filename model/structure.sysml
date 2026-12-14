package PassPlanStructure {
    doc /* Logical structure of the passplan demo: the applications, the items they
         * exchange and their interfaces. Kafka (events) and HTTP are the transport
         * and are not modeled as parts; each port def notes which one it uses.
         * Port defs are written from the provider's point of view; consumers use
         * the conjugate (~). See docs/design.md. */

    // ------------------------------------------------------------------
    // Items exchanged
    // ------------------------------------------------------------------

    item def ContactSchedule {
        doc /* The complete, versioned contact schedule for ONE spacecraft over the
             * horizon; each contact has contact ID, antenna, AOS, LOS and the assigned
             * pass template name. A newer one replaces the previous one for that SCID. */
    }
    item def SpcLoad {
        doc /* Stored program command load for one spacecraft, including transmitter
             * on/off times and the time of its first timed action. Published, or
             * retracted after a replan. */
    }
    item def DynamicList {
        doc /* The ordered list of one-off procedure calls for ONE spacecraft (item ID,
             * procedure ID, arguments), independent of any contact. Items run in the
             * dynamic window of whichever contact comes next. */
    }
    item def ContactRequest {
        doc /* passplan asks Mission Planning for a contact: SCID, reason, time window. */
    }
    item def ProcedureDefinition {
        doc /* A spacecraft-agnostic procedure and its metadata: constraints,
             * expected_duration_s, hazardous, modes, argument schema. */
    }
    item def PassTemplateDefinition {
        doc /* A named pass template: procedures with arguments, start rules
             * (AOS + t, LOS - t, after P), blocking flags, and the dynamic window. */
    }
    item def ProcedureCatalogChange {
        doc /* A procedure was published, updated or retired. */
    }
    item def TemplateCatalogChange {
        doc /* A pass template was published, updated or retired. */
    }
    item def ProcedureRunRequest {
        doc /* Run a procedure: procedure ID, arguments, SCID, idempotency key (activity ID). */
    }
    item def ProcedureRunStatus {
        doc /* Progress and outcome of a procedure run, including the failed step. */
    }
    item def SpacecraftState {
        doc /* Latest decoded telemetry for one spacecraft: mode, transmitter state,
             * battery, storage, SPC load on board, and values used by constraints. */
    }
    item def SpacecraftModeChange {
        doc /* A spacecraft changed mode (LEOP, Nominal, Contingency). */
    }
    item def OperatorActionRecord {
        doc /* Audit record of an operator action: execution mode change, dynamic-list
             * edit, manual start, approval decision, pause or resume. */
    }
    item def ContactStatus {
        doc /* AOS or LOS for a contact on an antenna. */
    }
    item def PassStatus {
        doc /* A pass or activity state change, with time, actor and reason. */
    }
    item def PassView {
        doc /* Read model for the UI: upcoming, active and as-executed passes. */
    }
    item def OperatorAction {
        doc /* Execution mode change, dynamic list edit, manual start, approval,
             * pause or resume, with the operator's identity. */
    }
    item def ClockState {
        doc /* Simulated clock anchor: simulated epoch, wall-clock anchor, speed, paused. */
    }
    item def Telecommand {
        doc /* One command to a spacecraft (emulated RF uplink). */
    }
    item def Telemetry {
        doc /* Telemetry frame from a spacecraft: SOH and command verification. */
    }
    item def FaultInjection {
        doc /* A scripted fault for the demo: procedure failure, command rejection,
             * mode change, missed contact, early LOS. */
    }

    // ------------------------------------------------------------------
    // Interfaces (provider's view)
    // ------------------------------------------------------------------

    port def ContactScheduleFeed {
        doc /* Events. Mission Planning publishes contact schedule versions. */
        out item schedule : ContactSchedule;
    }
    port def PlanFeed {
        doc /* Events. Mission Planning publishes SPC loads and dynamic lists, and
             * receives contact requests. */
        out item spcLoad : SpcLoad;
        out item dynamicList : DynamicList;
        in item contactRequest : ContactRequest;
    }
    port def CatalogService {
        doc /* HTTP (read) and events (changes). procedure-manager serves procedures,
             * scripts and templates, and publishes catalog changes. */
        out item procedure : ProcedureDefinition;
        out item template : PassTemplateDefinition;
        out item procedureChange : ProcedureCatalogChange;
        out item templateChange : TemplateCatalogChange;
    }
    port def ProcedureExecution {
        doc /* HTTP to start a run; events for run status. Provided by command-telemetry. */
        in item request : ProcedureRunRequest;
        out item status : ProcedureRunStatus;
    }
    port def SpacecraftStateFeed {
        doc /* Events. command-telemetry publishes decoded spacecraft state and mode changes. */
        out item spacecraftState : SpacecraftState;
        out item modeChange : SpacecraftModeChange;
    }
    port def ContactStatusFeed {
        doc /* Events. ground publishes AOS and LOS. */
        out item status : ContactStatus;
    }
    port def OperatorApi {
        doc /* HTTP + server-sent events. passplan's operator API used by the UI. */
        in item operatorAction : OperatorAction;
        out item passView : PassView;
        out item update : PassStatus;
    }
    port def PassStatusFeed {
        doc /* Events. passplan publishes every pass and activity state change, and
             * every operator action. */
        out item status : PassStatus;
        out item operatorActionRecord : OperatorActionRecord;
    }
    port def ClockFeed {
        doc /* Events (compacted topic) and HTTP. sim-clock publishes the clock anchor. */
        out item clock : ClockState;
    }
    port def RfLink {
        doc /* Emulated RF link: telecommands in, telemetry out (Kafka in the demo). */
        in item tc : Telecommand;
        out item tm : Telemetry;
    }
    port def FaultControl {
        doc /* HTTP. Demo-only fault injection on an emulator. */
        in item fault : FaultInjection;
    }
    port def OpsPort {
        doc /* Operational endpoints: /healthz, /readyz, /metrics. */
    }

    // ------------------------------------------------------------------
    // Applications
    // ------------------------------------------------------------------

    part def PassPlanService {
        doc /* The pass orchestrator (system under demonstration). Builds passes from
             * contacts, templates and dynamic lists, and orchestrates procedure
             * execution through command-telemetry. */
        port contactSchedule : ~ContactScheduleFeed;
        port plan : ~PlanFeed;
        port catalog : ~CatalogService;
        port procedures : ~ProcedureExecution;
        port spacecraftState : ~SpacecraftStateFeed;
        port contactStatus : ~ContactStatusFeed;
        port operatorApi : OperatorApi;
        port passEvents : PassStatusFeed;
        port clock : ~ClockFeed;
        port ops : OpsPort;
    }

    part def PassPlanUi {
        doc /* Operator web UI: upcoming, active and as-executed passes. */
        port backend : ~OperatorApi;
        port clock : ~ClockFeed;
    }

    part def ProcedureManager {
        doc /* Owns the procedure and pass template catalog. */
        port catalog : CatalogService;
    }

    part def MissionPlanningEmulator {
        doc /* Emulator: visibilities (SGP4), contact schedule with antenna and
             * template assignment, SPC loads, dynamic lists, contact requests. */
        port scheduleFeed : ContactScheduleFeed;
        port planFeed : PlanFeed;
        port catalog : ~CatalogService;
        port spacecraftState : ~SpacecraftStateFeed;
        port passEvents : ~PassStatusFeed;
        port clock : ~ClockFeed;
    }

    part def CommandTelemetryEmulator {
        doc /* Emulator: runs procedures (commands and telemetry checks) for a target
             * SCID, decodes telemetry, publishes spacecraft state. */
        port procedures : ProcedureExecution;
        port catalog : ~CatalogService;
        port spacecraftState : SpacecraftStateFeed;
        port rf : ~RfLink;
        port faults : FaultControl;
        port clock : ~ClockFeed;
    }

    part def SpacecraftEmulator {
        doc /* Emulator: n spacecraft. Executes commands and SPC loads; models mode,
             * battery, storage and transmitter; produces SOH and command verification. */
        port rf : RfLink;
        port faults : FaultControl;
        port clock : ~ClockFeed;
    }

    part def GroundEmulator {
        doc /* Emulator: sites and antennas. Raises AOS/LOS for scheduled contacts and
             * passes RF traffic only while a contact is up. */
        port contactSchedule : ~ContactScheduleFeed;
        port contactStatus : ContactStatusFeed;
        port groundLink : RfLink;
        port spaceLink : ~RfLink;
        port faults : FaultControl;
        port clock : ~ClockFeed;
    }

    part def SimClock {
        doc /* Shared simulated time with adjustable speed and pause. */
        port clock : ClockFeed;
    }

    // ------------------------------------------------------------------
    // Human actors
    // ------------------------------------------------------------------

    part def OpsLead {
        doc /* Flight Director / Ops Lead: approvals, pause and resume. */
    }
    part def SpacecraftOperator {
        doc /* Watches passes; sets execution mode; manages dynamic lists in manual mode. */
    }
    part def DemoOperator {
        doc /* Runs the demo: scenario, clock speed, fault injection. */
    }

    // ------------------------------------------------------------------
    // Demo deployment
    // ------------------------------------------------------------------

    part def DemoSystem {
        doc /* The whole demo as deployed by Docker Compose on one laptop. */
    }

    part demoSystem : DemoSystem {
        part passplan : PassPlanService;
        part ui : PassPlanUi;
        part procedureManager : ProcedureManager;
        part missionPlanning : MissionPlanningEmulator;
        part commandTelemetry : CommandTelemetryEmulator;
        part spacecraft : SpacecraftEmulator;
        part ground : GroundEmulator;
        part simClock : SimClock;

        // Planning inputs
        connect missionPlanning.scheduleFeed to passplan.contactSchedule;
        connect missionPlanning.scheduleFeed to ground.contactSchedule;
        connect missionPlanning.planFeed to passplan.plan;

        // Catalog
        connect procedureManager.catalog to passplan.catalog;
        connect procedureManager.catalog to missionPlanning.catalog;
        connect procedureManager.catalog to commandTelemetry.catalog;

        // Execution and state
        connect commandTelemetry.procedures to passplan.procedures;
        connect commandTelemetry.spacecraftState to passplan.spacecraftState;
        connect commandTelemetry.spacecraftState to missionPlanning.spacecraftState;
        connect ground.contactStatus to passplan.contactStatus;
        connect passplan.passEvents to missionPlanning.passEvents;

        // Emulated RF path
        connect ground.groundLink to commandTelemetry.rf;
        connect spacecraft.rf to ground.spaceLink;

        // Operator UI
        connect passplan.operatorApi to ui.backend;

        // Simulated time
        connect simClock.clock to passplan.clock;
        connect simClock.clock to ui.clock;
        connect simClock.clock to missionPlanning.clock;
        connect simClock.clock to commandTelemetry.clock;
        connect simClock.clock to spacecraft.clock;
        connect simClock.clock to ground.clock;
    }

    // ------------------------------------------------------------------
    // Kubernetes platform context (for the REQ-9xx platform requirements)
    // ------------------------------------------------------------------

    part def Kubelet {
        doc /* Kubernetes node agent that probes the service and sends SIGTERM. */
        port probes : ~OpsPort;
    }

    part def PrometheusScraper {
        doc /* Metrics collector that scrapes /metrics. */
        port scrape : ~OpsPort;
    }

    part k8sContext {
        doc /* passplan on Kubernetes (production target; the demo uses Compose). */
        part service : PassPlanService;
        part kubelet : Kubelet;
        part prometheus : PrometheusScraper;
        connect kubelet.probes to service.ops;
        connect prometheus.scrape to service.ops;
    }
}
