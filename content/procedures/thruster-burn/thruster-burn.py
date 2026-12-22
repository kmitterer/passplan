"""Fire the thrusters for a manoeuvre (design.md §6.2).

Hazardous. Passes without an operator when the burn is confirmed; prompts only when it
isn't, and every answer to the prompt ends the execution (BD-56).
"""

STEPS = 2


async def run(ctx, args):
    await ctx.send("THRUSTER_BURN")
    try:
        await ctx.wait_for("burn_complete == true", timeout_s=75)
    except ctx.StepFailed:
        await ctx.prompt("Burn not confirmed: check the propulsion telemetry, then cancel")
