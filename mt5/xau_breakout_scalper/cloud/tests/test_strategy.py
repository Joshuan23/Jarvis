"""Unit tests for the ported strategy, sizing and risk rules (cloud/strategy.py)."""
from datetime import datetime, timedelta

import pytest

from cloud import strategy as S
from cloud.strategy import Candle

T0 = datetime(2026, 12, 1, 10, 0)


def flat(t, px, rng=0.2):
    return Candle(t, px, px + rng / 2, px - rng / 2, px)


def test_ema_matches_hand_calculation():
    v = S.ema_values([1.0, 2.0, 3.0], 3)          # alpha 0.5, seeded with the first close
    assert v == [1.0, 1.5, 2.25]


def test_atr_is_simple_average_of_true_ranges():
    bars = [Candle(T0 + timedelta(minutes=i), 10, 11, 9, 10) for i in range(15)]
    assert S.atr_last(bars, 14) == pytest.approx(2.0)
    gap = bars[:-1] + [Candle(T0 + timedelta(minutes=14), 13, 14, 12.5, 13.5)]   # gap up: TR uses prev close 10
    assert S.atr_last(gap, 14) == pytest.approx((13 * 2.0 + 4.0) / 14)
    assert S.atr_last(bars[:14], 14) is None


def test_session_window_and_wrap():
    assert S.in_session(datetime(2026, 1, 1, 9, 0), "09:00", "21:00")
    assert not S.in_session(datetime(2026, 1, 1, 21, 0), "09:00", "21:00")
    assert S.in_session(datetime(2026, 1, 1, 23, 30), "22:00", "02:00")
    assert S.in_session(datetime(2026, 1, 1, 1, 59), "22:00", "02:00")
    assert not S.in_session(datetime(2026, 1, 1, 2, 0), "22:00", "02:00")
    assert S.in_session(datetime(2026, 1, 1, 5, 0), "00:00", "00:00")


def m5_trend(end_open, n=120, up=True):
    """M5 candles ending with the bar that opens at end_open; closes rise (or fall) steadily."""
    out = []
    for i in range(n):
        t = end_open - timedelta(minutes=5 * (n - 1 - i))
        px = 2600 + (i if up else -i) * 0.5
        out.append(Candle(t, px, px + 0.3, px - 0.3, px))
    return out


def test_trend_uses_last_completed_m5_bar():
    m5 = m5_trend(T0 + timedelta(minutes=5))      # last bar 10:05 (closes 10:10)
    assert S.trend_at(m5, T0 + timedelta(minutes=7))[3].t == T0              # 10:07 -> bar 10:00
    assert S.trend_at(m5, T0 + timedelta(minutes=10))[3].t == T0 + timedelta(minutes=5)
    assert S.trend_at(m5, T0 + timedelta(minutes=4))[3].t == T0 - timedelta(minutes=5)
    assert S.trend_at(m5, T0 + timedelta(minutes=7))[0] == 1
    assert S.trend_at(m5_trend(T0, up=False), T0 + timedelta(minutes=5))[0] == -1
    assert S.trend_at(m5_trend(T0, n=30), T0 + timedelta(minutes=5))[0] == 0   # too little history


def m1_breakout(signal_open, signal_close, n=20, base=2650.0):
    bars = [flat(signal_open - timedelta(minutes=n - i), base) for i in range(n)]
    return bars + [Candle(signal_open, base, max(base, signal_close) + 0.05, min(base, signal_close) - 0.05,
                          signal_close)]


def test_long_and_short_signals():
    new_bar = T0 + timedelta(minutes=21)
    sig_open = new_bar - timedelta(minutes=1)
    up = m5_trend(T0 + timedelta(minutes=15))
    down = m5_trend(T0 + timedelta(minutes=15), up=False)
    sig, atr = S.evaluate_signal(m1_breakout(sig_open, 2650.5), up, new_bar, 10, True, True)
    assert sig == 1 and atr > 0
    assert S.evaluate_signal(m1_breakout(sig_open, 2649.5), down, new_bar, 10, True, True)[0] == -1
    # equal to the prior high is not a breakout (strictly greater)
    assert S.evaluate_signal(m1_breakout(sig_open, 2650.1), up, new_bar, 10, True, True)[0] == 0
    # against the trend: nothing
    assert S.evaluate_signal(m1_breakout(sig_open, 2650.5), down, new_bar, 10, True, True)[0] == 0
    # longs disabled
    assert S.evaluate_signal(m1_breakout(sig_open, 2650.5), up, new_bar, 10, False, True)[0] == 0


