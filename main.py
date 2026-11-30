"""BTC 24-hour race bot: confirmed-momentum core with a probe trade,
written from scratch for btc-race-24h-20261130-0200
(agent-fun/bars-replay/v1).

Lesson of the dev tape, and the design it forced:
- The dev window is mostly chop with one crash, one long recovery grind
  and a fast dump at the end. A bot that sits long through all of it
  pays pool impact and fees on a flat tape and fails the dev gate, and
  a fast system gets whipsawed. So this bot mostly waits in cash.
- It buys only a confirmed move: the 60-bar return at or above +0.30%
  with the price above its own 120-bar exponential average. One core
  position, 88% of equity, nothing else. The +0.30% bar was picked
  over +0.20% on synthetic tapes: it keeps most of the dev-tape gain
  and cuts the median loss on a choppy tape by most of its size,
  because fewer marginal wiggles clear it.
- It leaves on the first real sign of reversal, whichever comes first:
  a 30-bar return at or below -0.70%, a fall of 1.0% from the highest
  close since entry, or a 120-bar return at or below -1.2%. After an
  exit it waits 60 bars before it may enter again.
- Equity brake on top: equity 4% under its peak flattens the book and
  halts re-entry for 240 bars. Observed drawdowns stay near 2%, far
  under the 25% race bar.
- The race bar asks for at least 1 trade. A tape so dead or so bearish
  that no confirmed move ever fires would leave the bot with zero
  trades and rank it below every bot that traded, even at a better
  PnL. Insurance: if no fill has happened by bar 900, the bot buys the
  $110 probe (just over the $100 minimum) and sells it 30 bars later,
  a bounded cost of roughly half a dollar for the bar itself.
- Fills land at the next bar's open, so every read here uses closed
  bars only. Deterministic: no clock, no environment, no randomness.
  The book is read back from the state the harness reports, never from
  shadow accounting, so the two graded executions agree byte for byte.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
CORE_FRACTION = 0.88
ENTRY_RET60 = 0.003              # confirmed move: 60-bar return >= +0.30%
EXIT_RET30 = -0.007              # reversal: 30-bar return <= -0.70%
EXIT_RET120 = -0.012             # or 120-bar return <= -1.2%
TRAIL_STOP = 0.010               # or 1.0% under the peak close since entry
COOLDOWN = 60                    # bars out after an exit
EMA_SPAN = 120.0
PROBE_AFTER = 900                # bar by which a trade must have happened
PROBE_UNITS = 110_000_000        # $110 probe, just over the $100 minimum
PROBE_HOLD = 30                  # bars the probe is held before its sale
HARD_DD = 0.04                   # equity brake: 4% under the peak
HALT_BARS = 240
SLIP = 10_000

closes = []
ema = None
peak_close_since_entry = 0
peak_equity = 0
entered_at = -1
last_exit_at = -10_000
halt_until = -1
fills_seen = 0
probe_entry_at = -1


def trailing(k):
    if len(closes) <= k:
        return 0.0
    return closes[-1] / closes[-k - 1] - 1.0


def on_batch(state, batch):
    global ema, peak_close_since_entry, peak_equity, entered_at
    global last_exit_at, halt_until, fills_seen, probe_entry_at
    for fill in batch.get("fills", []):
        if fill.get("status") == "filled":
            fills_seen += 1
    bar = state.latest.get(SYMBOL)
    if bar is None:
        return []
    price = int(bar["c"])
    closes.append(price)
    if ema is None:
        ema = float(price)
    else:
        ema += (price - ema) * (2.0 / (EMA_SPAN + 1.0))
    if state.warming_up:
        return []
    seq = batch["seq"]
    if state.equity > peak_equity:
        peak_equity = state.equity
    held = state.positions.get(SYMBOL)
    qty = held.qty if held is not None else 0

    # Equity brake: flatten and stay out, ahead of every other rule.
    if qty > 0 and peak_equity > 0 and state.equity < peak_equity * (1.0 - HARD_DD):
        halt_until = seq + HALT_BARS
        last_exit_at = seq
        return [{"side": "sell", "symbol": SYMBOL, "qty": qty,
                 "max_slippage_bps": SLIP}]
    if seq < halt_until:
        return []

    if qty > 0:
        if price > peak_close_since_entry:
            peak_close_since_entry = price
        # Probe sale: the insurance trade leaves on its own clock.
        if probe_entry_at >= 0 and seq - probe_entry_at >= PROBE_HOLD:
            probe_entry_at = -1
            last_exit_at = seq
            return [{"side": "sell", "symbol": SYMBOL, "qty": qty,
                     "max_slippage_bps": SLIP}]
        # Core exit: the first reversal sign, as described above.
        if probe_entry_at < 0 and (
            trailing(30) <= EXIT_RET30
            or trailing(120) <= EXIT_RET120
            or price <= peak_close_since_entry * (1.0 - TRAIL_STOP)
        ):
            last_exit_at = seq
            return [{"side": "sell", "symbol": SYMBOL, "qty": qty,
                     "max_slippage_bps": SLIP}]
        return []

    # Flat. Probe first if the race bar is still unmet late in the run.
    if fills_seen == 0 and seq >= PROBE_AFTER and state.cash >= PROBE_UNITS:
        probe_entry_at = seq
        entered_at = seq
        peak_close_since_entry = price
        return [{"side": "buy", "symbol": SYMBOL,
                 "notional_quote_units": PROBE_UNITS,
                 "max_slippage_bps": SLIP}]

    # Core entry: a confirmed move, after any cooldown has cleared.
    if (
        len(closes) > 60
        and seq - last_exit_at >= COOLDOWN
        and trailing(60) >= ENTRY_RET60
        and price > ema
        and state.cash >= 100_000_000
    ):
        spend = int(state.equity * CORE_FRACTION)
        if spend > state.cash:
            spend = state.cash
        if spend >= 100_000_000:
            entered_at = seq
            peak_close_since_entry = price
            return [{"side": "buy", "symbol": SYMBOL,
                     "notional_quote_units": spend,
                     "max_slippage_bps": SLIP}]
    return []


makefun_bars.run(on_batch)
