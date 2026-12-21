"""Turn on the transmitter.

A placeholder that follows command-control's procedure API (design.md §6);
increment 3 makes it run.
"""


async def run(ctx, args):
    await ctx.send("TX_ON")
    await ctx.wait_for("tx_state == 'on'", timeout_s=15)
