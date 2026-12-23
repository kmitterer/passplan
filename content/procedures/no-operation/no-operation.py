"""Send a no-operation command; verified when the spacecraft accepts it (design.md §6.2)."""

STEPS = 1


async def run(ctx, args):
    await ctx.send("NOOP")
