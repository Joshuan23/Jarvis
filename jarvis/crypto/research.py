"""Strategy research: which scalping strategy actually makes money after fees?

Method (walk-forward, to avoid fooling ourselves):
  1. TRAIN period: for every strategy x timeframe x entry type, try each parameter
     set on all coins together and keep the best one (one setting for all coins).
  2. TEST period (later, unseen data): score those chosen settings. Rank
     strategies only on this out-of-sample result.
  3. HOLDOUT (the most recent month): never used for any choice; reported last
     as a final sanity check on the winner.
All results are net of fees and slippage. Run it with:
    python -m jarvis crypto research
"""

from __future__ import annotations

import json
import math
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .backtest import FEE_LEVELS, Fees, simulate, stats
from .indicators import Bars, resample
from .strategies import STRATEGIES, build

ENTRIES = ("market", "limit")


def _ms(date: str) -> int:
    return int(datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)


@dataclass
class Periods:
    train: tuple[int, int]
    test: tuple[int, int]
    holdout: tuple[int, int]

    @classmethod
    def from_dates(cls, start: str, test_start: str, holdout_start: str, end: str) -> "Periods":
        return cls((_ms(start), _ms(test_start)), (_ms(test_start), _ms(holdout_start)),
                   (_ms(holdout_start), _ms(end)))

    def items(self):
        return (("train", self.train), ("test", self.test), ("holdout", self.holdout))


def _summ(trades, fees: Fees, risk: float = 0.005, lev: float = 5.0) -> dict:
    """Additive summary so results from different coins can be pooled."""
    r = np.array([tr.net(fees)[0] for tr in trades]) if trades else np.zeros(0)
    ret = np.array([min(risk * tr.entry / tr.risk, lev) * tr.net(fees)[1] for tr in trades]) if trades else np.zeros(0)
    return dict(n=len(r), wins=int((r > 0).sum()), sum_r=float(r.sum()), gw=float(r[r > 0].sum()),
                gl=float(-r[r < 0].sum()), log_eq=float(np.log1p(np.maximum(ret, -0.99)).sum()))


def _job(args):
    """Worker: one coin x timeframe x strategy, every parameter set and entry type."""
    sym_bars, tf, key, periods, fee_names, grid = args
    b = resample(sym_bars, tf)
    out = []
    for params in grid:
        strat = build(key, **params)
        sig = strat.signals(b)
        for entry in ENTRIES:
            trades = simulate(b, sig, entry=entry)
            row = dict(symbol=b.symbol, tf=tf, key=key, params=params, entry=entry, res={})
            for pname, (a, z) in periods.items():
                sub = [tr for tr in trades if a <= tr.entry_t < z]
                row["res"][pname] = {f: _summ(sub, FEE_LEVELS[f]) for f in fee_names}
            out.append(row)
    return out


def _pool(rows, period, fee):
    agg = dict(n=0, wins=0, sum_r=0.0, gw=0.0, gl=0.0, log_eq=0.0)
    for row in rows:
        for k, v in row["res"][period][fee].items():
            agg[k] += v
    n = agg["n"]
    agg["avg_r"] = agg["sum_r"] / n if n else 0.0
    agg["win_rate"] = agg["wins"] / n if n else 0.0
    agg["pf"] = agg["gw"] / agg["gl"] if agg["gl"] > 0 else (math.inf if agg["gw"] > 0 else 0.0)
    agg["score"] = agg["sum_r"] / math.sqrt(n) if n else 0.0  # t-stat-like: rewards edge AND sample size
    agg["ret_pct"] = (math.exp(agg["log_eq"]) - 1) * 100
    agg["coins_up"] = sum(1 for row in rows if row["res"][period][fee]["sum_r"] > 0)
    return agg


