// The bot's trading logic: XauBreakoutScalper's OnTick() rules, run once a minute by Cloudflare's
// timer (plus a one-off timer at each trade's 10-minute exit). Ported from ../cloud/engine.py.
//
// One tick, in the EA's order:
//   refresh account/price/trades -> record closed trades -> UpdateRiskState -> time exits -> CheckEntry
//
// `st` is the persisted state (a plain object the Durable Object saves after every tick).
// `mem` is an in-memory cache (account snapshot, instrument spec, M5 candles) that may be lost
// at any time when Cloudflare unloads the bot; everything in it is fetched again when needed.

import * as S from "./strategy.js";
import { unixMs } from "./oanda.js";

export const VERSION = "worker-1.2";
export const TAG = "xaubot";                       // tradeClientExtensions.tag of the bot's trades
export const LIVE_PHRASE = "I ACCEPT LIVE TRADING RISK";
export const M1_COUNT = 80;                        // >= breakout bars + ATR period + slack
export const M5_COUNT = 400;                       // EMA50 warm-up: the seed's weight is (49/51)^350 < 1e-6
export const SIGNAL_LATE_MS = 20_000;              // don't enter if the minute timer ran this late
export const TIME_EXIT_EARLY_MS = 25_000;          // minute timer: close if the 10 minutes end within 25 s
export const H1_COUNT = 300;                       // hourly strategy: EMA50 on H1, seed weight (49/51)^250 < 1e-4
export const HOURLY_LATE_MS = 5 * 60_000;          // hourly strategy: don't enter more than 5 min into the hour
export const M15_COUNT = 300;                      // POI strategy: EMA50 on M15
export const STRATEGIES = { breakout: "Breakout scalper (M1)", hourly: "Hourly take-profit (H1)",
  poi: "Trend + POI scalper (M15/M5/M1)" };

// Panel setting -> [kind, default, min, max]. Ranges are enforced here, server-side.
export const SETTINGS = {
  strategy: ["choice", "breakout", Object.keys(STRATEGIES)],
  symbol: ["symbol", "EUR_USD"],
  risk_percent: ["float", 0.25, 0.01, 2.0],
  session_start: ["time", "09:00"],
  session_end: ["time", "21:00"],
  max_spread_pips: ["float", 2.0, 0.1, 500.0],         // gold: 35 pips = $0.35/oz, the EA's default
  commission_per_lot: ["float", 0.0, 0.0, 100.0],       // round turn, per lot: 100,000 units (currencies), 100 oz (gold)
  daily_loss_percent: ["float", 1.0, 0.1, 10.0],
  peak_dd_percent: ["float", 6.0, 0.5, 50.0],
  breakout_bars: ["int", 10, 1, 100],
  atr_stop_mult: ["float", 1.0, 0.1, 10.0],
  reward_risk: ["float", 1.5, 0.1, 10.0],
  time_exit_minutes: ["int", 10, 0, 1440],
  hourly_tp_pips: ["float", 5.0, 0.5, 500.0],          // hourly: take profit this many pips from the entry
  hourly_stop_atr: ["float", 2.0, 0.5, 10.0],          // hourly: stop = this x ATR(14) of H1
  hourly_max_hours: ["int", 0, 0, 720],                // hourly: close after this many hours (0 = never)
  poi_displacement_atr: ["float", 1.0, 0.3, 5.0],      // POI: the move away from the zone, x ATR(14) of M5
  poi_lookback_hours: ["int", 4, 1, 24],               // POI: zones formed in the last N hours
  poi_rr: ["float", 2.0, 0.5, 10.0],                   // POI: target = this x the stop distance
  poi_max_minutes: ["int", 60, 0, 1440],               // POI: close after this many minutes (0 = never)
  allow_longs: ["bool", true],
  allow_shorts: ["bool", true],
};
export const DEFAULTS = Object.fromEntries(Object.entries(SETTINGS).map(([k, v]) => [k, v[1]]));
export const COMMANDS = new Set(["pause", "resume", "close_all", "reset_dd"]);

export class InputError extends Error {}

const label = (k) => k.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());

