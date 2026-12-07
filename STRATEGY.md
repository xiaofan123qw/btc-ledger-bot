# Strategy

## Goal

The score is `final BTC × (1 − worst drawdown)`. So the bot only holds an
asset while its trend is confirmed, and it cuts the position when the trend
breaks. It never chases a single candle and never holds through a falling
market just to stay invested.

## Entry

After a 24-step (6-hour) warm-up, the bot buys an asset when all three agree:

- the 1-hour momentum (return over the last 4 candles) is above +0.5%;
- the 3-hour momentum (return over the last 12 candles) is positive;
- the price is above its 4-hour average (mean of the last 16 closes).

It buys 40% of total holdings per asset, and never spends BTC it does not
have: it tracks its own balance and pending fills, and caps the buy at the
BTC actually available. After selling an asset it waits 4 steps before buying
it again, to avoid whipsaw. It stops opening new positions after step 270 of
the 288-step window, so a late trade cannot be stranded by the final
liquidation.

## Exit

It sells 100% of a position when either happens:

- a trailing stop: the close falls 2% below the highest close since entry;
- a confirmed reversal: the 1-hour momentum falls below −1% while the
  3-hour momentum is below −0.5%.

It also carries a portfolio guard: if total holdings fall 3% below their
peak, it sells every position it holds, line by line, until it is back in BTC.

## Bookkeeping

The bot keeps its own ledger (BTC balance, quantities, pending orders)
mirroring the replay's rules. A buy or sell decided on a line fills at that
asset's next candle open, so the bot marks an order filled when the asset's
next line arrives exactly one step later, and treats it as rejected when the
next line comes later (no candle). Signals are only computed from consecutive
steps: if an asset misses a candle, its lookbacks are suspended until it has
a full run of consecutive closes again, so a gap never stretches a momentum
window over a longer span of time. All prices are compared as exact integers
(pBTC); no float ever touches a price. There is no randomness, no clock and
no network, so two runs give the same decisions on the same candles.

## Validation

The bot was backtested on the kit's practice window (15-minute candles,
Dec 1–4 2026) with a local replay of the harness engine, and on three
out-of-sample 3-day windows of ETH/SOL/RAY quoted in BTC from public
exchanges, plus a synthetic downtrend made by inverting the practice
window's returns. It beats the kit's momentum baseline on every window and
keeps its worst drawdown near 3% while capturing most of an uptrend.
