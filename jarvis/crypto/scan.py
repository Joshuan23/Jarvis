"""Deep strategy scan: more history, bigger candles, more coins, more settings.

The first study (research.py) used one year of 1-minute data, and that year was
one long bear market. This scan uses 5-minute candles from January 2022 to the
last full month: the 2022 crash, the 2023 recovery, the 2024-25 bull run and the
2026 decline, on all seven coins. It adds 30-minute, 1-hour and 4-hour versions
of every strategy, a classic trend follower, and new settings for the FlowEdge
ICT logic (closer targets for a higher win rate, a breakeven stop).

Same walk-forward rules as research.py: settings are picked on TRAIN, ranked on
TEST, and confirmed on HOLDOUT (the last 5 months, never used for any choice).
Run it with:  python -m jarvis crypto scan
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from itertools import combinations
from pathlib import Path

import numpy as np

from .backtest import FEE_LEVELS, stats
from .indicators import Bars
from .research import Periods, _months_back, _trades_for, compact, finalize, run
from .strategies import STRATEGIES, _grid

BIG = (15, 30, 60, 240)
ICT_GRID = _grid(pivot=[3, 5], min_confl=[2, 3, 4], kill_only=[True, False],
                 min_rr=[1.0, 1.5, 2.0, 3.0], be_at_r=[0.0, 1.0])
CURRENT_BOT = dict(key="ict_sweep", tf=15, entry="limit",
                   params={"pivot": 5, "min_confl": 4, "kill_only": False, "min_rr": 2.0})


def plan() -> dict:
    p = {key: (BIG, cls.grid) for key, cls in STRATEGIES.items()}
    p["vwap_revert"] = ((15, 30, 60), STRATEGIES["vwap_revert"].grid)  # VWAP resets daily: no 4h
    p["ny_orb"] = ((5,), STRATEGIES["ny_orb"].grid)                    # an intraday opening-range idea
    p["ict_sweep"] = ((5, 15, 30, 60, 240), ICT_GRID)
    p["trend_breakout"] = ((60, 240), STRATEGIES["trend_breakout"].grid)
    return p


def _year(ms: int) -> int:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).year


def _row(trades, fee, a=0, z=2**62, risk=0.005):
    sub = [t for t in trades if a <= t.entry_t < z]
    s = stats(sub, fee, risk)
    return dict(trades=s["trades"], win_rate=round(s["win_rate"], 3), avg_r=round(s["avg_r"], 3),
                ret_pct=round(s["ret_pct"], 1), max_dd_pct=round(s["max_dd_pct"], 1),
                pf=round(s["profit_factor"], 2) if math.isfinite(s["profit_factor"]) else None,
                per_day=round(s["per_day"], 2))


def report(bars: dict[str, Bars], periods: Periods, cfg: dict, fee_name: str = "perps") -> dict:
    """Out-of-sample, holdout, per-year, per-coin, long-only and other-fee results for one setup."""
    fee = FEE_LEVELS[fee_name]
    trades = _trades_for(bars, cfg["key"], cfg["tf"], cfg["params"], cfg["entry"])
    oos = (periods.test[0], periods.holdout[1])
    years = sorted({_year(t.entry_t) for t in trades})
    longs = [t for t in trades if t.side > 0]
    return dict(
        key=cfg["key"], name=STRATEGIES[cfg["key"]].name, tf=cfg["tf"], entry=cfg["entry"], params=cfg["params"],
        oos=_row(trades, fee, *oos), holdout=_row(trades, fee, *periods.holdout),
        train=_row(trades, fee, *periods.train),
        years={y: _row([t for t in trades if _year(t.entry_t) == y], fee) for y in years},
        coins={c: _row([t for t in trades if t.symbol == c], fee, *oos) for c in bars},
        long_only_oos=_row(longs, fee, *oos),
        oos_other_fees={f: _row(trades, FEE_LEVELS[f], *oos) for f in FEE_LEVELS if f != fee_name},
    )


def combo(bars, periods, cfgs, fee_name="perps") -> dict:
    """Run several setups side by side, splitting the 0.5% risk per trade evenly between them."""
    fee = FEE_LEVELS[fee_name]
    trades = [t for c in cfgs for t in _trades_for(bars, c["key"], c["tf"], c["params"], c["entry"])]
    risk = 0.005 / len(cfgs)
    oos = (periods.test[0], periods.holdout[1])
    return dict(parts=[f'{c["key"]} {c["tf"]}m {c["entry"]}' for c in cfgs],
                oos=_row(trades, fee, *oos, risk=risk), holdout=_row(trades, fee, *periods.holdout, risk=risk),
                years={y: _row([t for t in trades if _year(t.entry_t) == y], fee, risk=risk)
                       for y in sorted({_year(t.entry_t) for t in trades})})


def buy_and_hold(bars: dict[str, Bars]) -> dict:
    out = {}
    for c, b in bars.items():
        yrs = np.array([_year(int(t)) for t in b.t[::288]])  # one sample a day is enough to split years
        row = {}
        for y in sorted(set(yrs.tolist())):
            idx = np.flatnonzero(yrs == y) * 288
            seg = b.c[idx[0]: min(idx[-1] + 288, len(b))]
            peak = np.maximum.accumulate(seg)
            row[y] = dict(ret_pct=round((seg[-1] / seg[0] - 1) * 100, 1),
                          max_dd_pct=round(float((1 - seg / peak).max()) * 100, 1))
        out[c] = row
    return out


def funding_carry(funding: dict[str, np.ndarray]) -> dict:
    """Hold the coin and short the same amount of perpetual future: you collect (or pay) funding.

    Returns the yearly funding yield on the position size, before fees, and how often
    a funding payment was positive (a "win").
    """
    out = {}
    for c, f in funding.items():
        if not len(f):
            continue
        yrs = np.array([_year(int(t)) for t in f[:, 0]])
        out[c] = {y: dict(yield_pct=round(float(f[yrs == y, 1].sum()) * 100, 1),
                          positive_share=round(float((f[yrs == y, 1] > 0).mean()), 3))
                  for y in sorted(set(yrs.tolist()))}
    return out


def main(coins=("BTC", "ETH", "SOL", "XRP", "DOGE", "AVAX", "LINK"), first_month: str = "2022-01",
         workers: int = 4, out_path: Path | None = None, log=print) -> dict:
    from .data import MARKETS, binance_funding, binance_history
    from .paper import DATA_DIR
    today = datetime.now(timezone.utc)
    months = [m for m in _months_back(240, today) if m >= first_month]
    cache = DATA_DIR / "history5m"
    log(f"Downloading 5-minute history {months[0]} .. {months[-1]} for {', '.join(coins)} (cached after the first run)...")
    bars, funding = {}, {}
    for c in coins:
        b = binance_history(MARKETS[c][1], months, cache, interval="5m")
        b.symbol = c
        bars[c] = b
        funding[c] = binance_funding(MARKETS[c][1], months, cache)
    test_start, hold_start = months[-23] + "-01", months[-5] + "-01"
    periods = Periods.from_dates(months[0] + "-01", test_start, hold_start, today.strftime("%Y-%m-01"))
    log(f"Train {months[0]}..{months[-24]}, test {months[-23]}..{months[-6]}, holdout {months[-5]}..{months[-1]}")
    result = run(bars, periods, workers=workers, log=log, plan=plan())
    log("Checking finalists...")
    result = finalize(result, bars, periods, log=log)

    finalists = sorted([c for c in result["candidates"] if c.get("consistent")],
                       key=lambda c: c["oos"]["ret_per_dd"], reverse=True)
    log(f"{len(finalists)} setups passed every check. Building reports...")
    result["reports"] = [report(bars, periods, dict(key=c["key"], tf=c["tf"], entry=c["entry"], params=c["params"]))
                         for c in finalists]
    result["current_bot"] = report(bars, periods, CURRENT_BOT)
    # pairs from the best few different strategies or timeframes
    top = []
    for c in finalists:
        if all((c["key"], c["tf"]) != (t["key"], t["tf"]) for t in top):
            top.append(c)
        if len(top) == 5:
            break
    cfg = lambda c: dict(key=c["key"], tf=c["tf"], entry=c["entry"], params=c["params"])  # noqa: E731
    result["combos"] = [combo(bars, periods, [cfg(a), cfg(b)]) for a, b in combinations(top, 2)]
    result["buy_and_hold"] = buy_and_hold(bars)
    result["funding_carry"] = funding_carry(funding)

    out_path = out_path or DATA_DIR / "scan.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out = compact(result)
    for k in ("reports", "current_bot", "combos", "buy_and_hold", "funding_carry"):
        out[k] = result[k]
    out_path.write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    log(f"Saved results to {out_path}")
    return result
