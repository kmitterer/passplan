# How passplan is built and checked

- Status: approved

## 1. Roles

| Role | Who | Does | Must not |
|---|---|---|---|
| **Owner** | You | Approves the design, the test cases and any change to them; answers questions | |
| **Lead** | Claude, main session | Splits the work into increments, briefs the two agents, settles what the spec says, merges each finished increment into `development`, reports to you | Write application code |
| **Builder** | Agent | Writes the application code and its unit tests; fixes issues | Edit acceptance tests; close issues |
| **Verifier** | A separate agent | Writes the acceptance tests from `test-cases.md`, the requirements and the model; runs them; reviews the code; opens and closes issues | Edit application code |

The verifier writes its tests before it sees the builder's code, and is never told what the
builder thinks is correct. Otherwise it would tend to confirm the builder's reading of the
spec, including its mistakes.

## 2. The loop, for each increment

1. The lead picks the requirements and test cases the increment must pass.
2. In parallel, in separate worktrees, the builder writes code and unit tests, and the
   verifier writes the acceptance tests.
3. The verifier runs everything: lint, types, unit tests, this increment's test cases, and
   **all earlier ones**.
4. The verifier opens one issue per finding.
5. The builder fixes them. The verifier runs the tests again and closes what is fixed.
6. Repeat until the increment is done.

**An increment is done when** all its test cases and all earlier ones pass, no severity 1 or
2 issue is open, and the docs match the code.

**It stops and comes to you when:**
- the same issue is still open after three attempts;
- the spec is unclear or contradicts itself;
- a test case looks wrong;
- something needs a new component, a download or access that you haven't approved.

A test is never weakened, skipped or retried until it passes. If one can't pass, that is
reported.

**Branches.** Each increment has its own branch and a pull request into `development`. The
lead merges it once the increment is done. **Nothing is merged into `main` without your
explicit approval.**

## 3. Issues

Tracked as **GitHub Issues** in `kmitterer/passplan`, next to the code and pull requests. A
local Jira would need another server and database, and a license.

**The repository is public, so its issues are too.** They never contain passwords, tokens,
email addresses or anything about the laptop beyond what is needed to reproduce the problem.

Each issue has:
- the test case and requirement it breaks;
- steps to reproduce, with the scenario and commit;
- expected and actual result;
- the log lines or trace ID that show it;
- once fixed: the cause, the fix's commit and the test that now covers it.

| Label | Meaning |
|---|---|
| `bug` | Doesn't do what a requirement says |
| `spec-question` | The spec is unclear; needs you |
| `sev-1` | Wrong command to a spacecraft, lost data, or the demo doesn't run |
| `sev-2` | A requirement isn't met |
| `sev-3` | Minor; may stay open at the end of an increment |
| `inc-N` | The increment it was found in |

## 4. Reporting

At the end of each increment you get a report, also in its pull request, with what now works, a table of test
cases with their results, the issues found and fixed, and what is still open. Nothing is
reported as working unless the verifier ran it.
