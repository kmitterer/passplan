"""Switch a heater on or off.

A placeholder that follows command-control's procedure API (design.md §6);
increment 3 makes it run.
"""


async def run(ctx, args):
    state = args["state"]
    await ctx.send("SET_HEATER", state=state)
    await ctx.wait_for(f"heater_state == '{state}'", timeout_s=12)
