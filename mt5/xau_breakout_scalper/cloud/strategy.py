"""Strategy, sizing and risk rules of XauBreakoutScalper.mq5 (v1.10), ported to Python.

Pure functions and a small state object, no I/O, so everything here is unit-tested
directly (tests/test_strategy.py). The engine feeds it broker data.

Times are BROKER wall-clock times (naive datetimes), like TimeCurrent() in MT5:
sessions, broker days and candle times all use the broker's clock.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

# Fixed EA inputs that the panel does not expose (same values as the starter .set).
FAST_EMA = 20
SLOW_EMA = 50
ATR_PERIOD = 14
TREND_MINUTES = 5          # InpTrendTF = M5
EST_SLIPPAGE_PER_SIDE = 0.05
MAX_DEVIATION_PRICE = 0.30
SIGNAL_WINDOW_SEC = 0      # 0 = no retry if the spread is too wide at the signal


@dataclass(frozen=True)
class Candle:
    t: datetime            # open time, broker clock
    open: float
    high: float
    low: float
    close: float


def parse_broker_time(s: str) -> datetime:
    """MetaApi 'brokerTime' ("YYYY-MM-DD HH:mm:ss.SSS") -> naive datetime (seconds precision)."""
    return datetime.strptime(str(s)[:19], "%Y-%m-%d %H:%M:%S")


def mt5_time(t: datetime) -> str:
    """Format like MT5 TimeToString(t, TIME_DATE|TIME_SECONDS), which the panel expects."""
    return t.strftime("%Y.%m.%d %H:%M:%S")


def floor_minutes(t: datetime, minutes: int) -> datetime:
    base = t.replace(second=0, microsecond=0)
    mins = base.hour * 60 + base.minute
    return base - timedelta(minutes=mins % minutes)


def in_session(t: datetime, start: str, end: str) -> bool:
    """Same as the EA's InSession(): [start, end) in broker time; start == end means always; may wrap midnight."""
    m = t.hour * 60 + t.minute
    sh, sm = (int(x) for x in start.split(":"))
    eh, em = (int(x) for x in end.split(":"))
    s, e = sh * 60 + sm, eh * 60 + em
    if s == e:
        return True
    if s < e:
        return s <= m < e
    return m >= s or m < e


def ema_values(closes: list[float], period: int) -> list[float]:
    """MT5 iMA(MODE_EMA, PRICE_CLOSE): seeded with the first close, alpha = 2/(period+1)."""
    if not closes:
        return []
    a = 2.0 / (period + 1.0)
    out = [closes[0]]
    for c in closes[1:]:
        out.append(c * a + out[-1] * (1.0 - a))
    return out


def atr_last(bars: list[Candle], period: int) -> float | None:
    """MT5 iATR value of the LAST bar: simple average of the last `period` true ranges
    (TR = max(high, prev close) - min(low, prev close)). Needs period + 1 bars."""
    if len(bars) < period + 1:
        return None
    trs = []
    for prev, cur in zip(bars[-period - 1:-1], bars[-period:]):
        trs.append(max(cur.high, prev.close) - min(cur.low, prev.close))
    return sum(trs) / period


def trend_at(m5: list[Candle], new_bar: datetime) -> tuple[int, float | None, float | None, Candle | None]:
    """Trend from the last COMPLETED M5 candle, as in EvaluateSignal():
    the M5 bar containing (new_bar - 5 min), which must have closed by new_bar.
    Returns (trend, fast, slow, bar)."""
    target = new_bar - timedelta(minutes=TREND_MINUTES)
    idx = None
    for i in range(len(m5) - 1, -1, -1):          # iBarShift(exact=false): last bar opening at or before target
        if m5[i].t <= target:
            idx = i
            break
    if idx is None or m5[idx].t + timedelta(minutes=TREND_MINUTES) > new_bar:
        return 0, None, None, None
    closes = [c.close for c in m5[: idx + 1]]
    if len(closes) < SLOW_EMA:                     # not enough history for a meaningful EMA50
        return 0, None, None, m5[idx]
    fast = ema_values(closes, FAST_EMA)[-1]
    slow = ema_values(closes, SLOW_EMA)[-1]
    trend = 1 if fast > slow else -1 if fast < slow else 0
    return trend, fast, slow, m5[idx]


def evaluate_signal(m1: list[Candle], m5: list[Candle], new_bar: datetime, breakout_bars: int,
                    allow_longs: bool, allow_shorts: bool) -> tuple[int, float | None]:
    """Signal at the open of `new_bar` (the first tick after an M1 candle closed).

    m1 / m5: completed candles only, oldest first. Mirrors EvaluateSignal():
      long  if trend up   and close[1] > max(high[2..n+1])
      short if trend down and close[1] < min(low[2..n+1])
    Returns (direction, ATR(14) of the signal candle)."""
    m1 = [c for c in m1 if c.t < new_bar]
    m5 = [c for c in m5 if c.t + timedelta(minutes=TREND_MINUTES) <= new_bar]
    atr = atr_last(m1, ATR_PERIOD)
    trend, *_ = trend_at(m5, new_bar)
    n = breakout_bars
    if trend == 0 or len(m1) < n + 1:
        return 0, atr
    sig = m1[-1]
    prior = m1[-1 - n:-1]
    if trend > 0 and allow_longs and sig.close > max(c.high for c in prior):
        return 1, atr
    if trend < 0 and allow_shorts and sig.close < min(c.low for c in prior):
        return -1, atr
    return 0, atr


# --------------------------------------------------------------------------- prices
def _digits_round(p: float, digits: int) -> float:
    return round(p, max(0, int(digits)))


def round_to_tick(p: float, tick: float, digits: int) -> float:
    return _digits_round(round(p / tick) * tick, digits)