export function validateSettings(raw = {}) {
  const out = {};
  for (const [key, [kind, def, lo, hi]] of Object.entries(SETTINGS)) {
    let v = raw[key] ?? def;
    if (kind === "bool") { out[key] = !!v; continue; }
    if (kind === "choice") {
      if (!lo.includes(v)) throw new InputError(`${label(key)} must be one of: ${lo.join(", ")}`);
      out[key] = v;
      continue;
    }
    if (kind === "symbol") {
      v = String(v).trim().toUpperCase();
      if (!/^[A-Z0-9]{2,10}_[A-Z0-9]{2,10}$/.test(v)) throw new InputError("Instrument must look like EUR_USD");
    } else if (kind === "time") {
      v = String(v).trim();
      if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(v)) throw new InputError(`${label(key)} must look like 09:00`);
    } else {
      v = typeof v === "string" && v.trim() === "" ? NaN : Number(v);
      if (kind === "int" && !Number.isInteger(v)) throw new InputError(`${label(key)} must be a whole number`);
      if (!Number.isFinite(v)) throw new InputError(`${label(key)} must be a number`);
      if (v < lo || v > hi) throw new InputError(`${label(key)} must be between ${lo} and ${hi}`);
    }
    out[key] = v;
  }
  if (!out.allow_longs && !out.allow_shorts) throw new InputError("Allow buys, sells, or both");
  return out;
}

/** Saved settings from an older version: max_spread ($) became max_spread_pips (gold: $0.01 = 1 pip), and
 *  settings added since get their defaults (strategy = breakout, so a running bot keeps doing what it did). */
export function migrateSettings(s) {
  if (!s) return s;
  const out = { ...s };
  if (out.max_spread_pips == null && out.max_spread != null) {
    out.max_spread_pips = /^XA[UG]_/.test(out.symbol || "") ? out.max_spread * 100 : DEFAULTS.max_spread_pips;
  }
  delete out.max_spread;
  return validateSettings(out);
}

export const zeroCounters = () => ({ signals: 0, entries: 0, skip_spread: 0, skip_min_size: 0, skip_margin: 0,
  skip_stops: 0, skip_late: 0, order_failures: 0, time_exits: 0 });

export function newState() {
  return {
    v: 1, running: false, live: false, env: "practice", accountId: "", tokenEnv: "", settings: null,
    risk: {}, lastSignalBar: 0, lastSignalCandle: 0, poiUsed: {}, trades: {}, closed: [], counters: zeroCounters(), seq: 0,
    messages: [], events: [], apiLog: [], lastTickMs: 0, lastTickOk: false, lastError: "", startedMs: 0,
  };
}

export function push(list, item, max = 30) {
  list.push(item);
  if (list.length > max) list.splice(0, list.length - max);
}

const round = (v, d = 2) => (v === null || v === undefined || Number.isNaN(+v) ? null : Math.round(+v * 10 ** d) / 10 ** d);
const errText = (e) => (e && e.message) || String(e);

export class Engine {
  constructor(st, api, mem, { now = () => Date.now(), sleep = (ms) => new Promise((r) => setTimeout(r, ms)),
    onTradeOpened = null, retryMs = 1500 } = {}) {
    this.st = st;
    this.api = api;
    this.mem = mem;
    this.now = now;
    this.sleep = sleep;
    this.onTradeOpened = onTradeOpened;
    this.retryMs = retryMs;
  }

  get s() { return this.st.settings; }
  get hourly() { return this.st.settings.strategy === "hourly"; }
  /** Time exit in minutes for the active strategy (0 = none). */
  exitMinutes() {
    const s = this.s;
    return s.strategy === "hourly" ? s.hourly_max_hours * 60 : s.strategy === "poi" ? s.poi_max_minutes : s.time_exit_minutes;
  }
  get sym() { return this.st.settings.symbol; }
  server() { return S.toServer(this.now()); }

  note(text) { push(this.st.messages, `${S.fmtServer(this.server())}  ${text}`); }
  apiNote(text) { push(this.st.apiLog, `${S.fmtServer(this.server())}  ${text}`); }

