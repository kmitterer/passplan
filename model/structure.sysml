package PassPlanStructure {
    doc /* Logical structure of the passplan demo: the applications, the items they
         * exchange and their interfaces. Kafka (events) and HTTP are the transport
         * and are not modeled as parts; each port def notes which one it uses.
         * Port defs are written from the provider's point of view; consumers use
         * the conjugate (~). Terms follow the CONOPS glossary (rev. 8). Topics are
         * allocated in docs/event-catalog.md section 3. */

    private import ScalarValues::*;

    // ------------------------------------------------------------------
    // Items exchanged
    // ------------------------------------------------------------------

    item def ContactSchedule {
        doc /* The complete, versioned contact schedule for ONE spacecraft over the
             * horizon; each contact has contact ID, antenna, AOS, LOS and contact type.
             * A newer one replaces the previous one for that SCID. A contact ID is an
             * identity, not a position: c-<16 lowercase hex>, assigned once by Mission
             * Planning and the same in every schedule version (REQ-065, BD-106). */
    }
    item def SpcLoad {
        doc /* Stored program command load for one spacecraft: the mechanism that loads
             * a schedule on board. In v1 generated once per day for 00:00:00Z to
             * 23:59:59Z (BD-36). Carries schedule_version and the timed transmitter
             * on/off. A file whose absolute path is the spc-load task's argument
             * (BD-37), in a folder mounted into mission-planning and command-control
             * (BD-95). */
    }
    item def DynamicActivity {
        doc /* One planned procedure call for one spacecraft (activity ID, procedure ID,
             * arguments, time added), tied to no contact (BD-41). */
        attribute scid : String { doc /* The spacecraft the activity is for. */ }
    }
    item def DynamicList {
        doc /* The ordered list of independent dynamic activities that passplan
             * allocates to ONE spacecraft; the list order is the priority (BD-53).
             * A ground construct: the list governs the spacecraft's configuration and
             * schedule, and the spacecraft neither owns nor knows of it (BD-52). */
        attribute scid : String { doc /* The spacecraft the list governs. */ }
        item activities : DynamicActivity[0..*] ordered;
    }
    item def ContactRequest {
        doc /* passplan-executive asks Mission Planning for a contact: SCID, reason, time window. */
    }
    item def ProcedureDefinition {
        doc /* A spacecraft-agnostic procedure and its metadata: scope (spacecraft or
             * ground), constraints, expected_duration_s, hazardous. Typed
             * argument definitions are v2 (BD-32). */
    }
    item def ContactTemplate {
        doc /* JSON document for one contact type: ordered template activities (procedure,
             * arguments, earliest start relative to AOS or LOS, which sets the
             * activity's phase, BD-48) and the dynamic window.
             * Exactly one template per contact type. */
    }
    item def ProcedureCatalogChange {
        doc /* A procedure was created, updated or retired. */
    }
    item def TemplateCatalogChange {
        doc /* A contact template was created, updated or retired. */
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
    item def TaskExecutionRecord {
        doc /* One task execution as command-control holds it: execution, task and
             * procedure IDs, SCID, its state, the step reached and, once finished, its
             * result and message (design.md section 6.3). */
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
        doc /* contact.start or contact.stop for one contact execution, issued by passplan-executive
             * at the contact start and stop offsets and consumed by the contact
             * executor. */
    }
    item def ContactExecutionStatus {
        doc /* A contact execution or task state change (including prompting, held,
             * grade, contact rejection and watchdog), with time, actor and reason. */
    }
    item def ActivityRemoval {
        doc /* An activity an Operator removed from a dynamic
             * list, with its unique ID, the actor and the reason (BD-73). */
    }
    item def ActivityOutcome :> ContactExecutionStatus {
        doc /* What became of a dynamic activity, reported by passplan-executive to the
             * applications that list or plan it: its task passed (BD-72). One of the
             * contact execution and task state changes, the only one they read
             * (BD-103). */
    }
    item def ContactOutcome :> ContactExecutionStatus {
        doc /* The grade of a contact execution, reported by passplan-executive to
             * Mission Planning, with the result of every template activity (BD-12,
             * BD-71). One of the contact execution and task state changes (BD-103). */
    }
    item def PassplanView {
        doc /* Read model for the UI: the passplan (upcoming contact executions with
             * forecast tasks, active ones live, complete ones as executed). The UI
             * asks for the part it needs: contacts in progress when it opens, and the
             * as-executed history when an Operator asks for it (BD-75). */
    }
    item def ContactDetailsRequest {
        doc /* An Operator opens a contact in the UI to see its details, such as its
             * forecast. It only reads, so it is not an OperatorAction and is not
             * recorded (BD-75). */
    }
    item def Forecast {
        doc /* The predicted passplan of ONE spacecraft: for each future contact, and
             * for what is left of an active one, its template activities and the dynamic activities projected into its dynamic
             * window, with projected times, or why an activity won't fit. A prediction,
             * never a result (BD-39, BD-40, BD-76). */
        attribute scid : String { doc /* The spacecraft the forecast is for. */ }
    }
    item def OperatorAction {
        doc /* A request from an Operator or Ops Lead:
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
    item def Alert {
        doc /* Something an operator should know of that passplan handled or can't
             * handle, with a code from a fixed list, a severity and the IDs concerned
             * (design.md section 4.5). */
    }
    item def ClockControl {
        doc /* A change of the simulated clock's speed or pause, or the start of a
             * scenario, asked for by the Demo Operator (design.md section 3). */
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
    port def DynamicListFeed {
        doc /* Events. passplan-administrator publishes the complete dynamic list allocated to
             * a spacecraft after every change (BD-51), to passplan-executive and the UI
             * (BD-74). */
        out item dynamicList : DynamicList;
    }
    port def ActivityFeed {
        doc /* Events. Mission Planning adds activities, including the daily spc-load
             * (BD-36). It only adds, first in, first out (BD-53). */
        out item activity : DynamicActivity;
    }
    port def ActivityRemovalFeed {
        doc /* Events. passplan-administrator reports each activity an Operator
             * removes from a dynamic list (BD-73), on a topic of its own,
             * passplan-administrator.activity.v1, so that every topic has one
             * producer (BD-103). */
        out item activityRemoval : ActivityRemoval;
    }
    port def ContactRequestIntake {
        doc /* Events. Mission Planning receives contact requests. */
        in item contactRequest : ContactRequest;
    }
    port def DynamicListApi {
        doc /* HTTP. passplan-administrator's API for the UI to edit
             * dynamic lists (add, remove, reorder), in either DynamicListMode (BD-51,
             * BD-52). */
        in item listEdit : OperatorAction;
        out item dynamicList : DynamicList;
    }
    port def CatalogService {
        doc /* HTTP (read) and events (changes). passplan-administrator serves procedures,
             * scripts and contact templates, and publishes catalog changes. */
        out item procedure : ProcedureDefinition;
        out item template : ContactTemplate;
        out item procedureChange : ProcedureCatalogChange;
        out item templateChange : TemplateCatalogChange;
    }
    port def TaskExecutionService {
        doc /* Events. Provided by command-control: accepts task execute and cancel requests,
             * reports task execution status. */
        in item executeRequest : TaskExecuteRequest;
        in item cancelRequest : TaskCancelRequest;
        out item status : TaskExecutionStatus;
    }
    port def ExecutionQueryApi {
        doc /* HTTP (read). Provided by command-control: GET /v1/executions/{execution_id}
             * returns one task execution. passplan-executive uses it after a restart to
             * learn what became of the executions it had open (REQ-062). */
        out item execution : TaskExecutionRecord;
    }
    port def TaskProgressFeed {
        doc /* Events. The task execution status command-control publishes, for
             * applications that only follow it, such as the UI (BD-74). The same
             * events as TaskExecutionService's status. */
        out item status : TaskExecutionStatus;
    }
    port def SpacecraftStateFeed {
        doc /* Events. command-control publishes decoded spacecraft state. */
        out item spacecraftState : SpacecraftState;
    }
    port def ContactStatusFeed {
        doc /* Events. ground publishes AOS and LOS. */
        out item status : ContactStatus;
    }
    port def OperatorApi {
        doc /* HTTP. passplan-executive's API for the UI:
             * requests, and the passplan as it stands now. Changes are published as
             * events (ContactExecutionFeed, BD-74). */
        in item operatorAction : OperatorAction;
        out item passplanView : PassplanView;
    }
    port def ContactExecutionFeed {
        doc /* Events. passplan-executive publishes contact.start/contact.stop, every contact
             * execution and task state change (including prompts), and every operator
             * action. The UI follows all of it; Mission Planning and
             * passplan-administrator use the narrower ActivityOutcomeFeed (BD-103). */
        out item windowSignal : ContactWindowSignal;
        out item status : ContactExecutionStatus;
        out item operatorActionRecord : OperatorActionRecord;
    }
    port def ActivityOutcomeFeed {
        doc /* Events. The part of passplan-executive's as-run events that Mission Planning
             * and passplan-administrator read: activity.complete (on passplan.activity.v1)
             * and contact.complete (on passplan.contact.v1). No task events and no
             * other contact events (BD-72, BD-103). */
        out item activityOutcome : ActivityOutcome;
        out item contactOutcome : ContactOutcome;
    }
    port def ForecastFeed {
        doc /* Events. passplan-executive publishes forecasts, on a topic of their own so
             * that a prediction can't be taken for an as-run result (BD-76). */
        out item forecast : Forecast;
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
    port def AlertFeed {
        doc /* Events. passplan-executive raises alerts on passplan.alert.v1. */
        out item alert : Alert;
    }
    port def ClockControlApi {
        doc /* HTTP. sim-clock's PUT /v1/clock and POST /v1/scenario/start. */
        in item control : ClockControl;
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

    abstract part def Application {
        doc /* One of the eight applications of the system: a FastAPI service in its own
             * container. Every application specializes it, so that the platform
             * requirements (REQ-901 to REQ-905, PlatformRequirement) apply to each of
             * them (BD-110). */
    }

    part def PassPlanExecutive :> Application {
        doc /* passplan-executive: runtime execution of passplan, given the rules and
             * activities passplan-administrator prescribes (BD-55). The contact
             * orchestrator (system under demonstration). Builds contact
             * executions from contacts, contact templates and dynamic lists, maintains
             * the passplan, and orchestrates task executions through command-control.
             * Includes the contact executor, one per spacecraft (BD-98). */
        port contactSchedule : ~ContactScheduleFeed;
        port dynamicLists : ~DynamicListFeed;
        port contactRequests : ~ContactRequestIntake;
        port catalog : ~CatalogService;
        port taskExecution : ~TaskExecutionService;
        port executionQuery : ~ExecutionQueryApi;
        port spacecraftState : ~SpacecraftStateFeed;
        port contactStatus : ~ContactStatusFeed;
        port operatorApi : OperatorApi;
        port executionEvents : ContactExecutionFeed;
        port activityOutcomes : ActivityOutcomeFeed;
        port forecasts : ForecastFeed;
        port alerts : AlertFeed;
        port clock : ~ClockFeed;
        port ops : OpsPort;
    }

    part def PassPlanUi :> Application {
        doc /* Operator web UI over the passplan: upcoming, active and as-executed
             * contacts; prompts, holds and task commands; dynamic list edits, sent to
             * passplan-administrator (BD-51). Consumes events to keep the Operator's
             * view current, and sends the Operator's requests over HTTP (BD-74).
             * Lists contacts from Mission Planning's schedule and reads a contact's
             * forecast only on request (BD-75), showing predictions differently from
             * as-run results (BD-76). */
        port forecasts : ~ForecastFeed;
        port contactSchedule : ~ContactScheduleFeed;
        port backend : ~OperatorApi;
        port listEditor : ~DynamicListApi;
        port executionEvents : ~ContactExecutionFeed;
        port dynamicLists : ~DynamicListFeed;
        port taskProgress : ~TaskProgressFeed;
        port spacecraftState : ~SpacecraftStateFeed;
        port contactStatus : ~ContactStatusFeed;
        port alerts : ~AlertFeed;
        port clock : ~ClockFeed;
    }

    part def PassPlanAdministrator :> Application {
        doc /* passplan-administrator: administration of the core components of passplan:
             * templates, procedures and dynamic lists (BD-55).
             * Has sole responsibility for the list and content of procedures (scripts
             * and metadata) and contact templates; every other application only reads
             * them (BD-50). Owns the content of the dynamic lists allocated to the
             * spacecraft and is passplan-executive's only source for them (BD-51). Doesn't use
             * DynamicListMode, which governs execution only (BD-52). Reports the
             * activities an Operator removes (BD-73). */
        port catalog : CatalogService;
        port addedActivities : ~ActivityFeed;
        port activityRemovals : ActivityRemovalFeed;
        port dynamicLists : DynamicListFeed;
        port dynamicListApi : DynamicListApi;
        port activityOutcomes : ~ActivityOutcomeFeed;
        port clock : ~ClockFeed;
    }

    part def MissionPlanningEmulator :> Application {
        doc /* Emulator: reads scenario visibility files (no Flight Dynamics service in
             * v1, BD-33), builds a contact schedule in which neither the contacts of one
             * spacecraft nor the contact windows on one antenna overlap (BD-91), with
             * antenna and contact type, the daily SPC load and its spc-load dynamic
             * activity (BD-36), other dynamic activities; answers contact requests.
             * Ignores activity.complete and activity.remove for an activity it did not
             * add, such as one an Operator added (BD-83). */
        port scheduleFeed : ContactScheduleFeed;
        port addedActivities : ActivityFeed;
        port activityRemovals : ~ActivityRemovalFeed;
        port contactRequests : ContactRequestIntake;
        port catalog : ~CatalogService;
        port spacecraftState : ~SpacecraftStateFeed;
        port activityOutcomes : ~ActivityOutcomeFeed;
        port faults : FaultControl;
        port clock : ~ClockFeed;
    }

    part def CommandControlEmulator :> Application {
        doc /* Emulator: executes tasks by running their procedures (commands and
             * telemetry checks) for a target SCID, reports step progress, prompts and
             * results per task execution, accepts cancels and guarantees that a
             * cancelled execution finishes (REQ-064, BD-102),
             * decodes telemetry, publishes spacecraft state. */
        port taskExecution : TaskExecutionService;
        port executionQuery : ExecutionQueryApi;
        port taskProgress : TaskProgressFeed;
        port catalog : ~CatalogService;
        port spacecraftState : SpacecraftStateFeed;
        port rf : ~RfLink;
        port faults : FaultControl;
        port clock : ~ClockFeed;
    }

    part def SpacecraftEmulator :> Application {
        doc /* Emulator: n spacecraft. Executes commands and the on-board schedule;
             * models battery, storage and transmitter; produces SOH and command
             * verification. */
        port rf : RfLink;
        port faults : FaultControl;
        port clock : ~ClockFeed;
    }

    part def GroundEmulator :> Application {
        doc /* Emulator: sites and antennas. Raises AOS/LOS for scheduled contacts and
             * passes RF traffic only while a contact is up. */
        port contactSchedule : ~ContactScheduleFeed;
        port contactStatus : ContactStatusFeed;
        port groundLink : RfLink;
        port spaceLink : ~RfLink;
        port faults : FaultControl;
        port clock : ~ClockFeed;
    }

    part def SimClock :> Application {
        doc /* Shared simulated time with adjustable speed and pause, and the scenario
             * runner, which injects the scenario's faults through the emulators' fault
             * APIs at their simulated times (design.md section 3). */
        port clock : ClockFeed;
        port control : ClockControlApi;
        port scenarioFaults : ~FaultControl;
    }

    // ------------------------------------------------------------------
    // Human actors
    // ------------------------------------------------------------------

    part def OpsLead {
        doc /* Flight Director / Ops Lead: approvals; pauses and resumes passplan for a
             * selection of spacecraft. */
    }
    part def SpacecraftOperator {
        doc /* Watches contact executions; sets DynamicListMode; adds, removes and
             * reorders dynamic activities (BD-53); holds contacts and starts or cancels tasks; answers
             * prompts. */
    }
    part def DemoOperator {
        doc /* Runs the demo: scenario, clock speed, fault injection, through
             * sim-clock's ClockControlApi and the emulators' FaultControl ports. */
    }

    // ------------------------------------------------------------------
    // Demo deployment
    // ------------------------------------------------------------------

    part def DemoSystem {
        doc /* The whole demo as deployed by Docker Compose on one laptop. */
    }

    part demoSystem : DemoSystem {
        part passplanExecutive : PassPlanExecutive;
        part ui : PassPlanUi;
        part passplanAdministrator : PassPlanAdministrator;
        part missionPlanning : MissionPlanningEmulator;
        part commandControl : CommandControlEmulator;
        part spacecraft : SpacecraftEmulator;
        part ground : GroundEmulator;
        part simClock : SimClock;

        // Planning inputs
        connect missionPlanning.scheduleFeed to passplanExecutive.contactSchedule;
        connect missionPlanning.scheduleFeed to ground.contactSchedule;
        connect missionPlanning.addedActivities to passplanAdministrator.addedActivities;
        connect passplanAdministrator.activityRemovals to missionPlanning.activityRemovals;
        connect passplanAdministrator.dynamicLists to passplanExecutive.dynamicLists;
        connect missionPlanning.contactRequests to passplanExecutive.contactRequests;

        // Catalog
        connect passplanAdministrator.catalog to passplanExecutive.catalog;
        connect passplanAdministrator.catalog to missionPlanning.catalog;
        connect passplanAdministrator.catalog to commandControl.catalog;

        // Execution and state
        connect commandControl.taskExecution to passplanExecutive.taskExecution;
        connect commandControl.executionQuery to passplanExecutive.executionQuery;
        connect commandControl.spacecraftState to passplanExecutive.spacecraftState;
        connect commandControl.spacecraftState to missionPlanning.spacecraftState;
        connect ground.contactStatus to passplanExecutive.contactStatus;
        connect passplanExecutive.activityOutcomes to missionPlanning.activityOutcomes;
        connect passplanExecutive.activityOutcomes to passplanAdministrator.activityOutcomes;

        // Emulated RF path
        connect ground.groundLink to commandControl.rf;
        connect spacecraft.rf to ground.spaceLink;

        // Operator UI
        connect missionPlanning.scheduleFeed to ui.contactSchedule;
        connect passplanExecutive.operatorApi to ui.backend;
        connect passplanAdministrator.dynamicListApi to ui.listEditor;
        connect passplanExecutive.executionEvents to ui.executionEvents;
        connect passplanExecutive.forecasts to ui.forecasts;
        connect passplanAdministrator.dynamicLists to ui.dynamicLists;
        connect commandControl.taskProgress to ui.taskProgress;
        connect commandControl.spacecraftState to ui.spacecraftState;
        connect ground.contactStatus to ui.contactStatus;
        connect passplanExecutive.alerts to ui.alerts;

        // Simulated time
        connect simClock.clock to passplanExecutive.clock;
        connect simClock.clock to ui.clock;
        connect simClock.clock to passplanAdministrator.clock;
        connect simClock.clock to missionPlanning.clock;
        connect simClock.clock to commandControl.clock;
        connect simClock.clock to spacecraft.clock;
        connect simClock.clock to ground.clock;

        // Scripted faults (scenario runner)
        connect simClock.scenarioFaults to missionPlanning.faults;
        connect simClock.scenarioFaults to commandControl.faults;
        connect simClock.scenarioFaults to spacecraft.faults;
        connect simClock.scenarioFaults to ground.faults;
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
        doc /* passplan-executive on Kubernetes (production target; the demo uses Compose). */
        part service : PassPlanExecutive;
        part kubelet : Kubelet;
        part prometheus : PrometheusScraper;
        connect kubelet.probes to service.ops;
        connect prometheus.scrape to service.ops;
    }
}
