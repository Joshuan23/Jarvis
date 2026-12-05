"""Paper-trading bot: the chosen strategy on live Coinbase prices, with pretend money.

Every time a candle closes, the bot:
  1. manages any open position (stop, target, exit rule, time limit),
  2. fills or expires a pending limit order,
  3. asks the strategy for a new signal and opens a trade if there is one.
It uses the exact `signals()` and `Position` code the backtest used, applies the
same fees and slippage, and saves its state to disk so restarts pick up where
they left off. No exchange account or API key is involved: nothing real is traded.
"""

from __future__ import annotations

import json
import math
import os
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .backtest import FEE_LEVELS, Fees, Position, Trade
from .data import MARKETS, DataError, coinbase_candles, coinbase_price
from .indicators import Bars, gold_market_open, resample
from .strategies import STRATEGIES, build

DATA_DIR = Path(os.environ.get("JARVIS_DATA_DIR", Path.home() / ".jarvis")) / "crypto"
STATE_PATH = DATA_DIR / "paper_state.json"
LOCK_PATH = DATA_DIR / "bot.lock"
GOLD_STATE_PATH = DATA_DIR / "gold_state.json"
GOLD_LOCK_PATH = DATA_DIR / "gold.lock"
MARKET_HOURS = {"gold": gold_market_open}   # markets that close; crypto trades around the clock
BUNDLED_RESEARCH = Path(__file__).parent / "research_results.json"
USER_RESEARCH = DATA_DIR / "research.json"

# Fallback if no research file is found. Normally the bot trades whatever the
# research picked (research_results.json, or your own re-run in ~/.jarvis/crypto).
RECOMMENDED = dict(strategy="ict_sweep", timeframe=15, entry="limit",
                   params=dict(pivot=5, min_confl=4, kill_only=False, min_rr=2.0))

MAX_TRADES_KEPT = 500
MAX_EVENTS_KEPT = 150
POLL_SECONDS = 20
SETTLE_SECONDS = 8   # wait after a candle closes so Coinbase has published it


def _env(name: str, default: str) -> str:
    return os.environ.get(f"JARVIS_CRYPTO_{name}", default).strip()


@dataclass
class BotSettings:
    strategy: str = RECOMMENDED["strategy"]
    params: dict = field(default_factory=lambda: dict(RECOMMENDED["params"]))
    timeframe: int = RECOMMENDED["timeframe"]
    entry: str = RECOMMENDED["entry"]
    coins: list = field(default_factory=lambda: ["BTC", "ETH", "SOL", "XRP"])
    start_balance: float = 10_000.0
    risk_pct: float = 0.5            # % of balance lost if a trade hits its stop
    max_leverage: float = 3.0        # cap on position size vs balance
    fee_level: str = "perps"         # perps | active | retail (see backtest.FEE_LEVELS)
    long_only: bool = False          # True if you'll trade spot (no shorting)
    daily_loss_limit_pct: float = 2.0
    history_bars: int = 1000
    limit_bars: int = 3
    market_hours: str = ""           # "" = 24/7, "gold" = only while gold trades
    bot: str = "crypto"              # which bot this is (crypto | gold)
    name: str = ""                   # display name and summary, if not the strategy's own
    summary: str = ""

    @classmethod
    def from_env(cls) -> "BotSettings":
        s = cls()
        research = load_research()
        win = (research or {}).get("winner")
        if win and win.get("key") in STRATEGIES:
            s.strategy, s.timeframe, s.entry, s.params = win["key"], int(win["tf"]), win["entry"], dict(win["params"])
        coins = [c.strip().upper() for c in _env("COINS", ",".join(s.coins)).split(",") if c.strip()]
        s.coins = [c for c in coins if c in MARKETS] or s.coins
        s.start_balance = float(_env("BALANCE", str(s.start_balance)))
        s.risk_pct = float(_env("RISK_PCT", str(s.risk_pct)))
        s.max_leverage = float(_env("MAX_LEVERAGE", str(s.max_leverage)))
        s.fee_level = _env("FEES", s.fee_level).lower()
        if s.fee_level not in FEE_LEVELS:
            s.fee_level = "perps"
        s.long_only = _env("LONG_ONLY", "false").lower() in ("1", "true", "yes", "on")
        s.daily_loss_limit_pct = float(_env("DAILY_LOSS_LIMIT_PCT", str(s.daily_loss_limit_pct)))
        return s

    @classmethod
    def gold_from_env(cls) -> "BotSettings":
        """The gold bot: the high win-rate Supertrend setup on PAXG prices, gold market hours only."""
        from .gold import SETUP

        def env(name: str, default: str) -> str:
            return os.environ.get(f"JARVIS_GOLD_{name}", default).strip()

        from .gold import NAME, SUMMARY
        s = cls(strategy=SETUP["strategy"], params=dict(SETUP["params"]), timeframe=SETUP["timeframe"],
                entry=SETUP["entry"], coins=["GOLD"], fee_level="cfd", market_hours="gold", bot="gold",
                name=NAME, summary=SUMMARY)
        s.start_balance = float(env("BALANCE", "10000"))
        s.risk_pct = float(env("RISK_PCT", "0.5"))
        s.fee_level = env("FEES", "cfd").lower()
        if s.fee_level not in FEE_LEVELS:
            s.fee_level = "cfd"
        s.daily_loss_limit_pct = float(env("DAILY_LOSS_LIMIT_PCT", "2"))
        return s

    @property
    def fees(self) -> Fees:
        return FEE_LEVELS[self.fee_level]

    @property
    def step_ms(self) -> int:
        return self.timeframe * 60_000

    def fingerprint(self) -> str:
        return json.dumps([self.strategy, self.params, self.timeframe, self.entry], sort_keys=True)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat(timespec="seconds")


