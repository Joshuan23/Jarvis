"""Price bars and technical indicators (numpy only).

Every indicator here uses only data up to and including bar i to produce
value i, so a signal computed on a closed bar never peeks into the future.
The same code runs in the backtester and in the live paper bot.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import numpy as np

MINUTE_MS = 60_000
NEW_YORK = ZoneInfo("America/New_York")


@dataclass
class Bars:
    """OHLCV candles. `t` is each bar's open time in epoch milliseconds (UTC)."""

    t: np.ndarray
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray
    c: np.ndarray
    v: np.ndarray
    minutes: int = 1
    symbol: str = ""
    _cache: dict = field(default_factory=dict, repr=False, compare=False)

    def __len__(self) -> int:
        return len(self.c)

    def slice(self, start: int, end: int | None = None) -> "Bars":
        s = slice(start, end)
        return Bars(self.t[s], self.o[s], self.h[s], self.l[s], self.c[s], self.v[s], self.minutes, self.symbol)

    @classmethod
    def from_rows(cls, rows, minutes: int = 1, symbol: str = "") -> "Bars":
        """rows: iterable of (t_ms, open, high, low, close, volume)."""
        a = np.asarray(list(rows), dtype=float).reshape(-1, 6)
        return cls(a[:, 0].astype(np.int64), a[:, 1], a[:, 2], a[:, 3], a[:, 4], a[:, 5], minutes, symbol)

    def cached(self, key, fn):
        if key not in self._cache:
            self._cache[key] = fn()
        return self._cache[key]


def resample(bars: Bars, minutes: int, drop_partial_last: bool = False) -> Bars:
    """Aggregate bars into `minutes`-minute bars aligned to UTC (5m bars open at :00, :05, ...)."""
    if minutes == bars.minutes:
        return bars
    if minutes % bars.minutes:
        raise ValueError("target timeframe must be a multiple of the source timeframe")
    bucket = bars.t // (minutes * MINUTE_MS)
    starts = np.flatnonzero(np.r_[True, bucket[1:] != bucket[:-1]])
    ends = np.r_[starts[1:], len(bucket)] - 1
    out = Bars(
        t=bucket[starts] * minutes * MINUTE_MS,
        o=bars.o[starts],
        h=np.maximum.reduceat(bars.h, starts),
        l=np.minimum.reduceat(bars.l, starts),
        c=bars.c[ends],
        v=np.add.reduceat(bars.v, starts),
        minutes=minutes,
        symbol=bars.symbol,
    )
    if drop_partial_last and len(out):
        per = minutes // bars.minutes
        if ends[-1] - starts[-1] + 1 < per:
            out = out.slice(0, len(out) - 1)
    return out


# ── Moving averages ───────────────────────────────────────────────────

def _recursive(x: np.ndarray, n: int, alpha: float) -> np.ndarray:
    """Exponential smoothing seeded with the SMA of the first n values (TradingView-style)."""
    out = np.full(len(x), np.nan)
    if len(x) < n:
        return out
    prev = float(np.mean(x[:n]))
    out[n - 1] = prev
    keep = 1.0 - alpha
    xs = x.tolist()
    vals = out.tolist()
    for i in range(n, len(xs)):
        prev = alpha * xs[i] + keep * prev
        vals[i] = prev
    return np.asarray(vals)


def ema(x: np.ndarray, n: int) -> np.ndarray:
    return _recursive(np.asarray(x, dtype=float), n, 2.0 / (n + 1))


def rma(x: np.ndarray, n: int) -> np.ndarray:
    """Wilder's smoothing (used by RSI, ATR, ADX)."""
    return _recursive(np.asarray(x, dtype=float), n, 1.0 / n)


def sma(x: np.ndarray, n: int) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        cs = np.cumsum(np.r_[0.0, x])
        out[n - 1:] = (cs[n:] - cs[:-n]) / n
    return out


def rolling_std(x: np.ndarray, n: int) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        w = np.lib.stride_tricks.sliding_window_view(x, n)
        out[n - 1:] = w.std(axis=1)
    return out


