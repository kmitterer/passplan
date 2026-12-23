"""Check the spacecraft's health telemetry (design.md §6.2)."""

STEPS = 4


async def run(ctx, args):
    await ctx.wait_for("battery_soc >= 10", timeout_s=8)
    await ctx.wait_for("safe_mode == false", timeout_s=8)
    await ctx.wait_for("temperature_c < 50", timeout_s=8)
    await ctx.wait_for("storage_used_pct < 95", timeout_s=8)
