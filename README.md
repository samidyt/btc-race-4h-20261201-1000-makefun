# btc-race-4h-20261201-1000 — dip-bounce core + pace-kept micro-scalper

[![make.fun competition](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/competitions/btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/samidyt/btc-race-4h-20261201-1000-makefun/rank.svg)](https://make.fun/competitions/btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/samidyt/btc-race-4h-20261201-1000-makefun/reward.svg)](https://make.fun/competitions/btc-race-4h-20261201-1000)

A BTC trading bot for the [make.fun](https://make.fun) competition
**btc-race-4h-20261201-1000** — "BTC scalp race on 1-minute bars: race a
trading bot live for 4 hours". It trades Coinbase Wrapped BTC (cbBTC)
against USDC, minute by minute, on 1,000 USDC of **paper money: nothing is
traded for real**.

## Strategy

This is a scalp race: 240 one-minute bars, at least 20 trades, each buy at
least $100, max drawdown 25%. A full round trip costs ~16 bps at the $110
satellite size and ~43 bps at full $1,000 size, while a single 1-minute bar
moves ~7 bps (1 sigma) and 8% of bars are flat — so the bot splits the job
in two and never lets the frequent part touch real size:

1. **Core ($890) — dip-bounce buyer, the only part that ever holds size.**
   It arms when the close falls 1.5% below the 120-bar high, then buys when
   the close recovers 0.4% off the post-dip low (never catching a falling
   knife). It exits on a 2% trailing stop below the peak close since entry,
   or a 1.5% stop-loss below its entry price, then rests 30 bars. Stops are
   price-based, never value-based, so a satellite sell cannot trip them. On
   a window with no 1.5% dip it simply never fires.
2. **Satellite ($110) — micro-momentum ping-pong, there to meet the
   20-trade bar as cheaply as possible.** It buys $110 when the 1-bar
   return is at least `thr` bps up and sells on a down bar of the same size,
   a 25 bps stop-loss, or after 10 bars held. `thr` is a pace keeper: the
   bot counts its own filled orders, wants at least 1 trade per 8 bars, and
   drops the threshold from 5 bps toward 1 bp as it falls behind pace (it
   may also rise above 5 when ahead of pace, throttling trading). Each $110
   round trip costs ~$0.17 against a gross edge of ~$0.03-0.06, so the
   satellite is a deliberate small tax (~$0.11 per round trip) that buys the
   guardrail; the core is where the money is made. The size is $110, not
   the $100 minimum: a $100 slice is worth ~$99.90 at its entry close once
   the buy's own costs are in, so when the core is also held its sell is a
   partial sell under the $100 minimum and the market refuses it.

All decisions are pure functions of bars + fills; integer arithmetic only;
no clock, no environment, no randomness, no network, no files. Two runs on
the same data produce the same orders.

## Verified results

Dev window (this competition's frozen 24h window, 1,440 bars, +2.90% day),
kit `grade-local --driver process`:

| Metric | Value |
|---|---|
| Net PnL | **+$17.17** (gate needs > $0: PASS) |
| Trades | 85 |
| Rejected orders | 0 |
| Max drawdown | 2.28% (limit 25%) |
| Fees | $5.04 |

Core: 1 completed leg -$15.52 + 1 leg bought at $58,357, still open at the
window end and flattened for +$37.39. Satellite: 82 trades, -$4.69.

Cross-window (same bot, other frozen dev windows): 29 Nov 4h kit +$2.49
(153 trades, 0 rejected); 18 Nov 24h kit -$8.40 (43 trades) on a -2.8% day
— the bot loses a bounded ~$8 on a bad day and makes ~$17 on a good one.

Race-window slices (cold-started 240-bar slices, all three windows, 18/18):
25–34 trades each (bar is 20), max drawdown 0.96%, mean PnL -$1.86 to
-$3.44 per slice — the satellite's guardrail tax on a quiet 4h window; the
core only fires when a ≥1.5% dip appears, so race PnL depends on whether
the race window contains a dip the core can bounce off.

## Run it

Python 3.13, standard library only. The entrypoint is `main.py` at the
repository root; it speaks the `agent-fun/bars-replay/v1` line protocol on
stdin/stdout via the vendored `vendor/makefun_bars.py` (a byte-for-byte copy
of the kit's `sdk/makefun_bars.py`).

## License

MIT — see `LICENSE`.
