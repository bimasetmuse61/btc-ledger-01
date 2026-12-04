# STRATEGY.md — btc-ledger-01

## What the bot does

A per-asset trend follower on 15-minute candles of ETH, SOL and RAY quoted in
BTC. It starts with 1 BTC of paper money and trades only when the trend says
so, because the score is final BTC × (1 − worst drawdown): a wild ride that
ends up is still punished for the drawdown along the way.

## Signals (per asset, closes only)

- **Trend:** fast moving average of the last 6 closes vs slow moving average
  of the last 32 closes, compared as exact integers (no floats anywhere).
  - Buy 30% of total holdings when the fast MA crosses above the slow MA by
    more than 0.2% and the bot holds none of that asset.
  - Sell 100% (close the whole position) when the fast MA crosses below the
    slow MA by more than 0.2% and the bot holds some.
  - The 0.2% hysteresis band keeps the bot from flipping on noise.
- **Trailing stop:** once holding, the bot remembers the highest close since
  entry. If a close falls 5% or more below that peak, it sells 100%. This
  directly protects the score's drawdown term.
- **Position size:** buys are 30% of total holdings, so all three assets can
  be held at once without a buy being rejected for insufficient BTC balance
  (3 × 30% < 100%).

## Fill tracking

An order decided on a line fills at that asset's next candle open only when
the next line for that asset arrives exactly one step (15 minutes) later.
The bot tracks a pending order per asset and only updates its held state
when that condition holds; a gap (missing candle) or the last step means the
order never filled. A sell of 100% always closes the whole position.

## Fallback trade

The entry needs at least one filled trade or it ranks below every trading
entry. If no trade has been placed at all by step 100, the bot buys 30% of
the asset with the strongest fast/slow ratio (exact cross-multiplication,
no floats), provided its fast MA already sits above its mean. In practice
the MA cross fires long before this on any trending market; the fallback is
belt-and-braces for a flat one.

## Robustness and determinism

- Standard library only, Python 3.13, one file (`main.py`).
- No randomness, no clock, no network, no floats: two runs on the same
  candles give byte-identical decisions.
- A line that is not valid JSON, or has wrong types or non-digit prices, is
  answered `hold`, so the bot never crashes and never breaks lockstep.
- Every input line gets exactly one JSON decision line, flushed at once, and
  the bot exits promptly on EOF. Nothing is written to stderr.
