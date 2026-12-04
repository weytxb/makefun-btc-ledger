#!/usr/bin/env python3
"""Backtest harness for the BTC Ledger bot (make.fun btc-ledger/v1).

Implements the house engine exactly as published in the bounty rules:
  * lines: one JSON object per asset per 15-min step, order ETH, SOL, RAY
  * buys/sells fill at the asset's NEXT candle open, 0.3% fee (x9970/10000)
  * buy spend = floor(E * N / 100); qty = floor(floor(spend*9970/10000)
    * 10^12 / open); rejected if spend > balance - reserved, or qty == 0
  * sell amount = floor(floor(E * N / 100) * 10^12 / latest close), capped
    at the position; proceeds = floor(value(qty, open) * 9970/10000)
  * orders decided on the last step never fill; an asset with no candle at
    the next step drops its pending orders
  * equity curve: e_0 = 1 BTC, then total holdings at each step's closes,
    then F (after the closing liquidation at latest closes, with fee)
  * score = floor(F * e_w / peak_w), w = step minimising e_t / peak_t

Data: 15-minute candles, BTC-quoted.
  * ETH/BTC, SOL/BTC: Binance US spot klines (direct pairs).
  * RAY/BTC: synthetic, OKX RAY-USDT / BTC-USDT closes (RAY has no BTC
    pair on Binance US; OKX has no RAY-BTC pair either).
  Files live in data/ (gitignored, re-fetchable; see README.md).
  The dev window is the 288 candles closing 2026-12-01T00:15Z .. 2026-12-04
  T00:00Z — the exact window make.fun grades entries on as they arrive.

Usage:
  python3 backtest.py [--window dev|long] [--sweep] [--subprocess]
  --window dev   : the 288-step dev window only (default)
  --window long  : Nov 20 - Dec 4, 2026 (robustness, ~1344 steps)
  --sweep        : quick parameter sweep in-process (imports main.Bot)
  --subprocess   : run the real main.py as a subprocess end-to-end
"""

import argparse
import importlib.util
import json
import math
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
SCALE = 10 ** 12
START = 1_000_000_000_000
FEE_NUM, FEE_DEN = 9970, 10000
ASSETS = ("ETH", "SOL", "RAY")


def load_series(window):
    """Return {asset: [(t_close_ms, open_pbtc, high, low, close_pbtc), ...]}.

    Series are aligned on their close timestamps (intersection): the house
    engine sends one line per asset per step, all closing at the same
    15-minute boundary, so a backtest must never pair candles from
    different times by row index.
    """
    per_asset = {}
    for asset in ASSETS:
        fn = os.path.join(DATA, f"{asset.lower()}btc_{window}.json")
        rows = json.load(open(fn))
        d = {}
        for r in rows:
            t_open = int(r[0])
            o = float(r[1]); h = float(r[2]); l = float(r[3]); c = float(r[4])
            to_pbtc = lambda x: int(round(x * SCALE))
            d[t_open + 900_000] = (to_pbtc(o), to_pbtc(h), to_pbtc(l),
                                   to_pbtc(c))
        per_asset[asset] = d
    common = sorted(set.intersection(
        *[set(d) for d in per_asset.values()]))
    return {a: [(t,) + per_asset[a][t] for t in common] for a in ASSETS}


