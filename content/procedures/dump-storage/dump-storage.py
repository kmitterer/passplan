"""Dump the on-board storage.

A placeholder that follows command-control's procedure API (design.md §6);
increment 3 makes it run.
"""


async def run(ctx, args):
    await ctx.send("DUMP")
    await ctx.wait_for("storage_used_pct == 0", timeout_s=115)
