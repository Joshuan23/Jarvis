// Strategy, sizing and risk rules of XauBreakoutScalper.mq5 (v1.10), ported from ../cloud/strategy.py.
//
// Pure functions and a small state class, no I/O, so everything here is unit-tested directly
// (test/strategy.test.js). The engine feeds it OANDA data.
//
// Times are epoch milliseconds (UTC). Sessions and the trading day use the "server clock":
// New York time + 7 hours, the clock most MT5 gold brokers use (midnight = 17:00 New York,
// when OANDA's trading day rolls over). Candle maths does not depend on the clock.

export const FAST_EMA = 20;
export const SLOW_EMA = 50;
export const ATR_PERIOD = 14;
export const TREND_MINUTES = 5;            // InpTrendTF = M5
export const EST_SLIPPAGE_PER_SIDE = 0.05;   // gold, $/oz (= 5 pips); other instruments: instrumentProfile()
export const MAX_DEVIATION_PRICE = 0.30;     // gold, $/oz (= 30 pips)

/** 10^n as the nearest double (10 ** -4 in JavaScript is 0.00009999999999999999). */
export const pow10 = (n) => Number(`1e${n}`);

/** Pip size, lot size and cost assumptions for an OANDA instrument (from its spec: type, pipLocation).
 *  Gold keeps the EA's numbers: slippage $0.05/oz per side and a $0.30 price bound (pip = $0.01). */
export function instrumentProfile(spec = {}) {
  const pip = pow10(Number.isFinite(+spec.pipLocation) ? +spec.pipLocation : -2);
  if (spec.type === "CURRENCY") return { pip, lot: 100_000, slipPips: 0.2, devPips: 2 };
  if (spec.type === "METAL") return { pip, lot: 100, slipPips: 5, devPips: 30 };
  return { pip, lot: 1, slipPips: 1, devPips: 10 };
}
export const MIN = 60_000;

// ------------------------------------------------------------------ clock
const nyFormat = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York", hourCycle: "h23",
  year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit",
});

/** Milliseconds to add to UTC to get New York wall-clock time (-5 h or -4 h). */
export function newYorkOffsetMs(utcMs) {
  const p = Object.fromEntries(nyFormat.formatToParts(new Date(utcMs)).map((x) => [x.type, x.value]));
  const wall = Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour, +p.minute, +p.second);
  return Math.round((wall - Math.floor(utcMs / 1000) * 1000) / MIN) * MIN;
}

/** UTC -> server clock (New York + 7 h), as epoch ms to read with the getUTC* methods. */
export function toServer(utcMs) {
  return utcMs + newYorkOffsetMs(utcMs) + 7 * 3_600_000;
}

const pad = (n, w = 2) => String(n).padStart(w, "0");

/** Like MT5 TimeToString(t, TIME_DATE|TIME_SECONDS), which the panel expects. */
export function fmtServer(serverMs) {
  const d = new Date(serverMs);
  return `${d.getUTCFullYear()}.${pad(d.getUTCMonth() + 1)}.${pad(d.getUTCDate())} ` +
    `${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())}`;
}

