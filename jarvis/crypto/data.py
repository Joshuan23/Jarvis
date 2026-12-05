"""Market data: live candles from Coinbase, history archives from Binance.

Both are public endpoints that need no API key or account.
  * Coinbase Exchange (api.exchange.coinbase.com) feeds the live paper bot. It
    serves US customers and is the venue the bot assumes you'd trade on later.
  * Binance's public archive (data.binance.vision) is used only for research:
    it offers months of 1-minute history as monthly zip files.
"""

from __future__ import annotations

import io
import json
import time
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .indicators import Bars, resample

USER_AGENT = "jarvis-crypto-paper-bot/1.0"
COINBASE = "https://api.exchange.coinbase.com"
BINANCE_ARCHIVE = "https://data.binance.vision/data/spot"

# display name -> (Coinbase product, Binance archive symbol)
MARKETS = {
    "BTC": ("BTC-USD", "BTCUSDT"),
    "ETH": ("ETH-USD", "ETHUSDT"),
    "SOL": ("SOL-USD", "SOLUSDT"),
    "XRP": ("XRP-USD", "XRPUSDT"),
    "DOGE": ("DOGE-USD", "DOGEUSDT"),
    "AVAX": ("AVAX-USD", "AVAXUSDT"),
    "LINK": ("LINK-USD", "LINKUSDT"),
    "GOLD": ("PAXG-USD", "PAXGUSDT"),   # PAX Gold: a token backed 1:1 by gold, tracks XAUUSD
}
COINBASE_GRANULARITIES = (60, 300, 900, 3600, 21600, 86400)


class DataError(RuntimeError):
    pass


