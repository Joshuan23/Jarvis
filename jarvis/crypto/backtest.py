"""Trade simulation shared by the backtester and the live paper bot.

Rules (deliberately conservative so paper results don't flatter the strategy):
  * Entries are market orders at the next bar's open, paying the taker fee + slippage.
  * Stops are stop-market orders: they pay the taker fee + slippage, and if a bar
    opens beyond the stop the fill is at that (worse) open.
  * Targets are resting limit orders: maker fee, filled only if price trades
    THROUGH the target (a touch is not enough).
  * If one bar reaches both the stop and the target, the stop is assumed first.
  * Exit-signal and time exits are market orders (taker + slippage).
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import numpy as np

from .indicators import Bars
from .strategies import Signals


@dataclass(frozen=True)
class Fees:
    maker: float = 0.0001     # 0.01 %
    taker: float = 0.0003     # 0.03 %
    slippage: float = 0.0001  # 0.01 % per market fill

    def exit_fee(self, reason: str) -> float:
        return self.maker if reason == "target" else self.taker

    def exit_slip(self, reason: str) -> float:
        return 0.0 if reason == "target" else self.slippage


# Named fee levels used in research and settings.
FEE_LEVELS = {
    "perps": Fees(maker=0.0000, taker=0.0003, slippage=0.0001),   # US perp-style futures / low-fee venues
    "active": Fees(maker=0.0010, taker=0.0020, slippage=0.0001),  # spot at a mid volume tier
    "retail": Fees(maker=0.0040, taker=0.0060, slippage=0.0001),  # spot at Coinbase's entry tier
    "cfd": Fees(maker=0.0001, taker=0.0001, slippage=0.00005),    # gold/index CFD: ~0.02% spread round trip
}


class Position:
    """An open trade. Feed it each bar after entry with `update()`.

    The entry bar itself (the bar whose open you filled at) must be fed too.
    """

    def __init__(self, side: int, entry: float, stop: float, target: float, max_hold: int, be_at_r: float = 0.0):
        self.side = int(side)
        self.entry = float(entry)
        self.stop = float(stop)
        self.initial_stop = float(stop)
        self.target = float(target) if target is not None and not math.isnan(target) else math.nan
        self.max_hold = int(max_hold)
        self.be_at_r = be_at_r
        self.risk = abs(self.entry - self.stop)
        self.bars_held = 0
        self.exit_pending = False
        self.limit_fill_bar = False  # True: entered by a limit order inside the next bar fed

    def to_dict(self) -> dict:
        return dict(side=self.side, entry=self.entry, stop=self.stop, initial_stop=self.initial_stop,
                    target=None if math.isnan(self.target) else self.target, max_hold=self.max_hold,
                    be_at_r=self.be_at_r, bars_held=self.bars_held, exit_pending=self.exit_pending)

    @classmethod
    def from_dict(cls, d: dict) -> "Position":
        p = cls(d["side"], d["entry"], d["initial_stop"], d["target"] if d["target"] is not None else math.nan,
                d["max_hold"], d.get("be_at_r", 0.0))
        p.stop = d["stop"]
        p.bars_held = d["bars_held"]
        p.exit_pending = d["exit_pending"]
        return p

    def update(self, o: float, h: float, l: float, c: float, exit_signal: bool = False):
        """Process one bar. Returns (exit_price, reason) when the trade closes, else None.

        reason is one of: 'signal' (exit rule, filled at this bar's open), 'stop',
        'target', or 'time' (filled at this bar's close).
        """
        s = self.side
        if self.exit_pending:
            return o, "signal"
        has_t = not math.isnan(self.target)
        if self.bars_held > 0:  # gaps at the open (not possible on the entry bar)
            if s * (o - self.stop) <= 0:
                return o, "stop"
            if has_t and s * (o - self.target) > 0:
                return self.target, "target"
        if (l <= self.stop) if s > 0 else (h >= self.stop):
            return self.stop, "stop"
        # On a limit-fill bar we can't know if the high came before the fill, so no target.
        if has_t and not self.limit_fill_bar and ((h > self.target) if s > 0 else (l < self.target)):
            return self.target, "target"
        self.limit_fill_bar = False
        self.bars_held += 1
        if self.bars_held >= self.max_hold:
            return c, "time"
        if exit_signal:
            self.exit_pending = True
        if self.be_at_r and self.risk > 0:
            best = h if s > 0 else l
            if s * (best - self.entry) >= self.be_at_r * self.risk:
                self.stop = max(self.stop, self.entry) if s > 0 else min(self.stop, self.entry)
        return None


@dataclass
class Trade:
    symbol: str
    side: int
    entry_t: int      # ms, open time of the entry bar
    exit_t: int       # ms, time the exit happened (bar open for 'signal', bar close otherwise)
    entry: float      # raw prices; fees/slippage are applied in the accounting below
    exit: float
    stop: float       # initial stop
    target: float
    reason: str
    bars: int
    maker_entry: bool = False  # filled by a resting limit order (maker fee, no slippage)

    @property
    def risk(self) -> float:
        return abs(self.entry - self.stop)

    def pnl_per_unit(self, fees: Fees) -> tuple[float, float]:
        """(net profit per coin after fees and slippage, effective entry price)."""
        e = self.entry * (1 + self.side * (0.0 if self.maker_entry else fees.slippage))
        x = self.exit * (1 - self.side * fees.exit_slip(self.reason))
        cost = e * (fees.maker if self.maker_entry else fees.taker) + x * fees.exit_fee(self.reason)
        return self.side * (x - e) - cost, e

    def net(self, fees: Fees) -> tuple[float, float]:
        """(net R multiple, net return on notional) after fees and slippage."""
        pnl, e = self.pnl_per_unit(fees)
        return pnl / self.risk, pnl / e

    def to_dict(self) -> dict:
        d = asdict(self)
        d["target"] = None if math.isnan(self.target) else self.target
        return d


def simulate(b: Bars, sig: Signals, long_only: bool = False, start: int = 0,
             entry: str = "market", limit_bars: int = 3) -> list[Trade]:
    """Run signals through the position rules. One position at a time per symbol.

    entry="market": fill at the next bar's open (taker fee + slippage).
    entry="limit":  rest a limit order at the signal bar's close for up to
                    `limit_bars` bars; it fills only if price trades through it
                    (maker fee, no slippage). Unfilled orders are cancelled.
    """
    n = len(b)
    o, h, l, c, t = b.o.tolist(), b.h.tolist(), b.l.tolist(), b.c.tolist(), b.t.tolist()
    step = b.minutes * 60_000
    ex_l = sig.exit_long.tolist() if sig.exit_long is not None else None
    ex_s = sig.exit_short.tolist() if sig.exit_short is not None else None
    ep = sig.entry_price.tolist() if sig.entry_price is not None else None
    trades: list[Trade] = []
    free_from = start
    maker = entry == "limit"
    for i in np.flatnonzero(sig.side).tolist():
        if i < free_from or i + 1 >= n:
            continue
        side = int(sig.side[i])
        if long_only and side < 0:
            continue
        stop, target = float(sig.stop[i]), float(sig.target[i])
        if maker:
            poi = ep is not None and ep[i] == ep[i]
            px = ep[i] if poi else c[i]
            wait = (sig.limit_bars or limit_bars) if poi else limit_bars
            e, last = None, min(n, i + 1 + wait) - 1
            for j in range(i + 1, min(n, i + 1 + wait)):
                if l[j] < px if side > 0 else h[j] > px:
                    e = j
                    break
                if poi and not math.isnan(target) and (h[j] > target if side > 0 else l[j] < target):
                    last = j  # the move reached the target without us: cancel
                    break
            if e is None:
                free_from = last  # order expired or cancelled; look for new signals after it
                continue
        else:
            e = i + 1
            px = o[e]
            if side * (px - stop) <= 0 or (not math.isnan(target) and side * (target - px) <= 0):
                continue  # the next open already jumped past the stop or target: skip
        pos = Position(side, px, stop, target, sig.max_hold, sig.be_at_r)
        pos.limit_fill_bar = maker
        ex = ex_l if side > 0 else ex_s
        res = None
        j = e
        while j < n:
            res = pos.update(o[j], h[j], l[j], c[j], ex[j] if ex is not None else False)
            if res:
                break
            j += 1
        if res is None:
            j, res = n - 1, (c[n - 1], "end")
        price, reason = res
        exit_t = t[j] if reason == "signal" else t[j] + step
        trades.append(Trade(b.symbol, side, t[e], exit_t, px, price, stop, target, reason, j - e + 1, maker))
        free_from = j
    return trades


# ── Statistics ────────────────────────────────────────────────────────

def stats(trades: list[Trade], fees: Fees, risk_frac: float = 0.005, max_leverage: float = 5.0,
          days: float | None = None) -> dict:
    """Summary of a list of trades (any symbols) under a fee model.

    Equity assumes fixed-fractional sizing: each trade risks `risk_frac` of equity
    at its stop, capped at `max_leverage` x equity notional. Trades are applied
    in exit-time order.
    """
    if not trades:
        return dict(trades=0, win_rate=0.0, avg_r=0.0, total_r=0.0, profit_factor=0.0, max_dd_r=0.0,
                    ret_pct=0.0, max_dd_pct=0.0, per_day=0.0, avg_bars=0.0, fee_r=0.0)
    trades = sorted(trades, key=lambda tr: tr.exit_t)
    r = np.empty(len(trades))
    eq_ret = np.empty(len(trades))
    gross = np.empty(len(trades))
    for k, tr in enumerate(trades):
        rr, ret = tr.net(fees)
        r[k] = rr
        gross[k] = tr.side * (tr.exit - tr.entry) / tr.risk
        size = min(risk_frac * tr.entry / tr.risk, max_leverage)
        eq_ret[k] = size * ret
    cum = np.cumsum(r)
    dd_r = float(np.max(np.maximum.accumulate(np.r_[0.0, cum]) - np.r_[0.0, cum]))
    eq = np.cumprod(1 + eq_ret)
    peak = np.maximum.accumulate(np.r_[1.0, eq])
    dd_pct = float(np.max(1 - np.r_[1.0, eq] / peak))
    wins, losses = r[r > 0].sum(), -r[r < 0].sum()
    if days is None:
        days = max((trades[-1].exit_t - min(tr.entry_t for tr in trades)) / 86_400_000, 1.0)
    return dict(
        trades=len(trades),
        win_rate=float((r > 0).mean()),
        avg_r=float(r.mean()),
        total_r=float(r.sum()),
        profit_factor=float(wins / losses) if losses > 0 else float("inf"),
        max_dd_r=dd_r,
        ret_pct=float((eq[-1] - 1) * 100),
        max_dd_pct=dd_pct * 100,
        per_day=len(trades) / days,
        avg_bars=float(np.mean([tr.bars for tr in trades])),
        fee_r=float((gross - r).mean()),  # average cost of fees + slippage, in R
    )
