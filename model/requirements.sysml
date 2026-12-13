package PassPlanRequirements {
    doc /* Requirements for passplan. Every requirement has a stable short name
         * REQ-nnn; tests that verify it carry the same ID. REQ-9xx are platform
         * (Kubernetes readiness) requirements; domain requirements use REQ-0xx..8xx
         * and are added once the service purpose is agreed. */

    private import PassPlanStructure::*;

    requirement def ServiceRequirement {
        doc /* Base for requirements whose subject is the passplan service. */
        subject service : PassPlanService;
    }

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
