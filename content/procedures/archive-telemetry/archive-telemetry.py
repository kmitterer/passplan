"""Archive the contact's telemetry on the ground (design.md §6.2).

A ground command: command-control's ground-equipment mock accepts it at once and reports
the archive done 10 s later.
"""

STEPS = 2


async def run(ctx, args):
    await ctx.send("ARCHIVE_TELEMETRY")
    await ctx.wait_for("archive_done == true", timeout_s=15)