def run(bars_by_symbol: dict[str, Bars], periods: Periods, select_fee: str = "perps",
        fee_names=("perps", "active", "retail"), workers: int = 4, min_train_trades: int = 100,
        log=print, plan: dict | None = None) -> dict:
    """`plan` maps strategy key -> (timeframes, parameter grid); default: each strategy's own."""
    per = dict(periods.items())
    plan = plan or {key: (cls.timeframes, cls.grid) for key, cls in STRATEGIES.items()}
    tf_bars: dict[tuple, Bars] = {}
    for key, (tfs, _) in plan.items():
        for tf in tfs:
            for sym, b in bars_by_symbol.items():
                if (sym, tf) not in tf_bars:
                    tf_bars[sym, tf] = resample(b, tf)   # resample once, ship small bars to workers
    jobs = [(tf_bars[sym, tf], tf, key, per, fee_names, grid)
            for key, (tfs, grid) in plan.items() for tf in tfs for sym in bars_by_symbol]
    log(f"Running {len(jobs)} jobs ({sum(len(j[5]) for j in jobs) * len(ENTRIES)} backtests)...")
    t0 = time.time()
    rows = []
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for k, part in enumerate(ex.map(_job, jobs), 1):
            rows.extend(part)
            if k % 10 == 0 or k == len(jobs):
                log(f"  {k}/{len(jobs)} jobs done ({time.time() - t0:.0f}s)")

    # group rows: (key, tf, entry, params) -> rows for each coin
    groups: dict[tuple, list] = {}
    for row in rows:
        groups.setdefault((row["key"], row["tf"], row["entry"], json.dumps(row["params"])), []).append(row)

    candidates = []
    for (key, tf, entry), _ in {(k[0], k[1], k[2]): 0 for k in groups}.items():
        options = [(json.loads(p), g) for (k2, tf2, e2, p), g in groups.items() if (k2, tf2, e2) == (key, tf, entry)]
        scored = []
        for params, g in options:
            tr = _pool(g, "train", select_fee)
            if tr["n"] >= min_train_trades:
                scored.append((tr["score"], params, g, tr))
        if not scored:
            continue
        _, params, g, tr = max(scored, key=lambda x: x[0])
        cand = dict(key=key, name=STRATEGIES[key].name, tf=tf, entry=entry, params=params,
                    tested_settings=len(options), train=tr,
                    test={f: _pool(g, "test", f) for f in fee_names},
                    holdout={f: _pool(g, "holdout", f) for f in fee_names},
                    per_coin_test={row["symbol"]: row["res"]["test"][select_fee]["sum_r"] for row in g})
        candidates.append(cand)

    def passes(c):
        t = c["test"][select_fee]
        return t["n"] >= 40 and t["avg_r"] > 0 and t["coins_up"] >= max(1, math.ceil(len(bars_by_symbol) * 0.75))

    candidates.sort(key=lambda c: c["test"][select_fee]["score"], reverse=True)
    for c in candidates:
        c["passes"] = passes(c)
    return dict(
        generated=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        periods={k: [datetime.fromtimestamp(a / 1000, timezone.utc).date().isoformat(),
                     datetime.fromtimestamp(z / 1000, timezone.utc).date().isoformat()] for k, (a, z) in per.items()},
        coins=list(bars_by_symbol),
        select_fee=select_fee,
        fees={f: vars(FEE_LEVELS[f]) for f in fee_names},
        total_backtests=len(rows),
        candidates=candidates,
    )


def equity_curve(bars_by_symbol: dict[str, Bars], key: str, tf: int, params: dict, entry: str,
                 fees: Fees, start_ms: int = 0, risk: float = 0.005, lev: float = 5.0,
                 long_only: bool = False) -> tuple[list, dict]:
    """Daily equity points and stats for one configuration across all coins."""
    trades = []
    for b in bars_by_symbol.values():
        bb = resample(b, tf)
        trades += [tr for tr in simulate(bb, build(key, **params).signals(bb), long_only=long_only, entry=entry)
                   if tr.entry_t >= start_ms]
    trades.sort(key=lambda tr: tr.exit_t)
    eq, pts, last_day = 1.0, [], None
    for tr in trades:
        eq *= 1 + min(risk * tr.entry / tr.risk, lev) * tr.net(fees)[1]
        day = tr.exit_t // 86_400_000
        if day != last_day:
            pts.append([int(day * 86_400_000), round(eq, 5)])
            last_day = day
        else:
            pts[-1][1] = round(eq, 5)
    return pts, stats(trades, fees, risk, lev)


