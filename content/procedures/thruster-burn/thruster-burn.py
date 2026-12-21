"""Fire the thrusters for a manoeuvre.

A placeholder that follows command-control's procedure API (design.md §6);
increment 3 makes it run.
"""


async def run(ctx, args):
    answer = await ctx.prompt("Confirm the burn parameters, then continue")
    ctx.log("burn confirmed", answer=answer)
    await ctx.send("THRUSTER_BURN")
    await ctx.wait_for("burn_complete == true", timeout_s=80)
