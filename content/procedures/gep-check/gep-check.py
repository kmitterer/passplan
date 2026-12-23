"""Check the ground equipment before AOS (design.md §6.2).

A ground command: command-control's ground-equipment mock accepts it at once and reports
the equipment ready 5 s later.
"""

STEPS = 2


async def run(ctx, args):
    await ctx.send("GEP_CHECK")
    await ctx.wait_for("gep_ready == true", timeout_s=8)