  // ------------------------------------------------------------------ snapshot
  async refresh() {
    const [summary, pr, trades] = await Promise.all([this.api.summary(), this.api.pricing(this.sym),
      this.api.openTrades()]);
    Object.assign(this.mem, { summary, price: pr.price, homeConversions: pr.homeConversions, openTrades: trades,
      updatedMs: this.now() });
    const m = this.mem;
    if (!m.spec || m.spec.name !== this.sym || this.now() - (m.specAt || 0) > 3_600_000) {
      const spec = await this.api.instrument(this.sym);
      if (!spec) throw new Error(`This account cannot trade ${this.sym}`);
      m.spec = spec;
      m.specAt = this.now();
    }
  }

  openTrades() { return (this.mem.openTrades || []).filter((t) => t.instrument === this.sym); }
  myTrades() {
    return this.openTrades().filter((t) => this.st.trades[t.id] || (t.clientExtensions && t.clientExtensions.tag === TAG));
  }
  hasExposure() { return this.openTrades().length > 0; }    // one position on the instrument at a time
  equity() { return +((this.mem.summary || {}).NAV || 0); }

  bidAsk() {
    const p = this.mem.price;
    if (!p) return [0, 0];
    const bid = +((p.bids && p.bids[0] && p.bids[0].price) || p.closeoutBid || 0);
    const ask = +((p.asks && p.asks[0] && p.asks[0].price) || p.closeoutAsk || 0);
    return [bid, ask];
  }

  /** Account-currency factor for amounts in the instrument's quote currency. */
  conversion(kind) {
    const quote = this.sym.split("_")[1];
    const ccy = (this.mem.summary || {}).currency;
    if (quote && quote === ccy) return 1;
    const hc = (this.mem.homeConversions || []).find((h) => h.currency === quote);
    if (hc && +hc[kind] > 0) return +hc[kind];
    const q = this.mem.price && this.mem.price.quoteHomeConversionFactors;
    if (q) return +(kind === "accountLoss" ? q.negativeUnits : q.positiveUnits) || 0;
    return 0;
  }

  /** Track bot-tagged trades we don't know yet (e.g. after the bot's storage was reset). */
  adopt() {
    for (const t of this.openTrades()) {
      if (this.st.trades[t.id] || !(t.clientExtensions && t.clientExtensions.tag === TAG)) continue;
      const u = +t.initialUnits;
      this.st.trades[t.id] = { id: t.id, dir: u > 0 ? 1 : -1, units: Math.abs(u), openMs: unixMs(t.openTime),
        entry: +t.price, sl: +((t.stopLossOrder || {}).price || 0), tp: +((t.takeProfitOrder || {}).price || 0) };
    }
  }

  /** Record the bot's trades that closed since the last tick (stop, target, time exit, panel...). */
  async syncClosed() {
    const open = new Set((this.mem.openTrades || []).map((t) => t.id));
    let checked = 0;
    for (const id of Object.keys(this.st.trades)) {
      if (open.has(id) || checked >= 5) continue;
      checked++;
      let tr;
      try {
        tr = await this.api.trade(id);
      } catch (e) {
        if (e.status === 404) { delete this.st.trades[id]; continue; }
        this.apiNote(`Trade #${id} details unavailable: ${errText(e)}`);
        continue;
      }
      if (!tr || tr.state !== "CLOSED") continue;
      const info = this.st.trades[id];
      const net = +(tr.realizedPL || 0) + +(tr.financing || 0) + +(tr.dividendAdjustment || 0);
      const closeMs = tr.closeTime ? unixMs(tr.closeTime) : this.now();
      const srv = S.toServer(closeMs);
      const exit = info.closing || this.guessExit(info, +tr.averageClosePrice);
      push(this.st.closed, { close_time: S.fmtServer(srv), day: S.tradingDay(srv), closeMs, dir: info.dir,
        volume: info.units, net: round(net), exit }, 50);
      const ccy = (this.mem.summary || {}).currency || "";
      this.note(`Closed #${id} (${exit}): ${net >= 0 ? "+" : ""}${net.toFixed(2)} ${ccy}`);
      delete this.st.trades[id];
    }
  }

