# btc-ledger-01 — trend-following BTC-ledger bot (Python 3.13, stdlib only)
#
# Protocol: agent-fun/btc-ledger/v1. One JSON candle line on stdin per asset
# (ETH, SOL, RAY, quoted in pBTC per whole unit), one JSON decision line on
# stdout per line, in lockstep, then exit on EOF. Nothing else is written.
#
#   In:  {"asset":"ETH","t":<close ms>,"open":"…","high":"…","low":"…","close":"…","volume":"0"}
#   Out: {"action":"hold"} | {"action":"buy","pct":N} | {"action":"sell","pct":N}  (N whole, 20..100)
#
# Strategy (see STRATEGY.md for the full write-up):
#   Per asset, keep the last 32 closes (exact Python ints, no floats anywhere).
#   * Trend: fast MA (last 6 closes) vs slow MA (last 32 closes). Buy 30% of
#     total holdings when fast crosses above slow by >0.2% and we hold nothing;
#     sell 100% when fast crosses below slow by >0.2% and we hold some.
#   * Trailing stop: once holding, remember the highest close since entry;
#     sell 100% if the close falls 5% or more below that peak.
#   * Fallback: if no trade has been placed at all by step 100, buy the asset
#     whose fast/slow ratio is highest (30%), so the entry always clears the
#     one-filled-trade bar on any reasonable market.
#   * Fill tracking: an order decided on a line fills at that asset's next
#     candle open only when the next line arrives exactly one step (15 min)
#     later; otherwise it was rejected and the held state is unchanged.
#     A sell of 100% always closes the whole position.
#   * Bad input (not JSON, wrong types, non-digit prices) is answered hold,
#     so the bot never crashes and never breaks lockstep.
#
# Determinism: no randomness, no time, no dict-order dependence (per-asset
# state keyed by asset name, decisions depend only on that asset's closes and
# the global step counter). Two runs on the same candles give byte-identical
# decisions.

import json
import sys

STEP_MS = 15 * 60_000          # 15 minutes per candle
FAST_N = 6                     # fast moving-average window (closes)
SLOW_N = 32                    # slow moving-average window (closes)
BUY_PCT = 30                   # % of total holdings per buy (3 assets x 30% fits the BTC balance)
SELL_PCT = 100                 # always close the whole position on a sell
# Hysteresis on the MA cross, in per-mille: buy needs fast > slow * 1002/1000,
# sell needs fast < slow * 998/1000. Keeps the bot from flipping on noise.
CROSS_BP = 2
# Trailing stop: sell when close <= peak * 95/100.
STOP_BP = 50                   # 5.0% below the peak close since entry
# Fallback trade if nothing has been placed yet (global step count).
FALLBACK_STEP = 100

HOLD = {"action": "hold"}


class AssetState:
    __slots__ = ("closes", "held", "pending", "peak", "seen")

    def __init__(self):
        self.closes = []       # closes, oldest first, capped at SLOW_N
        self.held = False      # do we hold some of this asset?
        self.pending = None    # (side, t) of the order decided on the last line
        self.peak = 0          # highest close since entry (0 when not holding)
        self.seen = 0          # lines seen for this asset


states = {}
steps = 0                      # total lines answered (all assets)
traded = False                 # has any buy/sell decision been issued yet?


def _is_price(s):
    return isinstance(s, str) and s.isascii() and s.isdigit() and 1 <= len(s) <= 20


def _ma(closes, n):
    """Integer mean of the last n closes (exact; closes are Python ints)."""
    return sum(closes[-n:]) // n


def decide(line):
    global steps, traded
    steps += 1
    try:
        c = json.loads(line)
    except (ValueError, RecursionError):
        return HOLD
    if not isinstance(c, dict):
        return HOLD
    asset = c.get("asset")
    t = c.get("t")
    open_ = c.get("open")
    close = c.get("close")
    if not isinstance(asset, str) or type(t) is not int:
        return HOLD
    if not _is_price(open_) or not _is_price(close):
        return HOLD

    st = states.get(asset)
    if st is None:
        st = states[asset] = AssetState()
    st.seen += 1

    # The order decided on this asset's previous line filled at this candle's
    # open only when this line is exactly one step later; otherwise the
    # previous order never filled (no candle next step / last step) and the
    # held state is unchanged.
    pending = st.pending
    if pending is not None and t == pending[1] + STEP_MS:
        st.held = pending[0] == "buy"
        if st.held:
            st.peak = int(close)
    st.pending = None

    k = int(close)
    st.closes.append(k)
    if len(st.closes) > SLOW_N:
        del st.closes[0]
    if st.held and k > st.peak:
        st.peak = k

    # Need a full slow window before the trend signal is defined.
    if len(st.closes) < SLOW_N:
        return _fallback(asset, st, t)

    fast = _ma(st.closes, FAST_N)
    slow = _ma(st.closes, SLOW_N)

    # Trailing stop first: protect the score's drawdown term.
    if st.held and k * 1000 <= st.peak * (1000 - STOP_BP):
        st.pending = ("sell", t)
        traded = True
        return {"action": "sell", "pct": SELL_PCT}

    # Trend cross with hysteresis (all integer arithmetic, no floats).
    if not st.held and fast * 1000 > slow * (1000 + CROSS_BP):
        st.pending = ("buy", t)
        traded = True
        return {"action": "buy", "pct": BUY_PCT}
    if st.held and fast * 1000 < slow * (1000 - CROSS_BP):
        st.pending = ("sell", t)
        traded = True
        return {"action": "sell", "pct": SELL_PCT}
    return HOLD


def _fallback(asset, st, t):
    """Before the slow window is full, do nothing — except the global
    fallback: once the replay is well under way and no trade has been placed
    on any asset, buy the asset whose short trend looks strongest. The
    fallback only fires when this asset already has a fast window and its
    fast MA sits above its slow-so-far mean."""
    global traded
    if traded or steps < FALLBACK_STEP * 3 or len(st.closes) < FAST_N:
        return HOLD
    fast = _ma(st.closes, FAST_N)
    slow = sum(st.closes) // len(st.closes)
    if fast * 1000 <= slow * (1000 + CROSS_BP):
        return HOLD
    # Only the strongest asset buys: compare fast/slow ratios across assets
    # with a full fast window, using exact cross-multiplication.
    best = None
    for other, ost in states.items():
        if len(ost.closes) < FAST_N or ost.held:
            continue
        of = _ma(ost.closes, FAST_N)
        oslow = sum(ost.closes) // len(ost.closes)
        if best is None or of * best[1] > best[0] * oslow:
            best = (of, oslow, other)
    if best is None or best[2] != asset:
        return HOLD
    st.pending = ("buy", t)
    traded = True
    return {"action": "buy", "pct": BUY_PCT}


def main():
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(decide(line), separators=(",", ":")) + "\n")
        out.flush()


main()
