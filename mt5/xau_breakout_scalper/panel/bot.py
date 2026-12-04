"""Controls the MT5 terminal that runs XauBreakoutScalper, and talks to the EA.

How it works
  * Start: writes the EA inputs (.set) and a fresh launch id into the terminal's
    MQL5 folders, writes a one-time startup .ini containing the login, then starts
    `terminal64.exe /portable /config:<ini>`. MT5 logs in and attaches the EA to an
    XAUUSD M1 chart. The .ini is deleted as soon as the EA reports in (or after
    90 s at most; 300 s under Wine on Linux), so the password does not stay on disk.
  * Status: the EA rewrites MQL5\\Files\\XauBreakoutScalper_status.json every 2 s.
  * Commands: the panel writes MQL5\\Files\\XauBreakoutScalper_cmd.txt
    ("<id> pause|resume|close_all|reset_dd"); the EA executes and acknowledges.
  * Stop: optionally closes the bot's position first, then closes the terminal.
  * Watchdog: if the terminal dies while the bot should be running, it is
    restarted with the remembered (encrypted) login, at most 3 times per
    30 minutes. Without a remembered login the panel asks you to reconnect.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

EA_NAME = "XauBreakoutScalper"
STATUS_FILE = "XauBreakoutScalper_status.json"
CMD_FILE = "XauBreakoutScalper_cmd.txt"
LAUNCH_FILE = "XauBreakoutScalper_launch.txt"
SET_FILE = "XauBreakoutScalper_panel.set"
LIVE_PHRASE = "I ACCEPT LIVE TRADING RISK"
STALE_AFTER = 15          # seconds without a status update => "not responding"
COMMANDS = {"pause", "resume", "close_all", "reset_dd"}

# Panel setting -> (EA input, kind, default, min, max). Ranges are enforced server-side.
SETTINGS = {
    "symbol":             ("", "symbol", "XAUUSD", None, None),
    "risk_percent":       ("InpRiskPercent", "float", 0.25, 0.01, 2.0),
    "session_start":      ("", "time", "09:00", None, None),
    "session_end":        ("", "time", "21:00", None, None),
    "max_spread":         ("InpMaxSpreadPrice", "float", 0.35, 0.01, 5.0),
    "commission_per_lot": ("InpCommissionPerLotRT", "float", 7.0, 0.0, 100.0),
    "daily_loss_percent": ("InpDailyLossPercent", "float", 1.0, 0.1, 10.0),
    "peak_dd_percent":    ("InpPeakDDPercent", "float", 6.0, 0.5, 50.0),
    "breakout_bars":      ("InpBreakoutBars", "int", 10, 1, 100),
    "atr_stop_mult":      ("InpAtrStopMult", "float", 1.0, 0.1, 10.0),
    "reward_risk":        ("InpRewardRisk", "float", 1.5, 0.1, 10.0),
    "time_exit_minutes":  ("InpTimeExitMinutes", "int", 10, 0, 1440),
    "allow_longs":        ("InpAllowLongs", "bool", True, None, None),
    "allow_shorts":       ("InpAllowShorts", "bool", True, None, None),
}

# Every EA input, with the starter defaults (Presets/XauBreakoutScalper_demo.set).
EA_DEFAULTS = {
    "InpAllowLive": "false", "InpLiveConfirm": "", "InpTrendTF": "5", "InpFastEMA": "20", "InpSlowEMA": "50",
    "InpSignalTF": "1", "InpBreakoutBars": "10", "InpAtrPeriod": "14", "InpAtrStopMult": "1.0",
    "InpRewardRisk": "1.5", "InpTimeExitMinutes": "10", "InpAllowLongs": "true", "InpAllowShorts": "true",
    "InpSignalWindowSec": "0", "InpSessionStartHour": "9", "InpSessionStartMinute": "0",
    "InpSessionEndHour": "21", "InpSessionEndMinute": "0", "InpMaxSpreadPrice": "0.35",
    "InpMaxDeviationPrice": "0.30", "InpReanchorToFill": "true", "InpRiskPercent": "0.25",
    "InpCommissionPerLotRT": "7.0", "InpEstSlippagePerSide": "0.05", "InpMaxLots": "0.0",
    "InpDailyLossPercent": "1.0", "InpPeakDDPercent": "6.0", "InpResetToken": "", "InpMagic": "26120401",
    "InpRunTag": "panel", "InpWriteCsv": "true", "InpMinTradesForScore": "100",
    "InpModelCommissionIfZero": "false", "InpPanelBridge": "true", "InpPanelLaunchId": "",
}

_SYMBOL_RE = re.compile(r"^[A-Za-z0-9._#+\-]{1,31}$")
_SERVER_RE = re.compile(r"^[A-Za-z0-9 ._\-]{2,64}$")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


class InputError(ValueError):
    """A user-facing validation error."""


def validate_settings(raw: dict) -> dict:
    out = {}
    for key, (_inp, kind, default, lo, hi) in SETTINGS.items():
        v = raw.get(key, default)
        if kind == "bool":
            out[key] = bool(v)
            continue
        if kind == "symbol":
            v = str(v).strip()
            if not _SYMBOL_RE.match(v):
                raise InputError("Symbol may only contain letters, digits and . _ # + -")
        elif kind == "time":
            v = str(v).strip()
            if not _TIME_RE.match(v):
                raise InputError(f"{key.replace('_', ' ').capitalize()} must look like 09:00")
        else:
            try:
                v = int(v) if kind == "int" else float(v)
            except (TypeError, ValueError):
                raise InputError(f"{key.replace('_', ' ').capitalize()} must be a number") from None
            if v != v or not (lo <= v <= hi):
                raise InputError(f"{key.replace('_', ' ').capitalize()} must be between {lo:g} and {hi:g}")
        out[key] = v
    if not (out["allow_longs"] or out["allow_shorts"]):
        raise InputError("Allow longs, shorts, or both")
    return out


def build_set(settings: dict, live: bool, launch_id: str) -> str:
    vals = dict(EA_DEFAULTS)
    for key, (inp, kind, *_r) in SETTINGS.items():
        if not inp:
            continue
        v = settings[key]
        vals[inp] = ("true" if v else "false") if kind == "bool" else (str(v) if kind == "int" else f"{v:g}")
    sh, sm = settings["session_start"].split(":")
    eh, em = settings["session_end"].split(":")
    vals.update(InpSessionStartHour=str(int(sh)), InpSessionStartMinute=str(int(sm)),
                InpSessionEndHour=str(int(eh)), InpSessionEndMinute=str(int(em)),
                InpAllowLive="true" if live else "false", InpLiveConfirm=LIVE_PHRASE if live else "",
                InpPanelBridge="true", InpPanelLaunchId=launch_id)
    return "; written by the XauBot panel\r\n" + "".join(f"{k}={v}\r\n" for k, v in vals.items())


def _ini_value(v: str) -> str:
    if any(c in v for c in "\r\n\x00"):
        raise InputError("Line breaks are not allowed")
    return v


def build_ini(login: int, password: str, server: str, symbol: str) -> str:
    return "\r\n".join([
        "[Common]",
        f"Login={login}",
        f"Password={_ini_value(password)}",
        f"Server={_ini_value(server)}",
        "NewsEnable=0",
        "[Charts]",
        "ProfileLast=XauBotPanel",
        "[Experts]",
        "AllowLiveTrading=1",
        "AllowDllImport=0",
        "Enabled=1",
        "Account=0",
        "Profile=0",
        "[StartUp]",
        f"Expert={EA_NAME}",
        f"ExpertParameters={SET_FILE}",
        f"Symbol={symbol}",
        "Period=M1",
        "",
    ])


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + f".{secrets.token_hex(4)}.tmp")
    tmp.write_text(text, encoding="ascii", newline="")
    os.replace(tmp, path)


def _tail_utf16(path: Path, lines: int = 15) -> list[str]:
    """MT5 journals are UTF-16LE. Return the last few lines."""
    try:
        size = path.stat().st_size
        with open(path, "rb") as fh:
            start = max(0, size - 24000)
            start -= start % 2
            fh.seek(start)
            data = fh.read()
        text = data.decode("utf-16-le", errors="replace").lstrip("﻿")
        return [ln.rstrip() for ln in text.splitlines() if ln.strip()][-lines:]
    except OSError:
        return []


class CredentialStore:
    """Remembers login + password + server, encrypted (Windows DPAPI, or an AES key file on Linux).

    A small plaintext side file keeps only login + server, so the status poll
    never has to decrypt the password.
    """

    def __init__(self, path: Path, protect, unprotect):
        self.path, self._protect, self._unprotect = path, protect, unprotect
        self.meta_path = path.with_name(path.stem + "_meta.json")

    def meta(self) -> dict | None:
        try:
            return json.loads(self.meta_path.read_text()) if self.path.exists() else None
        except (OSError, ValueError):
            return None

    def matches(self, login, server) -> bool:
        m = self.meta()
        return bool(m and str(m.get("login")) == str(login) and m.get("server") == server)

    @property
    def available(self) -> bool:
        return self._protect is not None

    def exists(self) -> bool:
        return self.path.exists()

    def save(self, login: int, password: str, server: str) -> None:
        blob = self._protect(json.dumps({"login": login, "password": password, "server": server}).encode())
        tmp = self.path.with_suffix(".tmp")
        tmp.write_bytes(blob)
        os.replace(tmp, self.path)
        _atomic_write(self.meta_path, json.dumps({"login": login, "server": server}))

    def load(self) -> dict | None:
        try:
            return json.loads(self._unprotect(self.path.read_bytes()))
        except Exception:
            return None

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)
        self.meta_path.unlink(missing_ok=True)


class BotController:
    def __init__(self, terminal, terminal_dir: Path, data_dir: Path, store: CredentialStore, simulate: bool = False,
                 start_timeout: int = 90):
        self.term = terminal
        self.start_timeout = start_timeout      # seconds to wait for the EA to report in after a start
        self.tdir = Path(terminal_dir)
        self.files = self.tdir / "MQL5" / "Files"
        self.presets = self.tdir / "MQL5" / "Presets"
        self.data = Path(data_dir)
        self.launch_dir = self.data / "launch"
        self.store = store
        self.simulate = simulate
        self.lock = threading.RLock()
        self.events: deque[str] = deque(maxlen=40)
        self.busy = ""                      # "Starting..." / "Stopping..." while an action runs
        self._restarts: deque[float] = deque(maxlen=10)
        self._status_cache: dict | None = None
        self._state_path = self.data / "panel_state.json"
        self.state = {"desired_running": False, "account": None, "settings": validate_settings({}),
                      "live": False, "launch_id": "", "launched_at": 0, "last_error": ""}
        try:
            self.state.update(json.loads(self._state_path.read_text()))
        except (OSError, ValueError):
            pass
        for d in (self.data, self.launch_dir, self.files, self.presets):
            d.mkdir(parents=True, exist_ok=True)
        for leftover in self.launch_dir.glob("*.ini"):      # never leave a password file behind
            leftover.unlink(missing_ok=True)
        self._log("Panel started" + (" in SIMULATION mode" if simulate else ""))
        threading.Thread(target=self._watchdog, daemon=True).start()

    # ----------------------------------------------------------------- helpers
    def _log(self, text: str) -> None:
        self.events.append(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {text}")

    def _save(self) -> None:
        _atomic_write(self._state_path, json.dumps(self.state, indent=1))

    def read_status(self) -> dict | None:
        try:
            raw = (self.files / STATUS_FILE).read_text(encoding="utf-8", errors="replace")
            self._status_cache = json.loads(raw)
        except (OSError, ValueError):
            pass   # file being replaced right now: keep the previous copy
        return self._status_cache

    def _current_status(self) -> dict | None:
        st = self.read_status()
        if st and st.get("launch_id") == self.state.get("launch_id"):
            return st
        return None

    # ----------------------------------------------------------------- start
    def connect(self, login: str, password: str, server: str, live: bool, live_phrase: str,
                remember: bool, settings: dict) -> None:
        login = str(login).strip()
        server = str(server).strip()
        if not login.isdigit() or len(login) > 20:
            raise InputError("Account number must be digits only")
        if not _SERVER_RE.match(server):
            raise InputError("Server name looks wrong. Copy it exactly from MT5, e.g. MetaQuotes-Demo")
        if live and live_phrase.strip() != LIVE_PHRASE:
            raise InputError(f'To trade a real account, type exactly: {LIVE_PHRASE}')
        if len(password) > 128 or any(c in password for c in "\r\n\x00"):
            raise InputError("Password contains characters MT5 cannot accept")
        settings = validate_settings(settings)
        if not password:
            saved = self.store.load() if self.store.matches(login, server) else None
            if not saved:
                raise InputError("Enter the account password (no saved password for this account and server)")
            password = saved["password"]
        if remember and not self.store.available:
            raise InputError("Remembering the password is not available here")
        if not self.simulate and not (self.tdir / "MQL5" / "Experts" / f"{EA_NAME}.ex5").exists():
            raise InputError(f"{EA_NAME}.ex5 not found in {self.tdir / 'MQL5' / 'Experts'}. "
                             "Copy the .mq5 there and compile it in MetaEditor (F7) first.")
        with self.lock:
            if self.busy:
                raise InputError(f"Busy: {self.busy}")
            self.busy = "Starting..."
        if remember:
            self.store.save(int(login), password, server)
        elif self.store.exists() and not self.store.matches(login, server):
            self.store.clear()              # a different account: don't keep the old one around
        self.state.update(account={"login": int(login), "server": server}, settings=settings, live=bool(live),
                          last_error="")
        threading.Thread(target=self._start_worker, args=(int(login), password, server), daemon=True).start()

    def _start_worker(self, login: int, password: str, server: str) -> None:
        try:
            self._launch(login, password, server, reason="Starting bot")
        except Exception as e:     # noqa: BLE001 - shown to the user
            self.state["last_error"] = f"Could not start MT5: {e}"
            self.state["desired_running"] = False
            self._save()
            self._log(self.state["last_error"])
        finally:
            self.busy = ""

    def _launch(self, login: int, password: str, server: str, reason: str) -> None:
        self._alive_at = 0
        if self.term.is_alive():
            self._log("Closing the running terminal first")
            self.term.stop()
        settings = self.state["settings"]
        launch_id = secrets.token_hex(8)
        _atomic_write(self.presets / SET_FILE, build_set(settings, self.state["live"], launch_id))
        _atomic_write(self.files / LAUNCH_FILE, launch_id + "\r\n")
        (self.files / STATUS_FILE).unlink(missing_ok=True)
        ini = self.launch_dir / f"start_{launch_id}.ini"
        text = build_ini(login, password, server, settings["symbol"])
        # plain ASCII when possible; otherwise UTF-16 with BOM, the encoding MT5 uses for its own .ini files
        ini.write_bytes(text.encode("ascii") if text.isascii() else b"\xff\xfe" + text.encode("utf-16-le"))
        try:
            self.state.update(launch_id=launch_id, launched_at=time.time(), desired_running=True)
            self._save()
            self._log(f"{reason}: account {login} on {server}, {'LIVE' if self.state['live'] else 'demo'} mode, "
                      f"{settings['risk_percent']:g}% risk")
            self.term.start(ini)
            deadline = time.time() + self.start_timeout
            while time.time() < deadline:            # wait for the EA to report in, then delete the ini
                if self._current_status():
                    break
                time.sleep(1)
        finally:
            ini.unlink(missing_ok=True)
        st = self._current_status()
        if not st:
            self._log(f"The EA has not reported in after {self.start_timeout} s. Check the terminal (see Logs).")
        elif not st.get("connected"):
            self._log("MT5 started but is not connected to the broker yet. Check account, password and server.")
        else:
            self._log(f"EA running on {st.get('trade_mode', '?')} account {st.get('login')}")

    # ----------------------------------------------------------------- stop
    def stop(self, close_positions: bool) -> None:
        with self.lock:
            if self.busy:
                raise InputError(f"Busy: {self.busy}")
            self.busy = "Stopping..."
        self.state["desired_running"] = False
        self.state["last_error"] = ""
        self._save()
        threading.Thread(target=self._stop_worker, args=(close_positions,), daemon=True).start()

    def _stop_worker(self, close_positions: bool) -> None:
        try:
            st = self._current_status()
            if close_positions and st and st.get("position"):
                self._log("Closing the bot's position before stopping")
                self._send("close_all")
                deadline = time.time() + 20
                while time.time() < deadline:
                    time.sleep(1)
                    st = self._current_status()
                    if st and not st.get("position"):
                        break
                else:
                    self._log("Position did not close within 20 s; it keeps its broker-side stop and target")
            self.term.stop()
            self._log("Bot stopped" + ("" if close_positions else " (any open position keeps its broker SL/TP)"))
        except Exception as e:     # noqa: BLE001
            self._log(f"Stop failed: {e}")
        finally:
            self._alive_at = 0
            self.busy = ""

    # ----------------------------------------------------------------- commands
    def _send(self, cmd: str) -> str:
        cid = f"{int(time.time())}{secrets.token_hex(3)}"
        path = self.files / CMD_FILE
        existing = ""
        try:
            existing = path.read_text(encoding="ascii")
        except OSError:
            pass
        _atomic_write(path, existing + f"{cid} {cmd}\r\n")
        return cid

    def command(self, cmd: str) -> str:
        if cmd not in COMMANDS:
            raise InputError("Unknown command")
        st = self._current_status()
        if not st or time.time() - st.get("updated_unix", 0) > STALE_AFTER or st.get("state") != "running":
            raise InputError("The bot is not responding, so it cannot take commands right now")
        cid = self._send(cmd)
        self._log(f"Sent command: {cmd.replace('_', ' ')}")
        return cid

    def forget(self) -> None:
        self.store.clear()
        self._log("Saved password deleted")

    # ----------------------------------------------------------------- watchdog
    def _watchdog(self) -> None:
        time.sleep(3)
        while True:
            try:
                self._check_terminal()
            except Exception as e:  # noqa: BLE001
                self._log(f"Watchdog error: {e}")
            time.sleep(15)

    def _check_terminal(self) -> None:
        if self.busy or not self.state.get("desired_running") or self.term.is_alive():
            return
        self._alive_at = 0
        now = time.time()
        recent = [t for t in self._restarts if now - t < 1800]
        acct = self.state.get("account") or {}
        saved = self.store.load() if self.store.matches(acct.get("login"), acct.get("server")) else None
        if saved and len(recent) < 3:
            self._restarts.append(now)
            self.busy = "Restarting..."
            try:
                self._launch(int(saved["login"]), saved["password"], saved["server"],
                             reason="Terminal was not running, restarting")
            finally:
                self.busy = ""
        else:
            self.state["desired_running"] = False
            self.state["last_error"] = ("The MT5 terminal closed unexpectedly. Enter your password to reconnect."
                                        if not saved else "MT5 keeps closing (3 restarts in 30 min). Check the server.")
            self._save()
            self._log(self.state["last_error"])

    # ----------------------------------------------------------------- view
    def _alive_cached(self) -> bool:
        now = time.time()
        if now - getattr(self, "_alive_at", 0) > 2:
            self._alive, self._alive_at = self.term.is_alive(), now
        return self._alive

    def view(self) -> dict:
        alive = self._alive_cached()
        raw = self.read_status()
        st = raw if raw and raw.get("launch_id") == self.state.get("launch_id") else None
        age = (time.time() - st["updated_unix"]) if st and st.get("updated_unix") else None
        fresh = age is not None and age <= STALE_AFTER

        if self.busy:
            phase, label = "busy", self.busy
        elif st and st.get("state") in ("refused_live", "bad_parameters", "init_failed") and \
                (alive or self.state.get("desired_running")):
            phase, label = "error", "Refused to start"
        elif not alive:
            phase, label = ("error", "Stopped") if self.state.get("last_error") else ("stopped", "Stopped")
        elif not st:
            starting = time.time() - self.state.get("launched_at", 0) < self.start_timeout + 30
            phase, label = ("busy", "Starting...") if starting else ("error", "Not responding")
        elif st.get("state") == "stopped" or not fresh:
            phase, label = "error", "Not responding"
        elif not st.get("connected"):
            phase, label = "warning", "Not connected"
        elif st.get("halted_dd"):
            phase, label = "critical", "Halted: drawdown limit"
        elif st.get("daily_paused"):
            phase, label = "warning", "Paused: daily loss limit"
        elif st.get("remote_paused"):
            phase, label = "warning", "Paused"
        elif not st.get("algo_allowed"):
            phase, label = "warning", "Algo trading off"
        else:
            phase, label = "good", "Running"

        logs = []
        today = datetime.now().strftime("%Y%m%d")
        if alive or st:
            logs = _tail_utf16(self.tdir / "logs" / f"{today}.log", 12)
            logs += _tail_utf16(self.tdir / "MQL5" / "Logs" / f"{today}.log", 12)
        acct = self.state.get("account")
        return {
            "phase": phase, "label": label, "terminal_running": alive, "status_age": age,
            "status": st, "busy": self.busy, "last_error": self.state.get("last_error", ""),
            "account": acct, "live": self.state.get("live", False), "settings": self.state.get("settings"),
            "remembered": bool(acct and self.store.matches(acct.get("login"), acct.get("server"))),
            "can_remember": self.store.available, "simulate": self.simulate,
            "events": list(self.events)[-15:], "terminal_log": logs, "live_phrase": LIVE_PHRASE,
            "defaults": validate_settings({}),
        }
