"""Cloud backend for the XauBot panel: the bot runs here (Linux, e.g. on Render) and trades
through MetaApi's hosted MT5 terminal, so no Windows computer or VPS is needed.

It offers the same interface as panel/bot.py's BotController (connect / stop / command /
forget / view), so the same phone UI works for both backends.

  * Start: finds or creates your account on MetaApi, deploys its cloud terminal, then runs
    the trading engine (engine.py) in a background asyncio loop.
  * Your MT5 password goes to MetaApi once (HTTPS) and is stored by MetaApi, not here.
  * Restarts (Render redeploys, crashes, connection errors) resume automatically with backoff,
    because MetaApi keeps the login. A failed first start does not retry: it needs you.
  * Stop: optionally closes the bot's position, then undeploys the cloud terminal.
  * Risk state (daily pause, drawdown halt, manual pause) is saved on disk and survives restarts.
"""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import sys
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

PANEL_DIR = Path(__file__).resolve().parent.parent / "panel"
if str(PANEL_DIR) not in sys.path:
    sys.path.insert(0, str(PANEL_DIR))

from bot import (COMMANDS, LIVE_PHRASE, STALE_AFTER, InputError, _SERVER_RE,  # noqa: E402
                 _atomic_write, validate_settings)

from .engine import MAGIC, Engine, new_run_id  # noqa: E402
from .metaapi_broker import BrokerLoginError  # noqa: E402

RESTART_BACKOFF = [15, 30, 60, 120, 300, 600]


def make_broker_factory(simulate: bool):
    if simulate:
        from .sim_broker import SimBroker
        return lambda symbol, log, progress: SimBroker(symbol, log=log, progress=progress)
    from .metaapi_broker import from_env
    return lambda symbol, log, progress: from_env(symbol, log, progress)