def rolling_max(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        out[n - 1:] = np.lib.stride_tricks.sliding_window_view(x, n).max(axis=1)
    return out


def rolling_min(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        out[n - 1:] = np.lib.stride_tricks.sliding_window_view(x, n).min(axis=1)
    return out


def shift(x: np.ndarray, k: int = 1, fill=np.nan) -> np.ndarray:
    """Value from k bars ago."""
    out = np.empty_like(x, dtype=float)
    out[:k] = fill
    out[k:] = x[:-k]
    return out


# ── Oscillators and volatility ────────────────────────────────────────

def true_range(b: Bars) -> np.ndarray:
    prev = np.r_[b.c[0], b.c[:-1]]
    return np.maximum(b.h - b.l, np.maximum(np.abs(b.h - prev), np.abs(b.l - prev)))


def atr(b: Bars, n: int = 14) -> np.ndarray:
    return b.cached(("atr", n), lambda: rma(true_range(b), n))


def rsi(x: np.ndarray, n: int = 14) -> np.ndarray:
    d = np.diff(x, prepend=x[0])
    up = rma(np.maximum(d, 0.0), n)
    dn = rma(np.maximum(-d, 0.0), n)
    with np.errstate(divide="ignore", invalid="ignore"):
        out = 100.0 - 100.0 / (1.0 + up / dn)
    out[(dn == 0) & ~np.isnan(dn)] = 100.0
    return out


def adx(b: Bars, n: int = 14) -> np.ndarray:
    up = np.diff(b.h, prepend=b.h[0])
    dn = -np.diff(b.l, prepend=b.l[0])
    plus_dm = np.where((up > dn) & (up > 0), up, 0.0)
    minus_dm = np.where((dn > up) & (dn > 0), dn, 0.0)
    tr = rma(true_range(b), n)
    with np.errstate(divide="ignore", invalid="ignore"):
        pdi = 100 * rma(plus_dm, n) / tr
        mdi = 100 * rma(minus_dm, n) / tr
        dx = 100 * np.abs(pdi - mdi) / (pdi + mdi)
    dx = np.nan_to_num(dx, nan=0.0)
    # Seed after the DI warm-up so the leading NaNs don't poison the average.
    out = np.full(len(dx), np.nan)
    if len(dx) > 2 * n:
        out[n:] = rma(dx[n:], n)
    return out


def session_vwap(b: Bars) -> np.ndarray:
    """VWAP that resets at 00:00 UTC each day (the usual crypto session anchor)."""
    day = b.t // 86_400_000
    tp = (b.h + b.l + b.c) / 3.0
    pv = np.cumsum(tp * b.v)
    vv = np.cumsum(b.v)
    starts = np.flatnonzero(np.r_[True, day[1:] != day[:-1]])
    idx = np.repeat(starts, np.diff(np.r_[starts, len(day)]))
    base_pv = np.where(idx > 0, pv[idx - 1], 0.0)
    base_v = np.where(idx > 0, vv[idx - 1], 0.0)
    with np.errstate(divide="ignore", invalid="ignore"):
        out = (pv - base_pv) / (vv - base_v)
    return np.where(np.isfinite(out), out, tp)


def supertrend(b: Bars, n: int = 10, mult: float = 3.0) -> tuple[np.ndarray, np.ndarray]:
    """Returns (line, direction) where direction is +1 (uptrend) or -1 (downtrend)."""
    a = atr(b, n)
    mid = (b.h + b.l) / 2.0
    upper = (mid + mult * a).tolist()
    lower = (mid - mult * a).tolist()
    c = b.c.tolist()
    line = [np.nan] * len(c)
    dirn = [0] * len(c)
    fu = fl = np.nan
    d = 1
    for i in range(len(c)):
        if np.isnan(upper[i]):
            continue
        if np.isnan(fu):
            fu, fl = upper[i], lower[i]
        else:
            fu = upper[i] if (upper[i] < fu or c[i - 1] > fu) else fu
            fl = lower[i] if (lower[i] > fl or c[i - 1] < fl) else fl
            if d == 1 and c[i] < fl:
                d = -1
            elif d == -1 and c[i] > fu:
                d = 1
        dirn[i] = d
        line[i] = fl if d == 1 else fu
    return np.asarray(line), np.asarray(dirn)


def htf_ema_bias(b: Bars, hours: int = 1, n: int = 50) -> np.ndarray:
    """+1/-1/0: was the last CLOSED higher-timeframe bar above or below its EMA?

    Uses only higher-timeframe bars that closed before the current bar's bucket,
    so it never repaints (same rule as the FlowEdge ICT feeder).
    """
    span = hours * 3_600_000
    bucket = b.t // span
    starts = np.flatnonzero(np.r_[True, bucket[1:] != bucket[:-1]])
    ends = np.r_[starts[1:], len(bucket)] - 1
    closes = b.c[ends]
    e = ema(closes, n)
    rel = np.sign(closes - e)
    rel[np.isnan(e)] = 0
    # bucket k (0-based) can only see buckets < k
    prior = np.r_[0.0, rel[:-1]]
    return np.repeat(prior, np.diff(np.r_[starts, len(bucket)]))


def new_york_clock(t_ms: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(minutes since NY midnight, NY day number, NY weekday Mon=0) for each timestamp.

    Handles daylight saving: the US stock open (9:30 New York) is 13:30 UTC in
    summer and 14:30 UTC in winter.
    """
    t_ms = np.asarray(t_ms, dtype=np.int64)
    utc_day = t_ms // 86_400_000
    days, inv = np.unique(utc_day, return_inverse=True)
    offsets = np.array([
        int(datetime.fromtimestamp(int(d) * 86_400 + 43_200, tz=timezone.utc)
            .astimezone(NEW_YORK).utcoffset().total_seconds() // 60)
        for d in days.tolist()
    ], dtype=np.int64)
    local = t_ms // MINUTE_MS + offsets[inv]
    ny_day = local // 1440
    return local % 1440, ny_day, (ny_day + 3) % 7


def gold_market_open(t_ms: np.ndarray) -> np.ndarray:
    """True for timestamps inside gold's trading hours (XAUUSD at most brokers).

    Gold trades Sunday 18:00 to Friday 17:00 New York time, with a daily break
    from 17:00 to 18:00. PAXG, the gold-backed token used for prices, trades
    around the clock, so the gold bot ignores the hours real gold is closed.
    """
    mins, _, wd = new_york_clock(t_ms)
    brk = (mins >= 17 * 60) & (mins < 18 * 60)
    return ((wd <= 3) & ~brk) | ((wd == 4) & (mins < 17 * 60)) | ((wd == 6) & (mins >= 18 * 60))
