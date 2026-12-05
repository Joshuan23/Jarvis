import math
from pathlib import Path

import numpy as np
import pytest

from jarvis.crypto import paper as paper_mod
from jarvis.crypto.backtest import FEE_LEVELS, Fees, Position, Trade, simulate, stats
from jarvis.crypto.indicators import Bars, new_york_clock, resample
from jarvis.crypto.paper import BotSettings, PaperBot
from jarvis.crypto.strategies import STRATEGIES, build


def random_walk(n=3000, minutes=15, seed=7, start_ms=1_780_000_000_000):
    rng = np.random.default_rng(seed)
    step = minutes * 60_000
    t = start_ms // step * step + np.arange(n) * step
    ret = rng.normal(0, 0.004, n) + 0.002 * np.sin(np.arange(n) / 40)  # some swings so setups appear
    c = 100 * np.exp(np.cumsum(ret))
    o = np.r_[c[0], c[:-1]]
    wick = np.abs(rng.normal(0, 0.002, n)) * c
    h = np.maximum(o, c) + wick
    l = np.minimum(o, c) - wick
    v = rng.uniform(50, 150, n)
    return Bars(t.astype(np.int64), o, h, l, c, v, minutes, "TEST")


# ── position rules ────────────────────────────────────────────────────

def test_stop_wins_when_bar_hits_stop_and_target():
    p = Position(1, 100, 99, 102, max_hold=10)
    assert p.update(100, 103, 98.5, 101) == (99, "stop")


def test_target_needs_trade_through():
    p = Position(1, 100, 99, 102, max_hold=10)
    assert p.update(100, 102, 99.5, 101.5) is None       # touched, not through
    assert p.update(101.5, 102.01, 101, 102) == (102, "target")


def test_gap_through_stop_fills_at_open():
    p = Position(-1, 100, 101, 98, max_hold=10)
    assert p.update(100, 100.5, 99.5, 100) is None
    assert p.update(101.7, 102, 101.5, 101.8) == (101.7, "stop")


def test_time_exit_and_exit_signal():
    p = Position(1, 100, 90, math.nan, max_hold=2)
    assert p.update(100, 101, 99, 100.5) is None
    assert p.update(100.5, 101, 99, 100.8) == (100.8, "time")
    q = Position(1, 100, 90, math.nan, max_hold=50)
    assert q.update(100, 101, 99, 100.5, exit_signal=True) is None
    assert q.update(100.7, 101, 99, 100.5) == (100.7, "signal")


def test_limit_fill_bar_ignores_target_but_not_stop():
    p = Position(1, 100, 99, 101, max_hold=10)
    p.limit_fill_bar = True
    assert p.update(100.5, 101.5, 99.8, 100.2) is None    # high above target, but maybe before the fill
    assert p.update(100.2, 101.2, 100, 101) == (101, "target")
    q = Position(1, 100, 99, 101, max_hold=10)
    q.limit_fill_bar = True
    assert q.update(100.5, 101.5, 98.9, 99.5) == (99, "stop")


def test_position_round_trips_through_dict():
    p = Position(-1, 50, 52, 46, max_hold=7, be_at_r=1.0)
    p.update(50, 50.5, 49, 49.5)
    q = Position.from_dict(p.to_dict())
    assert q.to_dict() == p.to_dict()


# ── fees ──────────────────────────────────────────────────────────────

def test_fee_math_long_target_and_stop():
    fees = Fees(maker=0.001, taker=0.002, slippage=0.0005)
    win = Trade("X", 1, 0, 1, 100.0, 102.0, 99.0, 102.0, "target", 3)
    pnl, e = win.pnl_per_unit(fees)
    assert e == pytest.approx(100.05)
    assert pnl == pytest.approx((102 - 100.05) - (100.05 * 0.002 + 102 * 0.001))
    loss = Trade("X", 1, 0, 1, 100.0, 99.0, 99.0, 102.0, "stop", 3, maker_entry=True)
    pnl, e = loss.pnl_per_unit(fees)
    assert e == 100.0
    x = 99.0 * (1 - 0.0005)
    assert pnl == pytest.approx((x - 100) - (100 * 0.001 + x * 0.002))
    r, _ = loss.net(fees)
    assert r < -1  # fees make a stopped trade cost more than 1R