def test_forming_candle_is_ignored():
    new_bar = T0 + timedelta(minutes=21)
    m1 = m1_breakout(new_bar - timedelta(minutes=1), 2650.0)            # no breakout on the closed candle
    forming = Candle(new_bar, 2650, 2660, 2650, 2659)                    # huge move, still forming
    up = m5_trend(T0 + timedelta(minutes=15))
    assert S.evaluate_signal(m1 + [forming], up, new_bar, 10, True, True)[0] == 0


def test_stop_rounding():
    sl, tp = S.stops_for(1, 2650.00, 1.234, 1.5, 0.01, 2)
    assert (sl, tp) == (2648.76, 2651.85)                # SL rounded down (away), TP to nearest
    sl, tp = S.stops_for(-1, 2650.00, 1.234, 1.5, 0.01, 2)
    assert (sl, tp) == (2651.24, 2648.15)


def test_lot_sizing_rounds_down_and_includes_costs():
    # 0.25% of 10,000 = 25. Stop 2.00 x 100/lot = 200, slippage 2 x 0.05 x 100 = 10, commission 7 -> 217/lot
    r = S.calc_lots(2650.0, 2648.0, 10000, 10000, 0.25, 100.0, 7.0, 0.01, 100, 0.01)
    assert r.lots == 0.11 and r.per_lot_risk == pytest.approx(217.0)
    r = S.calc_lots(2650.0, 2648.0, 500, 500, 0.25, 100.0, 7.0, 0.01, 100, 0.01, currency="USD")
    assert r.lots == 0 and r.skip == "min_lot" and "min lot 0.01" in r.why
    # free margin: 90% of 200 = 180 at 2650/lot -> 0.06 (budget alone would allow 0.11)
    r = S.calc_lots(2650.0, 2648.0, 10000, 200, 0.25, 100.0, 7.0, 0.01, 100, 0.01, margin_per_lot=2650.0)
    assert r.lots == 0.06
    r = S.calc_lots(2650.0, 2648.0, 10000, 20, 0.25, 100.0, 7.0, 0.01, 100, 0.01, margin_per_lot=2650.0)
    assert r.lots == 0 and r.skip == "margin"
    assert S.calc_lots(2650.0, 2648.0, 10000, 10000, 0.25, 0.0, 7.0, 0.01, 100, 0.01).skip == "error"
    assert S.calc_lots(2650.0, 2648.0, 1e7, 1e7, 2.0, 100.0, 7.0, 0.01, 50, 0.01).lots == 50    # broker max


def test_volume_digits():
    assert S.volume_digits(0.01) == 2 and S.volume_digits(0.1) == 1 and S.volume_digits(1) == 0


def test_risk_state_daily_pause_and_drawdown_halt():
    r = S.RiskState()
    assert r.update("2026-12-01", 10000, 1.0, 6.0) == []
    assert r.day_start_equity == 10000 and r.peak_equity == 10000
    msgs = r.update("2026-12-01", 9900, 1.0, 6.0)                 # -1.0% exactly
    assert r.daily_paused and any("DAILY LOSS PAUSE" in m for m in msgs)
    msgs = r.update("2026-12-02", 9900, 1.0, 6.0)                 # next broker day clears the pause
    assert not r.daily_paused and r.day_start_equity == 9900 and "cleared" in msgs[0]
    r.update("2026-12-02", 10500, 1.0, 6.0)
    assert r.peak_equity == 10500
    r.update("2026-12-03", 10500 * 0.94, 1.0, 6.0)                # -6% from peak
    assert r.halted_dd
    r.update("2026-12-04", 10500, 1.0, 6.0)                       # a new day does NOT clear the halt
    assert r.halted_dd
    again = S.RiskState.from_dict(r.to_dict())                    # survives a restart
    assert again.halted_dd and again.peak_equity == 10500 and not again.dirty
