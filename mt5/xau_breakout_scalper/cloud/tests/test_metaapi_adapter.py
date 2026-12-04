"""MetaApiBroker control flow against a fake MetaApi client (names as in the real SDK; see test_contract.py).
Uses the SDK's real exception classes, so it needs metaapi-cloud-sdk installed."""
import asyncio

import pytest

pytest.importorskip("metaapi_cloud_sdk")

from metaapi_cloud_sdk.clients.error_handler import UnauthorizedException, ValidationException  # noqa: E402
from metaapi_cloud_sdk.clients.metaapi.trade_exception import TradeException  # noqa: E402

from cloud import metaapi_broker as MB  # noqa: E402
from cloud.engine import MAGIC, OrderError  # noqa: E402
from cloud.metaapi_broker import BrokerLoginError, MetaApiBroker  # noqa: E402


class FakeTerminalState:
    def __init__(self, symbols=("XAUUSD",)):
        self.connected = True
        self.connected_to_broker = True
        self.account_information = {"login": 123, "equity": 1000}
        self.positions = [{"id": 1}]
        self.orders = []
        self.symbols = symbols

    def specification(self, symbol):
        return {"symbol": symbol, "tickSize": 0.01} if symbol in self.symbols else None

    def price(self, symbol):
        return {"symbol": symbol, "bid": 1.0, "ask": 1.2, "brokerTime": "2026-12-01 10:00:00.000"}


class FakeHistory:
    deals = [{"id": "d1"}]


class FakeConn:
    def __init__(self, log, symbols=("XAUUSD",)):
        self.log = log
        self.terminal_state = FakeTerminalState(symbols)
        self.history_storage = FakeHistory()
        self.trade_error = None

    async def connect(self):
        self.log.append("connect")

    async def wait_synchronized(self, opts=None):
        self.log.append(("wait_synchronized", opts))

    async def subscribe_to_market_data(self, symbol, subscriptions=None, timeout_in_seconds=None, wait_for_quote=True):
        self.log.append(("subscribe", symbol))

    async def close(self):
        self.log.append("conn.close")

    async def create_market_buy_order(self, symbol, volume, stop_loss=None, take_profit=None, options=None):
        if self.trade_error:
            raise self.trade_error
        self.log.append(("buy", symbol, volume, stop_loss, take_profit, options))
        return {"numericCode": 10009, "stringCode": "TRADE_RETCODE_DONE", "orderId": "11", "positionId": "22"}

    async def create_market_sell_order(self, symbol, volume, stop_loss=None, take_profit=None, options=None):
        self.log.append(("sell", symbol, volume, stop_loss, take_profit, options))
        return {"stringCode": "TRADE_RETCODE_DONE", "positionId": "23"}

    async def modify_position(self, position_id, stop_loss=None, take_profit=None):
        self.log.append(("modify", position_id, stop_loss, take_profit))

    async def close_position(self, position_id, options=None):
        self.log.append(("close", position_id))

    async def calculate_margin(self, order):
        self.log.append(("margin", order))
        return {"margin": 26.5}


class FakeAccount:
    def __init__(self, log, id="acc1", login="123", server="Demo-1", state="CREATED", statuses=("CONNECTED",),
                 symbols=("XAUUSD",)):
        self.log, self.id, self.login, self.server, self.state = log, id, login, server, state
        self.name = "XauBot 123"
        self._statuses = list(statuses)
        self.connection_status = "DISCONNECTED"
        self.conn = FakeConn(log, symbols)

    async def reload(self):
        if self._statuses:
            self.connection_status = self._statuses.pop(0) if len(self._statuses) > 1 else self._statuses[0]

    async def deploy(self):
        self.log.append("deploy")
        self.state = "DEPLOYING"

    async def redeploy(self):
        self.log.append("redeploy")

    async def undeploy(self):
        self.log.append("undeploy")
        self.state = "UNDEPLOYED"

    async def wait_deployed(self, timeout_in_seconds=300, interval_in_milliseconds=1000):
        self.state = "DEPLOYED"

    async def update(self, account):
        self.log.append(("update", dict(account)))

    async def remove(self):
        self.log.append("remove")

    def get_streaming_connection(self, history_storage=None, history_start_time=None):
        return self.conn

    async def get_historical_candles(self, symbol, timeframe, start_time=None, limit=None):
        self.log.append(("candles", symbol, timeframe, start_time, limit))
        return [
            {"brokerTime": "2026-12-01 10:01:00.000", "open": 2, "high": 3, "low": 1, "close": 2.5},
            {"brokerTime": "2026-12-01 10:00:00.000", "open": 1, "high": 2, "low": 0.5, "close": 1.5},
            {"brokerTime": "2026-12-01 10:01:00.000", "open": 2, "high": 3, "low": 1, "close": 2.6},
        ]


