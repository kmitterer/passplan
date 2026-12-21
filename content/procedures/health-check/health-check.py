"""Check the spacecraft's health telemetry.

A placeholder that follows command-control's procedure API (design.md §6);
increment 3 makes it run.
"""


async def run(ctx, args):
    ctx.log("checking health telemetry")
    await ctx.wait_for("battery_soc >= 10", timeout_s=10)
    await ctx.wait_for("safe_mode == false", timeout_s=8)