  guessExit(info, closePrice) {
    if (!(closePrice > 0) || !info.sl || !info.tp) return "other";
    return Math.abs(closePrice - info.sl) <= Math.abs(closePrice - info.tp) ? "SL" : "TP";
  }

  // ------------------------------------------------------------------ the minute tick
  async tick() {
    await this.refresh();
    this.adopt();
    await this.syncClosed();
    await this.updateRisk();
    await this.manageTrades(TIME_EXIT_EARLY_MS);
    await this.checkEntry();
  }

  async updateRisk() {
    const risk = new S.RiskState(this.st.risk);
    for (const m of risk.update(S.tradingDay(this.server()), this.equity(), this.s.daily_loss_percent,
      this.s.peak_dd_percent)) this.note(m);
    this.st.risk = risk.toJSON();
    if ((risk.halted_dd || risk.daily_paused) && this.myTrades().length) {
      await this.closeAll(risk.halted_dd ? "peak drawdown halt" : "daily loss pause", "Limit");
    }
  }

  /** Close every trade of this bot. Returns how many closes succeeded. */
  async closeAll(why, exitLabel) {
    let ok = 0;
    for (const t of this.myTrades()) {
      try {
        await this.api.closeTrade(t.id);
        ok++;
        this.note(`Closed #${t.id}: ${why}`);
      } catch (e) {
        if (e.status !== 404) { this.note(`Close #${t.id} (${why}) failed: ${errText(e)}`); continue; }
      }
      this.adopt();
      if (this.st.trades[t.id]) this.st.trades[t.id].closing = exitLabel;
    }
    if (ok) await this.afterClose();
    return ok;
  }

  /** Re-read the account and its trades after an order, so the panel shows the new equity at once. */
  async refreshAccount() {
    const [summary, trades] = await Promise.all([this.api.summary(), this.api.openTrades()]);
    Object.assign(this.mem, { summary, openTrades: trades });
  }

  async afterClose() {
    try {
      await this.refreshAccount();
      await this.syncClosed();
    } catch (e) { this.apiNote(`Refresh after close failed: ${errText(e)}`); }
  }

  /** Time exit after exitMinutes() (closes up to `earlyMs` before, to meet a minute tick). */
  async manageTrades(earlyMs) {
    const tmin = this.exitMinutes();
    if (tmin <= 0) return;
    let closed = 0;
    for (const t of this.myTrades()) {
      const info = this.st.trades[t.id];
      const openMs = info ? info.openMs : unixMs(t.openTime);
      if (this.now() - openMs < tmin * S.MIN - earlyMs) continue;
      try {
        await this.api.closeTrade(t.id);
        closed++;
        this.st.counters.time_exits++;
        if (info) info.closing = "Time";
        this.note(`Time exit: closed #${t.id} after ${tmin % 60 === 0 && tmin >= 60 ? `${tmin / 60} h` : `${tmin} min`}`);
      } catch (e) {
        if (e.status === 404) continue;
        this.note(`Time exit close #${t.id} failed: ${errText(e)}`);
      }
    }
    if (closed) await this.afterClose();
  }

  /** Milliseconds until the next time exit of an open bot trade, or null. */
  nextTimeExitMs() {
    const tmin = this.exitMinutes();
    if (tmin <= 0) return null;
    const due = this.myTrades().map((t) => (this.st.trades[t.id] ? this.st.trades[t.id].openMs : unixMs(t.openTime))
      + tmin * S.MIN);
    return due.length ? Math.min(...due) : null;
  }