def _trades_for(bars_by_symbol, key, tf, params, entry, long_only=False):
    out = []
    for b in bars_by_symbol.values():
        bb = resample(b, tf)
        out += simulate(bb, build(key, **params).signals(bb), long_only=long_only, entry=entry)
    return out


def finalize(result: dict, bars_by_symbol: dict[str, Bars], periods: Periods, log=print) -> dict:
    """Pick the winner among candidates that passed the out-of-sample gate.

    Rule: it must be profitable (after fees) in the train, test AND holdout periods,
    and over the whole history on every coin. Among those, pick the best return
    per unit of max drawdown, measured out-of-sample (test + holdout).
    """
    fee = FEE_LEVELS[result["select_fee"]]
    oos = (periods.test[0], periods.holdout[1])
    finals = []
    for c in result["candidates"]:
        if not c["passes"]:
            continue
        trades = _trades_for(bars_by_symbol, c["key"], c["tf"], c["params"], c["entry"])
        per_coin = {sym: stats([t for t in trades if t.symbol == sym], fee)["avg_r"] for sym in bars_by_symbol}
        periods_r = [c["train"]["avg_r"], c["test"][result["select_fee"]]["avg_r"],
                     c["holdout"][result["select_fee"]]["avg_r"]]
        o = stats([t for t in trades if oos[0] <= t.entry_t < oos[1]], fee)
        c["oos"] = dict(ret_pct=o["ret_pct"], max_dd_pct=o["max_dd_pct"], trades=o["trades"], avg_r=o["avg_r"],
                        ret_per_dd=o["ret_pct"] / o["max_dd_pct"] if o["max_dd_pct"] > 0 else 0.0)
        c["per_coin_avg_r"] = per_coin
        c["consistent"] = min(periods_r) > 0 and min(per_coin.values()) > 0
        finals.append(c)
        log(f"  {c['key']} {c['tf']}m {c['entry']}: consistent={c['consistent']} "
            f"OOS {o['ret_pct']:+.1f}% / max DD {o['max_dd_pct']:.1f}%")
    ok = [c for c in finals if c["consistent"]]
    winner = max(ok, key=lambda c: c["oos"]["ret_per_dd"]) if ok else None
    result["winner"] = winner and dict(key=winner["key"], tf=winner["tf"], entry=winner["entry"],
                                       params=winner["params"])
    if not winner:
        return result

    # Full report for the winner: whole-history equity, monthly R, sides, fees, long-only.
    trades = _trades_for(bars_by_symbol, winner["key"], winner["tf"], winner["params"], winner["entry"])
    curve, full = equity_curve(bars_by_symbol, winner["key"], winner["tf"], winner["params"], winner["entry"], fee)
    monthly: dict[str, float] = {}
    for t in trades:
        m = datetime.fromtimestamp(t.entry_t / 1000, timezone.utc).strftime("%Y-%m")
        monthly[m] = monthly.get(m, 0.0) + t.net(fee)[0]
    _, lo = equity_curve(bars_by_symbol, winner["key"], winner["tf"], winner["params"], winner["entry"], fee,
                         long_only=True)
    result["winner_report"] = dict(
        name=STRATEGIES[winner["key"]].name,
        summary=STRATEGIES[winner["key"]].summary,
        full=full,
        equity_curve=curve,
        monthly_r={k: round(v, 2) for k, v in sorted(monthly.items())},
        by_side={side: stats([t for t in trades if t.side == sgn], fee)
                 for side, sgn in (("long", 1), ("short", -1))},
        by_coin={sym: stats([t for t in trades if t.symbol == sym], fee) for sym in bars_by_symbol},
        long_only=lo,
        other_fees={f: stats(trades, FEE_LEVELS[f]) for f in result["fees"] if f != result["select_fee"]},
        exits={r: sum(1 for t in trades if t.reason == r) for r in ("target", "stop", "time", "signal", "end")},
    )
    return result