/** Trading day YYYY-MM-DD of a server-clock time. */
export function tradingDay(serverMs) {
  const d = new Date(serverMs);
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}`;
}

export function floorMinutes(ms, minutes) {
  const step = minutes * MIN;
  return Math.floor(ms / step) * step;
}

/** The EA's InSession(): [start, end) on the server clock; start == end means always; may wrap midnight. */
export function inSession(serverMs, start, end) {
  const d = new Date(serverMs);
  const m = d.getUTCHours() * 60 + d.getUTCMinutes();
  const [sh, sm] = start.split(":").map(Number);
  const [eh, em] = end.split(":").map(Number);
  const s = sh * 60 + sm, e = eh * 60 + em;
  if (s === e) return true;
  if (s < e) return s <= m && m < e;
  return m >= s || m < e;
}

// ------------------------------------------------------------------ indicators
/** MT5 iMA(MODE_EMA, PRICE_CLOSE): seeded with the first close, alpha = 2/(period+1). */
export function emaValues(closes, period) {
  if (!closes.length) return [];
  const a = 2 / (period + 1);
  const out = [closes[0]];
  for (let i = 1; i < closes.length; i++) out.push(closes[i] * a + out[i - 1] * (1 - a));
  return out;
}

/** MT5 iATR of the LAST bar: simple average of the last `period` true ranges. Needs period + 1 bars. */
export function atrLast(bars, period) {
  if (bars.length < period + 1) return null;
  let sum = 0;
  for (let i = bars.length - period; i < bars.length; i++) {
    const prev = bars[i - 1], cur = bars[i];
    sum += Math.max(cur.high, prev.close) - Math.min(cur.low, prev.close);
  }
  return sum / period;
}

/** Trend from the last COMPLETED M5 candle, as in EvaluateSignal(): the M5 bar containing
 *  (newBar - 5 min), which must have closed by newBar. Returns {trend, fast, slow, bar}. */
export function trendAt(m5, newBar, minutes = TREND_MINUTES) {
  const target = newBar - minutes * MIN;
  let idx = -1;
  for (let i = m5.length - 1; i >= 0; i--) {     // iBarShift(exact=false)
    if (m5[i].t <= target) { idx = i; break; }
  }
  if (idx < 0 || m5[idx].t + minutes * MIN > newBar) return { trend: 0, fast: null, slow: null, bar: null };
  const closes = m5.slice(0, idx + 1).map((c) => c.close);
  if (closes.length < SLOW_EMA) return { trend: 0, fast: null, slow: null, bar: m5[idx] };
  const fast = emaValues(closes, FAST_EMA).at(-1);
  const slow = emaValues(closes, SLOW_EMA).at(-1);
  return { trend: fast > slow ? 1 : fast < slow ? -1 : 0, fast, slow, bar: m5[idx] };
}

/** Hourly strategy: at the open of hour `newHour`, trade in the direction of EMA20 vs EMA50 on the last
 *  completed H1 candle. Returns {dir, atr} (atr = ATR(14) of H1, for the stop). */
export function evaluateHourly(h1, newHour, allowLongs, allowShorts) {
  h1 = h1.filter((c) => c.t + 60 * MIN <= newHour);
  const atr = atrLast(h1, ATR_PERIOD);
  const { trend } = trendAt(h1, newHour, 60);
  if (trend > 0 && allowLongs) return { dir: 1, atr };
  if (trend < 0 && allowShorts) return { dir: -1, atr };
  return { dir: 0, atr };
}

// ------------------------------------------------------------------ trend + POI (order block) strategy
export const POI_STOP_BUFFER_ATR = 0.25;     // stop this far (x ATR of M5) beyond the zone
export const POI_DISPLACEMENT_BARS = 3;      // the strong move must happen within 3 M5 candles

/** Order-block zones ("points of interest") on M5 candles completed before `beforeT`, newest first.
 *  Demand zone (dir 1): the last down candle before a strong up move: within 3 candles a close at least
 *  dispAtr x ATR(14) of M5 above that candle's high. The zone is the candle's low..high. Supply zone (dir -1)
 *  is the mirror. A zone is dropped once an M5 candle closes through its far side ("broken"), or when it is
 *  older than lookbackBars. Returns [{dir, low, high, t, formedT}] (t = the order-block candle's open time). */
export function findPOIs(m5, beforeT, dispAtr, lookbackBars) {
  const bars = m5.filter((c) => c.t + 5 * MIN <= beforeT);
  const atr = atrLast(bars, ATR_PERIOD);
  if (!(atr > 0)) return [];
  const zones = [];
  for (let i = Math.max(0, bars.length - lookbackBars); i < bars.length - 1; i++) {
    const ob = bars[i], next = bars[i + 1];
    const moves = bars.slice(i + 1, i + 1 + POI_DISPLACEMENT_BARS);
    let dir = 0, j = -1;
    if (ob.close < ob.open && next.close > next.open) {
      j = moves.findIndex((c) => c.close - ob.high >= dispAtr * atr);
      if (j >= 0) dir = 1;
    } else if (ob.close > ob.open && next.close < next.open) {
      j = moves.findIndex((c) => ob.low - c.close >= dispAtr * atr);
      if (j >= 0) dir = -1;
    }
    if (!dir) continue;
    const formed = i + 1 + j;
    const later = bars.slice(formed + 1);
    const broken = dir > 0 ? later.some((c) => c.close < ob.low) : later.some((c) => c.close > ob.high);
    if (!broken) zones.push({ dir, low: ob.low, high: ob.high, t: ob.t, formedT: bars[formed].t });
  }
  return zones.reverse();
}

/** At the open of `newBar`: if the trend on M15 (EMA20 vs EMA50) is up and the M1 candle that just closed
 *  dipped into a demand zone and closed up (close > open, still above the zone), buy; mirror for sells.
 *  `used` holds zones already traded (by t). Returns {dir, atr (M5), zone, stop} (stop = raw price). */
export function evaluatePOI(m1, m5, m15, newBar, { dispAtr, lookbackBars, allowLongs, allowShorts, used = {} }) {
  m1 = m1.filter((c) => c.t < newBar);
  const none = { dir: 0, atr: null, zone: null, stop: null };
  const sig = m1.at(-1);
  if (!sig || sig.t + MIN !== newBar) return none;
  const { trend } = trendAt(m15, newBar, 15);
  if (trend === 0 || (trend > 0 && !allowLongs) || (trend < 0 && !allowShorts)) return none;
  const bars = m5.filter((c) => c.t + 5 * MIN <= sig.t);
  const atr = atrLast(bars, ATR_PERIOD);
  for (const z of findPOIs(m5, sig.t, dispAtr, lookbackBars)) {
    if (z.dir !== trend || used[z.t]) continue;
    const touched = trend > 0
      ? sig.low <= z.high && sig.open > z.low && sig.close > sig.open && sig.close >= z.low
      : sig.high >= z.low && sig.open < z.high && sig.close < sig.open && sig.close <= z.high;
    if (!touched) continue;
    const stop = trend > 0 ? z.low - POI_STOP_BUFFER_ATR * atr : z.high + POI_STOP_BUFFER_ATR * atr;
    return { dir: trend, atr, zone: z, stop };
  }
  return { ...none, atr };
}

/** Signal at the open of `newBar` (right after an M1 candle closed). m1 / m5: candles
 *  {t, open, high, low, close}, oldest first. Mirrors EvaluateSignal():
 *    long  if trend up   and close[1] > max(high[2..n+1])
 *    short if trend down and close[1] < min(low[2..n+1])
 *  Returns {dir, atr} (atr = ATR(14) of the signal candle). */
export function evaluateSignal(m1, m5, newBar, breakoutBars, allowLongs, allowShorts) {
  m1 = m1.filter((c) => c.t < newBar);
  m5 = m5.filter((c) => c.t + TREND_MINUTES * MIN <= newBar);
  const atr = atrLast(m1, ATR_PERIOD);
  const { trend } = trendAt(m5, newBar);
  const n = breakoutBars;
  if (trend === 0 || m1.length < n + 1) return { dir: 0, atr };
  const sig = m1.at(-1);
  const prior = m1.slice(-1 - n, -1);
  if (trend > 0 && allowLongs && sig.close > Math.max(...prior.map((c) => c.high))) return { dir: 1, atr };
  if (trend < 0 && allowShorts && sig.close < Math.min(...prior.map((c) => c.low))) return { dir: -1, atr };
  return { dir: 0, atr };
}

// ------------------------------------------------------------------ prices
const roundDigits = (p, digits) => {
  const f = 10 ** Math.max(0, digits);
  return Math.round(p * f) / f;
};
export const roundToTick = (p, tick, digits) => roundDigits(Math.round(p / tick) * tick, digits);
export const roundDownTick = (p, tick, digits) => roundDigits(Math.floor(p / tick + 1e-9) * tick, digits);
export const roundUpTick = (p, tick, digits) => roundDigits(Math.ceil(p / tick - 1e-9) * tick, digits);

/** SL/TP exactly as ExecuteEntry()/ReanchorToFill(): SL rounded away from the entry, TP to the nearest tick. */
export function stopsFor(dir, entry, dist, rewardRisk, tick, digits) {
  if (dir > 0) return [roundDownTick(entry - dist, tick, digits), roundToTick(entry + rewardRisk * dist, tick, digits)];
  return [roundUpTick(entry + dist, tick, digits), roundToTick(entry - rewardRisk * dist, tick, digits)];
}

export function stepDigits(step) {
  let d = 0;
  while (d < 8 && Math.abs(step * 10 ** d - Math.round(step * 10 ** d)) > 1e-9) d++;
  return d;
}

/** CalcLots(), in OANDA units: units so that the stop loss + 2x estimated slippage + round-turn
 *  commission cost at most riskPct of equity. Rounds DOWN to the unit step; skips if the minimum
 *  size would exceed the budget; reduces to fit 90% of the free margin.
 *  valuePerPriceUnit: account-currency value of a 1.0 price move for 1 unit (losing side).
 *  Returns {units, why, skip: "" | "min_size" | "margin" | "error", perUnit}. */
export function calcUnits({ entry, sl, equity, freeMargin, riskPct, valuePerPriceUnit, commissionPerUnitRT = 0,
  vmin, vmax, vstep, currency = "", maxUnits = 0, marginPerUnit = null, estSlippage = EST_SLIPPAGE_PER_SIDE }) {
  if (!(valuePerPriceUnit > 0)) return { units: 0, why: "no conversion rate from OANDA", skip: "error", perUnit: 0 };
  const budget = equity * riskPct / 100;
  const loss = Math.abs(entry - sl) * valuePerPriceUnit;
  const slip = estSlippage > 0 ? 2 * estSlippage * valuePerPriceUnit : 0;
  const perUnit = loss + slip + Math.max(0, commissionPerUnitRT);
  if (!(perUnit > 0)) return { units: 0, why: "non-positive risk per unit", skip: "error", perUnit: 0 };
  if (!(vstep > 0)) vstep = vmin;
  let v = Math.floor(budget / perUnit / vstep + 1e-9) * vstep;
  if (maxUnits > 0) v = Math.min(v, Math.floor(maxUnits / vstep + 1e-9) * vstep);
  v = Math.min(v, vmax);
  if (v < vmin - 1e-12) {
    return { units: 0, skip: "min_size", perUnit,
      why: `minimum size ${vmin} units would risk ${(vmin * perUnit).toFixed(2)} ${currency} > budget ` +
        `${budget.toFixed(2)} ${currency} (risk per unit ${perUnit < 0.01 ? perUnit.toPrecision(3) : perUnit.toFixed(2)} incl. costs)` };
  }
  if (marginPerUnit && marginPerUnit > 0) {
    const free = freeMargin * 0.9;
    if (v * marginPerUnit > free) {
      v = Math.floor(free / marginPerUnit / vstep + 1e-9) * vstep;
      if (v < vmin - 1e-12) {
        return { units: 0, skip: "margin", perUnit,
          why: `not enough free margin for the minimum size (need ${marginPerUnit.toFixed(2)}/unit, free ${free.toFixed(2)})` };
      }
    }
  }
  const units = roundDigits(v, stepDigits(vstep));
  return { units, why: "", skip: units > 0 ? "" : "error", perUnit };
}

// ------------------------------------------------------------------ risk state
/** UpdateRiskState(): daily-loss pause (until the next trading day) and peak-drawdown halt
 *  (until a manual reset). Persisted by the bot so restarts keep it. */
export class RiskState {
  constructor(d = {}) {
    this.day = d.day || "";
    this.day_start_equity = +d.day_start_equity || 0;
    this.daily_paused = !!d.daily_paused;
    this.peak_equity = +d.peak_equity || 0;
    this.halted_dd = !!d.halted_dd;
    this.remote_paused = !!d.remote_paused;
  }

  toJSON() {
    const { day, day_start_equity, daily_paused, peak_equity, halted_dd, remote_paused } = this;
    return { day, day_start_equity, daily_paused, peak_equity, halted_dd, remote_paused };
  }

  /** Returns messages to log. */
  update(day, equity, dailyPct, ddPct) {
    const msgs = [];
    if (!(equity > 0)) return msgs;
    if (day !== this.day) {
      if (this.daily_paused) msgs.push(`New trading day ${day}: daily-loss pause cleared.`);
      this.day = day;
      this.day_start_equity = equity;
      this.daily_paused = false;
    }
    if (equity > this.peak_equity) this.peak_equity = equity;
    if (!this.halted_dd && this.peak_equity > 0 && equity <= this.peak_equity * (1 - ddPct / 100)) {
      this.halted_dd = true;
      msgs.push(`PEAK DRAWDOWN HALT: equity ${equity.toFixed(2)} <= ${ddPct.toFixed(2)}% below peak ` +
        `${this.peak_equity.toFixed(2)}. Manual reset required (Reset drawdown halt).`);
    }
    if (!this.daily_paused && this.day_start_equity > 0 && equity <= this.day_start_equity * (1 - dailyPct / 100)) {
      this.daily_paused = true;
      msgs.push(`DAILY LOSS PAUSE: equity ${equity.toFixed(2)} is ${dailyPct.toFixed(2)}% below day start ` +
        `${this.day_start_equity.toFixed(2)}. Paused until the next trading day.`);
    }
    return msgs;
  }
}