  // ------------------------------------------------------------------ entries
  async checkEntry() {
    const hourly = this.hourly;
    const bar = S.floorMinutes(this.now(), hourly ? 60 : 1);
    if (bar <= this.st.lastSignalBar) return;            // this minute (hour) was already evaluated
    this.st.lastSignalBar = bar;
    const r = this.st.risk;
    if (r.halted_dd || r.daily_paused || r.remote_paused) return;
    if (!S.inSession(this.server(), this.s.session_start, this.s.session_end)) return;
    if (this.hasExposure()) {
      if (hourly) this.note(`Hourly: still in trade #${this.myTrades().map((t) => t.id).join(", #") || "?"}, no new trade`);
      return;
    }
    if (!this.mem.price || !this.mem.price.tradeable) return;    // market closed (weekend, daily break)
    const late = this.now() - bar;
    if (hourly && late > HOURLY_LATE_MS) {
      this.st.counters.skip_late++;
      this.note(`Hourly: skipped this hour, the timer ran ${Math.round(late / 60_000)} min after the hour started`);
      return;
    }
    const poi = this.s.strategy === "poi";
    const sig = hourly ? await this.evaluateHourly(bar) : poi ? await this.evaluatePoi(bar) : await this.evaluate(bar);
    const { dir, atr } = sig;
    if (!dir) return;
    this.st.counters.signals++;
    if (!hourly && late > SIGNAL_LATE_MS) {
      this.st.counters.skip_late++;
      this.note(`Skip ${dir > 0 ? "BUY" : "SELL"} signal: the timer ran ${Math.round(late / 1000)} s after the candle closed`);
      return;
    }
    if (poi) {
      const z = sig.zone, d = +this.mem.spec.displayPrecision;
      this.note(`POI: ${dir > 0 ? "BUY" : "SELL"} signal, price turned at the ${dir > 0 ? "demand" : "supply"} zone ` +
        `${z.low.toFixed(d)}–${z.high.toFixed(d)} (order block of ${S.fmtServer(S.toServer(z.t)).slice(11, 16)})`);
    }
    await this.executeEntry(dir, atr, poi ? { stop: sig.stop, zone: sig.zone } : {});
  }

  /** M1 candles up to `bar`, or null if the just-closed candle was already evaluated (each candle once). */
  async loadM1(bar) {
    let m1 = await this.completed("M1", M1_COUNT, bar, 1);
    for (let i = 0; i < 2 && (!m1.length || m1.at(-1).t < bar - S.MIN); i++) {
      await this.sleep(this.retryMs);              // the just-closed candle can take a moment to appear
      m1 = await this.completed("M1", M1_COUNT, bar, 1);
    }
    if (!m1.length || m1.at(-1).t <= (this.st.lastSignalCandle || 0)) return null;
    this.st.lastSignalCandle = m1.at(-1).t;
    return m1;
  }

  /** Completed candles of `gran` (`minutes` long) up to `bar`, cached until the next one is due. */
  async loadCached(gran, minutes, count, bar) {
    const m = this.mem, c = (m.cache ||= {});
    const key = `${this.sym}:${S.floorMinutes(bar, minutes)}`;
    const want = S.floorMinutes(bar - minutes * S.MIN, minutes);
    const have = c[gran];
    if (have && have.key === key && have.bars.length && have.bars.at(-1).t >= want) return have.bars;
    let bars = await this.completed(gran, count, bar, minutes);
    if (!bars.length || bars.at(-1).t < want) {
      await this.sleep(this.retryMs);
      bars = await this.completed(gran, count, bar, minutes);
    }
    c[gran] = { key, bars };
    return bars;
  }

  async evaluatePoi(bar) {
    const m1 = await this.loadM1(bar);
    if (!m1) return { dir: 0, atr: null };
    const [m5, m15] = [await this.loadCached("M5", 5, M5_COUNT, bar), await this.loadCached("M15", 15, M15_COUNT, bar)];
    const s = this.s;
    return S.evaluatePOI(m1, m5, m15, bar, { dispAtr: s.poi_displacement_atr, lookbackBars: s.poi_lookback_hours * 12,
      allowLongs: s.allow_longs, allowShorts: s.allow_shorts, used: this.st.poiUsed || {} });
  }

  async evaluateHourly(hour) {
    const m = this.mem, key = `${this.sym}:${hour}`;
    if (m.h1Key !== key) {
      m.h1 = await this.completed("H1", H1_COUNT, hour, 60);
      for (let i = 0; i < 2 && (!m.h1.length || m.h1.at(-1).t < hour - 60 * S.MIN); i++) {
        await this.sleep(this.retryMs);            // the hour that just closed can take a moment to appear
        m.h1 = await this.completed("H1", H1_COUNT, hour, 60);
      }
      m.h1Key = key;
    }
    const r = S.evaluateHourly(m.h1, hour, this.s.allow_longs, this.s.allow_shorts);
    if (!r.dir) this.note(`Hourly: no trade this hour (${S.trendAt(m.h1, hour, 60).trend === 0 ? "no clear trend" : "trend direction not allowed"})`);
    return r;
  }