def _utc_date(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date().isoformat()


class PaperBot:
    def __init__(self, settings: BotSettings | None = None, state_path: Path = STATE_PATH,
                 candles=coinbase_candles, price=coinbase_price):
        self.settings = settings or BotSettings.from_env()
        self.state_path = state_path
        self.candles = candles     # injectable for tests
        self.price = price
        self.strategy = build(self.settings.strategy, **self.settings.params)
        self._max_hold = self.strategy.params.get("max_hold", 96)
        self._be_at_r = float(self.strategy.params.get("be_at_r", 0.0))
        self.lock = threading.RLock()
        self.state = self._load()

    # ── persistence ───────────────────────────────────────────────────
    def _fresh_state(self) -> dict:
        s = self.settings
        now = _now_ms()
        return dict(version=1, created=_iso(now), fingerprint=s.fingerprint(), paused=False,
                    balance=s.start_balance, start_balance=s.start_balance,
                    coins={c: dict(last_bar=None, position=None, pending=None) for c in s.coins},
                    trades=[], equity=[[now, s.start_balance]], events=[],
                    day=dict(date=_utc_date(now), start_balance=s.start_balance, realized=0.0, halted=False),
                    last_run=None, last_error=None)

    def _load(self) -> dict:
        try:
            st = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return self._fresh_state()
        for c in self.settings.coins:
            st["coins"].setdefault(c, dict(last_bar=None, position=None, pending=None))
        if st.get("fingerprint") != self.settings.fingerprint():
            # Strategy changed: keep the account, but close the books on old signals.
            st["fingerprint"] = self.settings.fingerprint()
            for c in st["coins"].values():
                c["pending"] = None
                c["last_bar"] = None
            self._event(st, "Strategy settings changed; old pending orders cancelled.")
        return st

    def save(self) -> None:
        with self.lock:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.state, indent=1), encoding="utf-8")
            tmp.replace(self.state_path)

    def reset(self) -> None:
        with self.lock:
            self.state = self._fresh_state()
            self._event(self.state, f"Paper account reset to ${self.settings.start_balance:,.2f}.")
            self.save()

    def set_paused(self, paused: bool) -> None:
        with self.lock:
            self.state["paused"] = paused
            self._event(self.state, "Bot paused: no new trades (open trades are still managed)."
                        if paused else "Bot resumed.")
            self.save()

    @staticmethod
    def _event(st: dict, msg: str, t: int | None = None) -> None:
        st["events"].append([t or _now_ms(), msg])
        del st["events"][:-MAX_EVENTS_KEPT]

    # ── trading logic ─────────────────────────────────────────────────
    def _size(self, entry: float, stop: float) -> float:
        s = self.settings
        bal = self.state["balance"]
        risk_qty = bal * s.risk_pct / 100 / abs(entry - stop)
        lev_qty = bal * s.max_leverage / entry
        return min(risk_qty, lev_qty)

    def _open(self, coin: str, side: int, price: float, stop: float, target: float, t: int, maker: bool):
        qty = self._size(price, stop)
        if qty <= 0 or not math.isfinite(qty):
            return None
        pos = Position(side, price, stop, target, self._max_hold, self._be_at_r)
        pos.limit_fill_bar = maker
        rec = dict(pos.to_dict(), qty=qty, entry_t=t, maker_entry=maker, limit_fill_bar=maker)
        self.state["coins"][coin]["position"] = rec
        tgt = "" if math.isnan(target) else f", target {target:,.4g}"
        self._event(self.state, f"{coin}: {'BUY' if side > 0 else 'SELL'} {qty:.6g} @ {price:,.4g} "
                                f"({'limit' if maker else 'market'}), stop {stop:,.4g}{tgt}", t)
        return rec

    def _close(self, coin: str, rec: dict, price: float, reason: str, t: int) -> dict:
        s = self.settings
        tr = Trade(coin, rec["side"], rec["entry_t"], t, rec["entry"], price, rec["initial_stop"],
                   math.nan if rec["target"] is None else rec["target"], reason,
                   rec["bars_held"] + 1, rec["maker_entry"])
        per_unit, _ = tr.pnl_per_unit(s.fees)
        pnl = per_unit * rec["qty"]
        r_mult, _ = tr.net(s.fees)
        st = self.state
        st["balance"] += pnl
        st["day"]["realized"] += pnl
        row = dict(tr.to_dict(), qty=rec["qty"], pnl=round(pnl, 2), r=round(r_mult, 3),
                   balance=round(st["balance"], 2))
        st["trades"].append(row)
        del st["trades"][:-MAX_TRADES_KEPT]
        st["equity"].append([t, round(st["balance"], 2)])
        st["coins"][coin]["position"] = None
        words = {"stop": "stop loss", "target": "take profit", "signal": "exit signal",
                 "time": "time limit"}.get(reason, reason)
        self._event(st, f"{coin}: closed {'long' if rec['side'] > 0 else 'short'} @ {price:,.4g} ({words}) "
                        f"{'+' if pnl >= 0 else '-'}${abs(pnl):,.2f} ({r_mult:+.2f}R)", t)
        return row

    def _roll_day(self, now: int) -> None:
        day = self.state["day"]
        today = _utc_date(now)
        if day["date"] != today:
            self.state["day"] = dict(date=today, start_balance=self.state["balance"], realized=0.0, halted=False)

    def _can_open(self) -> bool:
        st, s = self.state, self.settings
        if st["paused"]:
            return False
        day = st["day"]
        if day["realized"] <= -s.daily_loss_limit_pct / 100 * day["start_balance"]:
            if not day["halted"]:
                day["halted"] = True
                self._event(st, f"Daily loss limit ({s.daily_loss_limit_pct}%) reached: no new trades until 00:00 UTC.")
            return False
        return True

    def market_open(self, t_ms: int) -> bool:
        f = MARKET_HOURS.get(self.settings.market_hours)
        return True if f is None else bool(f(np.array([t_ms]))[0])

    def _bars(self, product: str, now: int) -> Bars:
        s = self.settings
        f = MARKET_HOURS.get(s.market_hours)
        if f is None:
            return self.candles(product, s.timeframe, s.history_bars, now_ms=now)
        # Build candles from hourly ones, leaving out the hours the market is closed,
        # exactly as the backtest did.
        count = int(s.history_bars * s.timeframe / 60 / 0.65) + s.timeframe // 60
        raw = self.candles(product, 60, count, now_ms=now)
        k = np.flatnonzero(f(raw.t))
        big = resample(Bars(raw.t[k], raw.o[k], raw.h[k], raw.l[k], raw.c[k], raw.v[k], 60, raw.symbol), s.timeframe)
        hour = now // 3_600_000 * 3_600_000
        n = int(np.searchsorted(big.t + s.step_ms, hour, side="right"))  # only candles that have fully closed
        return big.slice(max(0, n - s.history_bars), n)

    def step_coin(self, coin: str, now: int | None = None) -> None:
        """Process every candle of `coin` that closed since the last run."""
        s = self.settings
        now = now or _now_ms()
        product = MARKETS[coin][0]
        bars = self._bars(product, now)
        sig = self.strategy.signals(bars)
        self._max_hold = sig.max_hold
        self._be_at_r = sig.be_at_r
        cs = self.state["coins"][coin]
        t = bars.t.tolist()
        last_closed = len(t) - 1
        if cs["last_bar"] is None:
            new = [last_closed]  # first run: start from the latest candle, don't replay history
        else:
            new = [k for k in range(len(t)) if t[k] > cs["last_bar"]]
        o, h, l, c = bars.o.tolist(), bars.h.tolist(), bars.l.tolist(), bars.c.tolist()
        ex_l = sig.exit_long.tolist() if sig.exit_long is not None else None
        ex_s = sig.exit_short.tolist() if sig.exit_short is not None else None
        ep = sig.entry_price.tolist() if sig.entry_price is not None else None
        for k in new:
            close_t = t[k] + s.step_ms
            self._roll_day(close_t)
            # 1. pending limit order
            pend = cs["pending"]
            if pend and not cs["position"] and pend.get("market"):
                cs["pending"] = None
                side_, stop_ = pend["side"], pend["stop"]
                tgt_ = math.nan if pend["target"] is None else pend["target"]
                if side_ * (o[k] - stop_) > 0 and (math.isnan(tgt_) or side_ * (tgt_ - o[k]) > 0):
                    self._open(coin, side_, o[k], stop_, tgt_, t[k], False)
                else:
                    self._event(self.state, f"{coin}: the market opened past the stop or target; order skipped.", t[k])
            elif pend and not cs["position"]:
                filled = l[k] < pend["price"] if pend["side"] > 0 else h[k] > pend["price"]
                if filled:
                    cs["pending"] = None
                    self._open(coin, pend["side"], pend["price"], pend["stop"],
                               math.nan if pend["target"] is None else pend["target"], t[k], True)
                elif pend.get("poi") and pend["target"] is not None and (
                        h[k] > pend["target"] if pend["side"] > 0 else l[k] < pend["target"]):
                    cs["pending"] = None
                    self._event(self.state, f"{coin}: price reached the target before the limit order "
                                            f"@ {pend['price']:,.4g} filled; order cancelled.", close_t)
                else:
                    pend["bars_left"] -= 1
                    if pend["bars_left"] <= 0:
                        cs["pending"] = None
                        self._event(self.state, f"{coin}: limit order @ {pend['price']:,.4g} expired unfilled.", close_t)
            # 2. open position
            rec = cs["position"]
            if rec:
                pos = Position.from_dict(rec)
                pos.limit_fill_bar = rec.get("limit_fill_bar", False)
                ex = ex_l if pos.side > 0 else ex_s
                res = pos.update(o[k], h[k], l[k], c[k], ex[k] if ex is not None else False)
                if res:
                    price, reason = res
                    self._close(coin, rec, price, reason, t[k] if reason == "signal" else close_t)
                else:
                    rec.update(pos.to_dict(), limit_fill_bar=False)
            # 3. new signal
            side = int(sig.side[k])
            if side and not cs["position"] and not cs["pending"] and not (s.long_only and side < 0) \
                    and self._can_open():
                stop = float(sig.stop[k])
                target = float(sig.target[k])
                if s.entry == "limit":
                    poi = ep is not None and ep[k] == ep[k]
                    px = ep[k] if poi else c[k]
                    cs["pending"] = dict(side=side, price=px, stop=stop,
                                         target=None if math.isnan(target) else target,
                                         bars_left=(sig.limit_bars or s.limit_bars) if poi else s.limit_bars,
                                         placed_t=close_t, poi=poi)
                    self._event(self.state, f"{coin}: {self.strategy.name} signal → limit "
                                            f"{'buy' if side > 0 else 'sell'} @ {px:,.4g}", close_t)
                elif k < last_closed:
                    px, at = o[k + 1], t[k + 1]          # catching up: the next candle's open
                    if side * (px - stop) > 0 and (math.isnan(target) or side * (target - px) > 0):
                        self._open(coin, side, px, stop, target, at, False)
                elif not self.market_open(close_t):
                    # the market is closed now: buy or sell at the next candle's open, as the backtest does
                    cs["pending"] = dict(side=side, price=None, stop=stop, target=None if math.isnan(target) else target,
                                         bars_left=1, placed_t=close_t, market=True)
                    self._event(self.state, f"{coin}: {self.strategy.name} signal while the market is closed → "
                                            f"{'buy' if side > 0 else 'sell'} at the next open", close_t)
                else:
                    px, at = self.price(product), _now_ms()
                    if side * (px - stop) > 0 and (math.isnan(target) or side * (target - px) > 0):
                        self._open(coin, side, px, stop, target, at, False)
            cs["last_bar"] = t[k]

    def step(self, now: int | None = None) -> None:
        now = now or _now_ms()
        with self.lock:
            errors = []
            for coin in self.settings.coins:
                try:
                    self.step_coin(coin, now)
                except (DataError, OSError, ValueError) as exc:
                    errors.append(f"{coin}: {exc}")
            self.state["last_run"] = now
            if errors:
                self.state["last_error"] = [now, "; ".join(errors)]
            self.save()

    def due(self, now: int | None = None) -> bool:
        """Has a candle closed (and settled) since the last run?"""
        now = now or _now_ms()
        last = self.state.get("last_run")
        if last is None:
            return True
        step = self.settings.step_ms
        latest_close = (now - SETTLE_SECONDS * 1000) // step * step
        return latest_close > last - SETTLE_SECONDS * 1000 and latest_close > (last // step) * step

    # ── reporting ─────────────────────────────────────────────────────
    def status(self, live_prices: bool = True) -> dict:
        with self.lock:
            st = json.loads(json.dumps(self.state))
        s = self.settings
        prices = {}
        if live_prices:
            for coin, cs in st["coins"].items():
                if cs.get("position") and coin in MARKETS:
                    try:
                        prices[coin] = self.price(MARKETS[coin][0])
                    except Exception:
                        pass
        positions = []
        unreal = 0.0
        for coin, cs in st["coins"].items():
            p = cs.get("position")
            if not p:
                continue
            px = prices.get(coin)
            u = p["side"] * (px - p["entry"]) * p["qty"] if px else None
            unreal += u or 0.0
            positions.append(dict(coin=coin, side="long" if p["side"] > 0 else "short", qty=p["qty"],
                                  entry=p["entry"], stop=p["stop"], target=p["target"], price=px,
                                  unrealized=None if u is None else round(u, 2), opened=p["entry_t"],
                                  bars_held=p["bars_held"], max_hold=p["max_hold"]))
        pending = [dict(coin=c, side="buy" if cs["pending"]["side"] > 0 else "sell",
                        market=bool(cs["pending"].get("market")), **{
            k: cs["pending"][k] for k in ("price", "stop", "target", "bars_left", "placed_t")})
            for c, cs in st["coins"].items() if cs.get("pending")]
        trades = st["trades"]
        wins = [x for x in trades if x["pnl"] > 0]
        strat = STRATEGIES[s.strategy]
        return dict(
            bot=s.bot,
            market_hours=s.market_hours,
            market_open=self.market_open(_now_ms()),
            running=True,
            paused=st["paused"],
            strategy=dict(key=s.strategy, name=s.name or strat.name, summary=s.summary or strat.summary, params=s.params,
                          timeframe=s.timeframe, entry=s.entry),
            settings=dict(coins=s.coins, risk_pct=s.risk_pct, max_leverage=s.max_leverage,
                          fee_level=s.fee_level, fees=asdict(s.fees), long_only=s.long_only,
                          daily_loss_limit_pct=s.daily_loss_limit_pct, start_balance=st["start_balance"]),
            balance=round(st["balance"], 2),
            equity=round(st["balance"] + unreal, 2),
            pnl_total=round(st["balance"] - st["start_balance"], 2),
            pnl_total_pct=round((st["balance"] / st["start_balance"] - 1) * 100, 2),
            pnl_today=round(st["day"]["realized"], 2),
            halted_today=st["day"]["halted"],
            unrealized=round(unreal, 2),
            positions=positions,
            pending=pending,
            trades=trades[-60:][::-1],
            trade_count=len(trades),
            win_rate=round(len(wins) / len(trades), 3) if trades else None,
            avg_r=round(sum(x["r"] for x in trades) / len(trades), 3) if trades else None,
            equity_curve=st["equity"][-500:],
            events=st["events"][-40:][::-1],
            created=st["created"],
            last_run=st["last_run"],
            last_error=st.get("last_error"),
        )


def load_research() -> dict | None:
    """Your own re-run (`jarvis crypto research`) if it found a winner, else the bundled study."""
    for path in (USER_RESEARCH, BUNDLED_RESEARCH):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            continue
        if data.get("winner"):
            return data
    return None


class BotRunner:
    """Runs a PaperBot in a background thread, one instance per data folder."""

    def __init__(self, bot: PaperBot | None = None, lock_path: Path = LOCK_PATH, log=None,
                 name: str = "crypto-paper-bot"):
        self.bot = bot or PaperBot()
        self.name = name
        self.lock_path = lock_path
        self.token = secrets.token_hex(8)
        self.log = log
        self._stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.blocked = False

    def _claim(self) -> bool:
        try:
            other = json.loads(self.lock_path.read_text())
            if other["token"] != self.token and time.time() - other["t"] < 3 * POLL_SECONDS:
                return False
        except (FileNotFoundError, json.JSONDecodeError, KeyError):
            pass
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock_path.write_text(json.dumps(dict(token=self.token, t=time.time(), pid=os.getpid())))
        return True

    def run_forever(self) -> None:
        n_events = len(self.bot.state["events"])
        while not self._stop.is_set():
            if not self._claim():
                self.blocked = True  # another Jarvis process is running the bot on this data folder
            else:
                self.blocked = False
                if self.bot.due():
                    try:
                        self.bot.step()
                    except Exception as exc:  # keep the loop alive no matter what
                        with self.bot.lock:
                            self.bot.state["last_error"] = [_now_ms(), f"{type(exc).__name__}: {exc}"]
                    if self.log:
                        ev = self.bot.state["events"]
                        for t, msg in ev[max(0, len(ev) - (len(ev) - n_events)):] if len(ev) > n_events else []:
                            self.log(f"[{_iso(t)}] {msg}")
                        n_events = len(ev)
            self._stop.wait(POLL_SECONDS)

    def start(self) -> "BotRunner":
        if not self.thread:
            self.thread = threading.Thread(target=self.run_forever, name=self.name, daemon=True)
            self.thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()


def gold_bot(**kw) -> PaperBot:
    return PaperBot(BotSettings.gold_from_env(), GOLD_STATE_PATH, **kw)


def gold_runner(log=None) -> BotRunner:
    return BotRunner(gold_bot(), GOLD_LOCK_PATH, log=log, name="gold-paper-bot")
