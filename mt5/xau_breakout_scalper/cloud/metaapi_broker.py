"""Broker adapter for MetaApi (metaapi.cloud): a hosted MetaTrader 5 terminal reached over an API.

Written against metaapi-cloud-sdk 29.1.1 (pinned in requirements.txt). The method names and
fields used here were taken from that package's source code; tests/test_contract.py checks
them against the installed SDK. It has NOT been run against a live MetaApi account yet.

What happens on open():
  1. find the MetaApi account with this MT5 login + server (or create it: the MT5 password is
     sent to MetaApi once over HTTPS and stored by MetaApi, never by this app)
  2. deploy it (MetaApi starts a cloud MT5 terminal) and wait until it is logged in to the broker
  3. open a streaming connection, wait for synchronisation, subscribe to the symbol's quotes
"""
from __future__ import annotations

import asyncio
import os
import re
import time
from typing import Callable

from .engine import MAGIC, OrderError
from .strategy import Candle, parse_broker_time


class BrokerLoginError(Exception):
    """The account could not log in / be created: wrong details. Not retried automatically."""


def _clean(e: Exception) -> str:
    """User-facing text for an SDK exception (drop the request URL, add validation details)."""
    msg = re.sub(r"\. Request URL: \S+", "", str(e))
    msg = msg.replace(", check error.details for more information", "")
    details = getattr(e, "details", None)
    if details:
        parts = []
        for d in details if isinstance(details, list) else [details]:
            if isinstance(d, dict):
                parts.append(str(d.get("message") or d.get("code") or d))
            else:
                parts.append(str(d))
        msg += ": " + "; ".join(parts)
    return msg[:400]


