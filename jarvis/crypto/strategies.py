"""Scalping strategies.

Each strategy looks at closed bars and, for every bar i, may say "enter long"
(+1) or "enter short" (-1) with a stop price and an optional target price.
Orders are filled at the NEXT bar's open, so a signal never uses a price it
could not have seen. The backtester and the live paper bot call the same
`signals()` method, so what was tested is exactly what trades.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import product

import numpy as np

from . import indicators as ind
from .indicators import Bars


@dataclass
class Signals:
    side: np.ndarray            # int8 per bar: +1 long, -1 short, 0 nothing
    stop: np.ndarray            # stop-loss price per bar
    target: np.ndarray          # take-profit price per bar (nan = no fixed target)
    max_hold: int               # bars before a time exit
    exit_long: np.ndarray | None = None   # close longs at the next open when True
    exit_short: np.ndarray | None = None  # close shorts at the next open when True
    be_at_r: float = 0.0        # move stop to breakeven after +be_at_r R (0 = off)
    # Point-of-interest entries: with limit entries, rest the order at entry_price (not the
    # signal close) for up to limit_bars bars, cancelled if price reaches the target first.
    entry_price: np.ndarray | None = None
    limit_bars: int = 0


def _empty(n: int, max_hold: int) -> Signals:
    return Signals(np.zeros(n, dtype=np.int8), np.full(n, np.nan), np.full(n, np.nan), max_hold)


def _grid(**axes) -> list[dict]:
    keys = list(axes)
    return [dict(zip(keys, combo)) for combo in product(*(axes[k] for k in keys))]


def _finalize(sig: Signals, b: Bars) -> Signals:
    """Drop signals with a missing/invalid stop or a target on the wrong side."""
    side = sig.side.astype(np.int8)
    bad = np.isnan(sig.stop) | (side * (b.c - sig.stop) <= 0)
    has_t = ~np.isnan(sig.target)
    bad |= has_t & (side * (sig.target - b.c) <= 0)
    side[bad] = 0
    sig.side = side
    return sig


class Strategy:
    key = ""
    name = ""
    summary = ""
    defaults: dict = {}
    grid: list[dict] = []
    timeframes: tuple[int, ...] = (1, 5, 15)
    warmup = 300  # bars of history needed before signals are trustworthy

    def __init__(self, **params):
        unknown = set(params) - set(self.defaults)
        if unknown:
            raise ValueError(f"{self.key}: unknown parameters {sorted(unknown)}")
        self.params = {**self.defaults, **params}

    def __repr__(self) -> str:
        return f"{self.key}({', '.join(f'{k}={v}' for k, v in self.params.items())})"

    def signals(self, b: Bars) -> Signals:
        raise NotImplementedError


class EmaPullback(Strategy):
    key = "ema_pullback"
    name = "EMA trend pullback"
    summary = ("Trades with the trend: when the fast EMA is above the slow EMA, buy a dip that "
               "touches the fast EMA and closes back above it (mirror for shorts).")
    defaults = dict(fast=9, slow=21, trend=200, stop="swing", atr_mult=1.5, rr=1.5, max_hold=60)
    grid = _grid(fast_slow=[(9, 21), (20, 50)], stop=["swing", "atr"], rr=[1.0, 1.5, 2.0])

    def __init__(self, **params):
        if "fast_slow" in params:
            params["fast"], params["slow"] = params.pop("fast_slow")
        super().__init__(**params)

    def signals(self, b: Bars) -> Signals:
        p = self.params
        n = len(b)
        ef, es = ind.ema(b.c, p["fast"]), ind.ema(b.c, p["slow"])
        et = ind.ema(b.c, p["trend"]) if p["trend"] else None
        a = ind.atr(b, 14)
        up = (ef > es) & (b.l <= ef) & (b.c > ef) & (b.c > b.o)
        dn = (ef < es) & (b.h >= ef) & (b.c < ef) & (b.c < b.o)
        if et is not None:
            up &= b.c > et
            dn &= b.c < et
        sig = _empty(n, p["max_hold"])
        sig.side[up] = 1
        sig.side[dn] = -1
        if p["stop"] == "swing":
            lo = ind.rolling_min(b.l, 5) - 0.1 * a
            hi = ind.rolling_max(b.h, 5) + 0.1 * a
            # never tighter than half an ATR, or fees eat the trade
            lo = np.minimum(lo, b.c - 0.5 * a)
            hi = np.maximum(hi, b.c + 0.5 * a)
        else:
            lo, hi = b.c - p["atr_mult"] * a, b.c + p["atr_mult"] * a
        sig.stop = np.where(sig.side > 0, lo, hi)
        risk = np.abs(b.c - sig.stop)
        sig.target = b.c + sig.side * p["rr"] * risk
        return _finalize(sig, b)


class VwapReversion(Strategy):
    key = "vwap_revert"
    name = "VWAP mean reversion"
    summary = ("When price stretches far below the day's VWAP in a quiet (non-trending) market, "
               "buy and target a snap back to VWAP (mirror for shorts).")
    defaults = dict(k=2.0, stop_atr=1.5, adx_max=25, max_hold=60)
    grid = _grid(k=[1.5, 2.5, 3.5], stop_atr=[1.0, 2.0], adx_max=[20, 30, 0])

    def signals(self, b: Bars) -> Signals:
        p = self.params
        vw = ind.session_vwap(b)
        a = ind.atr(b, 14)
        dev = (b.c - vw) / a
        quiet = ind.adx(b, 14) < p["adx_max"] if p["adx_max"] else np.ones(len(b), bool)
        sig = _empty(len(b), p["max_hold"])
        sig.side[(dev < -p["k"]) & quiet] = 1
        sig.side[(dev > p["k"]) & quiet] = -1
        sig.stop = b.c - sig.side * p["stop_atr"] * a
        sig.target = vw
        return _finalize(sig, b)


class BollingerRsi(Strategy):
    key = "bb_rsi"
    name = "Bollinger band + RSI reversal"
    summary = ("Buy when price closes below the lower Bollinger band with RSI oversold; take profit "
               "at the middle band (mirror for shorts).")
    defaults = dict(dev=2.0, rsi_lo=30, stop_atr=1.5, max_hold=45)
    grid = _grid(dev=[2.0, 2.5, 3.0], rsi_lo=[20, 30], stop_atr=[1.0, 2.0])

    def signals(self, b: Bars) -> Signals:
        p = self.params
        mid = ind.sma(b.c, 20)
        sd = ind.rolling_std(b.c, 20)
        r = ind.rsi(b.c, 14)
        a = ind.atr(b, 14)
        sig = _empty(len(b), p["max_hold"])
        sig.side[(b.c < mid - p["dev"] * sd) & (r < p["rsi_lo"])] = 1
        sig.side[(b.c > mid + p["dev"] * sd) & (r > 100 - p["rsi_lo"])] = -1
        sig.stop = b.c - sig.side * p["stop_atr"] * a
        sig.target = mid
        return _finalize(sig, b)


class Rsi2Trend(Strategy):
    key = "rsi2_trend"
    name = "RSI(2) dip in a trend"
    summary = ("In an uptrend (price above the 200 EMA), buy when the 2-period RSI is deeply oversold "
               "and sell when price closes back above the 5 EMA (mirror for shorts).")
    defaults = dict(x=10, stop_atr=2.5, max_hold=30)
    grid = _grid(x=[5, 10, 15], stop_atr=[1.5, 2.5, 4.0])

    def signals(self, b: Bars) -> Signals:
        p = self.params
        e200, e5 = ind.ema(b.c, 200), ind.ema(b.c, 5)
        r2 = ind.rsi(b.c, 2)
        a = ind.atr(b, 14)
        sig = _empty(len(b), p["max_hold"])
        sig.side[(b.c > e200) & (r2 < p["x"])] = 1
        sig.side[(b.c < e200) & (r2 > 100 - p["x"])] = -1
        sig.stop = b.c - sig.side * p["stop_atr"] * a
        sig.exit_long = b.c > e5
        sig.exit_short = b.c < e5
        return _finalize(sig, b)


class DonchianBreakout(Strategy):
    key = "donchian_breakout"
    name = "Range breakout with volume"
    summary = ("Buy when price closes above the highest high of the last N bars on above-average "
               "volume (mirror for shorts); fixed ATR stop and reward:risk target.")
    defaults = dict(n=20, vol_mult=1.5, stop_atr=1.5, rr=2.0, max_hold=120)
    grid = _grid(n=[20, 55], vol_mult=[1.0, 2.0], stop_atr=[1.0, 2.0], rr=[1.5, 3.0])

    def signals(self, b: Bars) -> Signals:
        p = self.params
        hi = ind.shift(ind.rolling_max(b.h, p["n"]))
        lo = ind.shift(ind.rolling_min(b.l, p["n"]))
        vol_ok = b.v > p["vol_mult"] * ind.sma(b.v, 20)
        a = ind.atr(b, 14)
        sig = _empty(len(b), p["max_hold"])
        sig.side[(b.c > hi) & vol_ok] = 1
        sig.side[(b.c < lo) & vol_ok] = -1
        sig.stop = b.c - sig.side * p["stop_atr"] * a
        sig.target = b.c + sig.side * p["rr"] * p["stop_atr"] * a
        return _finalize(sig, b)


class SqueezeBreakout(Strategy):
    key = "squeeze"
    name = "Volatility squeeze breakout"
    summary = ("Waits for Bollinger bands to contract inside the Keltner channel (a quiet coil), then "
               "trades the direction price breaks when the squeeze releases.")
    defaults = dict(min_squeeze=6, stop_atr=1.5, rr=2.0, max_hold=90)
    grid = _grid(min_squeeze=[6, 12], stop_atr=[1.0, 1.5], rr=[1.5, 2.0, 3.0])

    def signals(self, b: Bars) -> Signals:
        p = self.params
        mid = ind.sma(b.c, 20)
        sd = ind.rolling_std(b.c, 20)
        a20 = ind.atr(b, 20)
        on = (mid + 2 * sd < mid + 1.5 * a20) & (mid - 2 * sd > mid - 1.5 * a20)
        on = np.nan_to_num(on, nan=0).astype(bool)
        # length of the squeeze run that ended on the previous bar
        run = np.zeros(len(b), dtype=np.int64)
        cnt = 0
        for i, flag in enumerate(on.tolist()):
            cnt = cnt + 1 if flag else 0
            run[i] = cnt
        fired = (~on) & (ind.shift(run.astype(float), 1, 0) >= p["min_squeeze"])
        mom = b.c - (ind.rolling_max(b.h, 20) + ind.rolling_min(b.l, 20) + 2 * mid) / 4
        a = ind.atr(b, 14)
        sig = _empty(len(b), p["max_hold"])
        sig.side[fired & (mom > 0)] = 1
        sig.side[fired & (mom < 0)] = -1
        sig.stop = b.c - sig.side * p["stop_atr"] * a
        sig.target = b.c + sig.side * p["rr"] * p["stop_atr"] * a
        return _finalize(sig, b)


class NyOpenBreakout(Strategy):
    key = "ny_orb"
    name = "New York open range breakout"
    summary = ("Marks the high and low of the first minutes after the US stock market opens "
               "(9:30 New York time), then trades the first close outside that range.")
    # open_min: session open in minutes after New York midnight. 570 = 9:30 stock open,
    # 500 = 8:20 COMEX gold open, 180 = 3:00 New York (8:00 London open).
    defaults = dict(range_min=15, stop="mid", rr=2.0, window_min=120, max_hold=120, open_min=570)
    grid = _grid(range_min=[15, 30], stop=["mid", "opposite"], rr=[1.0, 1.5, 2.0, 3.0])
    timeframes = (1, 5)
    warmup = 60

    def signals(self, b: Bars) -> Signals:
        p = self.params
        n = len(b)
        sig = _empty(n, p["max_hold"])
        mins, day, wd = ind.new_york_clock(b.t)
        open_m = p["open_min"]
        r_end = open_m + p["range_min"]
        tf = b.minutes
        h, l, c = b.h.tolist(), b.l.tolist(), b.c.tolist()
        mins, day, wd = mins.tolist(), day.tolist(), wd.tolist()
        cur, rh, rl, done = None, -np.inf, np.inf, False
        for i in range(n):
            if day[i] != cur:
                cur, rh, rl, done = day[i], -np.inf, np.inf, False
            if wd[i] >= 5:
                continue
            m = mins[i]
            if open_m <= m and m + tf <= r_end:           # bar lies inside the opening range
                rh, rl = max(rh, h[i]), min(rl, l[i])
                continue
            if done or not np.isfinite(rh) or m < r_end or m >= r_end + p["window_min"]:
                continue
            if c[i] > rh or c[i] < rl:
                s = 1 if c[i] > rh else -1
                stop = (rh + rl) / 2 if p["stop"] == "mid" else (rl if s > 0 else rh)
                sig.side[i] = s
                sig.stop[i] = stop
                sig.target[i] = c[i] + s * p["rr"] * abs(c[i] - stop)
                done = True
        return _finalize(sig, b)


class OrbPoi(Strategy):
    key = "orb_poi"
    name = "Opening range breakout + POI retest"
    summary = ("Marks the opening range, waits for a close outside it, then places a limit order back at a "
               "point of interest (POI) left by the breakout: its fair value gap, its order block (the last "
               "opposite candle before the push) or the broken range edge. Stop just beyond the POI.")
    defaults = dict(open_min=570, range_min=15, poi="fvg", rr=2.0, window_min=180, wait_bars=24, max_hold=96)
    grid = _grid(open_min=[180, 500, 570], range_min=[15, 30, 60], poi=["fvg", "ob", "level"], rr=[1.5, 2.0, 3.0])
    timeframes = (5,)
    warmup = 60

    def signals(self, b: Bars) -> Signals:
        p = self.params
        n = len(b)
        sig = _empty(n, p["max_hold"])
        sig.entry_price = np.full(n, np.nan)
        sig.limit_bars = int(p["wait_bars"])
        mins, day, wd = ind.new_york_clock(b.t)
        A = ind.atr(b, 14).tolist()
        o, h, l, c = b.o.tolist(), b.h.tolist(), b.l.tolist(), b.c.tolist()
        mins, day, wd = mins.tolist(), day.tolist(), wd.tolist()
        open_m, tf = p["open_min"], b.minutes
        r_end = open_m + p["range_min"]
        cur, rh, rl, done = None, -np.inf, np.inf, False
        nan = float("nan")
        for i in range(n):
            if day[i] != cur:
                cur, rh, rl, done = day[i], -np.inf, np.inf, False
            if wd[i] >= 5:
                continue
            m = mins[i]
            if open_m <= m and m + tf <= r_end:
                rh, rl = max(rh, h[i]), min(rl, l[i])
                continue
            if done or not np.isfinite(rh) or m < r_end or m >= r_end + p["window_min"]:
                continue
            if not (c[i] > rh or c[i] < rl):
                continue
            s = 1 if c[i] > rh else -1
            done = True                       # one setup per session
            buf = 0.1 * A[i] if A[i] == A[i] else 0.0
            entry = stop = nan
            lo = max(i - 12, 2)               # the breakout leg: up to 12 candles back
            if p["poi"] == "level":
                entry, stop = (rh if s > 0 else rl), (rh + rl) / 2
            elif p["poi"] == "fvg":
                for k in range(i, lo - 1, -1):    # newest gap first
                    if s > 0 and l[k] > h[k - 2]:
                        entry, stop = l[k], min(l[k - 2], l[k - 1]) - buf
                        break
                    if s < 0 and h[k] < l[k - 2]:
                        entry, stop = h[k], max(h[k - 2], h[k - 1]) + buf
                        break
            else:                                 # order block
                for k in range(i - 1, lo - 1, -1):
                    if s > 0 and c[k] < o[k]:
                        entry, stop = h[k], l[k] - buf
                        break
                    if s < 0 and c[k] > o[k]:
                        entry, stop = l[k], h[k] + buf
                        break
            if entry != entry or s * (c[i] - entry) <= 0 or s * (entry - stop) <= 0:
                continue                          # needs a pullback to the POI and a valid stop
            sig.side[i], sig.entry_price[i], sig.stop[i] = s, entry, stop
            sig.target[i] = entry + s * p["rr"] * abs(entry - stop)
        return _finalize(sig, b)


class IctSweepMss(Strategy):
    """Port of the FlowEdge ICT engine used for XAUUSD (lib/backtest/ict.ts)."""

    key = "ict_sweep"
    name = "ICT liquidity sweep + structure shift (FlowEdge gold logic)"
    summary = ("Your FlowEdge XAUUSD logic: price sweeps a swing low (stop hunt) and closes back "
               "inside, then breaks the opposite swing; enters if enough confluences agree "
               "(fair value gap, 1h trend, displacement candle, RSI, discount/premium).")
    defaults = dict(pivot=5, min_rr=2.0, cooldown=20, require_fvg=True, htf_bias=True,
                    min_confl=3, kill_only=True, max_hold=96, htf_hours=0, be_at_r=0.0)
    # htf_hours=0 means "auto": a trend timeframe 4x the candle size, at least 1 hour
    # (1h for 5- and 15-minute candles, as in FlowEdge). be_at_r>0 moves the stop to
    # breakeven once the trade is that many R in profit.
    grid = _grid(pivot=[3, 5], min_confl=[2, 3, 4], kill_only=[True, False], min_rr=[1.5, 2.0])

    def signals(self, b: Bars) -> Signals:
        p = self.params
        n = len(b)
        sig = _empty(n, p["max_hold"])
        k = p["pivot"]
        a = ind.atr(b, 14)
        r = ind.rsi(b.c, 14)
        htf = ind.htf_ema_bias(b, p["htf_hours"] or max(1, round(4 * b.minutes / 60)), 50)
        # pivot at bar c0 (strictly above/below k bars each side) is known at bar c0 + k
        left_h = ind.shift(ind.rolling_max(b.h, k))
        left_l = ind.shift(ind.rolling_min(b.l, k))
        right_h = ind.shift(ind.rolling_max(b.h[::-1], k))[::-1]
        right_l = ind.shift(ind.rolling_min(b.l[::-1], k))[::-1]
        is_ph = (b.h > left_h) & (b.h > right_h)
        is_pl = (b.l < left_l) & (b.l < right_l)
        hours = ((b.t // 3_600_000) % 24).tolist()
        o, h, l, c = b.o.tolist(), b.h.tolist(), b.l.tolist(), b.c.tolist()
        A, R, H = a.tolist(), r.tolist(), htf.tolist()
        ph, pl = is_ph.tolist(), is_pl.tolist()
        nan = float("nan")
        last_sh = prev_sh = last_sl = prev_sl = nan
        armed_l = armed_s = False
        sweep_l = sweep_h = mss_h = mss_l = nan
        last_entry = -10**9
        for i in range(n):
            c0 = i - k
            if c0 >= k:
                if ph[c0]:
                    prev_sh, last_sh = last_sh, h[c0]
                if pl[c0]:
                    prev_sl, last_sl = last_sl, l[c0]
            if last_sl == last_sl and l[i] < last_sl and c[i] > last_sl:
                armed_l, sweep_l, mss_h = True, l[i], last_sh
            if last_sh == last_sh and h[i] > last_sh and c[i] < last_sh:
                armed_s, sweep_h, mss_l = True, h[i], last_sl
            if armed_l and c[i] < sweep_l:
                armed_l = False
            if armed_s and c[i] > sweep_h:
                armed_s = False
            hr = hours[i]
            in_kill = 7 <= hr < 10 or 12 <= hr < 15
            if (p["kill_only"] and not in_kill) or i - last_entry < p["cooldown"] or A[i] != A[i]:
                continue
            rng = h[i] - l[i]
            disp = rng >= 1.2 * A[i] and abs(c[i] - o[i]) >= 0.5 * rng
            bull_fvg = i >= 2 and l[i] > h[i - 2]
            bear_fvg = i >= 2 and h[i] < l[i - 2]
            if armed_l and mss_h == mss_h and c[i] > mss_h:
                eq = (mss_h + sweep_l) / 2
                confl = bull_fvg + (H[i] > 0) + disp + (R[i] == R[i] and R[i] > 50) + (c[i] <= eq)
                if (confl >= p["min_confl"] and (not p["require_fvg"] or bull_fvg)
                        and (not p["htf_bias"] or H[i] > 0)):
                    stop = sweep_l - 0.1 * A[i]
                    risk = c[i] - stop
                    tgt = prev_sh if prev_sh == prev_sh and prev_sh > c[i] + p["min_rr"] * risk \
                        else c[i] + p["min_rr"] * risk
                    sig.side[i], sig.stop[i], sig.target[i] = 1, stop, tgt
                    armed_l, last_entry = False, i
            elif armed_s and mss_l == mss_l and c[i] < mss_l:
                eq = (sweep_h + mss_l) / 2
                confl = bear_fvg + (H[i] < 0) + disp + (R[i] == R[i] and R[i] < 50) + (c[i] >= eq)
                if (confl >= p["min_confl"] and (not p["require_fvg"] or bear_fvg)
                        and (not p["htf_bias"] or H[i] < 0)):
                    stop = sweep_h + 0.1 * A[i]
                    risk = stop - c[i]
                    tgt = prev_sl if prev_sl == prev_sl and prev_sl < c[i] - p["min_rr"] * risk \
                        else c[i] - p["min_rr"] * risk
                    sig.side[i], sig.stop[i], sig.target[i] = -1, stop, tgt
                    armed_s, last_entry = False, i
        sig.be_at_r = float(p["be_at_r"])
        return _finalize(sig, b)


class SupertrendFlip(Strategy):
    key = "supertrend"
    name = "Supertrend flip"
    summary = ("Enters when the Supertrend indicator flips direction (optionally only with the 200 EMA "
               "trend), stop at the Supertrend line, exit on the opposite flip or at a target.")
    # stop_mult: stop distance as a multiple of the distance to the Supertrend line (1 = on the line).
    # rr: target as a multiple of that same line distance. flip_exit: also exit when the trend flips.
    defaults = dict(mult=3.0, trend=True, rr=0.0, max_hold=240, stop_mult=1.0, flip_exit=True)
    grid = _grid(mult=[2.0, 3.0], trend=[True, False], rr=[0.0, 2.0])

    def signals(self, b: Bars) -> Signals:
        p = self.params
        line, d = ind.supertrend(b, 10, p["mult"])
        prev = ind.shift(d.astype(float), 1, 0)
        sig = _empty(len(b), p["max_hold"])
        up, dn = (d == 1) & (prev == -1), (d == -1) & (prev == 1)
        if p["trend"]:
            e200 = ind.ema(b.c, 200)
            up &= b.c > e200
            dn &= b.c < e200
        sig.side[up] = 1
        sig.side[dn] = -1
        dist = np.abs(b.c - line)
        sig.stop = line if p["stop_mult"] == 1.0 else b.c - sig.side * p["stop_mult"] * dist
        if p["rr"]:
            sig.target = b.c + sig.side * p["rr"] * dist
        if p["flip_exit"]:
            sig.exit_long = d == -1
            sig.exit_short = d == 1
        return _finalize(sig, b)


class TrendBreakout(Strategy):
    key = "trend_breakout"
    name = "Donchian trend follower"
    summary = ("Classic trend following: buy when price closes above its highest high of the last N "
               "candles (mirror for shorts). No profit target: it rides the move until a trailing exit "
               "(3 ATR below the recent high, or a close below the shorter-term low).")
    defaults = dict(n=20, exit="chandelier", trend=True, stop_atr=2.0, max_hold=1000)
    grid = _grid(n=[20, 55], exit=["chandelier", "donchian"], trend=[True, False], stop_atr=[2.0, 3.0])
    timeframes = (60, 240)
    warmup = 300

    def signals(self, b: Bars) -> Signals:
        p = self.params
        hi = ind.shift(ind.rolling_max(b.h, p["n"]))
        lo = ind.shift(ind.rolling_min(b.l, p["n"]))
        a = ind.atr(b, 14)
        up, dn = b.c > hi, b.c < lo
        if p["trend"]:
            e200 = ind.ema(b.c, 200)
            up &= b.c > e200
            dn &= b.c < e200
        sig = _empty(len(b), p["max_hold"])
        sig.side[up] = 1
        sig.side[dn] = -1
        sig.stop = b.c - sig.side * p["stop_atr"] * a
        if p["exit"] == "chandelier":
            a22 = ind.atr(b, 22)
            sig.exit_long = b.c < ind.rolling_max(b.h, 22) - 3 * a22
            sig.exit_short = b.c > ind.rolling_min(b.l, 22) + 3 * a22
        else:
            m = max(p["n"] // 2, 5)
            sig.exit_long = b.c < ind.shift(ind.rolling_min(b.l, m))
            sig.exit_short = b.c > ind.shift(ind.rolling_max(b.h, m))
        return _finalize(sig, b)


STRATEGIES: dict[str, type[Strategy]] = {
    cls.key: cls
    for cls in (EmaPullback, VwapReversion, BollingerRsi, Rsi2Trend, DonchianBreakout,
                SqueezeBreakout, NyOpenBreakout, IctSweepMss, SupertrendFlip, TrendBreakout, OrbPoi)
}


def build(key: str, **params) -> Strategy:
    return STRATEGIES[key](**params)
