"""Martingale grid basket, modeled on the "747 BOT" XAUUSD H1 settings.

Research comparator only. The 747 BOT preset (an Ilan-style grid EA) does:
  * when flat, open a trade on each new H1 candle in the direction of the last candle
  * add another trade every `PipStep` against the position, each `LotExponent` x bigger
  * close the whole basket when price returns `TakeProfit` beyond the average entry
  * close everything if the floating loss reaches `TotalEquityRisk` % of the balance
There is no per-trade stop loss. Gold distances are converted to percentages of
price: PipStep 200 points = $2.00 = ~0.10 % of gold's price when the preset was
made (Nov 2023, gold ~ $2,000) and TakeProfit 100 points = ~0.05 %.
"""

from __future__ import annotations

from .backtest import Fees
from .indicators import Bars


def simulate_grid(b: Bars, fees: Fees, step_pct: float = 0.10, tp_pct: float = 0.05,
                  lot_exp: float = 1.1, base_notional: float = 1.0, max_trades: int = 10,
                  equity_stop_pct: float = 4.0, decision_hours: int = 1) -> dict:
    """Simulate on 1-minute bars. Returns equity curve stats and basket list.

    base_notional is the first order's size as a multiple of current balance.
    Worst-case intrabar order: adverse extreme first (adds, equity stop), then the
    favorable extreme (take profit).
    """
    o, h, l, c, t = b.o.tolist(), b.h.tolist(), b.l.tolist(), b.c.tolist(), b.t.tolist()
    span = decision_hours * 3_600_000
    step, tp = step_pct / 100, tp_pct / 100
    bal = 1.0
    peak, max_dd = 1.0, 0.0
    baskets = []
    legs: list[tuple[float, float]] = []  # (price, notional)
    side = 0
    hour_open = {}  # decision bucket -> (open, close) of that bucket
    prev_bucket = None
    last_two = []   # closes of the last two finished decision candles
    for i in range(len(c)):
        bucket = t[i] // span
        if bucket != prev_bucket:
            if prev_bucket is not None:
                last_two = (last_two + [c[i - 1]])[-2:]
            prev_bucket = bucket
            new_candle = True
        else:
            new_candle = False
        if not legs and new_candle and len(last_two) == 2:
            side = 1 if last_two[1] > last_two[0] else -1
            px = o[i] * (1 + side * fees.slippage)
            n0 = base_notional * bal
            bal -= n0 * fees.taker
            legs = [(px, n0)]
        if not legs:
            continue
        adverse = l[i] if side > 0 else h[i]
        favorable = h[i] if side > 0 else l[i]
        # grid adds at each level crossed by the adverse extreme
        while len(legs) < max_trades:
            lvl = legs[-1][0] * (1 - side * step)
            if side * (adverse - lvl) > 0:
                break
            notional = legs[-1][1] * lot_exp
            bal -= notional * fees.taker
            legs.append((lvl, notional))
        tot = sum(nl for _, nl in legs)
        avg = sum(px * nl for px, nl in legs) / tot
        float_worst = tot * side * (adverse - avg) / avg
        closed = None
        if float_worst <= -equity_stop_pct / 100 * bal:
            # equity stop: exit everything at the price where the loss hit the limit
            exit_px = avg * (1 - side * equity_stop_pct / 100 * bal / tot)
            exit_px *= (1 - side * fees.slippage)
            closed = ("equity_stop", exit_px, fees.taker)
        else:
            target = avg * (1 + side * tp)
            if side * (favorable - target) > 0:
                closed = ("target", target, fees.maker)
        if closed:
            reason, px, fee = closed
            pnl = tot * side * (px - avg) / avg - tot * (px / avg) * fee
            bal += pnl
            baskets.append(dict(t=t[i], side=side, legs=len(legs), reason=reason, pnl_pct=pnl / (bal - pnl) * 100))
            legs = []
            peak = max(peak, bal)
            max_dd = max(max_dd, 1 - bal / peak)
            if bal <= 0:
                break
    n = len(baskets)
    stops = sum(1 for x in baskets if x["reason"] == "equity_stop")
    days = max((t[-1] - t[0]) / 86_400_000, 1)
    return dict(baskets=n, equity_stops=stops, win_rate=(n - stops) / n if n else 0.0,
                ret_pct=(bal - 1) * 100, max_dd_pct=max_dd * 100, per_day=n / days,
                avg_legs=sum(x["legs"] for x in baskets) / n if n else 0.0, basket_list=baskets)
