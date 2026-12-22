"""The tests' own procedures for command-control (design.md §6.3), written into the mounted
`content/procedures/` as `zz-test-cc-<case>-<session>` (support/content.py) once per session.

Each script exercises one rule of §6.3: how an execution ends, steps, prompts, the `ctx` API.
They only await `ctx` (ADR 0012), except the `stubborn` one, which keeps sleeping after a
cancel to check command-control's 2 s unwind limit. Arguments drive the generic ones
(`send-one`, `send-wait`, `wait-one`): values are strings, numbers or booleans (design.md
§5.2), so command parameters travel as a JSON string in `params`.

`STEPS` of each valid script is in `STEPS` below; the invalid ones get no `task.begin`.
"""

from __future__ import annotations

import textwrap
import time
import uuid

from support import admin, content

_HEADER = '"""Temporary procedure written by the acceptance tests (design.md §6.3)."""\n\n'


def _s(text: str) -> str:
    return _HEADER + textwrap.dedent(text).lstrip("\n")


# case -> script. Comments say what command-control must make of it.
SCRIPTS: dict[str, str] = {
    # pass, "completed 2 steps"; GEP_CHECK is verified at once and gep_ready is true 5 s later.
    "pass-ground": _s(
        """
        STEPS = 2


        async def run(ctx, args):
            await ctx.send("GEP_CHECK")
            await ctx.wait_for("gep_ready == true", timeout_s=8)
        """
    ),
    # pass; archive_done is true 10 s after ARCHIVE_TELEMETRY.
    "archive": _s(
        """
        STEPS = 2


        async def run(ctx, args):
            await ctx.send("ARCHIVE_TELEMETRY")
            await ctx.wait_for("archive_done == true", timeout_s=15)
        """
    ),
    # fail, "ended after step 1 of 3".
    "ends-early": _s(
        """
        STEPS = 3


        async def run(ctx, args):
            await ctx.send("GEP_CHECK")
        """
    ),
    # fail, "ended after step 0 of 1".
    "no-steps": _s(
        """
        STEPS = 1


        async def run(ctx, args):
            ctx.log("returning without a step")
        """
    ),
    # fail, "more steps than STEPS", once step 2 starts.
    "too-many": _s(
        """
        STEPS = 1


        async def run(ctx, args):
            await ctx.send("GEP_CHECK")
            await ctx.send("GEP_CHECK")
            ctx.log("step 2 was allowed to run")
        """
    ),
    # Step 2 fails and is caught, then run returns: fail, "ended after step 2 of 3" (k is the
    # last step started, §6.6), step 1 (the last verified), no failed_step.
    "ends-after-caught": _s(
        """
        STEPS = 3


        async def run(ctx, args):
            await ctx.send("GEP_CHECK")
            try:
                await ctx.wait_for("archive_done == true", timeout_s=2)
            except ctx.StepFailed:
                pass
        """
    ),
    # fail at step 2: failed_step 2, step 1, "condition not met within 3 s".
    "uncaught-fail": _s(
        """
        STEPS = 3


        async def run(ctx, args):
            await ctx.send("GEP_CHECK")
            await ctx.wait_for("archive_done == true", timeout_s=3)
            await ctx.send("GEP_CHECK")
        """
    ),
    # The model's `recover`: step 2 fails and is caught; step 3 is verified, so pass.
    "recover": _s(
        """
        STEPS = 3


        async def run(ctx, args):
            await ctx.send("GEP_CHECK")
            try:
                await ctx.wait_for("archive_done == true", timeout_s=2)
            except ctx.StepFailed as exc:
                ctx.log(f"caught step {exc.step}: {exc.message}")
            await ctx.wait_for("gep_ready == true", timeout_s=8)
        """
    ),
    # Prompts after step 2 failed: failed_step 2. ctx.prompt never returns.
    "prompt-on-fail": _s(
        """
        STEPS = 2


        async def run(ctx, args):
            await ctx.send("GEP_CHECK")
            try:
                await ctx.wait_for("archive_done == true", timeout_s=2)
            except ctx.StepFailed:
                await ctx.prompt("zz-test: step 2 failed. Retry or cancel?")
            ctx.log("prompt returned")
        """
    ),
    # Prompts with no step failed: no failed_step.
    "prompt-plain": _s(
        """
        STEPS = 1


        async def run(ctx, args):
            await ctx.prompt(str(args.get("text", "zz-test: proceed?")))
            ctx.log("prompt returned")
        """
    ),
    # Step 2 fails and is caught, step 3 is verified, then it prompts: the latest step didn't
    # fail, so no failed_step.
    "prompt-after-recovery": _s(
        """
        STEPS = 3


        async def run(ctx, args):
            await ctx.send("GEP_CHECK")
            try:
                await ctx.wait_for("archive_done == true", timeout_s=2)
            except ctx.StepFailed:
                pass
            await ctx.wait_for("gep_ready == true", timeout_s=8)
            await ctx.prompt("zz-test: all verified, prompting anyway")
        """
    ),
    # Sleeps `sleep_s` (simulated), then GEP_CHECK and gep_ready: pass after sleep_s + 5 s.
    "sleeper": _s(
        """
        STEPS = 2


        async def run(ctx, args):
            await ctx.sleep(float(args.get("sleep_s", 3600)))
            await ctx.send("GEP_CHECK")
            await ctx.wait_for("gep_ready == true", timeout_s=8)
        """
    ),
    # Doesn't unwind when cancelled: command-control waits at most 2 s (real) for it.
    "stubborn": _s(
        """
        STEPS = 1


        async def run(ctx, args):
            try:
                await ctx.sleep(3600)
            finally:
                await ctx.sleep(3600)
            await ctx.send("GEP_CHECK")
        """
    ),
    # fail, "script error: ZzTestBoom", step 1, no failed_step.
    "raises": _s(
        """
        STEPS = 2


        class ZzTestBoom(Exception):
            pass


        async def run(ctx, args):
            await ctx.send("GEP_CHECK")
            raise ZzTestBoom("zz-test")
        """
    ),
    # fail, "script error: ZzTestBaseBoom", step 1: "any other exception" includes one
    # that derives from BaseException only.
    "raises-base": _s(
        """
        STEPS = 2


        class ZzTestBaseBoom(BaseException):
            pass


        async def run(ctx, args):
            await ctx.send("GEP_CHECK")
            raise ZzTestBaseBoom("zz-test")
        """
    ),
    # fail, "script error: SystemExit", step 1; command-control carries on.
    "raises-exit": _s(
        """
        STEPS = 2


        async def run(ctx, args):
            await ctx.send("GEP_CHECK")
            raise SystemExit(3)
        """
    ),
    # fail, "script error: KeyboardInterrupt", step 1; command-control carries on.
    "raises-interrupt": _s(
        """
        STEPS = 2


        async def run(ctx, args):
            await ctx.send("GEP_CHECK")
            raise KeyboardInterrupt
        """
    ),
    # Invalid: fail, "script invalid", no task.begin.
    "steps-zero": _s(
        """
        STEPS = 0


        async def run(ctx, args):
            await ctx.send("GEP_CHECK")
        """
    ),
    "steps-string": _s(
        """
        STEPS = "1"


        async def run(ctx, args):
            await ctx.send("GEP_CHECK")
        """
    ),
    "steps-float": _s(
        """
        STEPS = 1.0


        async def run(ctx, args):
            await ctx.send("GEP_CHECK")
        """
    ),
    "steps-missing": _s(
        """
        async def run(ctx, args):
            await ctx.send("GEP_CHECK")
        """
    ),
    "run-missing": _s(
        """
        STEPS = 1


        async def main(ctx, args):
            await ctx.send("GEP_CHECK")
        """
    ),
    "run-not-async": _s(
        """
        STEPS = 1


        def run(ctx, args):
            return None
        """
    ),
    "syntax-error": _s(
        """
        STEPS = 1


        async def run(ctx, args):
            await ctx.send("GEP_CHECK"
        """
    ),
    # fail at step 1, "invalid condition".
    "bad-condition": _s(
        """
        STEPS = 1


        async def run(ctx, args):
            await ctx.wait_for("battery_soc >>> 3", timeout_s=5)
        """
    ),
    # Sleeps `sleep_s` (default 0), then sends `command` with `params` (a JSON object as text).
    "send-one": _s(
        """
        import json

        STEPS = 1


        async def run(ctx, args):
            await ctx.sleep(float(args.get("sleep_s", 0)))
            await ctx.send(str(args["command"]), **json.loads(str(args.get("params", "{}"))))
        """
    ),
    # Sends `command` with `params`, then waits for `condition` within `timeout_s`.
    "send-wait": _s(
        """
        import json

        STEPS = 2


        async def run(ctx, args):
            await ctx.send(str(args["command"]), **json.loads(str(args.get("params", "{}"))))
            await ctx.wait_for(str(args["condition"]), timeout_s=float(args["timeout_s"]))
        """
    ),
    # Waits for `condition` within `timeout_s`.
    "wait-one": _s(
        """
        STEPS = 1


        async def run(ctx, args):
            await ctx.wait_for(str(args["condition"]), timeout_s=float(args["timeout_s"]))
        """
    ),
    # LOAD_SPC with `loadfile` and `schedule_version` from the arguments.
    "load-spc": _s(
        """
        STEPS = 1


        async def run(ctx, args):
            await ctx.send(
                "LOAD_SPC", loadfile=args["loadfile"], schedule_version=args["schedule_version"]
            )
        """
    ),
    # Logs its IDs and arguments, then GEP_CHECK: pass.
    "ctx-echo": _s(
        """
        import json

        STEPS = 1


        async def run(ctx, args):
            ctx.log(f"ids {ctx.scid} {ctx.task_id} {ctx.execution_id}")
            ctx.log("args " + json.dumps(args, sort_keys=True))
            ctx.log("marker " + str(args.get("marker", "")))
            await ctx.send("GEP_CHECK")
        """
    ),
    # 60 entries of 300 characters: the record keeps at most 50 of at most 200 characters.
    "log-flood": _s(
        """
        STEPS = 1


        async def run(ctx, args):
            for i in range(60):
                ctx.log(f"entry {i:02d} " + "x" * 300)
            await ctx.send("GEP_CHECK")
        """
    ),
}

