"""Uplink the stored command load for a day (design.md §6.2).

command-control checks the load file before it uplinks a summary of it; the step after
waits for the spacecraft to report the load's schedule version.
"""

STEPS = 2


async def run(ctx, args):
    version = args["schedule_version"]
    await ctx.send("LOAD_SPC", loadfile=args["loadfile"], schedule_version=version)
    await ctx.wait_for(f"schedule_version == {int(version)}", timeout_s=45)