  async completed(gran, count, before, minutes) {
    const bars = await this.api.candles(this.sym, gran, count);
    return bars.filter((c) => c.t + minutes * S.MIN <= before);
  }

  async evaluate(bar) {
    let m1 = await this.completed("M1", M1_COUNT, bar, 1);
    for (let i = 0; i < 2 && (!m1.length || m1.at(-1).t < bar - S.MIN); i++) {
      await this.sleep(this.retryMs);              // the just-closed candle can take a moment to appear
      m1 = await this.completed("M1", M1_COUNT, bar, 1);
    }
    // Evaluate each signal candle once, like the EA's new-bar check: if no newer candle has appeared
    // (no prices in the last minute), don't act on the old one again.
    if (!m1.length || m1.at(-1).t <= (this.st.lastSignalCandle || 0)) return { dir: 0, atr: null };
    this.st.lastSignalCandle = m1.at(-1).t;
    const key = `${this.sym}:${S.floorMinutes(bar, S.TREND_MINUTES)}`;
    const want = S.floorMinutes(bar - S.TREND_MINUTES * S.MIN, S.TREND_MINUTES);
    const m = this.mem;
    if (m.m5Key !== key || !m.m5 || !m.m5.length || m.m5.at(-1).t < want) {
      m.m5 = await this.completed("M5", M5_COUNT, bar, S.TREND_MINUTES);
      if (!m.m5.length || m.m5.at(-1).t < want) {
        await this.sleep(this.retryMs);
        m.m5 = await this.completed("M5", M5_COUNT, bar, S.TREND_MINUTES);
      }
      m.m5Key = key;
    }
    return S.evaluateSignal(m1, m.m5, bar, this.s.breakout_bars, this.s.allow_longs, this.s.allow_shorts);
  }

