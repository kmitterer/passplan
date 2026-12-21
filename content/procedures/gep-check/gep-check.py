"""Check the ground equipment before AOS.

A placeholder that follows command-control's procedure API (design.md §6);
increment 3 makes it run.
"""


async def run(ctx, args):
    ctx.log("checking ground equipment")
    await ctx.send("GEP_CHECK")
    await ctx.wait_for("gep_ready == true", timeout_s=8)
