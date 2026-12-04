#!/usr/bin/env python3
"""
Walk-forward helper for XauBreakoutScalper (MetaTrader 5 Strategy Tester).

Commands
  plan       Split history chronologically, write tester .ini files, optimisation
             .set ranges and .bat runners for: rolling walk-forward folds on the first
             (1 - holdout) of history, a final optimisation on the last in-sample
             window, and ONE run on the held-out final slice.
  pick       Read an MT5 optimisation report (.xml), pick parameters (neighbourhood-
             averaged score, minimum trades) and write a frozen .set for the next run.
  summarize  Combine the EA's CSV reports (one or more run tags, chained in time) and
             print: dates, trades, net return, max equity drawdown, worst day, average
             net profit per trade, break-even extra slippage per side, and the
             approximate result with doubled spreads.
  compare    Side-by-side summary of two groups of run tags (e.g. spread x1 vs x2).

Only the Python standard library is used.
"""
from __future__ import annotations

import argparse
import csv
import glob
import json
import math
import os
import sys
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta

EXPERT_DEFAULT = "XauBreakoutScalper"

# Small, deliberately coarse grid: 4 x 4 x 3 x 3 = 144 combinations.
OPT_RANGES = {
    "InpBreakoutBars":    (10, 5, 5, 20),       # value, start, step, stop
    "InpAtrStopMult":     (1.0, 0.75, 0.25, 1.5),
    "InpRewardRisk":      (1.5, 1.0, 0.5, 2.0),
    "InpTimeExitMinutes": (10, 5, 5, 15),
}


# --------------------------------------------------------------------------- set files
def read_set(path: str) -> "dict[str, str]":
    data = open(path, "rb").read()
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        text = data.decode("utf-16")
    else:
        text = data.decode("utf-8-sig", errors="replace")
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(";") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.split("||", 1)[0].strip()
    return out


def write_set(path: str, values: "dict[str, str]", ranges: "dict | None" = None, header: str = "") -> None:
    lines = []
    if header:
        lines += [f"; {h}" for h in header.splitlines()]
    for k, v in values.items():
        if ranges and k in ranges:
            _, start, step, stop = ranges[k]
            lines.append(f"{k}={v}||{start}||{step}||{stop}||Y")
        else:
            lines.append(f"{k}={v}")
    with open(path, "w", encoding="ascii", newline="\r\n") as f:
        f.write("\n".join(lines) + "\n")


# --------------------------------------------------------------------------- plan
def parse_date(s: str) -> date:
    return datetime.strptime(s, "%Y-%m-%d").date()


def mt5_date(d: date) -> str:
    return d.strftime("%Y.%m.%d")


def ini_text(a, name: str, start: date, end: date, optimize: bool, setfile: str) -> str:
    return "\n".join([
        "[Tester]",
        f"Expert={a.expert}",
        f"ExpertParameters={setfile}",
        f"Symbol={a.symbol}",
        "Period=M1",
        "Model=4",                                   # every tick based on real ticks
        f"ExecutionMode={a.delay_ms}",               # fixed delay in ms (-1 = random delay)
        f"Optimization={2 if a.genetic else 1}" if optimize else "Optimization=0",
        "OptimizationCriterion=6" if optimize else "",   # custom max (OnTester)
        f"FromDate={mt5_date(start)}",
        f"ToDate={mt5_date(end)}",
        "ForwardMode=0",
        f"Deposit={a.deposit}",
        f"Currency={a.currency}",
        f"Leverage={a.leverage}",
        f"Report=wf\\{name}",
        "ReplaceReport=1",
        "UseLocal=1",
        "UseRemote=0",
        "UseCloud=0",
        "Visual=0",
        "ShutdownTerminal=1",
        "",
    ]).replace("\n\n", "\n")


