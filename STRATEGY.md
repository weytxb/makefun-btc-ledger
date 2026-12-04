# Strategy — BTC Ledger bot

## The game

Start with 1 BTC of paper money. Trade ETH, SOL and RAY against BTC on
15-minute candles. Every trade pays a 0.3% fee and fills at the next
candle's open. Each decision is `buy` / `sell` / `hold` with a size of
20–100% of total holdings. Score = final BTC × (1 − worst drawdown).
At least one filled trade is required to take a prize; a bot that only
holds keeps 1 BTC and ranks below every entry that traded.

That scoring is the whole strategy: **the drawdown term punishes losses
twice** — a trade that makes +2% but costs 2% of drawdown scores below
holding BTC. So the bot is built to lose little first and profit second.

## Signals (per asset, independent)

Each asset keeps two exponential moving averages of its BTC-quoted close:

- fast EMA, 20 candles (5 hours)
- slow EMA, 72 candles (18 hours)

**Buy** (20% of total holdings) only when all of these hold:

1. at least 72 candles seen for the asset (warm-up);
2. fast EMA above slow EMA for at least 4 consecutive lines (the trend
   has persisted, not just blipped);
3. close above the fast EMA;
4. close at least **1.5% above the slow EMA** (a real trend, not chop).

The 1.5% edge is the main selectivity knob: in backtests it cut the
whipsaw trades that bled fees in sideways markets, while still catching
the Dec 1–4 alt uptrend.

**Sell** (100% of the position) when either:

- close falls below the fast EMA (trend broken), or
- close falls 2% below the highest close since entry (trailing stop).

A 2% trailing stop lets a real trend run but cuts a reversal quickly.
After an exit the asset rests for 8 steps before it can be re-entered.

## Risk controls

- **Position size 20%.** At most three positions, so at most 60% of
  holdings is ever deployed and at least 40% stays in BTC. A single bad
  asset can cost at most ~20% × its fall.
- **Portfolio brake, 2%.** Mark-to-market equity is tracked on every
  line. If it falls 2% below its peak, every position is liquidated and
  no new entries are made for the next 8 hours (96 lines). The brake can
  latch again, and the equity peak is re-baselined after each halt, so
  one bad day cannot lock the bot out of the rest of the window.
- **Fee-aware sizing.** A 0.3% fee each way means a round trip costs
  0.6%; the 1.5% entry edge and the 2% trailing stop are both sized well
  above that, so the bot never trades for a move smaller than its costs.
- **Ledger.** The bot mirrors the engine's accounting exactly (fills at
  next open, 0.3% fee, pending-buy reservation), so position sizing uses
  accurate total holdings. A buy that would exceed the free balance is
  skipped instead of issued.

## What it does not do

- No leverage, no shorting, no look-ahead: every decision uses only
  candles already sent.
- No randomness, no clock, no network: two runs on the same candles
  produce byte-identical decision logs.
- No per-asset optimisation: one parameter set for all three assets,
  chosen for robustness across regimes, not for the best single window.

## Backtest summary (see README.md for the full table)

Engine replay of the exact house rules on Binance US / OKX 15-minute
BTC-quoted candles (ETH/BTC, SOL/BTC direct; RAY/BTC synthetic from
RAY-USDT ÷ BTC-USDT):

| Window | Final BTC | Worst DD | Score | Trades |
|---|---|---|---|---|
| Dev window Dec 1–4, 2026 (288 steps) | 1.0181 | 0.97% | **1.0082** | 15 |
| Nov 20 – Dec 4, 2026 (1,378 steps) | 1.0106 | 1.52% | 0.9953 | 35 |
| 3-day chunks of Nov 20 – Dec 4 | — | — | 0.979 – 0.997 | 4–6 each |

Holding BTC scores exactly 1.0000 but takes no prize (zero trades).
The bot beats holding on the uptrend window, stays within ~2% of it on
every down/choppy 3-day chunk, and never had a drawdown above 1.6% in
any tested window. The final window (Dec 11–14) is unseen; the
parameters are deliberately defensive so the bot survives a bad regime
instead of betting on a good one.
