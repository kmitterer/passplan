"""Archive the contact's telemetry on the ground.

A placeholder that follows command-control's procedure API (design.md §6);
increment 3 makes it run.
"""


async def run(ctx, args):
    ctx.log("archiving telemetry")
    await ctx.send("ARCHIVE_TELEMETRY")
    await ctx.wait_for("archive_done == true", timeout_s=18)