class FakeAccountApi:
    def __init__(self, log, existing=None, create_error=None):
        self.log, self.existing, self.create_error = log, existing or [], create_error
        self.created = None

    async def get_account(self, account_id):
        for a in self.existing:
            if a.id == account_id:
                return a
        raise Exception("not found")

    async def get_accounts_with_infinite_scroll_pagination(self, accounts_filter=None):
        self.log.append(("list", accounts_filter))
        return list(self.existing)

    async def create_account(self, account):
        if self.create_error:
            raise self.create_error
        self.log.append(("create", {k: v for k, v in account.items() if k != "password"}))
        self.created = FakeAccount(self.log, id="new1", login=account["login"], server=account["server"])
        return self.created


def install(monkeypatch, api_obj):
    class FakeMetaApi:
        def __init__(self, token, opts=None):
            api_obj.log.append(("MetaApi", token, opts))
            self.metatrader_account_api = api_obj

        def close(self):
            api_obj.log.append("api.close")

    monkeypatch.setattr("metaapi_cloud_sdk.MetaApi", FakeMetaApi)
    monkeypatch.setattr(MetaApiBroker, "POLL_SECONDS", 0)
    monkeypatch.setattr(MetaApiBroker, "BAD_LOGIN_GRACE", 0)


def broker():
    logs, progress = [], []
    b = MetaApiBroker("tok", "XAUUSD", log=logs.append, progress=progress.append)
    return b, logs, progress


def test_creates_deploys_and_streams(monkeypatch):
    log = []
    api = FakeAccountApi(log)
    install(monkeypatch, api)
    b, logs, progress = broker()
    asyncio.run(b.open("123", "secret", "Demo-1"))
    created = [e for e in log if isinstance(e, tuple) and e[0] == "create"][0][1]
    assert created == {"name": "XauBot 123", "type": "cloud-g2", "login": "123", "server": "Demo-1",
                       "platform": "mt5", "magic": MAGIC, "reliability": "regular"}
    assert "deploy" in log and ("wait_synchronized", {"timeoutInSeconds": 600}) in log
    assert ("subscribe", "XAUUSD") in log and b.account_id == "new1"
    assert not any("secret" in str(e) for e in log + logs + progress)       # the password is never logged
    snap = b.snapshot()
    assert snap["connected"] and snap["price"]["bid"] == 1.0 and snap["spec"]["tickSize"] == 0.01
    assert b.deals() == [{"id": "d1"}]


def test_existing_account_by_id_gets_new_password(monkeypatch):
    log = []
    acct = FakeAccount(log, state="DEPLOYED")
    install(monkeypatch, FakeAccountApi(log, existing=[acct]))
    b, *_ = broker()
    asyncio.run(b.open("123", "newpass", "Demo-1", account_id="acc1"))
    assert ("update", {"name": "XauBot 123", "password": "newpass", "server": "Demo-1"}) in log
    assert "redeploy" in log and "deploy" not in log and not any(e[0] == "list" for e in log if isinstance(e, tuple))


def test_existing_account_found_by_login_without_password(monkeypatch):
    log = []
    install(monkeypatch, FakeAccountApi(log, existing=[FakeAccount(log, id="x9", state="UNDEPLOYED")]))
    b, *_ = broker()
    asyncio.run(b.open("123", "", "Demo-1", account_id="gone"))
    assert b.account_id == "x9" and "deploy" in log
    assert not any(isinstance(e, tuple) and e[0] in ("update", "create") for e in log)


