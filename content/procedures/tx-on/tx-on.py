"""Turn on the transmitter (design.md §6.2)."""

STEPS = 2


async def run(ctx, args):
    await ctx.send("TX_ON")
    await ctx.wait_for("tx_state == 'on'", timeout_s=10)
