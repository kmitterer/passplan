package PassPlanStructure {
    doc /* Structure of the passplan service: the system of interest and its
         * external interfaces. Domain parts are added once the service purpose
         * is agreed (see docs/design.md). */

    port def HttpApiPort {
        doc /* Versioned business API (/v1/...), described in api/openapi.yaml. */
    }

    port def OpsPort {
        doc /* Operational endpoints: /healthz, /readyz, /metrics. */
    }

    part def PassPlanService {
        doc /* The passplan microservice, deployed on Kubernetes. */
        port api : HttpApiPort;
        port ops : OpsPort;
    }

    part def Kubelet {
        doc /* Kubernetes node agent that probes the service and sends SIGTERM. */
        port probes : ~OpsPort;
    }

    part def PrometheusScraper {
        doc /* Metrics collector that scrapes /metrics. */
        port scrape : ~OpsPort;
    }

    part context {
        doc /* Operational context: the service and the platform around it. */
        part service : PassPlanService;
        part kubelet : Kubelet;
        part prometheus : PrometheusScraper;
        connect kubelet.probes to service.ops;
        connect prometheus.scrape to service.ops;
    }
}
