#!/usr/bin/env python3
"""BTC Ledger bot — make.fun bounty
"BTC Ledger: Trade 14 Assets, Keep the Most BTC" (harness btc-ledger/v1).

Protocol (agent-fun/btc-ledger/v1), as published in the bounty rules:
  * stdin: one JSON line per candle,
    {"asset": "ETH"|"SOL"|"RAY", "t": <close, ms since epoch>,
     "open": "<pBTC per whole unit>", "high": "...", "low": "...",
     "close": "...", "volume": "0"}
    Lines arrive step by step (15-minute candles), in the order ETH, SOL, RAY.
  * stdout: exactly one JSON decision per line, before the next line arrives:
    {"action": "hold"} | {"action": "buy", "pct": N} | {"action": "sell", "pct": N}
    with N a whole number from 20 to 100 (percent of total holdings).
  * Start: 1 BTC = 1_000_000_000_000 pBTC. Every trade pays a 0.3% fee and
    fills at the asset's NEXT candle open. A decision on the last step never
    fills. Positions still held at the end are sold at their latest close
    (same fee). Score = final BTC x (1 - worst drawdown).

Strategy (see STRATEGY.md for the full write-up):
  Trend following with confirmation, per asset, plus a portfolio-level
  drawdown brake. Only clear uptrends are bought (close above a fast EMA,
  fast EMA above a slow EMA for at least 4 lines, price at least 1.5%
  above the slow EMA);
  exits are a fast-EMA breakdown or a 2% trailing stop from the peak
  since entry. Buys risk 20% of total holdings per asset (max 3 assets,
  so at most 60% deployed, 40% always in BTC). If mark-to-market equity
  falls 2% below its peak, every position is liquidated and new entries
  halt for 8 hours; the brake can latch again, and the equity peak is
  re-baselined after each halt so one bad day cannot lock the bot out
  of the rest of the window.

The bot keeps its own ledger that mirrors the engine exactly (fills at
next open, 0.3% fee, pending-buy reservation), so its position sizing
uses accurate total holdings. Fully deterministic: no randomness, no
clock, no network, stdlib only.
"""

import json
import sys

# ---------------------------------------------------------------- parameters
FAST_PERIOD = 20        # fast EMA, in 15-min candles (5h)
SLOW_PERIOD = 72        # slow EMA, in 15-min candles (18h)
ENTRY_EDGE = 0.015      # buy only if close is >= 1.5% above the slow EMA
BUY_PCT = 20            # percent of total holdings risked per new position
TRAIL_PCT = 0.02        # trailing stop: exit if close falls 2% off entry peak
BRAKE_DD = 0.02         # portfolio brake: liquidate if equity -2% off peak
BRAKE_COOLDOWN_STEPS = 96  # lines to halt new entries after a brake (96 lines = 8h)
TREND_MIN_STEPS = 4     # uptrend must persist this many lines before entry
COOLDOWN_STEPS = 8      # steps to wait before re-entering an asset after exit
FEE_NUM = 9970          # 0.3% fee: keep 9970/10000 of the traded value
FEE_DEN = 10000
SCALE = 10 ** 12        # pBTC per BTC; also 10^-12 units per whole asset unit
START_PBTC = 1_000_000_000_000
ASSETS = ("ETH", "SOL", "RAY")


def ema_update(prev, price, period):
    """Standard EMA update. prev is None on the first observation."""
    if prev is None:
        return price
    k = 2.0 / (period + 1)
    return price * k + prev * (1.0 - k)


class AssetState:
    __slots__ = ("closes", "ema_fast", "ema_slow", "n",
                 "position", "entry_peak", "cooldown", "trend_steps")

    def __init__(self):
        self.closes = []        # closes seen, newest last (floats, pBTC/unit)
        self.ema_fast = None
        self.ema_slow = None
        self.n = 0              # candles seen for this asset
        self.position = 0       # quantity held, in 10^-12 units (int)
        self.entry_peak = 0.0   # highest close since entry (float pBTC/unit)
        self.cooldown = 0       # steps remaining before re-entry allowed
        self.trend_steps = 0    # consecutive lines with fast EMA above slow


