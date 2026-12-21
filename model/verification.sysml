package PassPlanVerification {
    doc /* Verification cases. Each one names the requirements it verifies; the
         * automated test implementing it carries the same REQ IDs. */

    private import PassPlanStructure::*;
    private import PassPlanRequirements::*;

    verification def HealthProbesTest {
        doc /* Start the service; GET /healthz and /readyz return 200; make a
             * dependency unavailable and /readyz returns 503. */
        subject service : PassPlanExecutive;
        objective {
            verify liveness;
            verify readiness;
        }
    }

    verification def GracefulShutdownTest {
        doc /* Send SIGTERM during an in-flight request; the request completes,
             * /readyz returns 503, and the process exits before the timeout. */
        subject service : PassPlanExecutive;
        objective {
            verify gracefulShutdown;
        }
    }

    verification def ObservabilityTest {
        doc /* After traffic, /metrics shows per-route counters and histograms,
             * and logs are JSON lines with a trace ID. */
        subject service : PassPlanExecutive;
        objective {
            verify metrics;
            verify structuredLogs;
        }
    }
}