def test_stats_on_known_trades():
    fees = Fees(0, 0, 0)
    trades = [Trade("X", 1, 0, i * 1000 + 1, 100.0, 102.0, 99.0, 102.0, "target", 1) for i in range(3)]
    trades.append(Trade("X", 1, 0, 9999, 100.0, 99.0, 99.0, 102.0, "stop", 1))
    st = stats(trades, fees, days=1)
    assert st["trades"] == 4
    assert st["win_rate"] == 0.75
    assert st["total_r"] == pytest.approx(5.0)
    assert st["profit_factor"] == pytest.approx(6.0)


# ── data plumbing ─────────────────────────────────────────────────────

def test_resample_aggregates_ohlcv():
    b = random_walk(60, minutes=1, start_ms=1_780_000_200_000)
    r = resample(b, 5)
    first = b.t // 300_000 == r.t[0] // 300_000
    assert r.o[0] == b.o[first][0]
    assert r.h[0] == b.h[first].max()
    assert r.l[0] == b.l[first].min()
    assert r.c[0] == b.c[first][-1]
    assert r.v[0] == pytest.approx(b.v[first].sum())


def test_new_york_clock_handles_daylight_saving():
    summer = 1_782_912_600_000  # 2026-07-01 13:30 UTC = 09:30 EDT
    winter = 1_796_135_400_000  # 2026-12-01 14:30 UTC = 09:30 EST
    mins, _, wd = new_york_clock(np.array([summer, winter]))
    assert mins.tolist() == [570, 570]
    assert wd.tolist() == [2, 1]  # Wednesday, Tuesday


# ── strategies never look ahead ───────────────────────────────────────

@pytest.mark.parametrize("key", list(STRATEGIES))
def test_signals_do_not_use_future_bars(key):
    b = random_walk(1500, minutes=5)
    params = STRATEGIES[key].grid[0]
    full = build(key, **params).signals(b)
    for k in (700, 1001, 1350, 1499):
        part = build(key, **params).signals(b.slice(0, k + 1))
        assert part.side[k] == full.side[k], f"{key}: signal at bar {k} changed when future bars were removed"
        if part.side[k]:
            assert part.stop[k] == pytest.approx(full.stop[k])


def test_simulate_one_position_at_a_time_and_limit_entries():
    b = random_walk(2000, minutes=15)
    sig = build("ema_pullback").signals(b)
    for entry in ("market", "limit"):
        trades = simulate(b, sig, entry=entry)
        assert trades, entry
        for a, z in zip(trades, trades[1:]):
            assert z.entry_t >= a.exit_t - b.minutes * 60_000  # no overlap
        assert all(t.maker_entry == (entry == "limit") for t in trades)


# ── the live bot trades exactly like the backtest ─────────────────────

