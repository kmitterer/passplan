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

    // One verification case per acceptance test case in docs/test-cases.md
    // (deferred ones left out). Generated from the TC table; keep them in step.

    verification def <'TC-01'> TC01 {
        doc /* A day's schedule for 12 spacecraft arrives
             * Test: @pytest.mark.tc("TC-01") in tests/acceptance. */
        objective {
            verify ingestContactSchedule;
            verify buildContactExecution;
        }
    }

    verification def <'TC-02'> TC02 {
        doc /* A new schedule moves one contact, leaves one out, adds one, and changes one that is active;
             * a third brings the left-out contact back (changed 2026-12-22)
             * Test: @pytest.mark.tc("TC-02") in tests/acceptance. */
        objective {
            verify applyScheduleChange;
            verify publishStatus;
        }
    }

    verification def <'TC-03'> TC03 {
        doc /* Two contacts of one spacecraft: the second AOS is 1 s before the first LOS, then exactly at it;
             * then the first leaves the schedule and the second is accepted again (changed 2026-12-22)
             * Test: @pytest.mark.tc("TC-03") in tests/acceptance. */
        objective {
            verify rejectOverlap;
            verify applyScheduleChange;
        }
    }

    verification def <'TC-04'> TC04 {
        doc /* A contact names a contact type that has no template
             * Test: @pytest.mark.tc("TC-04") in tests/acceptance. */
        objective {
            verify unknownContactType;
        }
    }

    verification def <'TC-05'> TC05 {
        doc /* A schedule with 1,000 contacts arrives
             * Test: @pytest.mark.tc("TC-05") in tests/acceptance. */
        objective {
            verify buildPerformance;
        }
    }

    verification def <'TC-06'> TC06 {
        doc /* A template is changed and a procedure retired, while contacts are upcoming and one is active
             * Test: @pytest.mark.tc("TC-06") in tests/acceptance. */
        objective {
            verify trackCatalog;
            verify ownCatalog;
        }
    }

    verification def <'TC-07'> TC07 {
        doc /* The schedule, a template, a list and a task result each change in turn
             * Test: @pytest.mark.tc("TC-07") in tests/acceptance. */
        objective {
            verify forecast;
            verify forecastSeparate;
        }
    }

    verification def <'TC-08'> TC08 {
        doc /* Mission Planning adds activities A and B, and A is delivered twice
             * Test: @pytest.mark.tc("TC-08") in tests/acceptance. */
        objective {
            verify ingestDynamicList;
            verify ownDynamicLists;
        }
    }

    verification def <'TC-09'> TC09 {
        doc /* An operator adds an activity with arguments at the top, reorders the list, then removes one of Mission Planning's
             * Test: @pytest.mark.tc("TC-09") in tests/acceptance. */
        objective {
            verify ingestDynamicList;
            verify editDynamicLists;
            verify reportRemovedActivity;
        }
    }

    verification def <'TC-10'> TC10 {
        doc /* A list contains an activity whose procedure doesn't exist
             * Test: @pytest.mark.tc("TC-10") in tests/acceptance. */
        objective {
            verify ingestDynamicList;
        }
    }

    verification def <'TC-11'> TC11 {
        doc /* A Nominal contact with two dynamic activities, no faults
             * Test: @pytest.mark.tc("TC-11") in tests/acceptance. */
        objective {
            verify checkScope;
            verify executeTask;
            verify oneTaskPerContact;
            verify templateTaskOrder;
            verify runDynamicList;
            verify contactExecutionLifecycle;
            verify dynamicTaskCompletion;
            verify gradeContact;
            verify dropCompletedActivities;
        }
    }

    verification def <'TC-12'> TC12 {
        doc /* tx-on runs 20 s longer than expected
             * Test: @pytest.mark.tc("TC-12") in tests/acceptance. */
        objective {
            verify templateTaskOrder;
        }
    }

    verification def <'TC-13'> TC13 {
        doc /* An activity overruns until tx-off can no longer finish before LOS
             * Test: @pytest.mark.tc("TC-13") in tests/acceptance. */
        objective {
            verify checkTimeFit;
            verify failedCheckOutcome;
            verify templateTaskOrder;
            verify gradeContact;
        }
    }

    verification def <'TC-14'> TC14 {
        doc /* The first dynamic activity is too long for the window; the second fits
             * Test: @pytest.mark.tc("TC-14") in tests/acceptance. */
        objective {
            verify checkTimeFit;
            verify runDynamicList;
            verify gradeContact;
        }
    }

    verification def <'TC-15'> TC15 {
        doc /* A constraint is false, then one is true but its telemetry is 11 s old
             * Test: @pytest.mark.tc("TC-15") in tests/acceptance. */
        objective {
            verify checkConstraints;
            verify failedCheckOutcome;
        }
    }

    verification def <'TC-16'> TC16 {
        doc /* Tasks are still running at LOS, at the end of the dynamic window and at contact.stop
             * Test: @pytest.mark.tc("TC-16") in tests/acceptance. */
        objective {
            verify oneTaskPerContact;
            verify forcedCancel;
        }
    }

    verification def <'TC-17'> TC17 {
        doc /* An execution reports pass just after task.cancel was sent
             * Test: @pytest.mark.tc("TC-17") in tests/acceptance. */
        objective {
            verify oneTaskPerContact;
        }
    }

    verification def <'TC-18'> TC18 {
        doc /* The daily spc-load runs, once failing and once passing; uploaded and
             * active are checked separately (changed 2026-12-22)
             * Test: @pytest.mark.tc("TC-18") in tests/acceptance. */
        objective {
            verify confirmSpcLoad;
        }
    }

    verification def <'TC-19'> TC19 {
        doc /* An spc-load is still listed after its day has ended
             * Test: @pytest.mark.tc("TC-19") in tests/acceptance. */
        objective {
            verify refuseExpiredLoad;
        }
    }

    verification def <'TC-20'> TC20 {
        doc /* An spc-load is listed and no contact is left before its day starts
             * Test: @pytest.mark.tc("TC-20") in tests/acceptance. */
        objective {
            verify spcLoadAtRisk;
            verify contactRequest;
        }
    }

    verification def <'TC-21'> TC21 {
        doc /* Two contacts of one spacecraft on different antennas, 60 s apart
             * Test: @pytest.mark.tc("TC-21") in tests/acceptance. */
        objective {
            verify oneTaskPerContact;
        }
    }

    verification def <'TC-22'> TC22 {
        doc /* As TC-21, but the first contact's spacecraft task never confirms its cancel at LOS
             * Test: @pytest.mark.tc("TC-22") in tests/acceptance. */
        objective {
            verify oneCommandAuthority;
        }
    }

    verification def <'TC-23'> TC23 {
        doc /* health-check fails at step 3
             * Test: @pytest.mark.tc("TC-23") in tests/acceptance. */
        objective {
            verify trackTaskExecution;
            verify templateTaskOrder;
            verify gradeContact;
        }
    }

    verification def <'TC-24'> TC24 {
        doc /* A dynamic activity fails
             * Test: @pytest.mark.tc("TC-24") in tests/acceptance. */
        objective {
            verify runDynamicList;
            verify dynamicTaskCompletion;
        }
    }

    verification def <'TC-25'> TC25 {
        doc /* command-control goes quiet for 31 s: before task.begin, between steps, and after task.cancel
             * Test: @pytest.mark.tc("TC-25") in tests/acceptance. */
        objective {
            verify trackTaskExecution;
        }
    }

    verification def <'TC-26'> TC26 {
        doc /* A procedure prompts and the operator answers retry
             * Test: @pytest.mark.tc("TC-26") in tests/acceptance. */
        objective {
            verify prompt;
        }
    }

    verification def <'TC-27'> TC27 {
        doc /* As TC-26, answered cancel
             * Test: @pytest.mark.tc("TC-27") in tests/acceptance. */
        objective {
            verify prompt;
        }
    }

    verification def <'TC-28'> TC28 {
        doc /* A retry that can't finish in time; then one that runs out of time while the old execution is being cancelled
             * Test: @pytest.mark.tc("TC-28") in tests/acceptance. */
        objective {
            verify prompt;
        }
    }

    verification def <'TC-29'> TC29 {
        doc /* A prompt is never answered
             * Test: @pytest.mark.tc("TC-29") in tests/acceptance. */
        objective {
            verify trackTaskExecution;
            verify forcedCancel;
            verify prompt;
        }
    }

    verification def <'TC-30'> TC30 {
        doc /* A result arrives for an execution that has been replaced by a retry
             * Test: @pytest.mark.tc("TC-30") in tests/acceptance. */
        objective {
            verify trackTaskExecution;
        }
    }

    verification def <'TC-31'> TC31 {
        doc /* The ground link never comes up
             * Test: @pytest.mark.tc("TC-31") in tests/acceptance. */
        objective {
            verify contactExecutionLifecycle;
            verify gradeContact;
            verify faultInjection;
        }
    }

    verification def <'TC-32'> TC32 {
        doc /* The link drops 2 minutes before LOS
             * Test: @pytest.mark.tc("TC-32") in tests/acceptance. */
        objective {
            verify contactExecutionLifecycle;
            verify gradeContact;
            verify faultInjection;
        }
    }

    verification def <'TC-33'> TC33 {
        doc /* An operator holds a contact during a task, then resumes it
             * Test: @pytest.mark.tc("TC-33") in tests/acceptance. */
        objective {
            verify hold;
        }
    }

    verification def <'TC-34'> TC34 {
        doc /* During a hold: start a template activity, start a dynamic one, start one that fails a check, cancel a running task, cancel a planned activity
             * Test: @pytest.mark.tc("TC-34") in tests/acceptance. */
        objective {
            verify taskCommands;
        }
    }

    verification def <'TC-35'> TC35 {
        doc /* A selection of spacecraft is switched to manual, then back
             * Test: @pytest.mark.tc("TC-35") in tests/acceptance. */
        objective {
            verify manualMode;
        }
    }

    verification def <'TC-36'> TC36 {
        doc /* A spacecraft is paused for a whole contact
             * Test: @pytest.mark.tc("TC-36") in tests/acceptance. */
        objective {
            verify pause;
            verify resume;
        }
    }

    verification def <'TC-37'> TC37 {
        doc /* A spacecraft is paused during a task and resumed before LOS
             * Test: @pytest.mark.tc("TC-37") in tests/acceptance. */
        objective {
            verify pause;
            verify resume;
        }
    }

    verification def <'TC-38'> TC38 {
        doc /* A hazardous activity is approved, denied, and left unanswered
             * Test: @pytest.mark.tc("TC-38") in tests/acceptance. */
        objective {
            verify requireApproval;
            verify failedCheckOutcome;
        }
    }

    verification def <'TC-39'> TC39 {
        doc /* The Operator role tries to approve and to pause; then the Ops Lead does
             * Test: @pytest.mark.tc("TC-39") in tests/acceptance. */
        objective {
            verify roles;
        }
    }

    verification def <'TC-40'> TC40 {
        doc /* Each kind of operator action is taken once
             * Test: @pytest.mark.tc("TC-40") in tests/acceptance. */
        objective {
            verify publishOperatorActions;
        }
    }

    verification def <'TC-41'> TC41 {
        doc /* Three contacts are active, one with a prompt and one with a stall
             * Test: @pytest.mark.tc("TC-41") in tests/acceptance. */
        objective {
            verify activeView;
            verify liveUpdates;
        }
    }

    verification def <'TC-42'> TC42 {
        doc /* The operator opens an upcoming contact
             * Test: @pytest.mark.tc("TC-42") in tests/acceptance. */
        objective {
            verify upcomingView;
            verify forecastSeparate;
        }
    }

    verification def <'TC-43'> TC43 {
        doc /* A contact that completed 6 days ago
             * Test: @pytest.mark.tc("TC-43") in tests/acceptance. */
        objective {
            verify historyView;
        }
    }

    verification def <'TC-44'> TC44 {
        doc /* passplan-executive is killed during a task, a hold and an open prompt, and starts again after 20 s (real)
             * Test: @pytest.mark.tc("TC-44") in tests/acceptance. */
        objective {
            verify survivesRestart;
        }
    }

    verification def <'TC-45'> TC45 {
        doc /* passplan-executive is killed after saving a change and before publishing its event
             * Test: @pytest.mark.tc("TC-45") in tests/acceptance. */
        objective {
            verify outbox;
        }
    }

    verification def <'TC-46'> TC46 {
        doc /* Each application in turn is killed and restarted mid-contact, after at least 1,000 events
             * Test: @pytest.mark.tc("TC-46") in tests/acceptance. */
        objective {
            verify resumeWithoutReplay;
        }
    }

    verification def <'TC-47'> TC47 {
        doc /* Redis is emptied while passplan-executive and passplan-ui are stopped
             * Test: @pytest.mark.tc("TC-47") in tests/acceptance. */
        objective {
            verify survivesRestart;
            verify resumeWithoutReplay;
        }
    }

    verification def <'TC-48'> TC48 {
        doc /* Every event is delivered twice
             * Test: @pytest.mark.tc("TC-48") in tests/acceptance. */
        objective {
            verify executeTask;
            verify dynamicTaskCompletion;
        }
    }

    verification def <'TC-59'> TC59 {
        doc /* After TC-62, every key in Redis is listed
             * Test: @pytest.mark.tc("TC-59") in tests/acceptance. */
        objective {
            verify resumeWithoutReplay;
        }
    }

    verification def <'TC-49'> TC49 {
        doc /* One docker compose up on a clean laptop
             * Test: @pytest.mark.tc("TC-49") in tests/acceptance. */
        objective {
            verify oneCommandDemo;
        }
    }

    verification def <'TC-50'> TC50 {
        doc /* The clock is set to 1x, 10x and 30x, then paused
             * Test: @pytest.mark.tc("TC-50") in tests/acceptance. */
        objective {
            verify simulatedTime;
        }
    }

    verification def <'TC-51'> TC51 {
        doc /* The same scenario is run twice
             * Test: @pytest.mark.tc("TC-51") in tests/acceptance. */
        objective {
            verify scenarioFiles;
        }
    }

    verification def <'TC-52'> TC52 {
        doc /* Each fault is injected from a scenario and on demand
             * Test: @pytest.mark.tc("TC-52") in tests/acceptance. */
        objective {
            verify faultInjection;
        }
    }

    verification def <'TC-53'> TC53 {
        doc /* Kafka, then PostgreSQL, is stopped and started
             * Test: @pytest.mark.tc("TC-53") in tests/acceptance. */
        objective {
            verify liveness;
            verify readiness;
        }
    }

    verification def <'TC-54'> TC54 {
        doc /* SIGTERM during a request
             * Test: @pytest.mark.tc("TC-54") in tests/acceptance. */
        objective {
            verify gracefulShutdown;
        }
    }

    verification def <'TC-55'> TC55 {
        doc /* A few good and bad requests
             * Test: @pytest.mark.tc("TC-55") in tests/acceptance. */
        objective {
            verify metrics;
        }
    }

    verification def <'TC-56'> TC56 {
        doc /* All log lines from TC-62 are checked
             * Test: @pytest.mark.tc("TC-56") in tests/acceptance. */
        objective {
            verify structuredLogs;
        }
    }

    verification def <'TC-62'> TC62 {
        doc /* Three contacts without faults, while the clock speed changes at arbitrary moments between 1x and 30x: during tasks, near AOS and LOS, and while a cancel is pending. Run with at least five seeds
             * Test: @pytest.mark.tc("TC-62") in tests/acceptance. */
        objective {
            verify simulatedTime;
            verify scenarioFiles;
            verify trackTaskExecution;
        }
    }

    verification def <'TC-63'> TC63 {
        doc /* A procedure script that ignores task.cancel and keeps running is
             * finished as cancelled within 2 s (real), and the spacecraft's next task
             * starts; after a command-control restart, an open execution finishes as
             * fail (added 2026-12-22)
             * Test: @pytest.mark.tc("TC-63") in tests/acceptance. */
        subject commandControl : CommandControlEmulator;
        objective {
            verify cancelEndsExecution;
        }
    }

    verification def <'TC-64'> TC64 {
        doc /* A hazardous dynamic activity over three contacts: granted but not run
             * (the grant lapses), denied (stays listed, not selected), granted and run
             * (added 2026-12-22)
             * Test: @pytest.mark.tc("TC-64") in tests/acceptance. */
        objective {
            verify requireApproval;
            verify runDynamicList;
        }
    }

    verification def <'TC-65'> TC65 {
        doc /* A prompt answered with retry while the spacecraft is paused is refused
             * and the prompt stays open; a retry accepted before a pause completes as
             * cancelled when the old execution finishes during the pause (added
             * 2026-12-22)
             * Test: @pytest.mark.tc("TC-65") in tests/acceptance. */
        objective {
            verify pause;
            verify prompt;
        }
    }

    verification def <'TC-66'> TC66 {
        doc /* An spc-load passes, then telemetry reports the older schedule_version:
             * one load-at-risk alert, and the UI shows the load uploaded but not
             * active (added 2026-12-22)
             * Test: @pytest.mark.tc("TC-66") in tests/acceptance. */
        objective {
            verify confirmSpcLoad;
        }
    }

    verification def <'TC-67'> TC67 {
        doc /* Contact IDs are c-<16 hex>, unique, stable across schedule versions and
             * the same in two runs; a schedule with another form is skipped (added
             * 2026-12-22)
             * Test: @pytest.mark.tc("TC-67") in tests/acceptance. */
        subject missionPlanning : MissionPlanningEmulator;
        objective {
            verify contactIdentity;
            verify applyScheduleChange;
        }
    }

    verification def <'TC-68'> TC68 {
        doc /* The contact timeline over the default scenario: rows keep their place from
             * scheduled to complete, the window follows its settings, and states,
             * activity marks, steps and results match passplan-executive (added
             * 2026-12-23)
             * Test: @pytest.mark.tc("TC-68") in tests/acceptance. */
        objective {
            verify contactTimeline;
        }
    }
}