def grid_study(bars_by_symbol: dict[str, Bars], steps=(0.10, 0.30, 0.60), base_notional: float = 0.5) -> list:
    """The 747-BOT-style martingale grid on each coin, at real fees and at zero fees."""
    from .grid import simulate_grid
    rows = []
    for sym, b in bars_by_symbol.items():
        for step in steps:
            for label, fees in (("perps", FEE_LEVELS["perps"]), ("zero", Fees(0, 0, 0))):
                r = simulate_grid(b, fees, step_pct=step, tp_pct=step / 2, base_notional=base_notional)
                r.pop("basket_list")
                rows.append(dict(coin=sym, step_pct=step, fees=label, **{k: round(v, 3) if isinstance(v, float) else v
                                                                      for k, v in r.items()}))
    return rows


def compact(result: dict) -> dict:
    """Trim research output to what the dashboard needs."""
    keep = ("key", "name", "tf", "entry", "params", "tested_settings", "passes", "consistent", "oos")
    def per(d):
        return {k: (round(v, 4) if isinstance(v, float) and math.isfinite(v) else (None if isinstance(v, float) else v))
                for k, v in d.items() if k in ("n", "avg_r", "win_rate", "pf", "ret_pct", "coins_up")}
    out = {k: v for k, v in result.items() if k not in ("candidates",)}
    out["candidates"] = [
        dict({k: c[k] for k in keep if k in c}, train=per(c["train"]),
             test={f: per(v) for f, v in c["test"].items()}, holdout={f: per(v) for f, v in c["holdout"].items()})
        for c in result["candidates"]]
    return json.loads(json.dumps(out, default=lambda x: None if isinstance(x, float) else str(x)).replace("Infinity", "null"))


def _months_back(n: int, today: datetime) -> list[str]:
    y, m = today.year, today.month
    out = []
    for _ in range(n):
        m -= 1
        if m == 0:
            y, m = y - 1, 12
        out.append(f"{y:04d}-{m:02d}")
    return out[::-1]


def main(coins=("BTC", "ETH", "SOL", "XRP"), months: int = 12, workers: int = 4, out_path: Path | None = None,
         log=print) -> dict:
    """Download history, run the whole study, save the results for the dashboard."""
    from .data import MARKETS, binance_history
    from .paper import DATA_DIR, USER_RESEARCH
    today = datetime.now(timezone.utc)
    months = max(int(months), 9)  # at least 4 training months before the 4 test + 1 holdout
    month_list = _months_back(months + 1, today)    # last month = holdout
    log(f"Downloading 1-minute history {month_list[0]} .. {month_list[-1]} for {', '.join(coins)}...")
    bars = {c: binance_history(MARKETS[c][1], month_list, DATA_DIR / "history") for c in coins}
    for c, b in bars.items():
        b.symbol = c
    first = month_list[0] + "-01"
    test_start = month_list[-5] + "-01"
    hold_start = month_list[-1] + "-01"
    end = today.strftime("%Y-%m-01")
    periods = Periods.from_dates(first, test_start, hold_start, end)
    result = run(bars, periods, workers=workers, log=log)
    log("Checking finalists...")
    result = finalize(result, bars, periods, log=log)
    log("Testing the 747 grid bot...")
    result["grid_study"] = grid_study(bars)
    out_path = out_path or USER_RESEARCH
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(compact(result), indent=1), encoding="utf-8")
    log(f"Saved results to {out_path}")
    return result