# STEPS of each valid script; the others are invalid (fail, "script invalid").
STEPS: dict[str, int] = {
    "pass-ground": 2,
    "archive": 2,
    "ends-early": 3,
    "ends-after-caught": 3,
    "no-steps": 1,
    "too-many": 1,
    "uncaught-fail": 3,
    "recover": 3,
    "prompt-on-fail": 2,
    "prompt-plain": 1,
    "prompt-after-recovery": 3,
    "sleeper": 2,
    "stubborn": 1,
    "raises": 2,
    "raises-base": 2,
    "raises-exit": 2,
    "raises-interrupt": 2,
    "bad-condition": 1,
    "send-one": 1,
    "send-wait": 2,
    "wait-one": 1,
    "load-spc": 1,
    "ctx-echo": 1,
    "log-flood": 1,
}
INVALID = sorted(set(SCRIPTS) - set(STEPS))

SERVED_WITHIN_S = 30.0  # real; passplan-administrator reads content/ every 2 s (§5.1)


class Procedures:
    """The session's test procedures: `ids[case]` is the procedure ID to execute."""

    def __init__(self) -> None:
        session = uuid.uuid4().hex[:6]
        self.ids = {case: f"{content.TEST_PREFIX}cc-{case}-{session}" for case in SCRIPTS}

    def __getitem__(self, case: str) -> str:
        return self.ids[case]

    def write(self) -> None:
        for case, pid in self.ids.items():
            meta = content.procedure_meta(pid, description=f"Acceptance test: {case}")
            content.write_procedure(pid, meta=meta, script=SCRIPTS[case])

    def wait_served(self) -> None:
        """Until passplan-administrator serves every script as written: command-control
        fetches them from there (§6.3)."""
        deadline = time.monotonic() + SERVED_WITHIN_S
        pending = dict(self.ids)
        while pending:
            for case, pid in list(pending.items()):
                resp = admin.get(f"/v1/procedures/{pid}/script")
                if resp.status_code == 200 and resp.text.replace("\r\n", "\n") == SCRIPTS[case]:
                    del pending[case]
            if pending and time.monotonic() > deadline:
                raise AssertionError(
                    f"passplan-administrator does not serve {sorted(pending)} "
                    f"within {SERVED_WITHIN_S:.0f} s"
                )
            if pending:
                time.sleep(0.5)

    def remove(self) -> None:
        for pid in self.ids.values():
            content.remove_procedure(pid)