class MetaApiBroker:
    LOGIN_TIMEOUT = 300        # s to wait for the cloud terminal to log in to the broker
    BAD_LOGIN_GRACE = 90       # s of DISCONNECTED_FROM_BROKER before we call it a failed login
    POLL_SECONDS = 3

    def __init__(self, token: str, symbol: str, region: str | None = None, reliability: str = "regular",
                 log: Callable[[str], None] = print, progress: Callable[[str], None] = lambda s: None):
        self.token = token
        self.symbol = symbol
        self.region = region or None
        self.reliability = reliability if reliability in ("regular", "high") else "regular"
        self.log = log
        self.progress = progress
        self.api = None
        self.account = None
        self.conn = None

    @property
    def account_id(self) -> str | None:
        return self.account.id if self.account else None

    # ------------------------------------------------------------------ lifecycle
    async def _find(self, login: str, server: str, account_id: str | None):
        api = self.api.metatrader_account_api
        if account_id:
            try:
                a = await api.get_account(account_id)
                if str(a.login) == str(login) and a.server == server:
                    return a
            except Exception as e:  # noqa: BLE001 - deleted on the website, or another token: search instead
                self.log(f"MetaApi account {account_id} not usable ({_clean(e)}); searching by login")
        for flt in ({"query": str(login), "limit": 100}, {"limit": 1000}):
            for a in await api.get_accounts_with_infinite_scroll_pagination(flt):
                if str(a.login) == str(login) and a.server == server and a.state not in ("DELETING",):
                    return a
        return None

    async def open(self, login: str, password: str, server: str, account_id: str | None = None) -> None:
        from metaapi_cloud_sdk import MetaApi
        from metaapi_cloud_sdk.clients.error_handler import (ForbiddenException, UnauthorizedException,
                                                              ValidationException)

        self.api = MetaApi(self.token, {"region": self.region} if self.region else None)
        self.progress("Looking up your account on MetaApi...")
        try:
            acct = await self._find(login, server, account_id)
            if acct is None:
                if not password:
                    raise BrokerLoginError("This account is not on MetaApi yet. Enter its password.")
                self.progress("Adding your account to MetaApi...")
                new = {"name": f"XauBot {login}", "type": "cloud-g2", "login": str(login), "password": password,
                       "server": server, "platform": "mt5", "magic": MAGIC, "reliability": self.reliability}
                if self.region:
                    new["region"] = self.region
                acct = await self.api.metatrader_account_api.create_account(new)
                self.log(f"MetaApi account created: {acct.id}")
            elif password:
                self.progress("Updating the password on MetaApi...")
                await acct.update({"name": acct.name, "password": password, "server": server})
                self.log("MetaApi account password updated")
                if acct.state == "DEPLOYED":
                    await acct.redeploy()
        except (UnauthorizedException, ForbiddenException) as e:
            raise BrokerLoginError(f"MetaApi refused the API token ({_clean(e)}). Check METAAPI_TOKEN.") from e
        except ValidationException as e:
            raise BrokerLoginError(f"MetaApi rejected the account details: {_clean(e)}") from e
        del password                                        # not kept any longer than needed
        self.account = acct

        if acct.state not in ("DEPLOYING", "DEPLOYED"):
            self.progress("Starting your cloud MT5 terminal (1-3 min)...")
            await acct.deploy()
        await acct.wait_deployed(timeout_in_seconds=600)
        self.log(f"MetaApi account {acct.id}: deployed")
        await self._wait_broker_login(acct)

        self.progress("Synchronizing positions and history...")
        conn = acct.get_streaming_connection()
        await conn.connect()
        self.conn = conn
        await conn.wait_synchronized({"timeoutInSeconds": 600})
        await conn.subscribe_to_market_data(self.symbol)
        if not conn.terminal_state.specification(self.symbol):
            raise BrokerLoginError(f"The broker has no symbol '{self.symbol}'. Use the exact name from your "
                                   "broker (e.g. XAUUSD, XAUUSD.r, GOLD) in Settings.")
        self.log(f"Streaming {self.symbol} quotes")

    async def _wait_broker_login(self, acct) -> None:
        """Like account.wait_connected(), but fails early when the terminal is up and the broker login keeps failing."""
        timeout, disconnected_grace = self.LOGIN_TIMEOUT, self.BAD_LOGIN_GRACE
        self.progress("Logging in to your broker...")
        start = time.time()
        bad_since = None
        while True:
            await acct.reload()
            status = acct.connection_status
            if status == "CONNECTED":
                self.log("authorized: the cloud terminal is logged in to the broker")
                return
            if status == "DISCONNECTED_FROM_BROKER":
                bad_since = bad_since or time.time()
                if time.time() - bad_since >= disconnected_grace:
                    self.log("authorization failed: the cloud terminal cannot log in to the broker")
                    raise BrokerLoginError("The cloud MT5 terminal cannot log in to your broker. Check the account "
                                           "number, the trading (master) password and the server name.")
            else:
                bad_since = None
            if time.time() - start > timeout:
                raise TimeoutError(f"MetaApi terminal did not connect within {int(timeout)} s (status {status})")
            await asyncio.sleep(self.POLL_SECONDS)

    async def close(self, undeploy: bool) -> None:
        try:
            if self.conn is not None:
                await self.conn.close()
        except Exception as e:  # noqa: BLE001
            self.log(f"Closing the streaming connection: {_clean(e)}")
        self.conn = None
        if undeploy and self.account is not None:
            try:
                await self.account.undeploy()
                self.log("MetaApi account undeployed (cloud terminal stopped)")
            except Exception as e:  # noqa: BLE001
                self.log(f"Undeploy failed: {_clean(e)}")
        if self.api is not None:
            try:
                self.api.close()
            except Exception:  # noqa: BLE001
                pass
            self.api = None

    async def undeploy_account(self, account_id: str) -> None:
        from metaapi_cloud_sdk import MetaApi
        api = MetaApi(self.token, {"region": self.region} if self.region else None)
        try:
            acct = await api.metatrader_account_api.get_account(account_id)
            if acct.state not in ("UNDEPLOYED", "UNDEPLOYING", "CREATED", "DRAFT"):
                await acct.undeploy()
                self.log("MetaApi account undeployed (cloud terminal stopped)")
        finally:
            api.close()

    async def remove_account(self, account_id: str) -> None:
        from metaapi_cloud_sdk import MetaApi
        api = MetaApi(self.token, {"region": self.region} if self.region else None)
        try:
            acct = await api.metatrader_account_api.get_account(account_id)
            await acct.remove()
        finally:
            api.close()

    # ------------------------------------------------------------------ data
    def snapshot(self) -> dict:
        if self.conn is None:
            return {}
        ts = self.conn.terminal_state
        return {
            "connected": bool(ts.connected and ts.connected_to_broker),
            "info": ts.account_information,
            "price": ts.price(self.symbol),
            "spec": ts.specification(self.symbol),
            "positions": ts.positions or [],
            "orders": ts.orders or [],
        }

    async def candles(self, timeframe: str, limit: int) -> list[Candle]:
        raw = await self.account.get_historical_candles(self.symbol, timeframe, None, limit)
        out = {}
        for c in raw or []:
            if not c.get("brokerTime"):
                continue
            t = parse_broker_time(c["brokerTime"])
            out[t] = Candle(t, float(c["open"]), float(c["high"]), float(c["low"]), float(c["close"]))
        return [out[t] for t in sorted(out)]

    def deals(self) -> list[dict]:
        if self.conn is None:
            return []
        return list(self.conn.history_storage.deals or [])

    # ------------------------------------------------------------------ trading
    async def market_order(self, direction: int, volume: float, sl: float, tp: float, comment: str,
                           client_id: str, slippage_points: int) -> dict:
        from metaapi_cloud_sdk.clients.metaapi.trade_exception import TradeException
        opts = {"comment": comment, "clientId": client_id, "magic": MAGIC}
        if slippage_points > 0:
            opts["slippage"] = int(slippage_points)
        fn = self.conn.create_market_buy_order if direction > 0 else self.conn.create_market_sell_order
        try:
            r = await fn(self.symbol, volume, sl, tp, opts)
        except TradeException as e:
            raise OrderError(getattr(e, "stringCode", "") or "", str(e)) from e
        return {"position_id": r.get("positionId"), "order_id": r.get("orderId"), "code": r.get("stringCode")}

    async def modify_position(self, position_id: str, sl: float, tp: float) -> None:
        from metaapi_cloud_sdk.clients.metaapi.trade_exception import TradeException
        try:
            await self.conn.modify_position(str(position_id), sl, tp)
        except TradeException as e:
            raise OrderError(getattr(e, "stringCode", "") or "", str(e)) from e

    async def close_position(self, position_id: str) -> None:
        from metaapi_cloud_sdk.clients.metaapi.trade_exception import TradeException
        try:
            await self.conn.close_position(str(position_id), {"comment": "XBS close"})
        except TradeException as e:
            raise OrderError(getattr(e, "stringCode", "") or "", str(e)) from e

    async def margin(self, direction: int, volume: float, price: float) -> float | None:
        r = await self.conn.calculate_margin({"symbol": self.symbol, "volume": volume, "openPrice": price,
                                              "type": "ORDER_TYPE_BUY" if direction > 0 else "ORDER_TYPE_SELL"})
        m = (r or {}).get("margin")
        return float(m) if m else None


def from_env(symbol: str, log, progress) -> MetaApiBroker:
    return MetaApiBroker(os.environ.get("METAAPI_TOKEN", ""), symbol, os.environ.get("METAAPI_REGION") or None,
                         os.environ.get("METAAPI_RELIABILITY", "regular"), log=log, progress=progress)
