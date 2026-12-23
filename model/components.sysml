package PassPlanComponents {
    doc /* Component view: the parts of passplan-executive's code, in the ports and adapters
         * layers of docs/design.md section 4.1. Only passplan-executive is decomposed: it is
         * the system under demonstration, and the other applications are small services
         * with one job each. Style, so that docs/components.md can be generated: every
         * component is a part of passplanExecutiveComponents typed by one of the four layer
         * defs; "connection : DependsOn connect a to b;" means a calls b; "connection :
         * Serves connect a to p;" means the adapter a carries the application's port p;
         * "exhibit state" and "perform action" inside a component allocate a state machine
         * of PassPlanBehavior or an activity of PassPlanActivities to it. */

    private import PassPlanStructure::*;
    private import PassPlanBehavior::*;
    private import PassPlanActivities::*;

    part def Component {
        doc /* A part of an application's code with one responsibility. */
    }
    part def InboundAdapter :> Component {
        doc /* Turns events and requests from outside into calls on the application. */
    }
    part def ApplicationService :> Component {
        doc /* Carries out one use of the application; owns no I/O of its own. */
    }
    part def DomainModel :> Component {
        doc /* Pure rules: no I/O, and the current time is passed in. */
    }
    part def OutboundAdapter :> Component {
        doc /* Reaches storage, other services and the clock for the application. */
    }

    connection def DependsOn {
        doc /* The client calls the supplier. */
        end part client : Component;
        end part supplier : Component;
    }
    connection def Serves {
        doc /* The adapter carries what passes through one of the application's ports. */
        end part adapter : Component;
        end port boundary;
    }

    part passplanExecutiveComponents : PassPlanExecutive {
        doc /* passplan-executive decomposed into components (docs/design.md section 4.1). */

        // Inbound adapters
        part eventConsumers : InboundAdapter {
            doc /* Kafka consumers: schedule, catalog, dynamic lists, command-control's task
                 * events, spacecraft state, ground signals and the clock. Each event is
                 * recorded in the inbox in the same transaction as its effect (ADR 0006). */
        }
        part operatorRoutes : InboundAdapter {
            doc /* The operator HTTP API that passplan-ui calls: requests, and the passplan
                 * as it stands now (BD-74). */
        }
        part opsEndpoints : InboundAdapter {
            doc /* /healthz, /readyz and /metrics, from libs/service-kit. */
        }

        // Application services
        part contactBuilder : ApplicationService {
            doc /* Builds and rebuilds contact executions from the schedule and templates
                 * (section 4.2). */
            perform action applyScheduledContact : ApplyScheduledContact;
            perform action recheckOverlapRejection : RecheckOverlapRejection;
            perform action checkOverlap : CheckOverlap;
        }
        part contactExecutor : ApplicationService {
            doc /* Runs the contacts of one spacecraft; one per spacecraft (BD-98). Starts
                 * tasks after the pre-start checks, enforces bounds and grades contacts
                 * (section 4.3). */
            perform action startTask : StartTask;
        }
        part watchdog : ApplicationService {
            doc /* Publishes task.stall and task.recover (BD-43, REQ-031). */
        }
        part approvals : ApplicationService {
            doc /* Requests approvals for hazardous activities and applies grants, denials
                 * and deadlines (section 4.5, BD-101). */
        }
        part forecaster : ApplicationService {
            doc /* Forecasts the tasks of upcoming contacts in the passplan (BD-76). */
        }
        part operatorCommands : ApplicationService {
            doc /* Hold, release, task start and cancel, prompt answers, pause and resume,
                 * each recorded as an operator action (section 4.9). */
        }

        // Domain
        part stateMachines : DomainModel {
            doc /* The state machines of PassPlanBehavior as tables, one per machine.
                 * TaskExecutionStates is command-control's; passplan-executive keeps only
                 * a copy of each execution's state (BD-98). */
            exhibit state contactExecution : ContactExecutionStates;
            exhibit state templateActivity : TemplateActivityStates;
            exhibit state dynamicActivity : DynamicActivityStates;
            exhibit state task : TaskStates;
            exhibit state spacecraftCommanding : SpacecraftCommanding;
            exhibit state passplanMode : PassplanMode;
            exhibit state dynamicListMode : DynamicListMode;
        }
        part startRules : DomainModel {
            doc /* Absolute start times and bounds from a template's relative times, AOS
                 * and LOS. */
        }
        part preStartChecks : DomainModel {
            doc /* Scope, constraints, time fit, approval and expired load (section 4.4). */
        }
        part constraintParser : DomainModel {
            doc /* The small grammar for constraint expressions; never eval. */
        }
        part dynamicListSelection : DomainModel {
            doc /* Picks the next dynamic activity to try in the dynamic window. */
        }
        part grading : DomainModel {
            doc /* Grades a contact execution (BD-12). */
            perform action gradeContact : GradeContact;
        }

        // Outbound adapters
        part repositories : OutboundAdapter {
            doc /* PostgreSQL tables of contact executions, tasks and approvals, the inbox,
                 * and the outbox that every published event is written to (ADR 0006). */
        }
        part outboxRelay : OutboundAdapter {
            doc /* Publishes the outbox to Kafka in order and marks what was sent. */
        }
        part restartCache : OutboundAdapter {
            doc /* Redis: the state that speeds a restart (docs/redis-keys.md). */
        }
        part commandControlLookup : OutboundAdapter {
            doc /* After a restart, asks command-control over HTTP how the executions it
                 * was waiting for stand (GET /v1/executions/{id}). */
        }
        part simClock : OutboundAdapter {
            doc /* The shared simulated clock (libs/simclock); never datetime.now(). */
        }

        // Ports
        connection : Serves connect eventConsumers to contactSchedule;
        connection : Serves connect eventConsumers to dynamicLists;
        connection : Serves connect eventConsumers to catalog;
        connection : Serves connect eventConsumers to taskExecution;
        connection : Serves connect eventConsumers to spacecraftState;
        connection : Serves connect eventConsumers to contactStatus;
        connection : Serves connect eventConsumers to clock;
        connection : Serves connect operatorRoutes to operatorApi;
        connection : Serves connect opsEndpoints to ops;
        connection : Serves connect outboxRelay to taskExecution;
        connection : Serves connect outboxRelay to contactRequests;
        connection : Serves connect outboxRelay to executionEvents;
        connection : Serves connect outboxRelay to activityOutcomes;
        connection : Serves connect outboxRelay to forecasts;
        connection : Serves connect outboxRelay to alerts;
        connection : Serves connect commandControlLookup to executionQuery;

        // Dependencies
        connection : DependsOn connect eventConsumers to contactBuilder;
        connection : DependsOn connect eventConsumers to contactExecutor;
        connection : DependsOn connect eventConsumers to simClock;
        connection : DependsOn connect operatorRoutes to operatorCommands;
        connection : DependsOn connect operatorRoutes to repositories;
        connection : DependsOn connect operatorCommands to contactExecutor;
        connection : DependsOn connect operatorCommands to approvals;
        connection : DependsOn connect contactBuilder to startRules;
        connection : DependsOn connect contactBuilder to stateMachines;
        connection : DependsOn connect contactBuilder to repositories;
        connection : DependsOn connect contactExecutor to stateMachines;
        connection : DependsOn connect contactExecutor to preStartChecks;
        connection : DependsOn connect contactExecutor to dynamicListSelection;
        connection : DependsOn connect contactExecutor to grading;
        connection : DependsOn connect contactExecutor to repositories;
        connection : DependsOn connect contactExecutor to restartCache;
        connection : DependsOn connect contactExecutor to commandControlLookup;
        connection : DependsOn connect contactExecutor to simClock;
        connection : DependsOn connect watchdog to stateMachines;
        connection : DependsOn connect watchdog to repositories;
        connection : DependsOn connect watchdog to simClock;
        connection : DependsOn connect approvals to stateMachines;
        connection : DependsOn connect approvals to repositories;
        connection : DependsOn connect approvals to simClock;
        connection : DependsOn connect forecaster to startRules;
        connection : DependsOn connect forecaster to repositories;
        connection : DependsOn connect preStartChecks to constraintParser;
        connection : DependsOn connect outboxRelay to repositories;
    }
}
