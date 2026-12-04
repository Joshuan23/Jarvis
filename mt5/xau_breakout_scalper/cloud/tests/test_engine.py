"""Engine tests against a scripted broker: exact candles, prices and broker clock, no network."""
import asyncio
from datetime import datetime, timedelta

import pytest

from cloud import engine as E
from cloud.engine import MAGIC, Engine, OrderError
from cloud.strategy import Candle

T0 = datetime(2026, 12, 1, 10, 0)
SETTINGS = {"symbol": "XAUUSD", "risk_percent": 0.25, "session_start": "09:00", "session_end": "21:00",
            "max_spread": 0.35, "commission_per_lot": 7.0, "daily_loss_percent": 1.0, "peak_dd_percent": 6.0,
            "breakout_bars": 10, "atr_stop_mult": 1.0, "reward_risk": 1.5, "time_exit_minutes": 10,
            "allow_longs": True, "allow_shorts": True}

# Status keys the panel UI reads (written by the EA's WriteStatus()).
EA_STATUS_KEYS = {"v", "ea_version", "state", "message", "launch_id", "updated_unix", "server_time", "connected",
                  "algo_allowed", "login", "server", "company", "trade_mode", "currency", "balance", "equity",
                  "margin", "free_margin", "symbol", "bid", "ask", "spread", "max_spread", "in_session",
                  "halted_dd", "daily_paused", "remote_paused", "day_start_equity", "peak_equity", "daily_limit_pct",
                  "peak_dd_limit_pct", "risk_pct", "live_enabled", "position", "today", "recent_trades", "counters",
                  "last_cmd_id", "last_cmd_result", "messages"}


def bt(t):
    return t.strftime("%Y-%m-%d %H:%M:%S.000")


class ScriptedBroker:
    def __init__(self):
        self.now = T0 + timedelta(seconds=30)
        self.bid, self.ask = 2650.00, 2650.20
        self.equity = 10000.0
        self.type = "ACCOUNT_TRADE_MODE_DEMO"
        self.margin_mode = "ACCOUNT_MARGIN_MODE_RETAIL_HEDGING"
        self.investor = False
        self.positions = []
        self.deals_list = []
        self.m1 = []
        self.m5 = []
        self.orders = []
        self.closes = []
        self.modifies = []
        self.fill_slip = 0.0
        self.reject = None
        self.candle_calls = 0

    def snapshot(self):
        return {"connected": True,
                "info": {"login": 123, "server": "Demo-1", "broker": "Test", "currency": "USD", "balance": 10000.0,
                         "equity": self.equity, "margin": 0.0, "freeMargin": self.equity, "tradeAllowed": True,
                         "investorMode": self.investor, "marginMode": self.margin_mode, "type": self.type},
                "price": {"bid": self.bid, "ask": self.ask, "brokerTime": bt(self.now), "lossTickValue": 1.0},
                "spec": {"tickSize": 0.01, "point": 0.01, "digits": 2, "stopsLevel": 0, "minVolume": 0.01,
                         "maxVolume": 100.0, "volumeStep": 0.01, "contractSize": 100.0,
                         "tradeMode": "SYMBOL_TRADE_MODE_FULL", "profitCurrency": "USD"},
                "positions": [dict(p) for p in self.positions], "orders": []}

    async def candles(self, tf, limit):
        self.candle_calls += 1
        return list(self.m1 if tf == "1m" else self.m5)[-limit:]

    async def market_order(self, direction, volume, sl, tp, comment, client_id, slippage_points):
        if self.reject:
            raise OrderError(self.reject, "rejected")
        self.orders.append(dict(direction=direction, volume=volume, sl=sl, tp=tp, comment=comment,
                                client_id=client_id, slippage=slippage_points))
        fill = (self.ask if direction > 0 else self.bid) + self.fill_slip * direction
        pid = 7000 + len(self.orders)
        self.positions.append({"id": pid, "symbol": "XAUUSD", "magic": MAGIC, "volume": volume,
                               "type": "POSITION_TYPE_BUY" if direction > 0 else "POSITION_TYPE_SELL",
                               "openPrice": round(fill, 2), "stopLoss": sl, "takeProfit": tp,
                               "brokerTime": bt(self.now), "unrealizedProfit": 0.0, "swap": 0.0})
        return {"position_id": str(pid)}

    async def modify_position(self, pid, sl, tp):
        self.modifies.append((pid, sl, tp))
        for p in self.positions:
            if str(p["id"]) == pid:
                p["stopLoss"], p["takeProfit"] = sl, tp

    async def close_position(self, pid):
        self.closes.append(pid)
        self.positions = [p for p in self.positions if str(p["id"]) != pid]

    async def margin(self, direction, volume, price):
        return volume * price            # 1:100 on a 100 oz contract

    def deals(self):
        return list(self.deals_list)