def round_down_tick(p: float, tick: float, digits: int) -> float:
    return _digits_round(math.floor(p / tick + 1e-9) * tick, digits)


def round_up_tick(p: float, tick: float, digits: int) -> float:
    return _digits_round(math.ceil(p / tick - 1e-9) * tick, digits)


def stops_for(direction: int, entry: float, dist: float, reward_risk: float, tick: float, digits: int):
    """SL/TP exactly as ExecuteEntry()/ReanchorToFill(): SL rounded away from the entry, TP to the nearest tick."""
    if direction > 0:
        return (round_down_tick(entry - dist, tick, digits), round_to_tick(entry + reward_risk * dist, tick, digits))
    return (round_up_tick(entry + dist, tick, digits), round_to_tick(entry - reward_risk * dist, tick, digits))


def volume_digits(step: float) -> int:
    d = 0
    while d < 8 and abs(step * 10 ** d - round(step * 10 ** d)) > 1e-9:
        d += 1
    return d


@dataclass
class SizeResult:
    lots: float
    why: str = ""
    skip: str = ""         # "", "min_lot", "margin", "error"
    per_lot_risk: float = 0.0


def calc_lots(entry: float, sl: float, equity: float, free_margin: float, risk_pct: float,
              value_per_price_unit: float, commission_rt: float, vmin: float, vmax: float, vstep: float,
              currency: str = "", max_lots: float = 0.0, margin_per_lot: float | None = None,
              est_slippage_per_side: float = EST_SLIPPAGE_PER_SIDE) -> SizeResult:
    """CalcLots(): lots so that the stop loss + 2x estimated slippage + round-turn commission
    costs at most risk_pct of equity. Rounds DOWN to the volume step; skips if the minimum
    lot would exceed the budget; reduces to fit 90% of free margin.

    value_per_price_unit: account-currency value of a 1.0 price move for 1 lot (losing side)."""
    if value_per_price_unit <= 0:
        return SizeResult(0.0, "no tick value from the broker", "error")
    budget = equity * risk_pct / 100.0
    loss_per_lot = abs(entry - sl) * value_per_price_unit
    slip_per_lot = 2.0 * est_slippage_per_side * value_per_price_unit if est_slippage_per_side > 0 else 0.0
    per_lot = loss_per_lot + slip_per_lot + max(0.0, commission_rt)
    if per_lot <= 0:
        return SizeResult(0.0, "non-positive per-lot risk", "error")
    if vstep <= 0:
        vstep = vmin
    v = math.floor(budget / per_lot / vstep + 1e-9) * vstep
    if max_lots > 0:
        v = min(v, math.floor(max_lots / vstep + 1e-9) * vstep)
    v = min(v, vmax)
    if v < vmin - 1e-12:
        return SizeResult(0.0, f"min lot {vmin:.2f} would risk {vmin * per_lot:.2f} {currency} > budget "
                               f"{budget:.2f} {currency} (per-lot risk {per_lot:.2f} incl. costs)", "min_lot", per_lot)
    if margin_per_lot and margin_per_lot > 0:
        free = free_margin * 0.90
        if v * margin_per_lot > free:
            v = math.floor(free / margin_per_lot / vstep + 1e-9) * vstep
            if v < vmin - 1e-12:
                return SizeResult(0.0, f"insufficient free margin for min lot (need {margin_per_lot:.2f}/lot, "
                                       f"free {free:.2f})", "margin", per_lot)
    lots = round(v, volume_digits(vstep))
    return SizeResult(lots, "", "" if lots > 0 else "error", per_lot)


# --------------------------------------------------------------------------- risk state
@dataclass
class RiskState:
    """UpdateRiskState(): daily-loss pause (until the next broker day) and peak-drawdown halt
    (until a manual reset). Persisted by the controller so restarts keep it."""
    day: str = ""                 # broker date YYYY-MM-DD
    day_start_equity: float = 0.0
    daily_paused: bool = False
    peak_equity: float = 0.0
    halted_dd: bool = False
    remote_paused: bool = False
    dirty: bool = False

    @classmethod
    def from_dict(cls, d: dict | None) -> "RiskState":
        d = d or {}
        known = {k: d[k] for k in ("day", "day_start_equity", "daily_paused", "peak_equity", "halted_dd",
                                   "remote_paused") if k in d}
        return cls(**known)

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("dirty")
        return d

    def update(self, broker_day: str, equity: float, daily_pct: float, dd_pct: float) -> list[str]:
        msgs: list[str] = []
        if equity <= 0:
            return msgs
        if broker_day != self.day:
            if self.daily_paused:
                msgs.append(f"New broker day {broker_day}: daily-loss pause cleared.")
            self.day, self.day_start_equity, self.daily_paused, self.dirty = broker_day, equity, False, True
        if equity > self.peak_equity:
            if self.peak_equity <= 0 or equity >= self.peak_equity * 1.0005:
                self.dirty = True
            self.peak_equity = equity
        if not self.halted_dd and self.peak_equity > 0 and equity <= self.peak_equity * (1 - dd_pct / 100.0):
            self.halted_dd, self.dirty = True, True
            msgs.append(f"PEAK DRAWDOWN HALT: equity {equity:.2f} <= {dd_pct:.2f}% below peak {self.peak_equity:.2f}. "
                        "Manual reset required (Reset drawdown halt).")
        if not self.daily_paused and self.day_start_equity > 0 and \
                equity <= self.day_start_equity * (1 - daily_pct / 100.0):
            self.daily_paused, self.dirty = True, True
            msgs.append(f"DAILY LOSS PAUSE: equity {equity:.2f} is {daily_pct:.2f}% below day start "
                        f"{self.day_start_equity:.2f}. Paused until next broker day.")
        return msgs