def test_missing_account_without_password(monkeypatch):
    log = []
    install(monkeypatch, FakeAccountApi(log))
    b, *_ = broker()
    with pytest.raises(BrokerLoginError, match="Enter its password"):
        asyncio.run(b.open("123", "", "Demo-1"))


def test_broker_login_failure_is_reported(monkeypatch):
    log = []
    acct = FakeAccount(log, state="DEPLOYED", statuses=("DISCONNECTED_FROM_BROKER",))
    install(monkeypatch, FakeAccountApi(log, existing=[acct]))
    b, logs, _ = broker()
    with pytest.raises(BrokerLoginError, match="cannot log in"):
        asyncio.run(b.open("123", "", "Demo-1", account_id="acc1"))
    assert any("authorization failed" in s for s in logs)        # the panel's login-failed banner keys on this


def test_validation_and_token_errors(monkeypatch):
    log = []
    install(monkeypatch, FakeAccountApi(log, create_error=ValidationException(
        "Validation failed", [{"message": "Server Demo-1 not found"}], "https://x/accounts")))
    b, *_ = broker()
    with pytest.raises(BrokerLoginError) as e:
        asyncio.run(b.open("123", "pw", "Demo-1"))
    assert "Server Demo-1 not found" in str(e.value) and "https://" not in str(e.value)
    install(monkeypatch, FakeAccountApi(log, create_error=UnauthorizedException("Bad token")))
    with pytest.raises(BrokerLoginError, match="METAAPI_TOKEN"):
        asyncio.run(broker()[0].open("123", "pw", "Demo-1"))


def test_unknown_symbol(monkeypatch):
    log = []
    acct = FakeAccount(log, state="DEPLOYED", symbols=("GOLD",))
    install(monkeypatch, FakeAccountApi(log, existing=[acct]))
    b, *_ = broker()
    with pytest.raises(BrokerLoginError, match="no symbol 'XAUUSD'"):
        asyncio.run(b.open("123", "", "Demo-1", account_id="acc1"))


def test_trading_calls_and_errors(monkeypatch):
    log = []
    acct = FakeAccount(log, state="DEPLOYED")
    install(monkeypatch, FakeAccountApi(log, existing=[acct]))
    b, *_ = broker()

    async def go():
        await b.open("123", "", "Demo-1", account_id="acc1")
        r = await b.market_order(1, 0.21, 2650.19, 2652.71, "XBS L 1.01", "xabcdef001", 30)
        assert r["position_id"] == "22"
        assert ("buy", "XAUUSD", 0.21, 2650.19, 2652.71,
                {"comment": "XBS L 1.01", "clientId": "xabcdef001", "magic": MAGIC, "slippage": 30}) in log
        await b.market_order(-1, 0.1, 1, 0.5, "c", "x", 0)
        assert log[-1][0] == "sell" and "slippage" not in log[-1][5]
        acct.conn.trade_error = TradeException("No money", 10019, "TRADE_RETCODE_NO_MONEY")
        with pytest.raises(OrderError) as e:
            await b.market_order(1, 0.21, 1, 2, "c", "x", 0)
        assert e.value.code == "TRADE_RETCODE_NO_MONEY"
        await b.modify_position("22", 1.5, 2.5)
        await b.close_position("22")
        assert ("modify", "22", 1.5, 2.5) in log and ("close", "22") in log
        assert await b.margin(-1, 0.01, 2650.0) == 26.5
        assert ("margin", {"symbol": "XAUUSD", "volume": 0.01, "openPrice": 2650.0, "type": "ORDER_TYPE_SELL"}) in log
        c = await b.candles("1m", 80)
        assert [x.close for x in c] == [1.5, 2.6] and ("candles", "XAUUSD", "1m", None, 80) in log
        await b.close(undeploy=True)
        assert "conn.close" in log and "undeploy" in log and "api.close" in log
    asyncio.run(go())


def test_from_env(monkeypatch):
    monkeypatch.setenv("METAAPI_TOKEN", "t")
    monkeypatch.setenv("METAAPI_RELIABILITY", "bogus")
    b = MB.from_env("XAUUSD", print, print)
    assert b.token == "t" and b.reliability == "regular" and b.region is None
