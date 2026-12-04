"""A simulated broker with the same interface as MetaApiBroker: random gold prices, no network.

Used by PANEL_SIMULATE=1 (try the cloud panel without MetaApi) and by the tests.
In simulation:
  * the password "wrong" fails the broker login
  * a server name containing "real" or "live" is a real-money account
"""
from __future__ import annotations

import asyncio
import itertools
import math
import random
from datetime import datetime, timedelta, timezone

from .engine import OrderError
from .metaapi_broker import BrokerLoginError
from .strategy import Candle

BROKER_UTC_OFFSET = timedelta(hours=2)


def broker_clock() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None) + BROKER_UTC_OFFSET


def _bt(t: datetime) -> str:
    return t.strftime("%Y-%m-%d %H:%M:%S.000")


class SimBroker:
    def __init__(self, symbol: str, log=print, progress=lambda s: None, seed: int = 7, clock=broker_clock,
                 start_price: float = 2650.0, balance: float = 10000.0, connect_delay: float = 1.0):
        self.symbol = symbol
        self.log, self.progress = log, progress
        self.rnd = random.Random(seed)
        self.clock = clock
        self.px = start_price
        self.drift = 0.0
        self.spread = 0.20
        self.balance = balance
        self.connect_delay = connect_delay
        self.real = False
        self.login = 0
        self.server = ""
        self.account = None
        self.positions: list[dict] = []
        self._deals: list[dict] = []
        self._ids = itertools.count(5000)
        self.m1: dict[datetime, list[float]] = {}
        self._last: datetime | None = None
        self.opened = False
        self.closed_with_undeploy = None
        self.fail_orders = ""                      # tests: make the next order fail with this code

    @property
    def account_id(self) -> str | None:
        return self.account

    # ------------------------------------------------------------------ lifecycle
    async def open(self, login: str, password: str, server: str, account_id: str | None = None) -> None:
        self.progress("Starting your cloud MT5 terminal (simulated)...")
        await asyncio.sleep(self.connect_delay)
        if password == "wrong":
            self.log("authorization failed: the cloud terminal cannot log in to the broker")
            raise BrokerLoginError("The cloud MT5 terminal cannot log in to your broker. Check the account "
                                   "number, the trading (master) password and the server name.")
        if not password and not account_id:
            raise BrokerLoginError("This account is not on MetaApi yet. Enter its password.")
        self.login, self.server = int(login), server
        self.real = "real" in server.lower() or "live" in server.lower()
        self.account = account_id or f"sim-{login}"
        self._history()
        self.opened = True
        self.log("authorized: the cloud terminal is logged in to the broker (simulated)")

    async def close(self, undeploy: bool) -> None:
        self.opened = False
        self.closed_with_undeploy = undeploy

    async def undeploy_account(self, account_id: str) -> None:
        self.closed_with_undeploy = True

    async def remove_account(self, account_id: str) -> None:
        self.account = None

    # ------------------------------------------------------------------ market
    def _history(self) -> None:
        now = self.clock().replace(second=0, microsecond=0)
        t = now - timedelta(minutes=900)
        while t < now:
            o = self.px
            hi = lo = o
            for _ in range(6):                      # 10-second sub-steps
                self._walk(10)
                hi, lo = max(hi, self.px), min(lo, self.px)
            self.m1[t] = [o, hi, lo, self.px]
            t += timedelta(minutes=1)
        self._last = self.clock()

    def _walk(self, seconds: float) -> None:
        if self.rnd.random() < seconds / 600:         # a new trend regime every ~10 minutes
            self.drift = self.rnd.gauss(0, 0.004)
        self.px += self.drift * seconds + self.rnd.gauss(0, 0.07 * math.sqrt(seconds))

    def _advance(self) -> None:
        now = self.clock()
        if self._last is None:
            self._last = now
        secs = min((now - self._last).total_seconds(), 120)
        while secs >= 1:
            self._walk(1)
            self._tick(self._last + timedelta(seconds=1))
            self._last += timedelta(seconds=1)
            secs -= 1
        self.spread = round(self.rnd.uniform(0.12, 0.30), 2)

    def _tick(self, t: datetime) -> None:
        bar = t.replace(second=0, microsecond=0)
        b = self.m1.get(bar)
        if b is None:
            self.m1[bar] = [self.px, self.px, self.px, self.px]
        else:
            b[1], b[2], b[3] = max(b[1], self.px), min(b[2], self.px), self.px
        bid = round(self.px, 2)
        for p in list(self.positions):
            buy = p["type"] == "POSITION_TYPE_BUY"
            px = bid if buy else bid + self.spread
            if p.get("stopLoss") and ((buy and px <= p["stopLoss"]) or (not buy and px >= p["stopLoss"])):
                self._close(p, p["stopLoss"], "DEAL_REASON_SL", t)
            elif p.get("takeProfit") and ((buy and px >= p["takeProfit"]) or (not buy and px <= p["takeProfit"])):
                self._close(p, p["takeProfit"], "DEAL_REASON_TP", t)

    def _profit(self, p: dict, price: float) -> float:
        d = 1 if p["type"] == "POSITION_TYPE_BUY" else -1
        return round((price - p["openPrice"]) * d * p["volume"] * 100, 2)

    def _close(self, p: dict, price: float, reason: str, t: datetime) -> None:
        pr = self._profit(p, price)
        self.balance += pr - 3.5 * p["volume"]
        self.positions.remove(p)
        self._deals.append({"id": str(next(self._ids)), "type": "DEAL_TYPE_SELL" if p["type"] == "POSITION_TYPE_BUY"
                            else "DEAL_TYPE_BUY", "entryType": "DEAL_ENTRY_OUT", "symbol": self.symbol,
                            "magic": p["magic"], "brokerTime": _bt(t), "volume": p["volume"], "price": price,
                            "profit": pr, "commission": -3.5 * p["volume"], "swap": 0.0,
                            "positionId": str(p["id"]), "reason": reason})

    def snapshot(self) -> dict:
        if not self.opened:
            return {}
        self._advance()
        bid = round(self.px, 2)
        ask = round(bid + self.spread, 2)
        for p in self.positions:
            p["unrealizedProfit"] = self._profit(p, bid if p["type"] == "POSITION_TYPE_BUY" else ask)
        floating = sum(p["unrealizedProfit"] for p in self.positions)
        margin = sum(p["volume"] * bid * 100 / 100 for p in self.positions)
        equity = round(self.balance + floating, 2)
        return {
            "connected": True,
            "info": {"login": self.login, "server": self.server, "broker": "Simulated Broker", "currency": "USD",
                     "balance": round(self.balance, 2), "equity": equity, "margin": round(margin, 2),
                     "freeMargin": round(equity - margin, 2), "leverage": 100, "tradeAllowed": True,
                     "investorMode": False, "marginMode": "ACCOUNT_MARGIN_MODE_RETAIL_HEDGING",
                     "type": "ACCOUNT_TRADE_MODE_REAL" if self.real else "ACCOUNT_TRADE_MODE_DEMO"},
            "price": {"symbol": self.symbol, "bid": bid, "ask": ask, "brokerTime": _bt(self._last or self.clock()),
                      "profitTickValue": 1.0, "lossTickValue": 1.0},
            "spec": {"symbol": self.symbol, "tickSize": 0.01, "point": 0.01, "digits": 2, "stopsLevel": 0,
                     "minVolume": 0.01, "maxVolume": 100.0, "volumeStep": 0.01, "contractSize": 100.0,
                     "tradeMode": "SYMBOL_TRADE_MODE_FULL", "profitCurrency": "USD"},
            "positions": [dict(p) for p in self.positions],
            "orders": [],
        }

    async def candles(self, timeframe: str, limit: int) -> list[Candle]:
        self._advance()
        mins = {"1m": 1, "5m": 5}[timeframe]
        groups: dict[datetime, list] = {}
        for t in sorted(self.m1):
            k = t - timedelta(minutes=(t.hour * 60 + t.minute) % mins)
            o, h, l, c = self.m1[t]
            g = groups.get(k)
            groups[k] = [o, h, l, c] if g is None else [g[0], max(g[1], h), min(g[2], l), c]
        keys = sorted(groups)[-limit:]
        return [Candle(k, *(round(x, 2) for x in groups[k])) for k in keys]

    def deals(self) -> list[dict]:
        return list(self._deals)

    # ------------------------------------------------------------------ trading
    async def market_order(self, direction, volume, sl, tp, comment, client_id, slippage_points) -> dict:
        if self.fail_orders:
            code, self.fail_orders = self.fail_orders, ""
            raise OrderError(code, "simulated rejection")
        snap = self.snapshot()
        price = snap["price"]["ask"] if direction > 0 else snap["price"]["bid"]
        pid = next(self._ids)
        t = self._last or self.clock()
        self.positions.append({"id": pid, "type": "POSITION_TYPE_BUY" if direction > 0 else "POSITION_TYPE_SELL",
                               "symbol": self.symbol, "magic": 26120401, "volume": volume, "openPrice": price,
                               "stopLoss": sl, "takeProfit": tp, "brokerTime": _bt(t), "unrealizedProfit": 0.0,
                               "swap": 0.0, "comment": comment, "clientId": client_id})
        self._deals.append({"id": str(next(self._ids)), "type": "DEAL_TYPE_BUY" if direction > 0 else "DEAL_TYPE_SELL",
                            "entryType": "DEAL_ENTRY_IN", "symbol": self.symbol, "magic": 26120401,
                            "brokerTime": _bt(t), "volume": volume, "price": price, "profit": 0.0,
                            "commission": -3.5 * volume, "swap": 0.0, "positionId": str(pid),
                            "reason": "DEAL_REASON_EXPERT"})
        return {"position_id": str(pid), "order_id": str(pid), "code": "TRADE_RETCODE_DONE"}

    async def modify_position(self, position_id, sl, tp) -> None:
        for p in self.positions:
            if str(p["id"]) == str(position_id):
                p["stopLoss"], p["takeProfit"] = sl, tp
                return
        raise OrderError("TRADE_RETCODE_POSITION_CLOSED", "position not found")

    async def close_position(self, position_id) -> None:
        snap = self.snapshot()
        for p in self.positions:
            if str(p["id"]) == str(position_id):
                price = snap["price"]["bid"] if p["type"] == "POSITION_TYPE_BUY" else snap["price"]["ask"]
                self._close(p, price, "DEAL_REASON_EXPERT", self._last or self.clock())
                return
        raise OrderError("TRADE_RETCODE_POSITION_CLOSED", "position not found")

    async def margin(self, direction, volume, price) -> float | None:
        return volume * price * 100 / 100       # 1:100 leverage
