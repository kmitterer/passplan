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
             * a schedule on board. In v1 generated once per day for 00:00:00Z to
             * 23:59:59Z (BD-36). Carries schedule_version and the timed transmitter
             * on/off. A file whose absolute path is the spc-load task's argument
             * (BD-37); where it is hosted is open (O-4). */
    }
    item def DynamicList {
        doc /* The priority-ordered list of independent dynamic activities for ONE
             * spacecraft (activity ID, procedure ID, arguments), independent of any
             * contact (BD-41). */
    }
    item def ContactRequest {
        doc /* passplan asks Mission Planning for a contact: SCID, reason, time window. */
    }
    item def ProcedureDefinition {
        doc /* A spacecraft-agnostic procedure and its metadata: scope (spacecraft or
             * ground), constraints, expected_duration_s, hazardous. Typed
             * argument definitions are v2 (BD-32). */
    }
    item def ContactTemplate {
        doc /* JSON document for one contact type: ordered template activities (procedure,
             * arguments, earliest start relative to AOS or LOS) and the dynamic window.
             * Exactly one template per contact type. */
    }
    item def ProcedureCatalogChange {
        doc /* A procedure was published, updated or retired. */
    }
    item def TemplateCatalogChange {
        doc /* A contact template was published, updated or retired. */
    }
    item def TaskExecuteRequest {
        doc /* Start a task execution (BD-35): task ID, execution ID (idempotency key;
             * a retry gets a new one), procedure ID, arguments, SCID. */
    }
    item def TaskCancelRequest {
        doc /* Cancel a task execution by execution ID (operator cancel, prompt response
             * cancel or retry, or forced cancel at a task's bound) (BD-34). */
    }
    item def TaskExecutionStatus {
        doc /* Progress of a task execution: begun with step count N, step progress k/N,
             * prompting (with the prompt text), or finished with pass, fail or
             * cancelled and a descriptive message. */
    }
    item def SpacecraftState {
        doc /* Latest decoded telemetry for one spacecraft: transmitter state,
             * battery, storage, active schedule_version, and values used by
             * constraints. */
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
        doc /* A request from an Operator, Ops Lead or external automation:
             * DynamicListMode change, dynamic-list edit, hold, resume, command (start,
             * cancel), prompt response (retry, cancel), approval decision, or
             * PassplanMode change; mode changes name a selection of spacecraft (BD-44).
             * Carries the actor's identity. */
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
             * rejection, missed contact, early LOS. */
    }

    // ------------------------------------------------------------------
    // Interfaces (provider's view)
    // ------------------------------------------------------------------

    port def ContactScheduleFeed {
        doc /* Events. Mission Planning publishes contact schedule versions. */
        out item schedule : ContactSchedule;
    }
    port def PlanFeed {
        doc /* Events. Mission Planning publishes dynamic lists (including the daily
             * spc-load task, BD-36) and receives contact requests. */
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
    port def TaskExecutionService {
        doc /* Events. Provided by command-telemetry: accepts task execute and cancel requests,
             * reports task execution status. */
        in item executeRequest : TaskExecuteRequest;
        in item cancelRequest : TaskCancelRequest;
        out item status : TaskExecutionStatus;
    }
    port def SpacecraftStateFeed {
        doc /* Events. command-telemetry publishes decoded spacecraft state. */
        out item spacecraftState : SpacecraftState;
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
             * the passplan, and orchestrates task executions through command-telemetry.
             * Includes the contact executor (where it runs is open item O-3). */
        port contactSchedule : ~ContactScheduleFeed;
        port plan : ~PlanFeed;
        port catalog : ~CatalogService;
        port taskExecution : ~TaskExecutionService;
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
        doc /* Emulator: reads scenario visibility files (no Flight Dynamics service in
             * v1, BD-33), builds a non-overlapping contact schedule with
             * antenna and contact type, the daily SPC load and its spc-load dynamic
             * activity (BD-36), dynamic lists, contact requests. */
        port scheduleFeed : ContactScheduleFeed;
        port planFeed : PlanFeed;
        port catalog : ~CatalogService;
        port spacecraftState : ~SpacecraftStateFeed;
        port executionEvents : ~ContactExecutionFeed;
        port clock : ~ClockFeed;
    }

    part def CommandTelemetryEmulator {
        doc /* Emulator: executes tasks by running their procedures (commands and
             * telemetry checks) for a target SCID, reports step progress, prompts and
             * results per task execution, accepts cancels,
             * decodes telemetry, publishes spacecraft state. */
        port taskExecution : TaskExecutionService;
        port catalog : ~CatalogService;
        port spacecraftState : SpacecraftStateFeed;
        port rf : ~RfLink;
        port faults : FaultControl;
        port clock : ~ClockFeed;
    }

    part def SpacecraftEmulator {
        doc /* Emulator: n spacecraft. Executes commands and the on-board schedule;
             * models battery, storage and transmitter; produces SOH and command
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
        doc /* Flight Director / Ops Lead: approvals; pauses and resumes passplan for a
             * selection of spacecraft. */
    }
    part def SpacecraftOperator {
        doc /* Watches contact executions; sets DynamicListMode; manages dynamic lists
             * in manual mode; holds contacts and starts or cancels tasks; answers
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
        connect commandTelemetry.taskExecution to passplan.taskExecution;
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