def _get(url: str, timeout: float = 20.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def coinbase_candles(product: str, minutes: int, count: int, now_ms: int | None = None,
                     retries: int = 3) -> Bars:
    """The most recent `count` CLOSED candles for a Coinbase product (e.g. "BTC-USD").

    Coinbase omits minutes with no trades; those gaps are filled with flat
    candles at the previous close so bar counts stay aligned with time.
    """
    gran = minutes * 60
    now_ms = now_ms or int(time.time() * 1000)
    if gran not in COINBASE_GRANULARITIES:
        # e.g. 30-minute or 4-hour candles: build them from 15-minute or 1-hour ones
        base = max((g for g in COINBASE_GRANULARITIES if g < gran and gran % g == 0), default=None)
        if base is None:
            raise DataError(f"Coinbase has no {minutes}-minute candles")
        aligned = now_ms // (gran * 1000) * (gran * 1000)   # only whole, closed candles
        small = coinbase_candles(product, base // 60, (count + 1) * (gran // base), aligned, retries)
        big = resample(small, minutes)
        return big.slice(1, len(big))  # the first candle may be missing its start
    step = gran * 1000
    end = now_ms // step * step            # open time of the still-forming candle
    start = end - count * step
    rows: dict[int, list] = {}
    cursor = start
    while cursor < end:
        chunk_end = min(end, cursor + 300 * step)
        url = (f"{COINBASE}/products/{product}/candles?granularity={gran}"
               f"&start={_iso(cursor)}&end={_iso(chunk_end - 1000)}")
        for attempt in range(retries):
            try:
                data = json.loads(_get(url))
                break
            except Exception as exc:  # network blips, 429 rate limits
                if attempt == retries - 1:
                    raise DataError(f"Coinbase candles for {product} failed: {exc}") from exc
                time.sleep(1.5 * (attempt + 1))
        if isinstance(data, dict):
            raise DataError(f"Coinbase error for {product}: {data.get('message', data)}")
        for ts, low, high, open_, close, vol in data:
            t = int(ts) * 1000
            if start <= t < end:
                rows[t] = [t, float(open_), float(high), float(low), float(close), float(vol)]
        cursor = chunk_end
    if not rows:
        raise DataError(f"No candles returned for {product}")
    out, prev = [], None
    for t in range(min(rows), end, step):
        r = rows.get(t)
        if r is None:
            if prev is None:
                continue
            r = [t, prev, prev, prev, prev, 0.0]
        out.append(r)
        prev = r[4]
    return Bars.from_rows(out, minutes, product)


def coinbase_price(product: str) -> float:
    data = json.loads(_get(f"{COINBASE}/products/{product}/ticker"))
    return float(data["price"])


# ── Research history (Binance public archive) ─────────────────────────

def _read_kline_zip(raw: bytes) -> np.ndarray:
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        text = z.read(z.namelist()[0]).decode()
    rows = []
    for line in text.splitlines():
        f = line.split(",")
        if not f or not f[0].isdigit():
            continue  # header row
        t = int(f[0])
        if t > 10**14:  # newer archives use microseconds
            t //= 1000
        rows.append((t, float(f[1]), float(f[2]), float(f[3]), float(f[4]), float(f[5])))
    return np.asarray(rows, dtype=float)


def _archive(symbol: str, kind: str, stamp: str, cache_dir: Path, interval: str = "1m") -> np.ndarray:
    name = f"{symbol}-{interval}-{stamp}"
    cached = cache_dir / f"{name}.npy"
    if cached.exists():
        return np.load(cached)
    arr = _read_kline_zip(_get(f"{BINANCE_ARCHIVE}/{kind}/klines/{symbol}/{interval}/{name}.zip", timeout=120))
    np.save(cached, arr)
    return arr


INTERVAL_MINUTES = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240}


def binance_history(symbol: str, months: list[str], cache_dir: Path, days: list[str] | None = None,
                    interval: str = "1m") -> Bars:
    """History for e.g. "BTCUSDT" from monthly ("2026-05") and daily ("2026-11-03") archives.

    `interval` is the candle size ("1m" by default, "5m" for multi-year studies).

    A month whose monthly file isn't published yet (the first days of the next
    month) is assembled from its daily files instead.
    """
    import calendar
    cache_dir.mkdir(parents=True, exist_ok=True)
    parts = []
    for stamp in months:
        try:
            parts.append(_archive(symbol, "monthly", stamp, cache_dir, interval))
            continue
        except Exception:
            pass
        y, m = map(int, stamp.split("-"))
        got = 0
        for d in range(1, calendar.monthrange(y, m)[1] + 1):
            try:
                parts.append(_archive(symbol, "daily", f"{stamp}-{d:02d}", cache_dir, interval))
                got += 1
            except Exception:
                continue  # not published yet
        if not got:
            raise DataError(f"Could not download {symbol} history for {stamp}")
    for stamp in days or []:
        try:
            parts.append(_archive(symbol, "daily", stamp, cache_dir, interval))
        except Exception as exc:
            raise DataError(f"Could not download {symbol}-{interval}-{stamp}: {exc}") from exc
    if not parts:
        raise DataError(f"No history for {symbol}")
    a = np.concatenate(parts)
    a = a[np.argsort(a[:, 0], kind="stable")]
    a = a[np.r_[True, np.diff(a[:, 0]) > 0]]
    return Bars(a[:, 0].astype(np.int64), a[:, 1], a[:, 2], a[:, 3], a[:, 4], a[:, 5],
                INTERVAL_MINUTES[interval], symbol)


def binance_funding(symbol: str, months: list[str], cache_dir: Path) -> np.ndarray:
    """Perpetual-futures funding history: rows of (time ms, rate per funding period)."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    parts = []
    for stamp in months:
        cached = cache_dir / f"{symbol}-funding-{stamp}.npy"
        if cached.exists():
            parts.append(np.load(cached))
            continue
        try:
            raw = _get(f"https://data.binance.vision/data/futures/um/monthly/fundingRate/{symbol}/"
                       f"{symbol}-fundingRate-{stamp}.zip", timeout=60)
        except Exception:
            continue  # month not published yet
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            text = z.read(z.namelist()[0]).decode()
        rows = []
        for line in text.splitlines():
            f = line.split(",")
            if f and f[0].isdigit():
                rows.append((int(f[0]), float(f[2])))
        arr = np.asarray(rows, dtype=float)
        np.save(cached, arr)
        parts.append(arr)
    return np.concatenate(parts) if parts else np.zeros((0, 2))
