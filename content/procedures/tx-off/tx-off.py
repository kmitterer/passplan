"""Turn off the transmitter (design.md §6.2)."""

STEPS = 2


async def run(ctx, args):
    await ctx.send("TX_OFF")
    await ctx.wait_for("tx_state == 'off'", timeout_s=10)