def cmd_plan(a) -> None:
    start, end = parse_date(a.start), parse_date(a.end)
    span = (end - start).days
    hold_start = start + timedelta(days=round(span * (1.0 - a.holdout)))
    dev_days = (hold_start - start).days
    nb = a.blocks
    edges = [start + timedelta(days=round(dev_days * i / nb)) for i in range(nb)] + [hold_start]

    os.makedirs(a.out, exist_ok=True)
    base = read_set(a.base_set)
    base["InpWriteCsv"] = "true"

    folds = []
    for k in range(a.is_blocks, nb):
        folds.append({"name": f"fold{k - a.is_blocks + 1}",
                      "is_from": edges[k - a.is_blocks], "is_to": edges[k],
                      "oos_from": edges[k], "oos_to": edges[k + 1]})
    final = {"name": "final", "is_from": edges[nb - a.is_blocks], "is_to": hold_start,
             "oos_from": hold_start, "oos_to": end}

    opt_vals = dict(base)
    for k, (v, *_r) in OPT_RANGES.items():
        opt_vals.setdefault(k, str(v))
    opt_vals["InpRunTag"] = "opt"
    write_set(os.path.join(a.out, "opt_ranges.set"), opt_vals, OPT_RANGES,
              "Optimisation ranges (copy to MQL5\\Profiles\\Tester)")

    phase1, phase2, phase3 = [], [], []
    rows = []
    for f in folds + [final]:
        n = f["name"]
        oos_name = "holdout" if n == "final" else f"{n}_oos"
        with open(os.path.join(a.out, f"{n}_opt.ini"), "w", newline="\r\n") as fh:
            fh.write(ini_text(a, f"{n}_opt", f["is_from"], f["is_to"], True, "opt_ranges.set"))
        with open(os.path.join(a.out, f"{oos_name}.ini"), "w", newline="\r\n") as fh:
            fh.write(ini_text(a, oos_name, f["oos_from"], f["oos_to"], False, f"{oos_name}.set"))
        line_opt = f'"%MT5%\\terminal64.exe" /config:"%~dp0{n}_opt.ini"'
        line_run = f'"%MT5%\\terminal64.exe" /config:"%~dp0{oos_name}.ini"'
        if n == "final":
            phase1.append(line_opt)   # final optimisation can run with the others (uses only pre-holdout data)
            phase3.append(line_run)
        else:
            phase1.append(line_opt)
            phase2.append(line_run)
        rows.append([n, f["is_from"], f["is_to"], oos_name, f["oos_from"], f["oos_to"]])

    hdr = ["@echo off", "rem Set MT5 to your terminal folder, e.g. C:\\Program Files\\MetaTrader 5",
           'if "%MT5%"=="" set MT5=C:\\Program Files\\MetaTrader 5']
    for fn, body in (("phase1_optimize.bat", phase1), ("phase2_walkforward_oos.bat", phase2),
                     ("phase3_holdout_ONCE.bat", phase3)):
        with open(os.path.join(a.out, fn), "w", newline="\r\n") as fh:
            fh.write("\n".join(hdr + body) + "\n")

    with open(os.path.join(a.out, "plan.csv"), "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["window", "is_from", "is_to", "test_run", "test_from", "test_to"])
        w.writerows(rows)

    print(f"History {start} .. {end} ({span} days). Hold-out (final {a.holdout:.0%}): {hold_start} .. {end}")
    print(f"{'window':8} {'in-sample':25} {'test run':12} {'test period':25}")
    for r in rows:
        print(f"{r[0]:8} {str(r[1]) + ' .. ' + str(r[2]):25} {r[3]:12} {str(r[4]) + ' .. ' + str(r[5]):25}")
    print(f"\nFiles written to {a.out}. Next: README section 'Walk-forward'.")


# --------------------------------------------------------------------------- pick
SS_NS = "{urn:schemas-microsoft-com:office:spreadsheet}"


def read_opt_xml(path: str) -> "tuple[list[str], list[list[str]]]":
    root = ET.parse(path).getroot()
    rows = []
    for row in root.iter(f"{SS_NS}Row"):
        cells = []
        for cell in row.findall(f"{SS_NS}Cell"):
            idx = cell.get(f"{SS_NS}Index")
            if idx is not None:
                while len(cells) < int(idx) - 1:
                    cells.append("")
            d = cell.find(f"{SS_NS}Data")
            cells.append(d.text if d is not None and d.text is not None else "")
        rows.append(cells)
    hi = next(i for i, r in enumerate(rows) if "Pass" in r and ("Result" in r or "Custom" in r))
    return rows[hi], [r for r in rows[hi + 1:] if any(c.strip() for c in r)]


def to_float(s: str) -> float:
    try:
        return float(str(s).replace(" ", "").replace(",", ""))
    except ValueError:
        return float("nan")


def cmd_pick(a) -> None:
    header, rows = read_opt_xml(a.report)
    col = {name: i for i, name in enumerate(header)}
    score_col = "Custom" if "Custom" in col else "Result"
    params = [p for p in OPT_RANGES if p in col]
    if not params:
        sys.exit(f"None of {list(OPT_RANGES)} found in report columns: {header}")

    passes = []
    for r in rows:
        r = r + [""] * (len(header) - len(r))
        trades = to_float(r[col["Trades"]]) if "Trades" in col else float("nan")
        passes.append({"score": to_float(r[col[score_col]]), "trades": trades,
                       "p": {p: to_float(r[col[p]]) for p in params}, "raw": r})
    passes = [p for p in passes if not math.isnan(p["score"])]
    grids = {p: sorted({x["p"][p] for x in passes}) for p in params}

    def neighbours(x):
        out = []
        for y in passes:
            if all(abs(grids[p].index(y["p"][p]) - grids[p].index(x["p"][p])) <= 1 for p in params):
                out.append(y)
        return out

    eligible = [x for x in passes if not (x["trades"] < a.min_trades)]
    if not eligible:
        sys.exit(f"No pass has >= {a.min_trades} trades. Do not proceed with this window.")
    for x in eligible:
        nb = neighbours(x)
        x["robust"] = sum(y["score"] for y in nb) / len(nb) if a.neighbourhood else x["score"]
    eligible.sort(key=lambda x: x["robust"], reverse=True)

    print(f"{'robust':>9} {'score':>9} {'trades':>7}  " + "  ".join(params))
    for x in eligible[:10]:
        print(f"{x['robust']:9.3f} {x['score']:9.3f} {x['trades']:7.0f}  " +
              "  ".join(f"{x['p'][p]:g}" for p in params))
    best = eligible[0]

    vals = read_set(a.base)
    for p in params:
        v = best["p"][p]
        vals[p] = str(int(v)) if float(v).is_integer() and p in ("InpBreakoutBars", "InpTimeExitMinutes") else f"{v:g}"
    vals["InpRunTag"] = a.tag
    vals["InpWriteCsv"] = "true"
    write_set(a.out, vals, None, f"Frozen from {os.path.basename(a.report)} ({score_col}, neighbourhood={a.neighbourhood})")
    print(f"\nSelected: {best['p']}  -> {a.out}")


# --------------------------------------------------------------------------- summarize
def find_one(files_dir: str, tag: str, kind: str) -> str:
    hits = sorted(glob.glob(os.path.join(files_dir, f"{tag}_*_{kind}.csv")))
    if not hits:
        sys.exit(f"No {kind} CSV for tag '{tag}' in {files_dir}")
    if len(hits) > 1:
        print(f"warning: several {kind} files for tag '{tag}', using newest by name: {hits[-1]}", file=sys.stderr)
    return hits[-1]


def load_csv(path: str) -> "list[dict]":
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as fh:
        return list(csv.DictReader(fh))


def summarize(files_dir: str, tags: "list[str]") -> dict:
    trades, chain, worst_day, worst_day_date, worst_intraday = [], 1.0, 0.0, "", 0.0
    peak, max_dd_chained, max_dd_runs, first, last = 1.0, 0.0, 0.0, None, None
    for tag in tags:
        summ = {r["key"]: r["value"] for r in load_csv(find_one(files_dir, tag, "summary"))}
        daily = load_csv(find_one(files_dir, tag, "daily"))
        trades += load_csv(find_one(files_dir, tag, "trades"))
        init = float(summ["initial_equity"])
        scale = chain / init
        first = first or summ["first_tick"]
        last = summ["last_tick"]
        max_dd_runs = max(max_dd_runs, float(summ["max_equity_dd_pct"]))
        for d in daily:
            s, mn, e = float(d["start_equity"]), float(d["min_equity"]), float(d["end_equity"])
            peak = max(peak, s * scale)
            max_dd_chained = max(max_dd_chained, (peak - mn * scale) / peak * 100.0)
            peak = max(peak, e * scale)
            if s > 0 and (e - s) / s * 100 < worst_day:
                worst_day, worst_day_date = (e - s) / s * 100, d["date"]
            if s > 0:
                worst_intraday = min(worst_intraday, (mn - s) / s * 100)
        chain *= float(summ["final_equity_incl_modeled_comm"]) / init

    net = [float(t["net"]) for t in trades]
    vol = [float(t["volume"]) for t in trades]
    vpu = [float(t["value_per_price_unit_per_lot"]) for t in trades]
    sin = [float(t["spread_in"]) for t in trades]
    sout = [float(t["spread_out"]) for t in trades]
    eq0 = [float(t.get("equity_at_open") or 0) for t in trades]
    n = len(trades)
    total = sum(net)
    slip_den = sum(2 * v * u for v, u in zip(vol, vpu))
    spread_cost = sum(v * u * (a + b) / 2 for v, u, a, b in zip(vol, vpu, sin, sout))
    pct = [x / e * 100 for x, e in zip(net, eq0) if e > 0]
    wins = [x for x in net if x > 0]
    losses = [-x for x in net if x <= 0]
    # spread-doubling effect expressed in return terms, trade by trade (keeps compounding comparable)
    pct2x = [(x - v * u * (a + b) / 2) / e * 100 for x, v, u, a, b, e in zip(net, vol, vpu, sin, sout, eq0) if e > 0]
    comp2x = math.prod(1 + p / 100 for p in pct2x) - 1 if pct2x else float("nan")
    comp1x = math.prod(1 + p / 100 for p in pct) - 1 if pct else float("nan")
    return {
        "runs": tags,
        "first_tick": first, "last_tick": last,
        "trades": n,
        "net_return_pct_chained": (chain - 1) * 100,
        "max_equity_dd_pct": max(max_dd_runs, max_dd_chained),
        "worst_day_pct": worst_day, "worst_day_date": worst_day_date,
        "worst_intraday_pct": worst_intraday,
        "net_profit_sum": total,
        "avg_net_per_trade": total / n if n else 0.0,
        "avg_net_per_trade_pct_equity": sum(pct) / len(pct) if pct else 0.0,
        "win_rate_pct": 100 * len(wins) / n if n else 0.0,
        "profit_factor": sum(wins) / sum(losses) if losses and sum(losses) > 0 else float("nan"),
        "breakeven_extra_slippage_per_side_price": total / slip_den if total > 0 and slip_den > 0 else 0.0,
        "avg_spread_in": sum(sin) / n if n else 0.0,
        "approx_net_profit_spread_x2": total - spread_cost,
        "approx_return_pct_trade_compounded_x1": comp1x * 100,
        "approx_return_pct_trade_compounded_x2": comp2x * 100,
    }


def print_summary(s: dict) -> None:
    w = max(len(k) for k in s)
    for k, v in s.items():
        if isinstance(v, float):
            v = f"{v:,.4f}"
        print(f"{k:<{w}}  {v}")


def cmd_summarize(a) -> None:
    s = summarize(a.files_dir, a.tags)
    print_summary(s)
    if a.json:
        with open(a.json, "w") as fh:
            json.dump(s, fh, indent=2, default=str)


def cmd_compare(a) -> None:
    sa, sb = summarize(a.files_dir, a.a), summarize(a.files_dir, a.b)
    keys = ["first_tick", "last_tick", "trades", "net_return_pct_chained", "max_equity_dd_pct", "worst_day_pct",
            "avg_net_per_trade", "avg_net_per_trade_pct_equity", "profit_factor",
            "breakeven_extra_slippage_per_side_price", "avg_spread_in"]
    w = max(len(k) for k in keys)
    print(f"{'':<{w}}  {a.label_a:>18}  {a.label_b:>18}")
    for k in keys:
        fa, fb = sa[k], sb[k]
        f = (lambda v: f"{v:18,.4f}") if isinstance(fa, float) else (lambda v: f"{str(v):>18}")
        print(f"{k:<{w}}  {f(fa)}  {f(fb)}")


# --------------------------------------------------------------------------- main
def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("plan")
    p.add_argument("--start", required=True, help="YYYY-MM-DD, first day of real-tick history")
    p.add_argument("--end", required=True, help="YYYY-MM-DD, end of history")
    p.add_argument("--holdout", type=float, default=0.20)
    p.add_argument("--blocks", type=int, default=7, help="equal blocks the pre-holdout history is cut into")
    p.add_argument("--is-blocks", type=int, default=3, help="blocks per in-sample window (OOS = 1 block)")
    p.add_argument("--base-set", required=True)
    p.add_argument("--expert", default=EXPERT_DEFAULT)
    p.add_argument("--symbol", default="XAUUSD")
    p.add_argument("--deposit", default="10000")
    p.add_argument("--currency", default="USD")
    p.add_argument("--leverage", default="100")
    p.add_argument("--delay-ms", default="150", help="tester execution delay in ms, -1 = random")
    p.add_argument("--genetic", action="store_true", help="genetic instead of full grid optimisation")
    p.add_argument("--out", default="wf")
    p.set_defaults(fn=cmd_plan)

    p = sub.add_parser("pick")
    p.add_argument("--report", required=True, help="optimisation report .xml")
    p.add_argument("--base", required=True, help="base .set to copy non-optimised values from")
    p.add_argument("--out", required=True)
    p.add_argument("--tag", required=True, help="InpRunTag for the next run")
    p.add_argument("--min-trades", type=float, default=100)
    p.add_argument("--no-neighbourhood", dest="neighbourhood", action="store_false")
    p.set_defaults(fn=cmd_pick)

    p = sub.add_parser("summarize")
    p.add_argument("--files-dir", required=True, help="MT5 Common\\Files folder (or a copy)")
    p.add_argument("--tags", nargs="+", required=True, help="run tags in chronological order")
    p.add_argument("--json")
    p.set_defaults(fn=cmd_summarize)

    p = sub.add_parser("compare")
    p.add_argument("--files-dir", required=True)
    p.add_argument("--a", nargs="+", required=True)
    p.add_argument("--b", nargs="+", required=True)
    p.add_argument("--label-a", default="A")
    p.add_argument("--label-b", default="B")
    p.set_defaults(fn=cmd_compare)

    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