class Bot:
    def __init__(self):
        self.balance = START_PBTC          # BTC balance, pBTC (int)
        self.assets = {a: AssetState() for a in ASSETS}
        self.pending = {a: [] for a in ASSETS}   # orders waiting for next open
        self.reserved = 0                  # pBTC reserved by pending buys
        self.step_t = None                 # close-ms of the step being served
        self.step_index = -1
        self.peak_equity = START_PBTC      # highest total holdings seen (float)
        self.braked = False                # drawdown brake latched
        self.brake_cooldown = 0            # steps left before entries resume

    # ------------------------------------------------------------ accounting
    def latest_close(self, asset):
        st = self.assets[asset]
        return st.closes[-1] if st.closes else 0.0

    def total_holdings(self):
        """E: BTC balance + every position valued at its latest close."""
        total = float(self.balance)
        for a, st in self.assets.items():
            if st.position:
                total += st.position * self.latest_close(a) / SCALE
        return total

    def equity(self):
        return self.total_holdings()

    # ------------------------------------------------------------ fills
    def apply_fills(self, asset, open_price):
        """Fill this asset's pending orders at the new step's open.

        Mirrors the engine: buy fills qty = floor(floor(spend*9970/10000)
        * 10^12 / open); sell fills proceeds = floor(value(qty, open) *
        9970/10000). A buy whose quantity floors to 0 takes no BTC.
        """
        st = self.assets[asset]
        for order in self.pending[asset]:
            if order["action"] == "buy":
                spend = order["spend"]
                self.reserved -= spend
                qty = (spend * FEE_NUM // FEE_DEN) * SCALE // open_price
                if qty <= 0:
                    continue
                self.balance -= spend
                st.position += qty
            else:  # sell
                qty = order["qty"]
                if qty <= 0 or st.position <= 0:
                    continue
                qty = min(qty, st.position)
                st.position -= qty
                proceeds = (qty * open_price // SCALE) * FEE_NUM // FEE_DEN
                self.balance += proceeds
        self.pending[asset] = []

    def drop_pending(self, asset):
        """An asset with no candle at the next step: its orders never fill."""
        for order in self.pending[asset]:
            if order["action"] == "buy":
                self.reserved -= order["spend"]
        self.pending[asset] = []

    def on_new_step(self, t):
        """A step boundary: orders pending from the previous step that belong
        to assets with no line at this step will be dropped lazily when the
        step ends (see end_step). Fills happen per asset, on its first line
        of the new step, using that line's open."""
        if self.step_t is not None and t != self.step_t:
            self.end_step()
        if self.step_t is None or t != self.step_t:
            self.step_t = t
            self.step_index += 1
            self._step_assets_seen = set()

    def end_step(self):
        """The previous step is over: drop pending orders of assets that
        never got a line at that step (they never fill)."""
        for asset in ASSETS:
            if asset not in getattr(self, "_step_assets_seen", set()):
                if self.pending[asset]:
                    self.drop_pending(asset)

    # ------------------------------------------------------------ decisions
    def decide(self, line):
        asset = line["asset"]
        t = int(line["t"])
        open_p = int(line["open"])
        close_p = int(line["close"])

        self.on_new_step(t)
        st = self.assets[asset]

        # Fill this asset's pending orders at this step's open, before
        # answering (the engine fills orders before the step's first line).
        if asset not in self._step_assets_seen:
            self._step_assets_seen.add(asset)
            if self.pending[asset]:
                self.apply_fills(asset, open_p)

        # Record the candle.
        close_f = float(close_p)
        st.closes.append(close_f)
        st.ema_fast = ema_update(st.ema_fast, close_f, FAST_PERIOD)
        st.ema_slow = ema_update(st.ema_slow, close_f, SLOW_PERIOD)
        st.n += 1
        if st.cooldown > 0:
            st.cooldown -= 1
        if st.ema_fast > st.ema_slow:
            st.trend_steps += 1
        else:
            st.trend_steps = 0

        # Portfolio-level drawdown brake, checked on every line. When it
        # latches, positions are liquidated and new entries halt for
        # BRAKE_COOLDOWN_STEPS steps; the brake can latch again afterwards.
        eq = self.equity()
        if eq > self.peak_equity:
            self.peak_equity = eq
        if not self.braked and eq < self.peak_equity * (1.0 - BRAKE_DD):
            self.braked = True
            self.brake_cooldown = BRAKE_COOLDOWN_STEPS
        if self.braked:
            if self.brake_cooldown > 0:
                self.brake_cooldown -= 1
            if self.brake_cooldown <= 0:
                self.braked = False
                self.peak_equity = eq  # re-baseline the peak after a halt

        # If braked: liquidate anything still held, never open new trades.
        if self.braked:
            if st.position > 0:
                return self._sell(asset, 100)
            return {"action": "hold"}

        # Track the trailing-stop peak while holding.
        if st.position > 0 and close_f > st.entry_peak:
            st.entry_peak = close_f

        # Exit: fast-EMA breakdown or 2% trailing stop.
        if st.position > 0:
            if close_f < st.ema_fast or close_f <= st.entry_peak * (1.0 - TRAIL_PCT):
                return self._sell(asset, 100)
            return {"action": "hold"}

        # Entry: need a warmed-up trend that has persisted, a clear edge,
        # and no cooldown.
        if st.n < SLOW_PERIOD or st.cooldown > 0:
            return {"action": "hold"}
        if (st.trend_steps >= TREND_MIN_STEPS
                and close_f > st.ema_fast > st.ema_slow
                and close_f >= st.ema_slow * (1.0 + ENTRY_EDGE)):
            return self._buy(asset)
        return {"action": "hold"}

    def _buy(self, asset):
        st = self.assets[asset]
        total = self.total_holdings()
        spend = int(total * BUY_PCT // 100)
        if spend <= 0 or spend > self.balance - self.reserved:
            return {"action": "hold"}
        self.pending[asset].append({"action": "buy", "spend": spend})
        self.reserved += spend
        st.entry_peak = 0.0
        return {"action": "buy", "pct": BUY_PCT}

    def _sell(self, asset, pct):
        st = self.assets[asset]
        total = self.total_holdings()
        latest = self.latest_close(asset)
        if latest <= 0 or st.position <= 0:
            return {"action": "hold"}
        amount = int(total * pct // 100) * SCALE // int(latest)
        qty = min(amount, st.position)
        if qty <= 0:
            return {"action": "hold"}
        self.pending[asset].append({"action": "sell", "qty": qty})
        if pct >= 100:
            st.cooldown = COOLDOWN_STEPS
            st.entry_peak = 0.0
        return {"action": "sell", "pct": pct}


def main():
    bot = Bot()
    out = sys.stdout
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            line = json.loads(raw)
        except ValueError:
            out.write(json.dumps({"action": "hold"}) + "\n")
            out.flush()
            continue
        try:
            decision = bot.decide(line)
        except Exception:
            decision = {"action": "hold"}
        out.write(json.dumps(decision) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
