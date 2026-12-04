"""Simulation mode: a fake MT5 terminal + EA for trying the panel without MetaTrader.

It reads the same launch .ini / .set / launch-id files the real terminal would,
writes a status JSON in the same format as the EA, and obeys the same command
file. Prices and trades are random. Nothing here touches a broker.
Password "wrong" simulates a failed login; a server name containing "Real" or
"Live" simulates a real account (refused unless live mode was enabled).
"""
from __future__ import annotations

import configparser
import json
import os
import random
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from bot import CMD_FILE, LAUNCH_FILE, LIVE_PHRASE, SET_FILE, STATUS_FILE


def _read_set(path: Path) -> dict:
    out = {}
    for line in path.read_text(encoding="ascii", errors="replace").splitlines():
        if "=" in line and not line.startswith(";"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


class SimTerminal:
    def __init__(self, terminal_dir: Path):
        self.dir = Path(terminal_dir)
        self.files = self.dir / "MQL5" / "Files"
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def is_alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self, ini_path: Path) -> int:
        self.stop()
        cfg = configparser.ConfigParser(interpolation=None)
        raw = Path(ini_path).read_bytes()
        cfg.read_string(raw[2:].decode("utf-16-le") if raw.startswith(b"\xff\xfe") else raw.decode("ascii"))
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(dict(cfg["Common"]), dict(cfg["StartUp"])), daemon=True)
        self._thread.start()
        return os.getpid()

    def stop(self, timeout: float = 5.0) -> None:
        if self._thread and self._thread.is_alive():
            self._stop.set()
            self._thread.join(timeout)
            self._write_status(getattr(self, "_last", {}) | {"state": "stopped", "message": "terminal closed",
                                                              "updated_unix": int(time.time())})

    # ---------------------------------------------------------------- fake EA
    def _write_status(self, st: dict) -> None:
        if not st:
            return
        tmp = self.files / (STATUS_FILE + ".tmp")
        tmp.write_text(json.dumps(st), encoding="ascii")
        os.replace(tmp, self.files / STATUS_FILE)

    def _journal(self, text: str) -> None:
        logs = self.dir / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        f = logs / (datetime.now().strftime("%Y%m%d") + ".log")
        line = f"XX\t0\t{datetime.now():%H:%M:%S.%f}"[:-3] + f"\tNetwork\t{text}\r\n"
        new = not f.exists()
        with open(f, "ab") as fh:
            fh.write(line.encode("utf-16-le") if not new else "﻿".encode("utf-16-le") + line.encode("utf-16-le"))

    def _run(self, common: dict, startup: dict) -> None:
        rnd = random.Random(7)
        time.sleep(1.5)                                     # "terminal starting"
        params = _read_set(self.dir / "MQL5" / "Presets" / startup.get("expertparameters", SET_FILE))
        launch = (self.files / LAUNCH_FILE).read_text(encoding="ascii").strip()
        if params.get("InpPanelLaunchId") != launch:
            self._stop.wait()
            return
        login, server = int(common.get("login", "0")), common.get("server", "")
        connected = common.get("password") != "wrong"
        real = "real" in server.lower() or "live" in server.lower()
        live_ok = params.get("InpAllowLive") == "true" and params.get("InpLiveConfirm") == LIVE_PHRASE
        risk = float(params.get("InpRiskPercent", "0.25"))
        if not connected:
            self._journal(f"'{login}': authorization on {server} failed (Invalid account)")
        else:
            self._journal(f"'{login}': authorized on {server}")
        base = {"v": 1, "ea_version": "1.10-sim", "launch_id": launch, "login": login, "server": server,
                "company": "Simulated Broker", "trade_mode": "real" if real else "demo", "currency": "USD",
                "symbol": startup.get("symbol", "XAUUSD"), "max_spread": float(params.get("InpMaxSpreadPrice", 0.35)),
                "daily_limit_pct": float(params.get("InpDailyLossPercent", 1)), "risk_pct": risk,
                "peak_dd_limit_pct": float(params.get("InpPeakDDPercent", 6)), "live_enabled": live_ok}
        if real and not live_ok:
            self._write_status(base | {"state": "refused_live", "updated_unix": int(time.time()), "connected": True,
                                       "message": "Real account detected but live trading was not enabled."})
            self._stop.wait()            # like MT5: the terminal stays open, the EA is gone
            return

        balance = 10000.0
        price = 2650.0
        day_start = peak = balance
        pos = None
        trades: list[dict] = []
        msgs = [f"{datetime.now():%Y.%m.%d %H:%M:%S}  Started v1.10-sim, risk {risk:.2f}%/trade"]
        paused = halted = False
        done_ids: set[str] = set()
        last_id = last_result = ""
        n = 0
        while not self._stop.is_set():
            n += 1
            price += rnd.gauss(0, 0.35)
            spread = round(rnd.uniform(0.12, 0.30), 2)
            # commands
            cmd = self.files / CMD_FILE
            if cmd.exists():
                work = self.files / (CMD_FILE + ".work")
                os.replace(cmd, work)
                for line in work.read_text(encoding="ascii").splitlines():
                    if " " not in line:
                        continue
                    cid, c = line.split(" ", 1)
                    if cid in done_ids:
                        continue
                    done_ids.add(cid)
                    if c == "pause":
                        paused, last_result = True, "New entries paused"
                    elif c == "resume":
                        paused, last_result = False, "New entries resumed"
                    elif c == "close_all":
                        if pos:
                            balance += pos["profit"]
                            trades.insert(0, {"close_time": f"{datetime.now():%Y.%m.%d %H:%M:%S}", "dir": pos["dir"],
                                              "volume": pos["volume"], "net": round(pos["profit"], 2), "exit": "EA"})
                            pos = None
                        last_result = "Positions closed"
                    elif c == "reset_dd":
                        halted, peak, last_result = False, balance, f"Drawdown halt cleared; peak reset to {balance:.2f}"
                    else:
                        last_result = f"Unknown command: {c}"
                    last_id = cid
                    msgs.append(f"{datetime.now():%Y.%m.%d %H:%M:%S}  Panel: {last_result}")
                work.unlink()
            # trading
            if connected:
                if pos:
                    move = (price - pos["price_open"]) * pos["dir"]
                    pos["profit"] = round(move * pos["volume"] * 100 - 0.5, 2)
                    pos["seconds_to_time_exit"] -= 1
                    hit = "SL" if move <= -pos["dist"] else "TP" if move >= 1.5 * pos["dist"] else \
                          "EA" if pos["seconds_to_time_exit"] <= 0 else None
                    if hit:
                        balance += pos["profit"]
                        trades.insert(0, {"close_time": f"{datetime.now():%Y.%m.%d %H:%M:%S}", "dir": pos["dir"],
                                          "volume": pos["volume"], "net": round(pos["profit"], 2), "exit": hit})
                        msgs.append(f"{datetime.now():%Y.%m.%d %H:%M:%S}  Closed by {hit}: {pos['profit']:+.2f}")
                        pos = None
                elif not paused and not halted and n % 12 == 3:
                    d = rnd.choice([1, -1])
                    dist = 2.0
                    vol = max(0.01, round(balance * risk / 100 / (dist * 100 + 7), 2))
                    pos = {"ticket": 1000 + n, "dir": d, "volume": vol, "price_open": round(price, 2),
                           "sl": round(price - d * dist, 2), "tp": round(price + d * 1.5 * dist, 2), "profit": -0.5,
                           "open_time": f"{datetime.now():%Y.%m.%d %H:%M:%S}", "seconds_to_time_exit": 40, "dist": dist}
                    msgs.append(f"{datetime.now():%Y.%m.%d %H:%M:%S}  Opened {'BUY' if d > 0 else 'SELL'} {vol:.2f} lots")
            equity = balance + (pos["profit"] if pos else 0.0)
            peak = max(peak, equity)
            today = [t for t in trades]
            st = base | {
                "state": "running", "message": "", "updated_unix": int(datetime.now(timezone.utc).timestamp()),
                "server_time": f"{datetime.now():%Y.%m.%d %H:%M:%S}", "connected": connected, "algo_allowed": True,
                "balance": round(balance, 2), "equity": round(equity, 2), "margin": 0.0 if not pos else 52.0,
                "free_margin": round(equity - (52.0 if pos else 0.0), 2), "bid": round(price, 2),
                "ask": round(price + spread, 2), "spread": spread, "in_session": True, "halted_dd": halted,
                "daily_paused": False, "remote_paused": paused, "day_start_equity": day_start,
                "peak_equity": round(peak, 2),
                "position": None if not pos else {k: v for k, v in pos.items() if k != "dist"},
                "today": {"trades": len(today), "net": round(sum(t["net"] for t in today), 2)},
                "recent_trades": trades[:10], "counters": {"signals": n // 12, "entries": len(trades) + (1 if pos else 0)},
                "last_cmd_id": last_id, "last_cmd_result": last_result, "messages": msgs[-20:],
            }
            self._last = st
            self._write_status(st)
            self._stop.wait(1.0)
