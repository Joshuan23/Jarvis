"""Gold paper bot: setup and the backtest behind it.

Prices come from PAXG (PAX Gold), a token backed 1:1 by gold that tracks XAUUSD:
history from Binance's public archive, live prices from Coinbase. Only gold's
real trading hours are used (Sunday 18:00 to Friday 17:00 New York time, with
a daily 17:00-18:00 break), and costs are modelled like XAUUSD at a low-spread
CFD broker, because that's how you'd trade it for real.

The setup is the high-win-rate version of the Supertrend trend follower on
4-hour candles: same entries as the normal version, but the stop is twice as
far and the target is closer, so most trades win a little and a few lose more.
Rebuild the report with:  python -m jarvis crypto gold-research
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .backtest import FEE_LEVELS, simulate, stats
from .indicators import Bars, gold_market_open, resample
from .strategies import STRATEGIES, build

SETUP = dict(strategy="supertrend", timeframe=240, entry="market",
             params=dict(mult=2.0, trend=True, rr=1.0, stop_mult=2.0, flip_exit=False))
NORMAL = dict(mult=2.0, trend=True, rr=2.0, stop_mult=1.0, flip_exit=False)
NAME = "Supertrend trend follower, high win-rate version"
SUMMARY = ("Trades gold in the direction of the trend: it buys when the Supertrend indicator turns up while "
           "price is above its 200-candle average (mirror for shorts). The stop sits twice as far away as the "
           "normal version and the profit target is closer, so it wins most trades but each win is small.")
BUNDLED = Path(__file__).parent / "gold_research.json"
SPLIT = "2025-01-01"


def market_hours_only(b: Bars) -> Bars:
    k = np.flatnonzero(gold_market_open(b.t))
    return Bars(b.t[k], b.o[k], b.h[k], b.l[k], b.c[k], b.v[k], b.minutes, b.symbol)


def _ms(date: str) -> int:
    return int(datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)


def _year(ms: int) -> int:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).year


def _s(trades, fee, risk=0.005) -> dict:
    s = stats(trades, fee, risk)
    return {k: (round(v, 4) if isinstance(v, float) and math.isfinite(v) else (None if isinstance(v, float) else v))
            for k, v in s.items()}


def build_report(b4: Bars) -> dict:
    """Everything the Gold tab shows, from 4-hour gold-hours candles."""
    fee = FEE_LEVELS["cfd"]
    trades = simulate(b4, build(SETUP["strategy"], **SETUP["params"]).signals(b4), entry=SETUP["entry"])
    split = _ms(SPLIT)
    eq, curve, last_day = 1.0, [], None
    for t in sorted(trades, key=lambda t: t.exit_t):
        eq *= 1 + min(0.005 * t.entry / t.risk, 5.0) * t.net(fee)[1]
        d = t.exit_t // 86_400_000
        if d != last_day:
            curve.append([int(d * 86_400_000), round(eq, 5)])
            last_day = d
        else:
            curve[-1][1] = round(eq, 5)
    r = np.array([t.net(fee)[0] for t in trades])
    avg_win, avg_loss = float(r[r > 0].mean()), float(-r[r <= 0].mean())
    streak = max((len(x) for x in "".join("L" if v <= 0 else "W" for v in r).split("W")), default=0)
    # same entries, different target / stop: what the win rate costs
    tradeoff = []
    for stop_mult, rr in ((1.0, 2.0), (1.0, 1.0), (2.0, 1.0), (4.0, 0.5)):
        p = dict(SETUP["params"], stop_mult=stop_mult, rr=rr)
        tr = simulate(b4, build("supertrend", **p).signals(b4), entry=SETUP["entry"])
        s = stats(tr, fee)
        tradeoff.append(dict(stop_mult=stop_mult, rr=rr, win_rate=round(s["win_rate"], 3),
                             ret_pct=round(s["ret_pct"], 1), max_dd_pct=round(s["max_dd_pct"], 1),
                             trades=s["trades"], chosen=(stop_mult, rr) == (SETUP["params"]["stop_mult"],
                                                                            SETUP["params"]["rr"])))
    years = sorted({_year(t.entry_t) for t in trades})
    price_years = {}
    for y in years:
        c = b4.c[np.array([_year(int(t)) == y for t in b4.t])]
        price_years[y] = round((c[-1] / c[0] - 1) * 100, 1)
    first, last = datetime.fromtimestamp(b4.t[0] / 1000, timezone.utc), datetime.fromtimestamp(b4.t[-1] / 1000, timezone.utc)
    return dict(
        generated=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        name=NAME, summary=SUMMARY, setup=SETUP, strategy_name=STRATEGIES[SETUP["strategy"]].name,
        data=dict(source="PAXG (gold-backed token), Binance 5-minute history, gold market hours only",
                  start=first.date().isoformat(), end=last.date().isoformat(), split=SPLIT),
        fees=vars(fee),
        full=_s(trades, fee), before=_s([t for t in trades if t.entry_t < split], fee),
        after=_s([t for t in trades if t.entry_t >= split], fee),
        years={y: _s([t for t in trades if _year(t.entry_t) == y], fee) for y in years},
        gold_price_years=price_years,
        by_side={side: _s([t for t in trades if t.side == sgn], fee) for side, sgn in (("long", 1), ("short", -1))},
        other_fees={f: _s(trades, FEE_LEVELS[f]) for f in ("active", "retail")},
        risk_levels={str(k): _s(trades, fee, k / 100) for k in (0.5, 1.0, 1.5)},
        avg_win_r=round(avg_win, 3), avg_loss_r=round(avg_loss, 3),
        breakeven_win_rate=round(avg_loss / (avg_win + avg_loss), 3), longest_losing_streak=streak,
        tradeoff=tradeoff, equity_curve=curve,
        exits={k: sum(1 for t in trades if t.reason == k) for k in ("target", "stop", "time", "end")},
    )


def main(first_month: str = "2022-01", out_path: Path | None = None, log=print) -> dict:
    from .data import MARKETS, binance_history
    from .paper import DATA_DIR
    from .research import _months_back
    months = [m for m in _months_back(240, datetime.now(timezone.utc)) if m >= first_month]
    log(f"Downloading gold (PAXG) 5-minute history {months[0]} .. {months[-1]}...")
    b = binance_history(MARKETS["GOLD"][1], months, DATA_DIR / "history5m", interval="5m")
    b.symbol = "GOLD"
    rep = build_report(resample(market_hours_only(b), SETUP["timeframe"]))
    out_path = out_path or BUNDLED
    out_path.write_text(json.dumps(rep, indent=1), encoding="utf-8")
    f = rep["full"]
    log(f"{f['trades']} trades, win rate {f['win_rate']:.0%}, return {f['ret_pct']:+.1f}%, "
        f"worst drop {f['max_dd_pct']:.1f}%. Saved to {out_path}")
    return rep


def load_report() -> dict | None:
    try:
        return json.loads(BUNDLED.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None
