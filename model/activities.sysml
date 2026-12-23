package PassPlanActivities {
    doc /* Activities: the decision flows inside passplan-executive that the state machines
         * and sequences leave implicit. Each activity runs once per item it names, with no
         * waiting inside it; what happens over time is in the state machines of
         * PassPlanBehavior. Written from docs/design.md section 4 and
         * docs/behavior-decisions.md. Style, so that docs/activities.md can be generated:
         * "first start;" then a chain of "then" successions; a decision node is followed
         * by its "if ... then ...;" and "else ...;" branches; a "then" that names an
         * existing node ends a chain, and the next chain starts at a node declared without
         * "then". */

    private import ScalarValues::*;

    action def ApplyScheduledContact {
        doc /* UC-01, UC-10: apply a contact-schedule.update to one contact of the
             * spacecraft. It runs for every contact in the update, in AOS order, and for
             * every contact execution of the spacecraft that the update leaves out
             * (BD-08, BD-82, BD-105, REQ-001 to REQ-004). After all contacts are
             * applied, rejections for an overlap are checked again
             * (RecheckOverlapRejection), then overlaps are checked (CheckOverlap). */
        attribute inUpdate : Boolean { doc /* The update contains the contact. */ }
        attribute isScheduled : Boolean {
            doc /* The contact has a contact execution that is still scheduled. */
        }
        attribute hasExecution : Boolean {
            doc /* The contact has a contact execution, in any state. */
        }
        attribute comesBack : Boolean {
            doc /* The execution is cancelled, or rejected and the contact changed since. */
        }
        attribute changed : Boolean {
            doc /* AOS, LOS, antenna or contact type differ from the execution's. */
        }
        attribute templateExists : Boolean {
            doc /* The catalog has a template for the contact type. */
        }

        first start;
        then decide inTheUpdate;
            if inUpdate then hasAnExecution;
            else stillScheduled;

        decide stillScheduled;
            if isScheduled then cancelExecution;
            else done;
        action cancelExecution {
            doc /* Cancel the contact execution internally (contact.cancel, not
                 * published, BD-82). An active one finishes under the old schedule
                 * (BD-08). */
        }
        then done;

        decide hasAnExecution;
            if hasExecution then scheduledNow;
            else createExecution;
        decide scheduledNow;
            if isScheduled then contactChanged;
            else returning;
        decide returning;
            if comesBack then replaceExecution;
            else done;
        action replaceExecution {
            doc /* Delete the old execution and create a new one in its place (BD-105).
                 * The events already published are the record of the old one. */
        }
        then build;
        action createExecution {
            doc /* Create a scheduled contact execution for the contact. */
        }
        then build;
        decide contactChanged;
            if changed then updateInPlace;
            else done;
        action updateInPlace {
            doc /* Take the new AOS, LOS, antenna and contact type. */
        }
        then build;

        merge build;
        then decide templateFound;
            if templateExists then buildActivities;
            else rejectTemplateMissing;
        action rejectTemplateMissing {
            doc /* Reject the contact execution (contact.reject) and raise the alert
                 * template-missing (REQ-004). */
        }
        then done;
        action buildActivities {
            doc /* Take the template's activities with absolute times from AOS and LOS,
                 * and the dynamic window (REQ-001, REQ-002). An activity whose procedure
                 * doesn't exist or was retired is marked invalid and raises the alert
                 * activity-invalid (REQ-005). */
        }
        then done;
    }

    action def RecheckOverlapRejection {
        doc /* UC-01, UC-10: a rejection for an overlap holds only while the overlap
             * does (BD-105, REQ-009). Runs for each contact execution of the spacecraft
             * rejected for an overlap whose contact is in the latest schedule, after
             * ApplyScheduledContact has applied an update (so the contacts it left out
             * are already cancelled) and after a catalog change that rebuilt contact
             * executions, and before CheckOverlap. A rejected contact that changed in
             * the update was already replaced by ApplyScheduledContact. */
        attribute overlapGone : Boolean {
            doc /* No contact execution of the spacecraft that is scheduled, active or
                 * complete overlaps the contact: for each, the later AOS minus the
                 * earlier LOS is at least the minimum gap of REQ-009. Other rejected
                 * contacts don't count. */
        }
        attribute startAhead : Boolean {
            doc /* The contact's contact.start (AOS - 2 min) is later than now. */
        }

        first start;
        then decide noLongerOverlaps;
            if overlapGone then startNotPassed;
            else done;
        decide startNotPassed;
            if startAhead then replaceRejected;
            else done;
        action replaceRejected {
            doc /* Delete the rejected execution and create a new scheduled one with
                 * its activities, as ApplyScheduledContact's replaceExecution does
                 * (BD-105). Nothing is published for it; CheckOverlap then checks it
                 * with the rest, so two restored contacts that overlap each other
                 * leave the later one rejected again. */
        }
        then done;
    }

    action def CheckOverlap {
        doc /* UC-01: after a schedule update is applied, check each scheduled contact
             * execution of the spacecraft against the previous one, in AOS order (BD-09,
             * REQ-009). LOS of the previous contact may equal AOS of the next. */
        attribute overlaps : Boolean {
            doc /* AOS is earlier than the previous contact's LOS plus the minimum gap. */
        }

        first start;
        then decide overlapping;
            if overlaps then rejectOverlap;
            else done;
        action rejectOverlap {
            doc /* Reject the later contact execution (contact.reject) and raise the
                 * alert contact-rejected. */
        }
        then done;
    }

    action def StartTask {
        doc /* UC-04, UC-05, UC-06: the pre-start checks of one activity that is due:
             * a template activity at its earliest start, or the dynamic activity selected
             * in the dynamic window, automatically or by an operator. A start is never
             * due while the contact is held or the spacecraft paused (docs/design.md
             * section 4.4, REQ-021 to REQ-027). */
        attribute inScope : Boolean {
            doc /* A spacecraft task between AOS and LOS, a ground task between
                 * contact.start and contact.stop (REQ-026). */
        }
        attribute constraintsHold : Boolean {
            doc /* Every constraint expression holds; a value older than 10 s
                 * (simulated) counts as false (REQ-021). */
        }
        attribute fits : Boolean {
            doc /* Now plus the expected duration is no later than the task's bound
                 * (REQ-022). */
        }
        attribute approved : Boolean {
            doc /* Not hazardous, or an approval was granted for this contact (REQ-023,
                 * BD-101). */
        }
        attribute loadCurrent : Boolean {
            doc /* Not an spc-load, or the day the load covers has not ended (REQ-027,
                 * BD-54). */
        }
        attribute isTemplate : Boolean {
            doc /* A template activity, not a dynamic one. */
        }

        first start;
        then decide withinScope;
            if inScope then constraintsMet;
            else failed;
        decide constraintsMet;
            if constraintsHold then fitsBeforeBound;
            else failed;
        decide fitsBeforeBound;
            if fits then approvalValid;
            else failed;
        decide approvalValid;
            if approved then loadNotExpired;
            else failed;
        decide loadNotExpired;
            if loadCurrent then executeTask;
            else failed;
        action executeTask {
            doc /* Create the task and publish task.execute with a new execution ID,
                 * which command-control uses as its idempotency key (REQ-030). */
        }
        then done;

        merge failed;
        then decide templateActivity;
            if isTemplate then cancelActivity;
            else keepListed;
        action cancelActivity {
            doc /* The template activity completes as cancelled, with the failed check
                 * as its reason (REQ-024). */
        }
        then done;
        action keepListed {
            doc /* The dynamic activity stays on the list with the failed check as its
                 * reason, and the next one is tried (REQ-024). */
        }
        then done;
    }

    action def GradeContact {
        doc /* UC-04, UC-09, UC-11: grade a contact execution at contact.stop and
             * publish contact.complete with every template activity's result (BD-12,
             * BD-31, BD-34, BD-42, BD-68, REQ-047). */
        attribute pausedWithNoTaskRun : Boolean {
            doc /* passplan is paused at contact.stop and no task ran in the contact
                 * (BD-42). */
        }
        attribute allPassed : Boolean {
            doc /* Every template activity passed and every task that ran passed. A
                 * cancelled activity counts as fail, also one cancelled before it
                 * started; a dynamic activity never started doesn't count (BD-12,
                 * BD-34). A template with no activities and no task run passes. */
        }

        first start;
        then action cancelPlanned {
            doc /* Template activities still planned complete as cancelled: reason
                 * "paused" while passplan is paused, else contact.stop. */
        }
        then decide nothingRanWhilePaused;
            if pausedWithNoTaskRun then skip;
            else everythingPassed;
        action skip {
            doc /* The contact completes as skipped (BD-28, BD-31). */
        }
        then publish;
        decide everythingPassed;
            if allPassed then pass;
            else fail;
        action pass {
            doc /* The contact completes as pass. */
        }
        then publish;
        action fail {
            doc /* The contact completes as fail, with the first activity or task that
                 * didn't pass as the reason. */
        }
        then publish;

        merge publish;
        then action publishComplete {
            doc /* Publish contact.complete with the grade and every template activity's
                 * result; Mission Planning consumes it (BD-68). */
        }
        then done;
    }
}
