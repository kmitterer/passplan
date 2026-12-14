package PassPlanTraceability {
    doc /* Traceability metadata. Use cases trace to CONOPS scenarios (OS-nn);
         * requirements trace to CONOPS capabilities (CAP-nn). See docs/conops.md. */

    private import ScalarValues::String;

    metadata def ConopsTrace {
        doc /* Links a model element to one or more CONOPS IDs (OS-nn or CAP-nn). */
        attribute refs : String [1..*];
    }
}
