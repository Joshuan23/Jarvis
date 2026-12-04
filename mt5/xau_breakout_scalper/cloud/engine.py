"""The cloud bot's trading loop: XauBreakoutScalper's OnTick() logic driven by a broker adapter.

The adapter (metaapi_broker.MetaApiBroker, or sim_broker.SimBroker for simulation and tests) gives:
    snapshot()                       -> {"connected", "info", "price", "spec", "positions", "orders"}
                                        (MetaApi terminal-state dicts, no network call)
    await candles(timeframe, limit)  -> list[Candle], oldest first (may include the forming candle)
    await market_order(direction, volume, sl, tp, comment, client_id, slippage_points) -> {"position_id": ...}
    await modify_position(position_id, sl, tp)
    await close_position(position_id)
    await margin(direction, volume, price) -> float | None
    deals()                          -> list of MetaApi deal dicts (recent history)
Trade calls raise OrderError on a broker rejection.

Every ~0.5 s the engine runs, in the EA's order:
    UpdateRiskState -> ManagePositions (time exit) -> CheckEntry -> panel commands -> status
and publishes `self.status` in the same JSON shape the EA writes for the panel.
"""
from __future__ import annotations

import asyncio
import secrets
import time
from collections import deque
from datetime import datetime, timedelta

from . import strategy as S

VERSION = "cloud-1.0"
MAGIC = 26120401
LOOP_SECONDS = 0.5
M1_LIMIT = 80            # >= breakout bars + ATR period + slack
M5_LIMIT = 500           # EMA50 warm-up: 500 bars leaves no visible seed error


class OrderError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}" if code else message)
        self.code = code