class CloudController:
    backend = "cloud"

    def __init__(self, data_dir: Path, broker_factory, simulate: bool = False, token_set: bool = True):
        self.data = Path(data_dir)
        self.data.mkdir(parents=True, exist_ok=True)
        self.broker_factory = broker_factory
        self.simulate = simulate
        self.token_set = token_set
        self.lock = threading.RLock()
        self.events: deque[str] = deque(maxlen=40)
        self.mlog: deque[str] = deque(maxlen=30)
        self.busy = ""
        self._state_path = self.data / "cloud_state.json"
        self.state = {"desired_running": False, "account": None, "settings": validate_settings({}), "live": False,
                      "launch_id": "", "launched_at": 0, "last_error": "", "resume_ok": False, "risk": {}}
        try:
            self.state.update(json.loads(self._state_path.read_text()))
        except (OSError, ValueError):
            pass
        self.engine: Engine | None = None
        self.task: asyncio.Task | None = None
        self.last_status: dict | None = None
        self._stop_event: asyncio.Event | None = None
        self._stop_close = False
        self._exit_undeploy: bool | None = None    # set by _halt; None = decide from desired_running
        self._fails = 0
        self._next_restart = 0.0
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self._loop_main, daemon=True, name="xaubot-cloud").start()
        self._log("Panel started (cloud backend" + (", SIMULATION" if simulate else "") + ")")
        asyncio.run_coroutine_threadsafe(self._supervisor(), self.loop)

    # ------------------------------------------------------------------ plumbing
    def _loop_main(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def _submit(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def _log(self, text: str) -> None:
        self.events.append(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {text}")

    def _mlog(self, text: str) -> None:
        self.mlog.append(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {text}")

    def _progress(self, text: str) -> None:
        if self.busy and self.busy != "Stopping...":
            self.busy = text
        self._mlog(text)

    def _save(self) -> None:
        with self.lock:
            _atomic_write(self._state_path, json.dumps(self.state, indent=1))

    def _save_risk(self, key: str, d: dict) -> None:
        self.state.setdefault("risk", {})[key] = d
        self._save()

    def _alive(self) -> bool:
        return self.task is not None and not self.task.done()

    # ------------------------------------------------------------------ start
    def connect(self, login: str, password: str, server: str, live: bool, live_phrase: str,
                remember: bool, settings: dict) -> None:
        login = str(login).strip()
        server = str(server).strip()
        if not login.isdigit() or len(login) > 20:
            raise InputError("Account number must be digits only")
        if not _SERVER_RE.match(server):
            raise InputError("Server name looks wrong. Copy it exactly from MT5, e.g. MetaQuotes-Demo")
        if live and live_phrase.strip() != LIVE_PHRASE:
            raise InputError(f"To trade a real account, type exactly: {LIVE_PHRASE}")
        if len(password) > 128 or any(c in password for c in "\r\n\x00"):
            raise InputError("Password contains characters MT5 cannot accept")
        settings = validate_settings(settings)
        if not self.token_set:
            raise InputError("METAAPI_TOKEN is not set. On Render: your service → Environment → add METAAPI_TOKEN, "
                             "save, and wait for the redeploy.")
        prev = self.state.get("account") or {}
        same = str(prev.get("login")) == login and prev.get("server") == server
        if not password and not (same and prev.get("metaapi_id")):
            raise InputError("Enter the account password (this account is not on MetaApi yet)")
        with self.lock:
            if self.busy:
                raise InputError(f"Busy: {self.busy}")
            self.busy = "Starting..."
        self.state.update(account={"login": int(login), "server": server,
                                   "metaapi_id": prev.get("metaapi_id") if same else None},
                          settings=settings, live=bool(live), last_error="", resume_ok=False)
        self._save()
        self._fails = 0
        self._submit(self._restart(int(login), password, server, keep_deployed=same))

    async def _restart(self, login: int, password: str, server: str, keep_deployed: bool) -> None:
        try:
            if self._alive():
                self.busy = "Restarting..."
                await self._halt(close_positions=False, keep_deployed=keep_deployed)
            self.busy = "Starting..."
            self._start_task(login, password, server, user=True)
        except Exception as e:  # noqa: BLE001
            self.busy = ""
            self.state["last_error"] = f"Could not start: {e}"
            self._log(self.state["last_error"])

    def _start_task(self, login: int, password: str, server: str, user: bool) -> None:
        self.task = self.loop.create_task(self._run(login, password, server, user))

    async def _run(self, login: int, password: str, server: str, user: bool) -> None:
        run_id = new_run_id()
        s = self.state["settings"]
        live = bool(self.state.get("live"))
        self.state.update(launch_id=run_id, launched_at=time.time(), desired_running=True)
        self._save()
        broker = self.broker_factory(s["symbol"], self._mlog, self._progress)
        self._stop_event = asyncio.Event()
        self._stop_close, self._exit_undeploy = False, None
        engine = None
        self.busy = self.busy or "Connecting..."
        try:
            self._log(f"{'Starting' if user else 'Reconnecting'} bot: account {login} on {server}, "
                      f"{'LIVE' if live else 'demo'} mode, {s['risk_percent']:g}% risk")
            acct = self.state.get("account") or {}
            await broker.open(str(login), password, server, account_id=acct.get("metaapi_id"))
            password = ""
            if self.state.get("account"):
                self.state["account"]["metaapi_id"] = broker.account_id
            self._save()
            key = f"{login}|{server}|{s['symbol']}|{MAGIC}"
            engine = Engine(broker, s, live, self.state.get("risk", {}).get(key),
                            lambda d: self._save_risk(key, d), run_id)
            self.engine = engine
            self.busy = ""
            await engine.run(self._stop_event)
            if engine.state == "refused_live":
                self.state.update(desired_running=False, resume_ok=False, last_error="")
                self._log("Refused to start: " + engine.message)
            elif self._stop_close:
                self._log("Closing the bot's position before stopping")
                if not await engine.shutdown(True):
                    self._log("Position did not close within 20 s; it keeps its broker-side stop and target")
        except asyncio.CancelledError:
            self._log("Start cancelled")
            raise
        except BrokerLoginError as e:
            self.state.update(desired_running=False, resume_ok=False, last_error=str(e))
            self._log(str(e))
        except Exception as e:  # noqa: BLE001
            if engine is None and user:
                self.state.update(desired_running=False, last_error=f"Could not start the bot: {e}")
                self._log(self.state["last_error"])
            else:
                wait = RESTART_BACKOFF[min(self._fails, len(RESTART_BACKOFF) - 1)]
                self._next_restart = time.time() + wait
                self._log(f"Bot stopped by an error: {e}. Reconnecting in about {wait} s.")
        finally:
            if self.busy != "Stopping..." and self.busy != "Restarting...":
                self.busy = ""
            undeploy = self._exit_undeploy if self._exit_undeploy is not None else \
                not self.state.get("desired_running")      # error exits keep it deployed for the reconnect
            try:
                await broker.close(undeploy=undeploy)
            except Exception as e:  # noqa: BLE001
                self._log(f"Disconnect error: {e}")
            if engine is not None:
                if engine.state in ("running", "starting"):
                    engine.state = "stopped"
                engine.publish()
                self.last_status = engine.status
            self.engine = None
            self._save()

    # ------------------------------------------------------------------ stop
    async def _halt(self, close_positions: bool, keep_deployed: bool) -> None:
        task = self.task
        if not task or task.done():
            return
        self._stop_close, self._exit_undeploy = close_positions, not keep_deployed
        if self.engine is not None and self._stop_event is not None:
            self._stop_event.set()
        else:
            task.cancel()                      # still connecting
        try:
            await asyncio.wait_for(asyncio.shield(task), 90)
        except asyncio.TimeoutError:
            task.cancel()
        except asyncio.CancelledError:
            pass

    def stop(self, close_positions: bool) -> None:
        with self.lock:
            if self.busy == "Stopping...":
                raise InputError("Busy: Stopping...")
            self.busy = "Stopping..."
        self.state.update(desired_running=False, last_error="")
        self._save()
        self._submit(self._stop(close_positions))

    async def _stop(self, close_positions: bool) -> None:
        try:
            if self._alive():
                await self._halt(close_positions=close_positions, keep_deployed=False)
                self._log("Bot stopped" + ("" if close_positions else " (any open position keeps its broker SL/TP)"))
            else:
                acct = self.state.get("account") or {}
                if acct.get("metaapi_id"):        # a reconnect was pending: its terminal may still be deployed
                    broker = self.broker_factory(self.state["settings"]["symbol"], self._mlog, self._progress)
                    await broker.undeploy_account(acct["metaapi_id"])
                self._log("Bot stopped")
        except Exception as e:  # noqa: BLE001
            self._log(f"Stop failed: {e}")
        finally:
            self.busy = ""

    # ------------------------------------------------------------------ commands
    def command(self, cmd: str) -> str:
        if cmd not in COMMANDS:
            raise InputError("Unknown command")
        eng = self.engine
        st = eng.status if eng else None
        if not st or st.get("state") != "running" or time.time() - st.get("updated_unix", 0) > STALE_AFTER:
            raise InputError("The bot is not responding, so it cannot take commands right now")
        cid = f"{int(time.time())}{secrets.token_hex(3)}"
        self.loop.call_soon_threadsafe(eng.submit, cid, cmd)
        self._log(f"Sent command: {cmd.replace('_', ' ')}")
        return cid

    def forget(self) -> None:
        """Remove the account from MetaApi, which deletes the MT5 password MetaApi stores."""
        acct = self.state.get("account") or {}
        if self._alive() or self.state.get("desired_running"):
            raise InputError("Stop the bot first")
        if not acct.get("metaapi_id"):
            raise InputError("No MetaApi account is linked")
        with self.lock:
            if self.busy:
                raise InputError(f"Busy: {self.busy}")
            self.busy = "Removing account..."
        self._submit(self._forget(acct["metaapi_id"]))

    async def _forget(self, account_id: str) -> None:
        try:
            broker = self.broker_factory(self.state["settings"]["symbol"], self._mlog, self._progress)
            await broker.remove_account(account_id)
            if self.state.get("account"):
                self.state["account"]["metaapi_id"] = None
            self._save()
            self._log("Account removed from MetaApi (MetaApi deletes its stored password)")
        except Exception as e:  # noqa: BLE001
            self._log(f"Removing the account failed: {e}")
        finally:
            self.busy = ""

    # ------------------------------------------------------------------ supervisor
    async def _supervisor(self) -> None:
        await asyncio.sleep(1)
        while True:
            try:
                self._supervise()
            except Exception as e:  # noqa: BLE001
                self._log(f"Supervisor error: {e}")
            await asyncio.sleep(2)

    def _supervise(self) -> None:
        eng = self.engine
        if eng is not None and eng.state == "running":
            if not self.state.get("resume_ok"):
                self.state["resume_ok"] = True
                self._save()
            if time.time() - self.state.get("launched_at", 0) > 600:
                self._fails = 0
        if not self.state.get("desired_running") or self._alive() or self.busy:
            return
        acct = self.state.get("account") or {}
        if self.state.get("resume_ok") and acct.get("metaapi_id"):
            if time.time() < self._next_restart:
                return
            self._next_restart = time.time() + RESTART_BACKOFF[min(self._fails, len(RESTART_BACKOFF) - 1)]
            self._fails += 1
            self._start_task(int(acct["login"]), "", acct["server"], user=False)
        else:
            self.state.update(desired_running=False,
                              last_error="The bot stopped before it finished starting. Tap Start bot again.")
            self._save()
            self._log(self.state["last_error"])

    # ------------------------------------------------------------------ view
    def view(self) -> dict:
        eng = self.engine
        st = eng.status if (eng is not None and eng.status) else self.last_status
        if st and st.get("launch_id") != self.state.get("launch_id"):
            st = None
        alive = self._alive()
        age = (time.time() - st["updated_unix"]) if st and st.get("updated_unix") else None
        fresh = age is not None and age <= STALE_AFTER
        if self.busy:
            phase, label = "busy", self.busy
        elif st and st.get("state") == "refused_live":
            phase, label = "error", "Refused to start"
        elif not alive:
            if self.state.get("desired_running"):
                phase, label = "busy", "Reconnecting..."
            else:
                phase, label = ("error", "Stopped") if self.state.get("last_error") else ("stopped", "Stopped")
        elif not st:
            phase, label = "busy", "Starting..."
        elif not fresh:
            phase, label = "error", "Not responding"
        elif st.get("state") == "starting" or not st.get("connected"):
            phase, label = "warning", "Not connected"
        elif st.get("halted_dd"):
            phase, label = "critical", "Halted: drawdown limit"
        elif st.get("daily_paused"):
            phase, label = "warning", "Paused: daily loss limit"
        elif st.get("remote_paused"):
            phase, label = "warning", "Paused"
        elif not st.get("algo_allowed"):
            phase, label = "warning", "Trading not allowed"
        else:
            phase, label = "good", "Running"
        acct = self.state.get("account")
        return {
            "backend": "cloud", "phase": phase, "label": label, "terminal_running": alive, "status_age": age,
            "status": st, "busy": self.busy, "last_error": self.state.get("last_error", ""),
            "account": {"login": acct["login"], "server": acct["server"]} if acct else None,
            "live": self.state.get("live", False), "settings": self.state.get("settings"),
            "remembered": bool(acct and acct.get("metaapi_id")), "can_remember": False,
            "desired_running": bool(self.state.get("desired_running")),
            "simulate": self.simulate, "token_missing": not self.token_set,
            "events": list(self.events)[-15:], "terminal_log": list(self.mlog)[-15:],
            "live_phrase": LIVE_PHRASE, "defaults": validate_settings({}),
        }


def default_data_dir() -> Path:
    return Path(os.environ.get("PANEL_DATA_DIR", str(Path.home() / ".xaubotpanel"))).expanduser()
