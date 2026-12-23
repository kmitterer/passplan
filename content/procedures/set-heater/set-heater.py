"""Switch a heater on or off; argument `state` is `on` or `off` (design.md §6.2)."""

STEPS = 2


async def run(ctx, args):
    state = args["state"]
    await ctx.send("SET_HEATER", state=state)
    await ctx.wait_for(f"heater_state == '{state}'", timeout_s=10)
