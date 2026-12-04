"""Contract test: every MetaApi SDK name, argument and field the adapter relies on exists in the
installed metaapi-cloud-sdk. Skipped when the SDK is not installed. This checks names and
signatures only; it does not talk to MetaApi."""
import asyncio
import inspect

import pytest

sdk = pytest.importorskip("metaapi_cloud_sdk")

from metaapi_cloud_sdk import MetaApi  # noqa: E402
from metaapi_cloud_sdk.clients.error_handler import (ForbiddenException, UnauthorizedException,  # noqa: E402
                                                      ValidationException)
from metaapi_cloud_sdk.clients.metaapi.metatrader_account_client import (MetatraderAccountUpdateDto,  # noqa: E402
                                                                          NewMetatraderAccountDto)
from metaapi_cloud_sdk.clients.metaapi.trade_exception import TradeException  # noqa: E402
from metaapi_cloud_sdk.metaapi import models as M  # noqa: E402
from metaapi_cloud_sdk.metaapi.history_storage import HistoryStorage  # noqa: E402
from metaapi_cloud_sdk.metaapi.metatrader_account import MetatraderAccount  # noqa: E402
from metaapi_cloud_sdk.metaapi.metatrader_account_api import MetatraderAccountApi  # noqa: E402
from metaapi_cloud_sdk.metaapi.streaming_metaapi_connection import SynchronizationOptions  # noqa: E402
from metaapi_cloud_sdk.metaapi.streaming_metaapi_connection_instance import (  # noqa: E402
    StreamingMetaApiConnectionInstance as Conn)
from metaapi_cloud_sdk.metaapi.terminal_state import TerminalState  # noqa: E402


def params(fn):
    return list(inspect.signature(fn).parameters)


def keys(td):
    return set(td.__required_keys__) | set(td.__optional_keys__)


def test_client_constructs_inside_an_event_loop():
    async def go():
        api = MetaApi("header.payload.signature")
        assert hasattr(api, "metatrader_account_api")
        api.close()
    asyncio.run(go())


def test_account_api():
    assert params(MetatraderAccountApi.get_account)[1] == "account_id"
    assert params(MetatraderAccountApi.get_accounts_with_infinite_scroll_pagination)[1] == "accounts_filter"
    assert params(MetatraderAccountApi.create_account)[1] == "account"


def test_account_entity():
    for prop in ("id", "state", "connection_status", "login", "server", "name"):
        assert isinstance(getattr(MetatraderAccount, prop), property), prop
    for name in ("deploy", "undeploy", "redeploy", "reload", "remove", "update", "get_streaming_connection"):
        assert callable(getattr(MetatraderAccount, name)), name
    assert "timeout_in_seconds" in params(MetatraderAccount.wait_deployed)
    assert params(MetatraderAccount.get_historical_candles)[1:5] == ["symbol", "timeframe", "start_time", "limit"]


def test_account_dto_fields():
    assert {"name", "type", "login", "password", "server", "platform", "magic", "reliability",
            "region"} <= keys(NewMetatraderAccountDto)
    assert {"name", "password", "server"} <= keys(MetatraderAccountUpdateDto)


def test_streaming_connection():
    for name in ("connect", "wait_synchronized", "subscribe_to_market_data", "close", "calculate_margin"):
        assert callable(getattr(Conn, name)), name
    assert params(Conn.create_market_buy_order)[1:6] == ["symbol", "volume", "stop_loss", "take_profit", "options"]
    assert params(Conn.create_market_sell_order)[1:6] == ["symbol", "volume", "stop_loss", "take_profit", "options"]
    assert params(Conn.modify_position)[1:4] == ["position_id", "stop_loss", "take_profit"]
    assert params(Conn.close_position)[1:3] == ["position_id", "options"]
    assert params(Conn.calculate_margin)[1] == "order"
    assert params(Conn.subscribe_to_market_data)[1] == "symbol"
    assert isinstance(Conn.terminal_state, property) and isinstance(Conn.history_storage, property)
    assert "timeoutInSeconds" in keys(SynchronizationOptions)


def test_terminal_state_and_history():
    for prop in ("connected", "connected_to_broker", "account_information", "positions", "orders"):
        assert isinstance(getattr(TerminalState, prop), property), prop
    assert params(TerminalState.specification)[1] == "symbol"
    assert params(TerminalState.price)[1] == "symbol"
    assert isinstance(HistoryStorage.deals, property)


def test_trade_options_and_margin_order_fields():
    assert {"comment", "clientId", "magic", "slippage"} <= keys(M.CreateMarketTradeOptions)
    assert {"symbol", "type", "volume", "openPrice"} <= keys(M.MarginOrder)
    assert "margin" in keys(M.Margin)


def test_model_fields_used_by_the_engine():
    assert {"tickSize", "point", "digits", "stopsLevel", "minVolume", "maxVolume", "volumeStep", "contractSize",
            "tradeMode", "profitCurrency"} <= keys(M.MetatraderSymbolSpecification)
    assert {"bid", "ask", "brokerTime", "lossTickValue"} <= keys(M.MetatraderSymbolPrice)
    assert {"login", "server", "broker", "currency", "balance", "equity", "margin", "freeMargin", "tradeAllowed",
            "investorMode", "marginMode", "type"} <= keys(M.MetatraderAccountInformation)
    assert {"id", "type", "symbol", "magic", "volume", "openPrice", "stopLoss", "takeProfit", "brokerTime",
            "unrealizedProfit", "profit", "swap"} <= keys(M.MetatraderPosition)
    assert {"type", "entryType", "symbol", "magic", "brokerTime", "volume", "profit", "commission", "swap",
            "positionId", "reason"} <= keys(M.MetatraderDeal)
    assert {"brokerTime", "open", "high", "low", "close"} <= keys(M.MetatraderCandle)
    assert {"positionId", "orderId", "stringCode"} <= keys(M.MetatraderTradeResponse)


def test_exceptions():
    e = TradeException("Not enough money", 10019, "TRADE_RETCODE_NO_MONEY")
    assert e.stringCode == "TRADE_RETCODE_NO_MONEY" and e.numericCode == 10019
    v = ValidationException("Validation failed", [{"message": "server not found"}])
    assert v.details == [{"message": "server not found"}]
    assert issubclass(UnauthorizedException, Exception) and issubclass(ForbiddenException, Exception)