def uptrend_m5(last_open, n=120):
    return [Candle(last_open - timedelta(minutes=5 * (n - 1 - i)), 2600 + i * 0.5, 2600 + i * 0.5 + 0.3,
                   2600 + i * 0.5 - 0.3, 2600 + i * 0.5) for i in range(n)]


def downtrend_m5(last_open, n=120):
    return [Candle(c.t, 2700 - (c.open - 2600), 2700 - (c.open - 2600) + 0.3, 2700 - (c.open - 2600) - 0.3,
                   2700 - (c.close - 2600)) for c in uptrend_m5(last_open, n)]


def m1_with_signal(signal_open, close, n=30, base=2650.0):
    """Flat 2649.50-2650.50 candles (true range 1.00); the last one (opening at signal_open) closes at `close`."""
    bars = [Candle(signal_open - timedelta(minutes=n - i), base, base + 0.5, base - 0.5, base) for i in range(n)]
    return bars + [Candle(signal_open, base, max(base, close) + 0.05, min(base, close) - 0.05, close)]


def make(broker=None, live=False, settings=None, risk=None):
    b = broker or ScriptedBroker()
    saved = {}
    eng = Engine(b, dict(SETTINGS, **(settings or {})), live, risk, lambda d: saved.update(d), "abcdef0123456789",
                 retry_delay=0)
    eng._cmds = asyncio.Queue()
    return eng, b, saved


def run(coro):
    return asyncio.run(coro)


async def start(eng, b):
    await eng.step()                 # first full snapshot: running, current candle skipped
    assert eng.state == "running"


async def to_signal(eng, b, close=2651.00, m5=None):
    """Move the clock to 10:21:01 with a closed signal candle at 10:20."""
    b.m5 = m5 if m5 is not None else uptrend_m5(T0 + timedelta(minutes=15))
    b.m1 = m1_with_signal(T0 + timedelta(minutes=20), close)
    b.now = T0 + timedelta(minutes=21, seconds=1)
    b.bid, b.ask = close, close + 0.20
    await eng.step()


def test_long_entry_sizing_stops_and_reanchor():
    async def go():
        eng, b, saved = make()
        b.now = T0 + timedelta(minutes=20, seconds=30)
        await start(eng, b)
        b.fill_slip = 0.05                               # filled 5 cents worse than the quote
        await to_signal(eng, b)
        assert len(b.orders) == 1
        o = b.orders[0]
        assert o["direction"] == 1
        # ATR(14) over the last 14 candles: 13 x 1.00 + the signal candle's TR (2651.05 - 2649.95 = 1.10)
        dist = (13 * 1.0 + 1.10) / 14
        entry = 2651.20
        assert o["sl"] == pytest.approx(round(int((entry - dist) * 100 + 1e-9) / 100, 2))
        # risk 25 USD / (dist*100 + 2*0.05*100 + 7) per lot, rounded down to 0.01
        assert o["volume"] == pytest.approx(int(25 / (dist * 100 + 10 + 7) * 100) / 100)
        assert o["slippage"] == 30 and len(o["comment"]) + len(o["client_id"]) <= 26
        assert o["volume"] == 0.21
        # re-anchored to the fill (2651.25): SL/TP keep the planned distance
        pid, sl, tp = b.modifies[0]
        assert (sl, tp) == (2650.24, 2652.76)
        assert eng.counters["signals"] == 1 and eng.counters["entries"] == 1
        eng.publish()
        st = eng.status
        assert EA_STATUS_KEYS <= set(st)
        assert st["position"]["dir"] == 1 and st["position"]["seconds_to_time_exit"] == 600
        assert st["state"] == "running" and st["trade_mode"] == "demo" and st["connected"]
    run(go())


def test_no_entry_on_first_partial_candle_and_one_position_only():
    async def go():
        eng, b, _ = make()
        b.m5 = uptrend_m5(T0 + timedelta(minutes=15))
        b.m1 = m1_with_signal(T0 + timedelta(minutes=20), 2651.00)
        b.now = T0 + timedelta(minutes=21, seconds=40)    # bot starts mid-candle
        b.bid, b.ask = 2651.00, 2651.20
        await start(eng, b)
        assert b.orders == [] and b.candle_calls == 0
        await to_signal(eng, b)                          # same clock minute: still nothing
        assert b.orders == []
        b.m1 = m1_with_signal(T0 + timedelta(minutes=21), 2651.00)
        b.now = T0 + timedelta(minutes=22, seconds=1)
        await eng.step()
        assert len(b.orders) == 1
        b.m1 = m1_with_signal(T0 + timedelta(minutes=22), 2651.10)
        b.now = T0 + timedelta(minutes=23, seconds=1)
        await eng.step()
        assert len(b.orders) == 1                        # a position is open: no second entry
    run(go())