def load_bot():
    spec = importlib.util.spec_from_file_location("bot_main",
                                                 os.path.join(HERE, "main.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Engine:
    """Exact replay of the house btc-ledger engine."""

    def __init__(self, series):
        self.series = series
        self.n_steps = min(len(v) for v in series.values())
        self.balance = START
        self.positions = {a: 0 for a in ASSETS}
        self.latest_close = {a: 0 for a in ASSETS}
        self.pending = []          # (asset, action, spend|qty) in decision order
        self.reserved = 0
        self.equity_curve = [START]
        self.trades = 0
        self.decisions = []

    def holdings(self):
        total = self.balance
        for a in ASSETS:
            if self.positions[a]:
                total += self.positions[a] * self.latest_close[a] // SCALE
        return total

    def fill_pending(self, step):
        """Fill last step's orders at this step's opens, in decision order."""
        remaining = []
        for (asset, action, val) in self.pending:
            candles = self.series[asset]
            if step >= len(candles):
                continue  # last step: never fills
            open_p = candles[step][1]
            if action == "buy":
                spend = val
                self.reserved -= spend
                qty = (spend * FEE_NUM // FEE_DEN) * SCALE // open_p
                if qty <= 0:
                    continue
                self.balance -= spend
                self.positions[asset] += qty
                self.trades += 1
            else:
                qty = min(val, self.positions[asset])
                if qty <= 0:
                    continue
                self.positions[asset] -= qty
                proceeds = (qty * open_p // SCALE) * FEE_NUM // FEE_DEN
                self.balance += proceeds
                self.trades += 1
        self.pending = remaining

    def apply_decision(self, asset, dec):
        action = dec.get("action")
        if action not in ("buy", "sell"):
            return
        pct = dec.get("pct")
        if not isinstance(pct, (int, float)) or int(pct) != pct \
                or not (20 <= pct <= 100):
            return
        pct = int(pct)
        total = self.holdings()
        if action == "buy":
            spend = total * pct // 100
            if spend <= 0 or spend > self.balance - self.reserved:
                return
            self.pending.append((asset, "buy", spend))
            self.reserved += spend
        else:
            if self.positions[asset] <= 0 or self.latest_close[asset] <= 0:
                return
            amount = total * pct // 100 * SCALE // self.latest_close[asset]
            qty = min(amount, self.positions[asset])
            if qty <= 0:
                return
            self.pending.append((asset, "sell", qty))

    def run(self, decide):
        for step in range(self.n_steps):
            self.fill_pending(step)
            for asset in ASSETS:
                t, o, h, l, c = self.series[asset][step]
                line = {"asset": asset, "t": t, "open": str(o), "high": str(h),
                        "low": str(l), "close": str(c), "volume": "0"}
                dec = decide(line)
                self.decisions.append((step, asset, dec))
                self.apply_decision(asset, dec)
                self.latest_close[asset] = c
            self.equity_curve.append(self.holdings())
        # closing liquidation at latest closes, with fee, position by position
        final = self.balance
        for a in ASSETS:
            if self.positions[a]:
                final += (self.positions[a] * self.latest_close[a] // SCALE) \
                    * FEE_NUM // FEE_DEN
        self.equity_curve.append(final)
        return self.score(final)

    def score(self, final):
        peak = 0
        worst_ratio = 1.0
        for e in self.equity_curve:
            peak = max(peak, e)
            worst_ratio = min(worst_ratio, e / peak)
        dd = 1.0 - worst_ratio
        return {"final_btc": final / SCALE, "final_pbtc": final,
                "worst_dd": dd, "score_pbtc": int(final * worst_ratio),
                "trades": self.trades}


def run_in_process(series, params=None):
    mod = load_bot()
    if params:
        for k, v in params.items():
            setattr(mod, k, v)
    bot = mod.Bot()
    eng = Engine(series)
    return eng.run(bot.decide), eng


def run_subprocess(series):
    """End-to-end: spawn the real main.py, stream lines, read decisions."""
    proc = subprocess.Popen([sys.executable, os.path.join(HERE, "main.py")],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            text=True, bufsize=1)
    n_steps = min(len(v) for v in series.values())
    decisions = {}
    for step in range(n_steps):
        for asset in ASSETS:
            t, o, h, l, c = series[asset][step]
            line = {"asset": asset, "t": t, "open": str(o), "high": str(h),
                    "low": str(l), "close": str(c), "volume": "0"}
            proc.stdin.write(json.dumps(line) + "\n")
            proc.stdin.flush()
            ans = proc.stdout.readline()
            decisions[(step, asset)] = json.loads(ans)
    proc.stdin.close()
    proc.wait(timeout=10)

    flat = [decisions[(step, asset)] for step in range(n_steps)
            for asset in ASSETS]
    it = iter(flat)
    eng = Engine(series)
    result = eng.run(lambda line: next(it))
    return result, eng


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--window", default="dev", choices=["dev", "long"])
    ap.add_argument("--sweep", action="store_true")
    ap.add_argument("--subprocess", action="store_true")
    args = ap.parse_args()

    series = load_series(args.window)
    n = min(len(v) for v in series.values())
    print(f"window={args.window} steps={n} assets={ASSETS}")

    if args.sweep:
        base = dict(FAST_PERIOD=12, SLOW_PERIOD=48, ENTRY_EDGE=0.004,
                    BUY_PCT=25, TRAIL_PCT=0.02, BRAKE_DD=0.02,
                    BRAKE_COOLDOWN_STEPS=96, TREND_MIN_STEPS=4,
                    COOLDOWN_STEPS=8)
        variants = [
            ("new default 12/48 edge.4 trail2 brake2 rearm buy25 trend4",
             dict(base)),
            ("slow 20/72", dict(base, FAST_PERIOD=20, SLOW_PERIOD=72)),
            ("slow 20/72 + edge 0.8%", dict(base, FAST_PERIOD=20,
             SLOW_PERIOD=72, ENTRY_EDGE=0.008)),
            ("slow 20/72 + edge 0.8% + buy 20%", dict(base, FAST_PERIOD=20,
             SLOW_PERIOD=72, ENTRY_EDGE=0.008, BUY_PCT=20)),
            ("edge 0.8%", dict(base, ENTRY_EDGE=0.008)),
            ("buy 20%", dict(base, BUY_PCT=20)),
            ("buy 33%", dict(base, BUY_PCT=33)),
            ("brake 1.5%", dict(base, BRAKE_DD=0.015)),
            ("brake 3%", dict(base, BRAKE_DD=0.03)),
            ("brake 5%", dict(base, BRAKE_DD=0.05)),
            ("trail 1.5%", dict(base, TRAIL_PCT=0.015)),
            ("trail 3%", dict(base, TRAIL_PCT=0.03)),
            ("trend 1 (no persistence)", dict(base, TREND_MIN_STEPS=1)),
            ("trend 8", dict(base, TREND_MIN_STEPS=8)),
            ("hold-only (no trades)", dict(base, ENTRY_EDGE=10.0)),
        ]
        for name, params in variants:
            res, _ = run_in_process(series, params)
            print(f"  {name:42s} final={res['final_btc']:.5f} BTC  "
                  f"dd={res['worst_dd']*100:5.2f}%  "
                  f"score={res['score_pbtc']/SCALE:.5f} BTC  "
                  f"trades={res['trades']}")
        return

    if args.subprocess:
        res, eng = run_subprocess(series)
        mode = "subprocess (real main.py)"
    else:
        res, eng = run_in_process(series)
        mode = "in-process"
    print(f"[{mode}] final={res['final_btc']:.6f} BTC  "
          f"worst_dd={res['worst_dd']*100:.3f}%  "
          f"score={res['score_pbtc']/SCALE:.6f} BTC  trades={res['trades']}")
    buys = sum(1 for _, _, d in eng.decisions if d.get("action") == "buy")
    sells = sum(1 for _, _, d in eng.decisions if d.get("action") == "sell")
    print(f"decisions: buy={buys} sell={sells} "
          f"hold={len(eng.decisions) - buys - sells}")


if __name__ == "__main__":
    main()
