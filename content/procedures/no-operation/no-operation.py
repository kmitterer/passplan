"""Send a no-operation command and verify the counter.

A placeholder that follows command-control's procedure API (design.md §6);
increment 3 makes it run.
"""


async def run(ctx, args):
    await ctx.send("NOOP")
    await ctx.wait_for("command_accepted == true", timeout_s=8)