def test_short_entry_in_downtrend():
    async def go():
        eng, b, _ = make()
        b.now = T0 + timedelta(minutes=20, seconds=30)
        await start(eng, b)
        await to_signal(eng, b, close=2649.00, m5=downtrend_m5(T0 + timedelta(minutes=15)))
        assert len(b.orders) == 1 and b.orders[0]["direction"] == -1
        assert b.orders[0]["sl"] > 2649.00 > b.orders[0]["tp"]
    run(go())


def test_spread_filter_and_session_filter():
    async def go():
        eng, b, _ = make()
        b.now = T0 + timedelta(minutes=20, seconds=30)
        await start(eng, b)
        b.m5 = uptrend_m5(T0 + timedelta(minutes=15))
        b.m1 = m1_with_signal(T0 + timedelta(minutes=20), 2651.00)
        b.now = T0 + timedelta(minutes=21, seconds=1)
        b.bid, b.ask = 2651.00, 2651.40                  # spread 0.40 > 0.35
        await eng.step()
        assert b.orders == [] and eng.counters["skip_spread"] == 1 and eng.pending == 0

        eng2, b2, _ = make(settings={"session_start": "11:00", "session_end": "21:00"})
        b2.now = T0 + timedelta(minutes=20, seconds=30)
        await start(eng2, b2)
        await to_signal(eng2, b2)
        assert b2.orders == [] and eng2.counters["signals"] == 0
    run(go())


def test_time_exit_after_ten_minutes():
    async def go():
        eng, b, _ = make()
        b.now = T0 + timedelta(minutes=20, seconds=30)
        await start(eng, b)
        await to_signal(eng, b)
        assert len(b.positions) == 1
        b.now = T0 + timedelta(minutes=31, seconds=0)    # opened 10:21:01 -> 9 min 59 s
        await eng.step()
        assert b.closes == []
        b.now = T0 + timedelta(minutes=31, seconds=1)
        await eng.step()
        assert len(b.closes) == 1 and eng.counters["time_exits"] == 1
    run(go())


def test_daily_loss_pause_closes_and_blocks_and_is_saved():
    async def go():
        eng, b, saved = make()
        b.now = T0 + timedelta(minutes=20, seconds=30)
        await start(eng, b)
        await to_signal(eng, b)
        assert len(b.positions) == 1
        b.equity = 9899.0                                # -1.01% on the day
        b.now += timedelta(seconds=5)
        await eng.step()
        assert eng.risk.daily_paused and len(b.closes) == 1 and saved["daily_paused"] is True
        b.m1 = m1_with_signal(T0 + timedelta(minutes=21), 2651.30)
        b.now = T0 + timedelta(minutes=22, seconds=1)
        await eng.step()
        assert len(b.orders) == 1                        # no new entries while paused
    run(go())


def test_drawdown_halt_persists_until_reset_command():
    async def go():
        eng, b, saved = make(risk={"day": "2026-12-01", "day_start_equity": 10000, "peak_equity": 10700,
                                   "halted_dd": False, "daily_paused": False, "remote_paused": False})
        b.now = T0 + timedelta(minutes=20, seconds=30)
        await start(eng, b)
        assert eng.risk.halted_dd                         # 10000 <= 10700 * 0.94
        await to_signal(eng, b)
        assert b.orders == []
        eng.submit("1a", "reset_dd")
        await eng.process_commands()
        assert not eng.risk.halted_dd and eng.risk.peak_equity == 10000 and saved["halted_dd"] is False
        assert eng.last_cmd_id == "1a" and "peak reset" in eng.last_cmd_result
        eng.submit("1a", "reset_dd")                      # duplicate id is ignored
        await eng.process_commands()
        assert sum("peak reset" in m for m in eng.msgs) == 1
    run(go())


def test_pause_resume_close_commands():
    async def go():
        eng, b, _ = make()
        b.now = T0 + timedelta(minutes=20, seconds=30)
        await start(eng, b)
        eng.submit("c1", "pause")
        await eng.process_commands()
        await to_signal(eng, b)
        assert b.orders == [] and eng.risk.remote_paused
        eng.submit("c2", "resume")
        await eng.process_commands()
        b.m1 = m1_with_signal(T0 + timedelta(minutes=21), 2651.00)
        b.now = T0 + timedelta(minutes=22, seconds=1)
        await eng.step()
        assert len(b.orders) == 1
        eng.submit("c3", "close_all")
        await eng.process_commands()
        assert b.positions == [] and eng.last_cmd_result == "Positions closed"
    run(go())