class Engine:
    def __init__(self, broker, settings: dict, live: bool, risk: dict | None, save_risk, run_id: str,
                 retry_delay: float = 1.0):
        self.b = broker
        self.s = settings
        self.sym = settings["symbol"]
        self.live = live
        self.risk = S.RiskState.from_dict(risk)
        self._save_risk = save_risk
        self.run_id = run_id
        self.retry_delay = retry_delay           # waits for just-closed candles to be published (0 in tests)

        self.state = "starting"                  # starting | running | refused_live | stopped
        self.message = ""
        self.msgs: deque[str] = deque(maxlen=20)
        self.counters = dict(signals=0, entries=0, skip_spread=0, skip_min_lot=0, skip_margin=0, skip_stops=0,
                             order_failures=0, time_exits=0)
        self.status: dict | None = None
        self.snap: dict = {}
        self.now: datetime | None = None

        self.last_signal_bar: datetime | None = None
        self.pending = 0
        self.pending_since: datetime | None = None
        self.signal_atr = 0.0
        self._m5_key: datetime | None = None
        self._m5: list[S.Candle] = []

        self._cmds: asyncio.Queue | None = None
        self._done_ids: deque[str] = deque(maxlen=50)
        self.last_cmd_id = ""
        self.last_cmd_result = ""
        self._closing: dict[str, float] = {}
        self._last_save = 0.0
        self._trades_at = 0.0
        self._trades_npos = -1
        self._recent: list[dict] = []
        self._today = {"trades": 0, "net": 0.0}
        self._seq = 0

    # ------------------------------------------------------------------ helpers
    def note(self, text: str) -> None:
        stamp = S.mt5_time(self.now) if self.now else time.strftime("%Y.%m.%d %H:%M:%S", time.gmtime())
        self.msgs.append(f"{stamp}  {text}")

    def _persist(self) -> None:
        self._save_risk(self.risk.to_dict())
        self.risk.dirty = False
        self._last_save = time.time()

    @property
    def info(self) -> dict:
        return self.snap.get("info") or {}

    @property
    def spec(self) -> dict:
        return self.snap.get("spec") or {}

    @property
    def price(self) -> dict:
        return self.snap.get("price") or {}

    def my_positions(self) -> list[dict]:
        return [p for p in (self.snap.get("positions") or [])
                if p.get("symbol") == self.sym and int(p.get("magic") or 0) == MAGIC]

    def has_exposure(self) -> bool:
        if self.my_positions():
            return True
        hedging = self.info.get("marginMode", "ACCOUNT_MARGIN_MODE_RETAIL_HEDGING") == "ACCOUNT_MARGIN_MODE_RETAIL_HEDGING"
        if not hedging and any(p.get("symbol") == self.sym for p in (self.snap.get("positions") or [])):
            return True               # netting account: any position on the symbol blocks us
        return any(o.get("symbol") == self.sym and int(o.get("magic") or 0) == MAGIC
                   for o in (self.snap.get("orders") or []))

    def trading_permitted(self) -> bool:
        return bool(self.info.get("tradeAllowed", True)) and not self.info.get("investorMode")

    def trade_mode(self) -> str:
        t = self.info.get("type", "")
        return "real" if t == "ACCOUNT_TRADE_MODE_REAL" else "contest" if t == "ACCOUNT_TRADE_MODE_CONTEST" else "demo"

    def value_per_price_unit(self) -> float:
        tick = float(self.spec.get("tickSize") or 0)
        ltv = float(self.price.get("lossTickValue") or 0)
        if tick > 0 and ltv > 0:
            return ltv / tick
        if self.spec.get("profitCurrency") and self.spec.get("profitCurrency") == self.info.get("currency"):
            return float(self.spec.get("contractSize") or 0)
        return 0.0

    # ------------------------------------------------------------------ main loop
    async def run(self, stop: asyncio.Event) -> None:
        self._cmds = asyncio.Queue()
        errors = 0
        while not stop.is_set() and self.state != "refused_live":
            try:
                await self.step()
                errors = 0
            except Exception as e:  # noqa: BLE001 - keep trading loop alive; repeated failures end the run
                errors += 1
                self.note(f"Error: {e}")
                if errors >= 20:
                    raise
            await self.process_commands()
            self.publish()
            try:
                await asyncio.wait_for(stop.wait(), LOOP_SECONDS)
            except asyncio.TimeoutError:
                pass
        await self.process_commands()
        self.publish()

    def submit(self, cid: str, cmd: str) -> None:
        """Thread-safe enqueue is done by the controller via loop.call_soon_threadsafe."""
        if self._cmds is not None:
            self._cmds.put_nowait((cid, cmd))

    async def step(self) -> None:
        self.snap = self.b.snapshot() or {}
        info, price, spec = self.snap.get("info"), self.snap.get("price"), self.snap.get("spec")
        if not self.snap.get("connected") or not info or not price or not spec or not price.get("brokerTime"):
            return
        self.now = S.parse_broker_time(price["brokerTime"])
        if self.state == "starting":
            if self.trade_mode() == "real" and not self.live:
                self.state = "refused_live"
                self.message = ("Real-money account detected but live trading was not enabled. Choose 'Real money' "
                                "and type the confirmation phrase, or use a demo account.")
                self.note(self.message)
                return
            self.state = "running"
            # don't act on a candle that was already half over when the bot started
            self.last_signal_bar = S.floor_minutes(self.now, 1)
            self.note(f"Started {VERSION}, risk {self.s['risk_percent']:.2f}%/trade, symbol {self.sym}")
            self.note(f"Connected to {self.trade_mode()} account {info.get('login')} ({info.get('currency')}) "
                      f"at {info.get('broker', '')}")
            if self.trade_mode() == "real":
                self.note("LIVE TRADING ENABLED: real money at risk.")
        if self.state != "running":
            return
        await self.update_risk()
        await self.manage_positions()
        await self.check_entry()

    # ------------------------------------------------------------------ risk
    async def update_risk(self) -> None:
        for m in self.risk.update(self.now.strftime("%Y-%m-%d"), float(self.info.get("equity") or 0),
                                  self.s["daily_loss_percent"], self.s["peak_dd_percent"]):
            self.note(m)
        if (self.risk.halted_dd or self.risk.daily_paused) and self.my_positions():
            await self.close_all("peak drawdown halt" if self.risk.halted_dd else "daily loss pause")
        if self.risk.dirty or time.time() - self._last_save > 60:
            self._persist()

    async def close_all(self, why: str) -> int:
        """Close every position of this bot. Returns how many close requests succeeded."""
        ok = 0
        for p in self.my_positions():
            pid = str(p.get("id"))
            if time.time() - self._closing.get(pid, 0) < 5:      # already closing; state not updated yet
                continue
            self._closing[pid] = time.time()
            try:
                await self.b.close_position(pid)
                ok += 1
                self.note(f"Closed #{pid}: {why}")
            except Exception as e:  # noqa: BLE001
                self.note(f"Close #{pid} ({why}) failed: {e}")
        return ok

    async def manage_positions(self) -> None:
        tmin = int(self.s["time_exit_minutes"])
        if tmin <= 0:
            return
        for p in self.my_positions():
            opened = S.parse_broker_time(p.get("brokerTime") or p.get("time"))
            pid = str(p.get("id"))
            if (self.now - opened).total_seconds() >= tmin * 60 and time.time() - self._closing.get(pid, 0) >= 5:
                self._closing[pid] = time.time()
                try:
                    await self.b.close_position(pid)
                    self.counters["time_exits"] += 1
                    self.note(f"Time exit: closed #{pid} after {tmin} min")
                except Exception as e:  # noqa: BLE001
                    self.note(f"Time exit close #{pid} failed: {e}")

    # ------------------------------------------------------------------ entries
    async def check_entry(self) -> None:
        now = self.now
        bar_t = S.floor_minutes(now, 1)
        if bar_t != self.last_signal_bar:
            self.last_signal_bar = bar_t
            self.pending = 0
            if not (self.risk.halted_dd or self.risk.daily_paused or self.risk.remote_paused) and \
                    S.in_session(now, self.s["session_start"], self.s["session_end"]) and not self.has_exposure():
                sig = await self.evaluate(bar_t)
                if sig:
                    self.pending, self.pending_since = sig, now
                    self.counters["signals"] += 1
        if self.pending == 0:
            return
        if self.risk.halted_dd or self.risk.daily_paused or self.risk.remote_paused or self.has_exposure() or \
                not S.in_session(now, self.s["session_start"], self.s["session_end"]) or not self.trading_permitted():
            self.pending = 0
            return
        mode = self.spec.get("tradeMode") or "SYMBOL_TRADE_MODE_FULL"
        if mode != "SYMBOL_TRADE_MODE_FULL" and not (
                (mode == "SYMBOL_TRADE_MODE_LONGONLY" and self.pending > 0) or
                (mode == "SYMBOL_TRADE_MODE_SHORTONLY" and self.pending < 0)):
            self.pending = 0
            return
        r = await self.execute_entry(self.pending)
        if r != 0:
            self.pending = 0
            return
        if S.SIGNAL_WINDOW_SEC <= 0 or (now - self.pending_since).total_seconds() > S.SIGNAL_WINDOW_SEC:
            self.pending = 0

    async def _completed(self, tf: str, limit: int, before: datetime, minutes: int) -> list[S.Candle]:
        bars = await self.b.candles(tf, limit)
        return [c for c in bars if c.t + timedelta(minutes=minutes) <= before]

    async def evaluate(self, bar_t: datetime) -> int:
        m1 = await self._completed("1m", M1_LIMIT, bar_t, 1)
        for _ in range(3):        # the candle that just closed may take a moment to appear in the history API
            if m1 and m1[-1].t >= bar_t - timedelta(minutes=1):
                break
            await asyncio.sleep(self.retry_delay)
            m1 = await self._completed("1m", M1_LIMIT, bar_t, 1)
        m5_key = S.floor_minutes(bar_t, S.TREND_MINUTES)
        want_m5 = S.floor_minutes(bar_t - timedelta(minutes=S.TREND_MINUTES), S.TREND_MINUTES)
        if self._m5_key != m5_key or not self._m5 or self._m5[-1].t < want_m5:
            self._m5 = await self._completed("5m", M5_LIMIT, bar_t, S.TREND_MINUTES)
            if not self._m5 or self._m5[-1].t < want_m5:
                await asyncio.sleep(self.retry_delay)
                self._m5 = await self._completed("5m", M5_LIMIT, bar_t, S.TREND_MINUTES)
            self._m5_key = m5_key
        sig, atr = S.evaluate_signal(m1, self._m5, bar_t, int(self.s["breakout_bars"]),
                                     bool(self.s["allow_longs"]), bool(self.s["allow_shorts"]))
        self.signal_atr = atr or 0.0
        return sig

    async def execute_entry(self, direction: int) -> int:
        """1 entered, 0 retryable rejection (spread), -1 final rejection. Mirrors ExecuteEntry()."""
        bid, ask = float(self.price.get("bid") or 0), float(self.price.get("ask") or 0)
        if bid <= 0 or ask <= 0:
            return 0
        spread = ask - bid
        if spread > float(self.s["max_spread"]) + 1e-9:
            self.counters["skip_spread"] += 1
            self.note(f"Skip {'BUY' if direction > 0 else 'SELL'} signal: spread {spread:.2f} > max "
                      f"{self.s['max_spread']:.2f}")
            return 0
        atr = self.signal_atr
        if atr <= 0:
            return -1
        spec = self.spec
        tick = float(spec.get("tickSize") or spec.get("point") or 0.01)
        point = float(spec.get("point") or tick)
        digits = int(spec.get("digits") if spec.get("digits") is not None else 2)
        dist = float(self.s["atr_stop_mult"]) * atr
        stops_lvl = float(spec.get("stopsLevel") or 0) * point
        if dist < spread + stops_lvl + tick:
            self.counters["skip_stops"] += 1
            self.note(f"Skip signal: stop distance {dist:.2f} is inside spread + broker stop level")
            return -1
        entry = ask if direction > 0 else bid
        sl, tp = S.stops_for(direction, entry, dist, float(self.s["reward_risk"]), tick, digits)

        vstep = float(spec.get("volumeStep") or spec.get("minVolume") or 0.01)
        vmin = float(spec.get("minVolume") or vstep)
        vmax = float(spec.get("maxVolume") or 1e9)
        margin_per_lot = None
        try:
            m = await self.b.margin(direction, vmin, entry)
            margin_per_lot = (m / vmin) if m else None
        except Exception as e:  # noqa: BLE001 - margin check is a safety net; the broker checks margin too
            self.note(f"Margin estimate unavailable ({e}); relying on the broker's check")
        size = S.calc_lots(entry, sl, float(self.info.get("equity") or 0), float(self.info.get("freeMargin") or 0),
                           float(self.s["risk_percent"]), self.value_per_price_unit(),
                           float(self.s["commission_per_lot"]), vmin, vmax, vstep,
                           currency=self.info.get("currency", ""), margin_per_lot=margin_per_lot)
        side = "BUY" if direction > 0 else "SELL"
        if size.lots <= 0:
            if size.skip == "min_lot":
                self.counters["skip_min_lot"] += 1
            elif size.skip == "margin":
                self.counters["skip_margin"] += 1
            self.note(f"Skip {side} signal: {size.why}")
            return -1

        self._seq += 1
        comment = f"XBS {'L' if direction > 0 else 'S'} {atr:.2f}"[:14]
        client_id = f"x{self.run_id[:6]}{self._seq:03d}"
        try:
            res = await self.b.market_order(direction, size.lots, sl, tp, comment, client_id,
                                            max(0, round(S.MAX_DEVIATION_PRICE / point)))
        except OrderError as e:
            self.counters["order_failures"] += 1
            self.note(f"Order failed: {e} (lots {size.lots:.2f} sl {sl} tp {tp} spread {spread:.2f})")
            return -1
        self.counters["entries"] += 1
        pid = str(res.get("position_id") or "")
        pos = await self._wait_position(pid)
        fill = float(pos.get("openPrice")) if pos else entry
        self.note(f"Opened {side} {size.lots:.2f} lots @ {fill:.{digits}f}, SL {sl:.{digits}f}, TP {tp:.{digits}f}")
        if pos:
            await self.reanchor(direction, dist, pos, tick, point, digits)
        self._trades_at = 0
        return 1

    async def _wait_position(self, pid: str, timeout: float = 5.0) -> dict | None:
        deadline = time.time() + timeout
        while True:
            self.snap = self.b.snapshot() or self.snap
            for p in self.my_positions():
                if not pid or str(p.get("id")) == pid:
                    return p
            if time.time() >= deadline:
                return None
            await asyncio.sleep(0.2)

    async def reanchor(self, direction: int, dist: float, pos: dict, tick: float, point: float, digits: int) -> None:
        """ReanchorToFill(): keep the planned stop distance from the actual fill price."""
        fill = float(pos.get("openPrice") or 0)
        if fill <= 0:
            return
        want_sl, want_tp = S.stops_for(direction, fill, dist, float(self.s["reward_risk"]), tick, digits)
        cur_sl = float(pos.get("stopLoss") or 0)
        if abs(want_sl - cur_sl) < tick * 0.5:
            return
        bid, ask = float(self.price.get("bid") or 0), float(self.price.get("ask") or 0)
        gap = float(self.spec.get("stopsLevel") or 0) * point
        ok = (want_sl < bid - gap and want_tp > bid + gap) if direction > 0 else \
             (want_sl > ask + gap and want_tp < ask - gap)
        if not ok:
            return                                  # keep the original broker-side stops
        try:
            await self.b.modify_position(str(pos.get("id")), want_sl, want_tp)
        except Exception as e:  # noqa: BLE001
            self.note(f"Re-anchor #{pos.get('id')} failed: {e}")

    # ------------------------------------------------------------------ panel commands
    async def process_commands(self) -> None:
        if self._cmds is None:
            return
        while not self._cmds.empty():
            cid, cmd = self._cmds.get_nowait()
            if cid in self._done_ids:
                continue
            self._done_ids.append(cid)
            if cmd == "pause":
                self.risk.remote_paused, self.pending = True, 0
                result = "New entries paused"
            elif cmd == "resume":
                self.risk.remote_paused = False
                result = "New entries resumed"
            elif cmd == "close_all":
                self.snap = self.b.snapshot() or self.snap
                self._closing.clear()
                await self.close_all("panel request")
                for _ in range(15):                  # give the position list a moment to update
                    self.snap = self.b.snapshot() or self.snap
                    if not self.my_positions():
                        break
                    await asyncio.sleep(0.2)
                result = "Positions closed" if not self.my_positions() else \
                    "Close requested; position still open (see messages)"
            elif cmd == "reset_dd":
                eq = float(self.info.get("equity") or 0)
                if eq <= 0:
                    result = "Not connected to the broker; try again"
                else:
                    self.risk.halted_dd, self.risk.peak_equity = False, eq
                    result = f"Drawdown halt cleared; peak reset to {eq:.2f}"
            else:
                result = f"Unknown command: {cmd}"
            self.risk.dirty = True
            self.last_cmd_id, self.last_cmd_result = cid, result
            self.note(f"Panel: {result}")
            self._persist()

    async def shutdown(self, close_positions: bool) -> bool:
        """Close this bot's positions (if asked). Returns True when none are left open."""
        self.snap = self.b.snapshot() or self.snap
        if not close_positions or not self.my_positions():
            return not self.my_positions()
        self._closing.clear()
        await self.close_all("bot stopped")
        for _ in range(40):
            await asyncio.sleep(0.5)
            self.snap = self.b.snapshot() or self.snap
            if not self.my_positions():
                return True
        return False

    # ------------------------------------------------------------------ status
    def _refresh_trades(self) -> None:
        npos = len(self.my_positions())
        if time.time() - self._trades_at < 30 and npos == self._trades_npos:
            return
        if not self.now:
            return
        self._trades_at, self._trades_npos = time.time(), npos
        now = self.now
        since = now - timedelta(days=7)
        deals = [d for d in (self.b.deals() or []) if d.get("symbol") == self.sym and d.get("brokerTime")]
        mine = {str(d.get("positionId")) for d in deals
                if d.get("entryType") == "DEAL_ENTRY_IN" and int(d.get("magic") or 0) == MAGIC}
        trades: dict[str, dict] = {}
        for d in deals:
            pid = str(d.get("positionId"))
            if pid not in mine or d.get("type") not in ("DEAL_TYPE_BUY", "DEAL_TYPE_SELL"):
                continue
            t = trades.setdefault(pid, {"net": 0.0, "dir": 0, "volume": 0.0, "close": None, "reason": ""})
            t["net"] += float(d.get("profit") or 0) + float(d.get("commission") or 0) + float(d.get("swap") or 0)
            if d.get("entryType") == "DEAL_ENTRY_IN":
                t["dir"] = 1 if d.get("type") == "DEAL_TYPE_BUY" else -1
                t["volume"] = float(d.get("volume") or 0)
            else:
                t["close"] = S.parse_broker_time(d["brokerTime"])
                t["reason"] = d.get("reason") or ""
        closed = sorted((t for t in trades.values() if t["close"] and t["close"] >= since),
                        key=lambda t: t["close"], reverse=True)
        day = now.strftime("%Y-%m-%d")
        today = [t for t in closed if t["close"].strftime("%Y-%m-%d") == day]
        self._today = {"trades": len(today), "net": round(sum(t["net"] for t in today), 2)}
        names = {"DEAL_REASON_SL": "SL", "DEAL_REASON_TP": "TP", "DEAL_REASON_EXPERT": "EA",
                 "DEAL_REASON_SO": "Stop-out", "DEAL_REASON_CLIENT": "Manual", "DEAL_REASON_MOBILE": "Manual",
                 "DEAL_REASON_WEB": "Manual"}
        self._recent = [{"close_time": S.mt5_time(t["close"]), "dir": t["dir"], "volume": round(t["volume"], 2),
                         "net": round(t["net"], 2), "exit": names.get(t["reason"], "other")} for t in closed[:10]]

    def publish(self) -> None:
        info, price, spec = self.info, self.price, self.spec
        digits = int(spec.get("digits") if spec.get("digits") is not None else 2)
        bid, ask = price.get("bid"), price.get("ask")
        pos = None
        mine = self.my_positions()
        if mine and self.now:
            p = mine[0]
            opened = S.parse_broker_time(p.get("brokerTime") or p.get("time"))
            tmin = int(self.s["time_exit_minutes"])
            left = int(tmin * 60 - (self.now - opened).total_seconds()) if tmin > 0 else -1
            profit = float(p.get("unrealizedProfit", p.get("profit")) or 0) + float(p.get("swap") or 0)
            pos = {"ticket": p.get("id"), "dir": 1 if p.get("type") == "POSITION_TYPE_BUY" else -1,
                   "volume": round(float(p.get("volume") or 0), 2), "price_open": p.get("openPrice"),
                   "sl": p.get("stopLoss") or 0, "tp": p.get("takeProfit") or 0, "profit": round(profit, 2),
                   "open_time": S.mt5_time(opened), "seconds_to_time_exit": left}
        if self.state == "running":
            try:
                self._refresh_trades()
            except Exception as e:  # noqa: BLE001
                self.note(f"Trade history unavailable: {e}")
        r = lambda v, d=2: round(float(v), d) if v is not None else None  # noqa: E731
        self.status = {
            "v": 1, "ea_version": VERSION, "backend": "cloud", "state": self.state, "message": self.message,
            "launch_id": self.run_id, "updated_unix": int(time.time()),
            "server_time": S.mt5_time(self.now) if self.now else "",
            "connected": bool(self.snap.get("connected")), "algo_allowed": self.trading_permitted() if info else False,
            "investor_mode": bool(info.get("investorMode")),
            "login": info.get("login"), "server": info.get("server"), "company": info.get("broker", ""),
            "trade_mode": self.trade_mode() if info else "", "currency": info.get("currency", ""),
            "balance": r(info.get("balance")), "equity": r(info.get("equity")), "margin": r(info.get("margin")),
            "free_margin": r(info.get("freeMargin")), "symbol": self.sym,
            "bid": r(bid, digits), "ask": r(ask, digits),
            "spread": r(ask - bid, digits) if bid is not None and ask is not None else None,
            "max_spread": self.s["max_spread"],
            "in_session": S.in_session(self.now, self.s["session_start"], self.s["session_end"]) if self.now else False,
            "halted_dd": self.risk.halted_dd, "daily_paused": self.risk.daily_paused,
            "remote_paused": self.risk.remote_paused, "day_start_equity": r(self.risk.day_start_equity),
            "peak_equity": r(self.risk.peak_equity), "daily_limit_pct": self.s["daily_loss_percent"],
            "peak_dd_limit_pct": self.s["peak_dd_percent"], "risk_pct": self.s["risk_percent"],
            "live_enabled": self.live, "position": pos, "today": self._today, "recent_trades": self._recent,
            "counters": dict(self.counters), "last_cmd_id": self.last_cmd_id, "last_cmd_result": self.last_cmd_result,
            "messages": list(self.msgs),
        }


def new_run_id() -> str:
    return secrets.token_hex(8)
