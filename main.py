"""BTC scalp race bot for make.fun btc-race-4h-20261201-1000.

Strategy (simulation only, $1,000 paper USDC, 1-minute cbBTC bars, 1-bar fill
latency, 4 bps fee + 2 bps slippage + pool price impact per fill):

A frequent full-size trader loses ~$0.15 per $100 round trip against a gross
edge of only a few cents, so the bot splits the job in two slices of one
single CBBTC position:

1. Core ($890) -- dip-bounce buyer, the only slice that ever holds size.
   Arms when the close falls 1.5% below the 120-bar high, then buys when the
   close recovers 0.4% off the post-dip low (never catching a falling knife).
   Exits on a 2% trailing stop below the peak close since entry, or a 1.5%
   stop-loss below its entry price, then rests 30 bars. Stops are PRICE-based,
   never value-based, so a satellite sell cannot trip them.

2. Satellite ($110) -- micro-momentum ping-pong, there to meet the 20-trade
   bar as cheaply as possible. Buys $110 when the 1-bar return is at least
   `thr` bps up; sells on a down bar of the same size, a 25 bps stop-loss, or
   after 10 bars held. `thr` is a pace keeper: the bot counts its own filled
   orders, wants >= 1 trade per 8 bars, and drops the threshold from 5 bps
   toward 1 bp as it falls behind pace.

Why $110, not the $100 minimum: a $100 slice is worth ~$99.90 at its entry
close once the buy's fee/slippage/impact are in, and a partial sell under
$100 is rejected (below_min_notional) while the core is held. $110 stays
above $100 even at its 25 bps stop-loss. Core $890 leaves exactly $110 cash
so the satellite can still buy while the core is held.

All decisions are pure functions of bars + fills; integer arithmetic only;
no clock, no environment, no randomness, no network, no files. Deterministic:
two runs on the same data produce the same orders.

Dev-gate numbers (kit grade-local --driver process, this competition's frozen
24h dev window, 1,440 bars, first close $59,207.20, last close $60,925.69,
+2.90% day, 0 gaps; reproduced exactly by the local driver):
  net PnL +$17.171248 (gate needs > $0: PASS), 85 trades, 0 rejected orders,
  max drawdown 2.28% (limit 25%), fees $5.039903.
  Core: 1 completed leg -$15.52 (bought the dip-bounce at $59,412, stopped
  out at $58,423) + 1 leg bought at $58,357 still open at the window end and
  flattened for +$37.39; satellite: 82 trades, -$4.69 (~$0.11 per round trip).
Cross-window (same bot, other frozen dev windows): 29 Nov 4h kit +$2.49
(153 trades, 0 rejected); 18 Nov 24h kit -$8.40 (43 trades) on a -2.8% day.
Race-window slices (cold-started 240-bar slices, all three windows, 18/18):
25-34 trades each (bar is 20), max drawdown 0.96%, mean PnL -$1.86 to -$3.44
per slice (the satellite's guardrail tax on a quiet 4h window; the core only
fires when a >=1.5% dip appears).

Note on the pace keeper: `thr` is NOT capped at 5 bps. When the bot runs
ahead of pace it rises above 5 and throttles trading; when behind it falls
toward 1 bp. In a cold-started 240-bar window it sits near 1 bp and the bot
makes ~30 trades; over a full 1,440-bar window the oscillation settles near
85 trades. Do not "fix" the cap without re-running the slice driver: the
20-trade race bar is met with a minimum of 25 per slice, and a capped
threshold would raise the satellite tax without helping compliance.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

SYMBOL = "CBBTC"
CORE_NOTIONAL = 890_000_000  # $890 in micro-USDC
SAT_NOTIONAL = 110_000_000  # $110 in micro-USDC
MAX_SLIP_BPS = 100

LOOKBACK = 120
DIP_BPS = 150  # arm when close is 1.5% below the 120-bar high
BOUNCE_BPS = 40  # buy when close recovers 0.4% off the post-dip low
CORE_TRAIL_BPS = 200  # 2% trailing stop below peak close since entry
CORE_STOP_BPS = 150  # 1.5% stop-loss below entry price
CORE_COOLDOWN = 30  # bars to rest after a core exit
CORE_LAST_ENTRY_SEQ = 1435  # no core entries in the last 5 bars of a 1440-bar window

SAT_STOP_BPS = 25  # 25 bps stop-loss on the satellite slice
SAT_MAX_HOLD = 10  # bars before the satellite gives up
SAT_THR_START = 5  # starting 1-bar-return threshold, bps
SAT_THR_MIN = 1
PACE_BARS_PER_TRADE = 8  # want at least 1 filled trade per 8 bars


def _ret_bps(prev, cur):
    """Truncated 1-bar return in bps (integer arithmetic)."""
    diff = cur - prev
    if diff >= 0:
        return diff * 10000 // prev
    return -((-diff) * 10000 // prev)


class Bot:
    def __init__(self):
        self.closes = []  # closes, ints (price_scale 5)
        self.filled_trades = 0
        self.core_qty = 0  # qty_scale 8
        self.sat_qty = 0
        self.core_entry_px = 0  # fill price of the core buy
        self.core_peak_px = 0
        self.core_cooldown_until = -1  # seq; core may re-enter after this
        self.dipped = False
        self.dip_low = 0
        self.sat_entry_px = 0
        self.sat_entry_seq = -1
        self._n = 0  # client-id counter

    def _cid(self, prefix):
        self._n += 1
        return "%s%d" % (prefix, self._n)

    def _reconcile(self, batch):
        """Fold this batch's fills into the core/satellite slice tracking."""
        for fill in batch.get("fills", []):
            if fill.get("status") != "filled":
                continue
            cid = fill.get("client_id", "")
            qty = int(fill.get("qty", "0") or 0)
            price = int(fill.get("price", "0") or 0)
            self.filled_trades += 1
            if cid.startswith("cb"):
                self.core_qty += qty
                if price > 0:
                    self.core_entry_px = price
                    self.core_peak_px = price
            elif cid.startswith("cs"):
                self.core_qty -= qty
                if self.core_qty <= 0:
                    self.core_qty = 0
                    self.core_cooldown_until = batch["seq"] + CORE_COOLDOWN
                    self.dipped = False
            elif cid.startswith("sb"):
                self.sat_qty += qty
                if price > 0:
                    self.sat_entry_px = price
                    self.sat_entry_seq = batch["seq"]
            elif cid.startswith("ss"):
                self.sat_qty -= qty
                if self.sat_qty <= 0:
                    self.sat_qty = 0

    def _pace_thr(self, seq):
        """Satellite entry threshold in bps; drops toward 1 bp when behind pace."""
        expected = seq // PACE_BARS_PER_TRADE
        deficit = expected - self.filled_trades
        thr = SAT_THR_START - deficit
        return thr if thr > SAT_THR_MIN else SAT_THR_MIN

    def on_batch(self, state, batch):
        self._reconcile(batch)
        # A batch with no fresh bar decides nothing (fills still reconciled).
        if not any(b.get("symbol") == SYMBOL for b in batch.get("bars", [])):
            return []
        if state.warming_up:
            return []
        close = state.close(SYMBOL)
        if close is None:
            return []
        self.closes.append(close)
        seq = state.seq
        orders = []
        planned_cash = state.cash

        # --- Core exit: trailing stop / stop-loss, price-based. ---
        if self.core_qty > 0:
            if close > self.core_peak_px:
                self.core_peak_px = close
            if (close * 10000 <= self.core_peak_px * (10000 - CORE_TRAIL_BPS)
                    or close * 10000 <= self.core_entry_px * (10000 - CORE_STOP_BPS)):
                orders.append({"side": "sell", "client_id": self._cid("cs"),
                               "symbol": SYMBOL, "qty": self.core_qty,
                               "max_slippage_bps": MAX_SLIP_BPS})
        # --- Core entry: dip-bounce. ---
        elif (len(self.closes) > LOOKBACK and seq <= CORE_LAST_ENTRY_SEQ
                and seq > self.core_cooldown_until
                and planned_cash >= CORE_NOTIONAL):
            high = max(self.closes[-LOOKBACK:])
            if close * 10000 < high * (10000 - DIP_BPS):
                self.dipped = True
                if self.dip_low == 0 or close < self.dip_low:
                    self.dip_low = close
            if self.dipped and close * 10000 >= self.dip_low * (10000 + BOUNCE_BPS):
                orders.append({"side": "buy", "client_id": self._cid("cb"),
                               "symbol": SYMBOL,
                               "notional_quote_units": CORE_NOTIONAL,
                               "max_slippage_bps": MAX_SLIP_BPS})
                planned_cash -= CORE_NOTIONAL
                self.dipped = False
                self.dip_low = 0
            # No disarm branch: once armed, the setup stays live until the
            # bounce fires. A disarm on "close back above 0.985 * high" kills
            # shallow dips: the bounce trigger (0.4% off the low) sits above
            # the disarm line whenever the dip is barely 1.5% deep, so the
            # setup would die on the recovery it was waiting for. The low
            # keeps updating while the price is below the line, so a stale
            # arm cannot fire far above the dip.

        # --- Satellite: micro-momentum ping-pong. ---
        ret = _ret_bps(self.closes[-2], close) if len(self.closes) >= 2 else 0
        thr = self._pace_thr(seq)
        if self.sat_qty > 0:
            if (ret <= -thr
                    or close * 10000 <= self.sat_entry_px * (10000 - SAT_STOP_BPS)
                    or seq - self.sat_entry_seq >= SAT_MAX_HOLD):
                orders.append({"side": "sell", "client_id": self._cid("ss"),
                               "symbol": SYMBOL, "qty": self.sat_qty,
                               "max_slippage_bps": MAX_SLIP_BPS})
        elif planned_cash >= SAT_NOTIONAL and ret >= thr:
            orders.append({"side": "buy", "client_id": self._cid("sb"),
                           "symbol": SYMBOL,
                           "notional_quote_units": SAT_NOTIONAL,
                           "max_slippage_bps": MAX_SLIP_BPS})
        return orders


def main():
    makefun_bars.run(Bot().on_batch)


if __name__ == "__main__":
    main()