  /** ExecuteEntry(): spread check, ATR stop, sizing, market order with broker-side SL/TP, re-anchor. */
  async executeEntry(dir, atr, { stop = null, zone = null } = {}) {
    const s = this.s, side = dir > 0 ? "BUY" : "SELL";
    const [bid, ask] = this.bidAsk();
    if (!(bid > 0 && ask > 0)) return;
    const spec = this.mem.spec;
    const prof = S.instrumentProfile(spec);
    const pips = (x) => `${(x / prof.pip).toFixed(1)} pips`;
    const spread = ask - bid;
    if (spread / prof.pip > s.max_spread_pips + 1e-9) {
      this.st.counters.skip_spread++;
      this.note(`Skip ${side} signal: spread ${pips(spread)} > max ${s.max_spread_pips.toFixed(1)}`);
      return;
    }
    if (!(atr > 0)) return;
    const digits = +spec.displayPrecision;
    const tick = S.pow10(-digits);
    const entry = dir > 0 ? ask : bid;
    const dist = stop !== null ? dir * (entry - stop) : (this.hourly ? s.hourly_stop_atr : s.atr_stop_mult) * atr;
    if (dist < spread + tick) {
      this.st.counters.skip_stops++;
      this.note(`Skip ${side} signal: stop distance ${pips(dist)} is inside the spread`);
      return;
    }
    const [sl, tp] = this.targets(dir, entry, dist, tick, digits);
    const unitDigits = +spec.tradeUnitsPrecision || 0;
    const vstep = S.pow10(-unitDigits);
    const sm = this.mem.summary;
    const size = S.calcUnits({
      entry, sl, equity: this.equity(), freeMargin: +sm.marginAvailable, riskPct: s.risk_percent,
      valuePerPriceUnit: this.conversion("accountLoss"), commissionPerUnitRT: s.commission_per_lot / prof.lot,
      estSlippage: prof.slipPips * prof.pip,
      vmin: +spec.minimumTradeSize || vstep, vmax: +spec.maximumOrderUnits || 1e9, vstep, currency: sm.currency,
      marginPerUnit: entry * (+spec.marginRate || 0) * (this.conversion("positionValue") || this.conversion("accountLoss")),
    });
    if (size.units <= 0) {
      if (size.skip === "min_size") this.st.counters.skip_min_size++;
      else if (size.skip === "margin") this.st.counters.skip_margin++;
      this.note(`Skip ${side} signal: ${size.why}`);
      return;
    }
    const dev = prof.devPips * prof.pip;
    const bound = dir > 0 ? entry + dev : entry - dev;
    let opened;
    try {
      opened = await this.api.marketOrder({
        instrument: this.sym, units: (dir * size.units).toFixed(unitDigits), sl: sl.toFixed(digits),
        tp: tp.toFixed(digits), priceBound: bound.toFixed(digits), tag: TAG,
        comment: `${{ hourly: "XBH", poi: "XBP" }[s.strategy] || "XBS"} ${dir > 0 ? "L" : "S"} ${atr.toFixed(digits)}`,
      });
    } catch (e) {
      this.st.counters.order_failures++;
      this.note(`Order failed: ${errText(e)} (units ${size.units}, SL ${sl.toFixed(digits)}, TP ${tp.toFixed(digits)}, ` +
        `spread ${pips(spread)})`);
      return;
    }
    this.st.counters.entries++;
    this.st.seq++;
    const fill = +opened.price || entry;
    const openMs = this.now();
    const units = Math.abs(+opened.units) || size.units;
    const info = { id: opened.tradeID, dir, units, openMs, entry: fill, sl, tp };
    this.st.trades[opened.tradeID] = info;
    if (zone) {                                        // each zone is traded once
      const used = (this.st.poiUsed ||= {});
      used[zone.t] = openMs;
      for (const [k, v] of Object.entries(used)) if (openMs - v > 86_400_000) delete used[k];
    }
    this.note(`Opened ${side} ${units} units @ ${fill.toFixed(digits)}, SL ${sl.toFixed(digits)}, TP ${tp.toFixed(digits)}`);
    await this.reanchor(info, dist, tick, digits);
    if (this.onTradeOpened && this.exitMinutes() > 0) {
      try { await this.onTradeOpened(openMs + this.exitMinutes() * S.MIN); } catch (e) { this.apiNote(`Exit timer: ${errText(e)}`); }
    }
    try { await this.refreshAccount(); } catch { /* the next tick refreshes */ }
  }

  /** ReanchorToFill(): keep the planned stop distance from the actual fill price. */
  /** [stop, target]: breakout = target at reward_risk x the stop; hourly = target hourly_tp_pips from the entry. */
  targets(dir, entry, dist, tick, digits) {
    const rr = this.s.strategy === "poi" ? this.s.poi_rr : this.s.reward_risk;
    const [sl, tp] = S.stopsFor(dir, entry, dist, rr, tick, digits);
    if (!this.hourly) return [sl, tp];
    const pip = S.instrumentProfile(this.mem.spec).pip;
    return [sl, S.roundToTick(entry + dir * this.s.hourly_tp_pips * pip, tick, digits)];
  }

  async reanchor(info, dist, tick, digits) {
    const [wantSl, wantTp] = this.targets(info.dir, info.entry, dist, tick, digits);
    if (Math.abs(wantSl - info.sl) < tick * 0.5) return;
    const [bid, ask] = this.bidAsk();
    const ok = info.dir > 0 ? wantSl < bid && wantTp > bid : wantSl > ask && wantTp < ask;
    if (!ok) return;                                   // keep the original broker-side stops
    try {
      await this.api.setStops(info.id, wantSl.toFixed(digits), wantTp.toFixed(digits));
      info.sl = wantSl;
      info.tp = wantTp;
    } catch (e) { this.note(`Re-anchor #${info.id} failed: ${errText(e)}`); }
  }

