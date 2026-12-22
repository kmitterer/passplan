"""Dump the on-board storage; about 1 s per percent stored (design.md §6.2)."""

STEPS = 2


async def run(ctx, args):
    await ctx.send("DUMP")
    await ctx.wait_for("storage_used_pct == 0", timeout_s=110)
