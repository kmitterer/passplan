package PassPlanStructure {
    doc /* Logical structure of the passplan demo: the applications, the items they
         * exchange and their interfaces. Kafka (events) and HTTP are the transport
         * and are not modeled as parts; each port def notes which one it uses.
         * Port defs are written from the provider's point of view; consumers use
         * the conjugate (~). Terms follow the CONOPS glossary (rev. 7). Which events
         * share a Kafka topic is being re-derived from the behavior model. */

    // ------------------------------------------------------------------
    // Items exchanged
    // ------------------------------------------------------------------

    item def ContactSchedule {
        doc /* The complete, versioned contact schedule for ONE spacecraft over the
             * horizon; each contact has contact ID, antenna, AOS, LOS and contact type.
             * A newer one replaces the previous one for that SCID. */
    }
    item def SpcLoad {
        doc /* Stored program command load for one spacecraft: the mechanism that loads
             * a schedule on board. Carries schedule_version, transmitter on/off times
             * and the time of its first timed action. Published, or retracted after a
             * replan. */
    }
    item def DynamicList {
        doc /* The priority-ordered list of independent one-off tasks for ONE spacecraft
             * (item ID, procedure ID, arguments), independent of any contact. */
    }
    item def ContactRequest {
        doc /* passplan asks Mission Planning for a contact: SCID, reason, time window. */
    }
    item def ProcedureDefinition {
        doc /* A spacecraft-agnostic procedure and its metadata: scope (spacecraft or
             * ground), constraints, expected_duration_s, hazardous, modes. Typed
             * argument definitions are v2 (BD-32). */
    }
    item def ContactTemplate {
        doc /* JSON document for one contact type: ordered template tasks (procedure,
             * arguments, earliest start relative to AOS or LOS) and the dynamic window.
             * Exactly one template per contact type. */
    }
    item def ProcedureCatalogChange {
        doc /* A procedure was published, updated or retired. */
    }
    item def TemplateCatalogChange {
        doc /* A contact template was published, updated or retired. */
    }
    item def ProcedureStartRequest {
        doc /* Start a procedure run: run ID (idempotency key, derived from the task
             * ID), procedure ID, arguments, SCID. */
    }
    item def ProcedureCancelRequest {
        doc /* Cancel a procedure run by run ID (operator cancel, prompt skip/abort/retry,
             * or forced cancel at a task's bound). */
    }
    item def ProcedureRunStatus {
        doc /* Progress of a procedure run: running with step progress k/N (N reported at
             * start), prompting (with the prompt text), or complete with pass or fail
             * and a descriptive message. */
    }
    item def SpacecraftState {
        doc /* Latest decoded telemetry for one spacecraft: mode, transmitter state,
             * battery, storage, active schedule_version, and values used by
             * constraints. */
    }
    item def SpacecraftModeChange {
        doc /* A spacecraft changed mode (LEOP, Nominal, Contingency). */
    }
    item def ContactStatus {
        doc /* AOS or LOS reported by the ground for a contact on an antenna
             * (informational in v1). */
    }
    item def ContactWindowSignal {
        doc /* contact.start or contact.stop for one contact execution, issued by passplan
             * at the contact start and stop offsets and consumed by the contact
             * executor. */
    }
    item def ContactExecutionStatus {
        doc /* A contact execution or task state change (including prompting, held,
             * grade, contact rejection and watchdog), with time, actor and reason. */
    }
    item def PassplanView {
        doc /* Read model for the UI: the passplan (upcoming contact executions with
             * forecast tasks, active ones live, complete ones as executed). */
    }
    item def OperatorAction {
        doc /* A request from an Operator, Ops Lead or external automation: manual-mode
             * change, dynamic-list edit, hold, resume, task command (start, cancel,
             * skip), prompt response (retry, skip, abort), approval decision, pause or
             * resume; with the actor's identity. */
    }
    item def OperatorActionRecord {
        doc /* Audit record of an accepted OperatorAction, with actor, time and reason. */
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
        doc /* A scripted fault for the demo: procedure failure, prompt or stall, command
             * rejection, mode change, missed contact, early LOS. */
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
             * scripts and contact templates, and publishes catalog changes. */
        out item procedure : ProcedureDefinition;
        out item template : ContactTemplate;
        out item procedureChange : ProcedureCatalogChange;
        out item templateChange : TemplateCatalogChange;
    }
    port def ProcedureExecution {
        doc /* Events. Provided by command-telemetry: accepts start and cancel requests,
             * reports run status. */
        in item startRequest : ProcedureStartRequest;
        in item cancelRequest : ProcedureCancelRequest;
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
        doc /* HTTP + server-sent events. passplan's API for the UI and external
             * automation. */
        in item operatorAction : OperatorAction;
        out item passplanView : PassplanView;
        out item update : ContactExecutionStatus;
    }
    port def ContactExecutionFeed {
        doc /* Events. passplan publishes contact.start/contact.stop, every contact
             * execution and task state change (including prompts), and every operator
             * action. */
        out item windowSignal : ContactWindowSignal;
        out item status : ContactExecutionStatus;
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
        doc /* The contact orchestrator (system under demonstration). Builds contact
             * executions from contacts, contact templates and dynamic lists, maintains
             * the passplan, and orchestrates procedure runs through command-telemetry.
             * Includes the contact executor (where it runs is open item O-3). */
        port contactSchedule : ~ContactScheduleFeed;
        port plan : ~PlanFeed;
        port catalog : ~CatalogService;
        port procedures : ~ProcedureExecution;
        port spacecraftState : ~SpacecraftStateFeed;
        port contactStatus : ~ContactStatusFeed;
        port operatorApi : OperatorApi;
        port executionEvents : ContactExecutionFeed;
        port clock : ~ClockFeed;
        port ops : OpsPort;
    }

    part def PassPlanUi {
        doc /* Operator web UI over the passplan: upcoming, active and as-executed
             * contacts; prompts, holds and task commands. */
        port backend : ~OperatorApi;
        port clock : ~ClockFeed;
    }

    part def ProcedureManager {
        doc /* Owns the procedure and contact template catalog. */
        port catalog : CatalogService;
    }

    part def MissionPlanningEmulator {
        doc /* Emulator: visibilities (SGP4), non-overlapping contact schedule with
             * antenna and contact type, SPC loads, dynamic lists, contact requests. */
        port scheduleFeed : ContactScheduleFeed;
        port planFeed : PlanFeed;
        port catalog : ~CatalogService;
        port spacecraftState : ~SpacecraftStateFeed;
        port executionEvents : ~ContactExecutionFeed;
        port clock : ~ClockFeed;
    }

    part def CommandTelemetryEmulator {
        doc /* Emulator: runs procedures (commands and telemetry checks) for a target
             * SCID, reports step progress, prompts and results, accepts cancels,
             * decodes telemetry, publishes spacecraft state. */
        port procedures : ProcedureExecution;
        port catalog : ~CatalogService;
        port spacecraftState : SpacecraftStateFeed;
        port rf : ~RfLink;
        port faults : FaultControl;
        port clock : ~ClockFeed;
    }

    part def SpacecraftEmulator {
        doc /* Emulator: n spacecraft. Executes commands and the on-board schedule;
             * models mode, battery, storage and transmitter; produces SOH and command
             * verification. */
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

    part def ExternalAutomation {
        doc /* Optional software outside passplan that answers prompts and manages
             * dynamic lists under the same authorization rules as an operator. Not
             * part of the demo deployment. */
        port backend : ~OperatorApi;
        port executionEvents : ~ContactExecutionFeed;
    }

    // ------------------------------------------------------------------
    // Human actors
    // ------------------------------------------------------------------

    part def OpsLead {
        doc /* Flight Director / Ops Lead: approvals, pause and resume. */
    }
    part def SpacecraftOperator {
        doc /* Watches contact executions; sets manual mode; manages dynamic lists in
             * manual mode; holds contacts and starts, cancels or skips tasks; answers
             * prompts. */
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
        connect passplan.executionEvents to missionPlanning.executionEvents;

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
