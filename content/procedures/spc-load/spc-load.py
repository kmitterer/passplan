"""Uplink the stored command load for a day.

A placeholder that follows command-control's procedure API (design.md §6);
increment 3 makes it run.
"""


async def run(ctx, args):
    ctx.log("uplinking load", load_date=args["load_date"])
    await ctx.send("LOAD_SPC", loadfile=args["loadfile"], schedule_version=args["schedule_version"])
    await ctx.wait_for(f"schedule_version == {args['schedule_version']}", timeout_s=55)