@pytest.mark.parametrize("key,params", [
    ("ict_sweep", dict(pivot=3, min_confl=2, kill_only=False, min_rr=2.0)),
    ("ema_pullback", dict(fast_slow=(9, 21), stop="atr", rr=1.5)),
])
def test_paper_bot_matches_backtest(tmp_path: Path, monkeypatch, key, params):
    b = random_walk(2600, minutes=15)
    step = 15 * 60_000

    def candles(product, minutes, count, now_ms=None):
        k = int(np.searchsorted(b.t, now_ms // step * step))
        return b.slice(max(0, k - count), k)

    monkeypatch.setitem(paper_mod.MARKETS, "TEST", ("TEST", "TEST"))
    strat = build(key, **params)
    s = BotSettings(strategy=key, params=strat.params, timeframe=15, entry="limit", coins=["TEST"],
                    daily_loss_limit_pct=1000, history_bars=1000)
    bot = PaperBot(s, state_path=tmp_path / "state.json", candles=candles, price=lambda p: math.nan)
    start = 1200
    for k in range(start, len(b)):
        bot.step_coin("TEST", int(b.t[k]) + 5_000)  # bar k is forming; bars < k are closed
    live = [(t["entry_t"], t["exit_t"], t["side"], t["reason"], round(t["exit"], 9)) for t in bot.state["trades"]]
    first_bar = int(b.t[start - 1])
    bt = [(t.entry_t, t.exit_t, t.side, t.reason, round(t.exit, 9))
          for t in simulate(b, strat.signals(b), entry="limit", start=start - 1)  # both start flat here
          if t.entry_t > first_bar and t.reason != "end"]
    bt = [x for x in bt if x[1] <= int(b.t[-1])]
    assert live, "no trades in the replay"
    assert live == bt[:len(live)]
    assert len(bt) - len(live) <= 1


def test_paper_bot_sizing_pnl_and_persistence(tmp_path: Path, monkeypatch):
    monkeypatch.setitem(paper_mod.MARKETS, "TEST", ("TEST", "TEST"))
    s = BotSettings(strategy="ict_sweep", coins=["TEST"], start_balance=1000, risk_pct=1.0, max_leverage=100,
                    fee_level="perps")
    bot = PaperBot(s, state_path=tmp_path / "state.json", candles=None, price=None)
    rec = bot._open("TEST", 1, 100.0, 98.0, 104.0, 0, True)
    assert rec["qty"] == pytest.approx(1000 * 0.01 / 2)  # risk $10 over a $2 stop
    row = bot._close("TEST", rec, 98.0, "stop", 60_000)
    fees = FEE_LEVELS["perps"]
    expected = (98 * (1 - fees.slippage) - 100) * 5 - (100 * fees.maker + 98 * (1 - fees.slippage) * fees.taker) * 5
    assert row["pnl"] == pytest.approx(expected, abs=0.01)
    bot.save()
    again = PaperBot(s, state_path=tmp_path / "state.json", candles=None, price=None)
    assert again.state["balance"] == pytest.approx(1000 + expected)
    assert again.status(live_prices=False)["trade_count"] == 1


def test_daily_loss_limit_blocks_new_trades(tmp_path: Path, monkeypatch):
    monkeypatch.setitem(paper_mod.MARKETS, "TEST", ("TEST", "TEST"))
    s = BotSettings(coins=["TEST"], start_balance=1000, daily_loss_limit_pct=2.0)
    bot = PaperBot(s, state_path=tmp_path / "state.json")
    assert bot._can_open()
    bot.state["day"]["realized"] = -25.0
    assert not bot._can_open()
    bot.set_paused(False)
    bot.state["day"]["realized"] = 0.0
    bot.set_paused(True)
    assert not bot._can_open()


def test_paper_bot_honours_breakeven_stop(tmp_path: Path, monkeypatch):
    b = random_walk(2600, minutes=15, seed=11)
    step = 15 * 60_000

    def candles(product, minutes, count, now_ms=None):
        k = int(np.searchsorted(b.t, now_ms // step * step))
        return b.slice(max(0, k - count), k)

    monkeypatch.setitem(paper_mod.MARKETS, "TEST", ("TEST", "TEST"))
    params = dict(pivot=3, min_confl=2, kill_only=False, min_rr=2.0, be_at_r=1.0)
    strat = build("ict_sweep", **params)
    s = BotSettings(strategy="ict_sweep", params=strat.params, timeframe=15, entry="limit", coins=["TEST"],
                    daily_loss_limit_pct=1000, history_bars=1000)
    bot = PaperBot(s, state_path=tmp_path / "state.json", candles=candles, price=lambda p: math.nan)
    start = 1200
    for k in range(start, len(b)):
        bot.step_coin("TEST", int(b.t[k]) + 5_000)
    live = [(t["entry_t"], t["exit_t"], t["reason"], round(t["exit"], 9)) for t in bot.state["trades"]]
    bt = [(t.entry_t, t.exit_t, t.reason, round(t.exit, 9))
          for t in simulate(b, strat.signals(b), entry="limit", start=start - 1)
          if t.entry_t > int(b.t[start - 1]) and t.reason != "end" and t.exit_t <= int(b.t[-1])]
    assert any(abs(t.exit - t.entry) < 1e-9 for t in simulate(b, strat.signals(b), entry="limit")), \
        "expected some trades stopped out at breakeven"
    assert live and live == bt[:len(live)]


def test_coinbase_builds_four_hour_candles_from_hourly(monkeypatch):
    import json as _json
    from urllib.parse import parse_qs, urlparse
    from jarvis.crypto import data

    def fake_get(url, timeout=20.0):
        q = parse_qs(urlparse(url).query)
        gran = int(q["granularity"][0])
        to_ms = lambda s: int(np.datetime64(s.rstrip("Z"), "ms").astype(np.int64))  # noqa: E731
        a, z = to_ms(q["start"][0]), to_ms(q["end"][0])
        rows = []
        for t in range(a, z + 1, gran * 1000):
            px = 100 + (t // 3_600_000) % 7      # deterministic price per hour
            rows.append([t // 1000, px - 1, px + 1, px, px + 0.5, 10])
        return _json.dumps(rows[::-1]).encode()

    monkeypatch.setattr(data, "_get", fake_get)
    now = 1_796_400_000_000 + 2 * 3_600_000 + 123  # 2 hours into a 4-hour candle
    b = data.coinbase_candles("BTC-USD", 240, 10, now_ms=now)
    assert b.minutes == 240 and len(b) == 10
    assert (b.t % 14_400_000 == 0).all()
    assert b.t[-1] + 14_400_000 <= now          # the forming 4-hour candle is left out
    first_hour = b.t[-1]
    assert b.o[-1] == 100 + (first_hour // 3_600_000) % 7
    assert b.c[-1] == 100 + ((first_hour + 3 * 3_600_000) // 3_600_000) % 7 + 0.5


def test_orb_poi_limit_waits_at_the_poi_and_paper_bot_matches(tmp_path: Path, monkeypatch):
    b = random_walk(9000, minutes=5, seed=5)
    strat = build("orb_poi", open_min=570, range_min=15, poi="fvg", rr=2.0)
    sig = strat.signals(b)
    trades = simulate(b, sig, entry="limit")
    assert trades, "no ORB+POI trades in the sample"
    for t in trades:  # every fill is at the POI price of its signal, never at the signal close
        i = int(np.searchsorted(b.t, t.entry_t)) - 1
        k = max(j for j in np.flatnonzero(sig.side) if j <= i)
        assert t.entry == pytest.approx(sig.entry_price[k])

    step = 5 * 60_000

    def candles(product, minutes, count, now_ms=None):
        k = int(np.searchsorted(b.t, now_ms // step * step))
        return b.slice(max(0, k - count), k)

    monkeypatch.setitem(paper_mod.MARKETS, "TEST", ("TEST", "TEST"))
    s = BotSettings(strategy="orb_poi", params=strat.params, timeframe=5, entry="limit", coins=["TEST"],
                    daily_loss_limit_pct=1000, history_bars=1000)
    bot = PaperBot(s, state_path=tmp_path / "state.json", candles=candles, price=lambda p: math.nan)
    start = 1500
    for k in range(start, len(b)):
        bot.step_coin("TEST", int(b.t[k]) + 5_000)
    live = [(t["entry_t"], t["exit_t"], t["reason"], round(t["exit"], 9)) for t in bot.state["trades"]]
    bt = [(t.entry_t, t.exit_t, t.reason, round(t.exit, 9))
          for t in simulate(b, sig, entry="limit", start=start - 1)
          if t.entry_t > int(b.t[start - 1]) and t.reason != "end" and t.exit_t <= int(b.t[-1])]
    assert live and live == bt[:len(live)]


def test_gold_bot_trades_gold_hours_like_the_backtest(tmp_path: Path):
    from jarvis.crypto.gold import SETUP, market_hours_only

    h = random_walk(26000, minutes=60, seed=3)   # hourly prices around the clock, like Coinbase's PAXG
    hour = 3_600_000
    clock = {"now": 0}

    def candles(product, minutes, count, now_ms=None):
        assert minutes == 60
        k = int(np.searchsorted(h.t, now_ms // hour * hour))
        return h.slice(max(0, k - count), k)

    def price(product):  # a market order placed right after a candle closes fills at the next open
        return float(h.o[int(np.searchsorted(h.t, clock["now"] // hour * hour))])

    s = BotSettings.gold_from_env()
    assert (s.coins, s.fee_level, s.market_hours, s.timeframe) == (["GOLD"], "cfd", "gold", 240)
    s.daily_loss_limit_pct = 1000
    bot = PaperBot(s, state_path=tmp_path / "gold.json", candles=candles, price=price)
    start = 8000
    for k in range(start, len(h)):
        if h.t[k] % (4 * hour) == 0:             # 4-hour candles close on these hours
            clock["now"] = int(h.t[k]) + 5_000
            bot.step_coin("GOLD", clock["now"])

    b4 = resample(market_hours_only(h), 240)
    j0 = int(np.searchsorted(b4.t + 240 * 60_000, int(h.t[start]), side="right")) - 1  # the bot's first candle
    sig = build(SETUP["strategy"], **SETUP["params"]).signals(b4)
    bt = [(t.side, round(t.entry, 9), t.exit_t, t.reason, round(t.exit, 9))
          for t in simulate(b4, sig, entry="market", start=j0)
          if t.entry_t > int(b4.t[j0]) and t.reason != "end" and t.exit_t <= int(h.t[-1])]
    live = [(t["side"], round(t["entry"], 9), t["exit_t"], t["reason"], round(t["exit"], 9))
            for t in bot.state["trades"]]
    assert len(live) >= 10
    assert live == bt[:len(live)] and len(bt) - len(live) <= 1


def test_gold_signal_at_the_friday_close_fills_at_sunday_open(tmp_path: Path):
    from datetime import datetime, timezone

    from jarvis.crypto.indicators import gold_market_open
    from jarvis.crypto.strategies import _empty

    h = random_walk(3000, minutes=60, seed=3)
    hour = 3_600_000

    def candles(product, minutes, count, now_ms=None):
        k = int(np.searchsorted(h.t, now_ms // hour * hour))
        return h.slice(max(0, k - count), k)

    def buy_on_last_candle(b):
        sig = _empty(len(b), 240)
        sig.side[-1], sig.stop[-1], sig.target[-1] = 1, b.c[-1] * 0.5, b.c[-1] * 2
        return sig

    s = BotSettings.gold_from_env()
    s.history_bars = 300
    bot = PaperBot(s, state_path=tmp_path / "gold.json", candles=candles,
                   price=lambda p: pytest.fail("gold is shut: there is no live price to trade at"))
    bot.strategy.signals = buy_on_last_candle
    saturday = next(int(t) for t in h.t[2000:] if t % (24 * hour) == 0
                    and datetime.fromtimestamp(t / 1000, timezone.utc).weekday() == 5)
    bot.step_coin("GOLD", saturday + 5_000)          # Friday's last candle has just closed
    pend = bot.state["coins"]["GOLD"]["pending"]
    assert pend and pend["market"] and bot.state["coins"]["GOLD"]["position"] is None
    assert bot.status(live_prices=False)["pending"][0]["market"]
    reopen = next(k for k in range(len(h)) if h.t[k] > saturday and gold_market_open(h.t[k:k + 1])[0])
    monday = saturday + 2 * 24 * hour
    bot.step_coin("GOLD", monday + 5_000)            # the first candle of the new week has closed
    pos = bot.state["coins"]["GOLD"]["position"]
    assert pos and pos["entry"] == pytest.approx(h.o[reopen])     # the open of the first hour gold trades again