  // ------------------------------------------------------------------ panel commands
  async command(cmd) {
    let result;
    if (cmd === "pause") {
      this.st.risk = { ...this.st.risk, remote_paused: true };
      result = "New entries paused";
    } else if (cmd === "resume") {
      this.st.risk = { ...this.st.risk, remote_paused: false };
      result = "New entries resumed";
    } else if (cmd === "close_all") {
      await this.refresh();
      await this.closeAll("panel request", "Panel");
      result = this.myTrades().length ? "Close requested; position still open (see messages)" : "Positions closed";
    } else if (cmd === "reset_dd") {
      await this.refresh();
      const eq = this.equity();
      if (!(eq > 0)) result = "Not connected to OANDA; try again";
      else {
        this.st.risk = { ...this.st.risk, halted_dd: false, peak_equity: eq };
        result = `Drawdown halt cleared; peak reset to ${eq.toFixed(2)}`;
      }
    } else throw new InputError("Unknown command");
    this.note(`Panel: ${result}`);
    return result;
  }

  // ------------------------------------------------------------------ status for the panel
  status() {
    const st = this.st, s = st.settings, m = this.mem, sm = m.summary;
    if (!s || !sm) return null;
    const now = this.now(), srv = this.server();
    const digits = m.spec ? +m.spec.displayPrecision : 2;
    const [bid, ask] = this.bidAsk();
    let position = null;
    const mine = this.myTrades();
    if (mine.length) {
      const t = mine[0], info = st.trades[t.id] || {};
      const openMs = info.openMs || unixMs(t.openTime);
      const tmin = this.exitMinutes();
      position = {
        ticket: t.id, dir: +t.currentUnits > 0 ? 1 : -1, volume: Math.abs(+t.currentUnits),
        price_open: +t.price, sl: +((t.stopLossOrder || {}).price || info.sl || 0),
        tp: +((t.takeProfitOrder || {}).price || info.tp || 0),
        profit: round(+(t.unrealizedPL || 0) + +(t.financing || 0)), open_time: S.fmtServer(S.toServer(openMs)),
        seconds_to_time_exit: tmin > 0 ? Math.max(0, Math.round((openMs + tmin * S.MIN - now) / 1000)) : -1,
      };
    }
    const day = S.tradingDay(srv);
    const today = st.closed.filter((c) => c.day === day);
    const recent = st.closed.filter((c) => now - c.closeMs < 7 * 86_400_000).slice(-10).reverse()
      .map(({ close_time, dir, volume, net, exit }) => ({ close_time, dir, volume, net, exit }));
    const r = st.risk;
    return {
      v: 1, ea_version: VERSION, backend: "oanda", state: st.running ? "running" : "stopped", message: st.lastError,
      updated_unix: Math.floor((m.updatedMs || 0) / 1000), server_time: S.fmtServer(srv),
      connected: !!m.updatedMs && now - m.updatedMs < 150_000, algo_allowed: true, investor_mode: false,
      login: st.accountId, server: st.env === "live" ? "OANDA live" : "OANDA practice", company: "OANDA",
      trade_mode: st.env === "live" ? "real" : "demo", currency: sm.currency,
      balance: round(sm.balance), equity: round(sm.NAV), margin: round(sm.marginUsed),
      free_margin: round(sm.marginAvailable), symbol: s.symbol, strategy: s.strategy, strategy_name: STRATEGIES[s.strategy],
      bid: bid ? round(bid, digits) : null, ask: ask ? round(ask, digits) : null,
      spread: bid && ask ? round(ask - bid, digits) : null, max_spread_pips: s.max_spread_pips,
      spread_pips: bid && ask && m.spec ? round((ask - bid) / S.instrumentProfile(m.spec).pip, 1) : null,
      market_open: !!(m.price && m.price.tradeable), in_session: S.inSession(srv, s.session_start, s.session_end),
      halted_dd: !!r.halted_dd, daily_paused: !!r.daily_paused, remote_paused: !!r.remote_paused,
      day_start_equity: round(r.day_start_equity), peak_equity: round(r.peak_equity),
      daily_limit_pct: s.daily_loss_percent, peak_dd_limit_pct: s.peak_dd_percent, risk_pct: s.risk_percent,
      live_enabled: st.live, position, today: { trades: today.length, net: round(today.reduce((a, c) => a + c.net, 0)) },
      recent_trades: recent, counters: { ...st.counters }, messages: [...st.messages],
    };
  }
}