def test_real_account_refused_without_live_opt_in():
    async def go():
        b = ScriptedBroker()
        b.type = "ACCOUNT_TRADE_MODE_REAL"
        eng, _, _ = make(b)
        await eng.step()
        assert eng.state == "refused_live" and "live trading was not enabled" in eng.message
        await eng.run(asyncio.Event())                   # returns at once, places nothing
        assert b.orders == [] and eng.status["state"] == "refused_live"
        eng2, _, _ = make(ScriptedBroker(), live=True)
        eng2.b.type = "ACCOUNT_TRADE_MODE_REAL"
        await eng2.step()
        assert eng2.state == "running" and eng2.trade_mode() == "real"
    run(go())


def test_order_rejection_investor_password_and_netting_block():
    async def go():
        eng, b, _ = make()
        b.now = T0 + timedelta(minutes=20, seconds=30)
        await start(eng, b)
        b.reject = "TRADE_RETCODE_NO_MONEY"
        await to_signal(eng, b)
        assert eng.counters["order_failures"] == 1 and any("Order failed" in m for m in eng.msgs)

        eng2, b2, _ = make()
        b2.investor = True
        b2.now = T0 + timedelta(minutes=20, seconds=30)
        await start(eng2, b2)
        await to_signal(eng2, b2)
        assert b2.orders == []
        eng2.publish()
        assert eng2.status["algo_allowed"] is False and eng2.status["investor_mode"] is True

        eng3, b3, _ = make()
        b3.margin_mode = "ACCOUNT_MARGIN_MODE_RETAIL_NETTING"
        b3.positions = [{"id": 1, "symbol": "XAUUSD", "magic": 0, "type": "POSITION_TYPE_BUY", "volume": 1,
                         "openPrice": 2600, "brokerTime": bt(T0)}]
        b3.now = T0 + timedelta(minutes=20, seconds=30)
        await start(eng3, b3)
        await to_signal(eng3, b3)
        assert b3.orders == []                           # someone else's position on a netting account
    run(go())


def test_recent_trades_and_today_from_deals():
    async def go():
        eng, b, _ = make()
        b.now = T0 + timedelta(hours=2)
        d = lambda **k: dict({"symbol": "XAUUSD", "magic": MAGIC, "commission": -0.35, "swap": 0.0}, **k)  # noqa
        b.deals_list = [
            d(type="DEAL_TYPE_BUY", entryType="DEAL_ENTRY_IN", positionId="1", volume=0.1, profit=0.0,
              brokerTime=bt(T0 - timedelta(days=1))),
            d(type="DEAL_TYPE_SELL", entryType="DEAL_ENTRY_OUT", positionId="1", volume=0.1, profit=12.0,
              brokerTime=bt(T0 - timedelta(days=1) + timedelta(minutes=3)), reason="DEAL_REASON_TP"),
            d(type="DEAL_TYPE_SELL", entryType="DEAL_ENTRY_IN", positionId="2", volume=0.2, profit=0.0,
              brokerTime=bt(T0)),
            d(type="DEAL_TYPE_BUY", entryType="DEAL_ENTRY_OUT", positionId="2", volume=0.2, profit=-20.0,
              brokerTime=bt(T0 + timedelta(minutes=10)), reason="DEAL_REASON_EXPERT"),
            d(type="DEAL_TYPE_BUY", entryType="DEAL_ENTRY_IN", positionId="3", volume=1.0, profit=0, magic=0,
              brokerTime=bt(T0)),                                    # manual trade: not ours
            d(type="DEAL_TYPE_SELL", entryType="DEAL_ENTRY_OUT", positionId="3", volume=1.0, profit=99, magic=0,
              brokerTime=bt(T0 + timedelta(minutes=1))),
        ]
        await start(eng, b)
        eng.publish()
        st = eng.status
        assert [t["exit"] for t in st["recent_trades"]] == ["EA", "TP"]
        assert st["recent_trades"][0] == {"close_time": "2026.12.01 10:10:00", "dir": -1, "volume": 0.2,
                                          "net": -20.7, "exit": "EA"}
        assert st["today"] == {"trades": 1, "net": -20.7}
    run(go())


def test_loop_survives_errors_then_gives_up():
    class Boom(ScriptedBroker):
        def snapshot(self):
            raise RuntimeError("socket closed")

    async def go():
        eng, b, _ = make(Boom())
        E.LOOP_SECONDS, old = 0, E.LOOP_SECONDS
        try:
            with pytest.raises(RuntimeError):
                await eng.run(asyncio.Event())
        finally:
            E.LOOP_SECONDS = old
        assert sum("socket closed" in m for m in eng.msgs) >= 19
    run(go())
