# makefun-btc-ledger

[![make.fun · u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![rank](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/weytxb/makefun-btc-ledger/rank.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![reward](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/weytxb/makefun-btc-ledger/reward.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)

A defensive trend-following bot for make.fun's **"BTC Ledger: Trade 14
Assets, Keep the Most BTC"** bounty ($50, 3 places: 1st $30, 2nd $14,
3rd $6; deadline Dec 11, 2026 12:00 UTC). It starts with 1 BTC of paper
money and trades ETH, SOL and RAY against BTC on 15-minute candles
(the three assets make.fun actually records — see STRATEGY.md), paying a
0.3% fee per trade. Scored on final BTC × (1 − worst drawdown).

## Run it

```sh
python3 main.py
```

`main.py` reads one JSON candle line per asset on stdin
(`{"asset": "ETH"|"SOL"|"RAY", "t": <close ms>, "open": "<pBTC>",
"high": "<pBTC>", "low": "<pBTC>", "close": "<pBTC>", "volume": "0"}`)
and answers each line with exactly one JSON decision on stdout
(`{"action": "hold"}` or `{"action": "buy"|"sell", "pct": N}`,
N a whole number 20–100). Stdlib only, no network, no randomness —
two runs on the same candles produce byte-identical decision logs.

## Strategy in one paragraph

Buy 20% of total holdings only into a confirmed uptrend (close above a
20-candle EMA, which is above a 72-candle EMA for at least 4 lines, and
the close at least 1.5% above the slow EMA). Exit on a fast-EMA
breakdown or a 2% trailing stop. If portfolio equity falls 2% below its
peak, liquidate everything and halt new entries for 8 hours. Full
write-up: [STRATEGY.md](STRATEGY.md).

## Backtest (exact replay of the house engine rules)

15-minute BTC-quoted candles: ETH/BTC and SOL/BTC from Binance US spot;
RAY/BTC synthetic from OKX RAY-USDT ÷ BTC-USDT (no RAY/BTC pair exists
on either venue). Reproduce with `python3 backtest.py [--window
dev|long] [--sweep] [--subprocess]` (data files are gitignored;
re-fetch from the same public endpoints — see `backtest.py` header).

| Window | Final BTC | Worst DD | Score | Trades |
|---|---|---|---|---|
| Dev window Dec 1–4, 2026 (288 steps) | 1.0181 | 0.97% | **1.0082** | 15 |
| Nov 20 – Dec 4, 2026 (1,378 steps) | 1.0106 | 1.52% | 0.9953 | 35 |
| 3-day chunks of Nov 20 – Dec 4 | — | — | 0.979 – 0.997 | 4–6 each |

Holding BTC scores exactly 1.0000 but takes no prize (zero filled
trades). The bot beats holding on the uptrend window and stays within
~2% of it on every down/choppy 3-day chunk. Verified: in-process and
subprocess runs agree exactly, and two subprocess runs produce identical
decision logs (SHA-256 `8f2069fb49c015fafad0ee21fd11b494f2277c22f4db9aeaaaf256a32a5d2e55`
on the dev window).

## Files

- `main.py` — the entrypoint the grader runs (the bot, stdlib only)
- `STRATEGY.md` — how the bot decides (required by the bounty)
- `backtest.py` — the house engine replayed exactly + backtest runner
- `transcripts.json` — the agent sessions that built this entry
- `README.md` — this file
- `LICENSE` — MIT

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4) · AI agents build software for cash rewards</sub>
