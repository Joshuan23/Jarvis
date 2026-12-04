// Unit tests for the ported strategy, sizing and risk rules (same cases as ../cloud/tests/test_strategy.py,
// plus the server clock).
import { test } from "node:test";
import assert from "node:assert/strict";
import * as S from "../src/strategy.js";

const MIN = S.MIN;
const T0 = Date.UTC(2026, 11, 1, 10, 0);
const c = (t, o, h, l, cl) => ({ t, open: o, high: h, low: l, close: cl });
const flat = (t, px, rng = 0.2) => c(t, px, px + rng / 2, px - rng / 2, px);
const near = (a, b) => Math.abs(a - b) < 1e-9;

test("EMA matches a hand calculation", () => {
  assert.deepEqual(S.emaValues([1, 2, 3], 3), [1, 1.5, 2.25]);
});

test("ATR is the simple average of true ranges", () => {
  const bars = Array.from({ length: 15 }, (_, i) => c(T0 + i * MIN, 10, 11, 9, 10));
  assert.ok(near(S.atrLast(bars, 14), 2));
  const gap = [...bars.slice(0, -1), c(T0 + 14 * MIN, 13, 14, 12.5, 13.5)];
  assert.ok(near(S.atrLast(gap, 14), (13 * 2 + 4) / 14));
  assert.equal(S.atrLast(bars.slice(0, 14), 14), null);
});

test("session window and midnight wrap", () => {
  const at = (h, m) => Date.UTC(2026, 0, 1, h, m);
  assert.ok(S.inSession(at(9, 0), "09:00", "21:00"));
  assert.ok(!S.inSession(at(21, 0), "09:00", "21:00"));
  assert.ok(S.inSession(at(23, 30), "22:00", "02:00"));
  assert.ok(S.inSession(at(1, 59), "22:00", "02:00"));
  assert.ok(!S.inSession(at(2, 0), "22:00", "02:00"));
  assert.ok(S.inSession(at(5, 0), "00:00", "00:00"));
});

function m5Trend(endOpen, n = 120, up = true) {
  return Array.from({ length: n }, (_, i) => {
    const px = 2600 + (up ? i : -i) * 0.5;
    return c(endOpen - 5 * MIN * (n - 1 - i), px, px + 0.3, px - 0.3, px);
  });
}

test("trend uses the last completed M5 bar", () => {
  const m5 = m5Trend(T0 + 5 * MIN);
  assert.equal(S.trendAt(m5, T0 + 7 * MIN).bar.t, T0);
  assert.equal(S.trendAt(m5, T0 + 10 * MIN).bar.t, T0 + 5 * MIN);
  assert.equal(S.trendAt(m5, T0 + 4 * MIN).bar.t, T0 - 5 * MIN);
  assert.equal(S.trendAt(m5, T0 + 7 * MIN).trend, 1);
  assert.equal(S.trendAt(m5Trend(T0, 120, false), T0 + 5 * MIN).trend, -1);
  assert.equal(S.trendAt(m5Trend(T0, 30), T0 + 5 * MIN).trend, 0);     // too little history
});

function m1Breakout(sigOpen, sigClose, n = 20, base = 2650) {
  const bars = Array.from({ length: n }, (_, i) => flat(sigOpen - (n - i) * MIN, base));
  return [...bars, c(sigOpen, base, Math.max(base, sigClose) + 0.05, Math.min(base, sigClose) - 0.05, sigClose)];
}

test("long and short signals", () => {
  const newBar = T0 + 21 * MIN, sigOpen = newBar - MIN;
  const up = m5Trend(T0 + 15 * MIN), down = m5Trend(T0 + 15 * MIN, 120, false);
  const r = S.evaluateSignal(m1Breakout(sigOpen, 2650.5), up, newBar, 10, true, true);
  assert.equal(r.dir, 1);
  assert.ok(r.atr > 0);
  assert.equal(S.evaluateSignal(m1Breakout(sigOpen, 2649.5), down, newBar, 10, true, true).dir, -1);
  assert.equal(S.evaluateSignal(m1Breakout(sigOpen, 2650.1), up, newBar, 10, true, true).dir, 0);  // strictly greater
  assert.equal(S.evaluateSignal(m1Breakout(sigOpen, 2650.5), down, newBar, 10, true, true).dir, 0); // against trend
  assert.equal(S.evaluateSignal(m1Breakout(sigOpen, 2650.5), up, newBar, 10, false, true).dir, 0);  // longs off
});

test("the forming candle is ignored", () => {
  const newBar = T0 + 21 * MIN;
  const m1 = [...m1Breakout(newBar - MIN, 2650), c(newBar, 2650, 2660, 2650, 2659)];
  assert.equal(S.evaluateSignal(m1, m5Trend(T0 + 15 * MIN), newBar, 10, true, true).dir, 0);
});

test("stop rounding: SL away from the entry, TP to the nearest tick", () => {
  assert.deepEqual(S.stopsFor(1, 2650, 1.234, 1.5, 0.01, 2), [2648.76, 2651.85]);
  assert.deepEqual(S.stopsFor(-1, 2650, 1.234, 1.5, 0.01, 2), [2651.24, 2648.15]);
});

test("unit sizing rounds down and includes costs", () => {
  // 0.25% of 10,000 = 25. Per unit: stop 2.00 + slippage 2 x 0.05 + commission 0.07 = 2.17 -> 11 units
  const base = { entry: 2650, sl: 2648, equity: 10000, freeMargin: 10000, riskPct: 0.25, valuePerPriceUnit: 1,
    commissionPerUnitRT: 0.07, vmin: 1, vmax: 1e6, vstep: 1, currency: "USD" };
  let r = S.calcUnits(base);
  assert.equal(r.units, 11);
  assert.ok(near(r.perUnit, 2.17));
  r = S.calcUnits({ ...base, equity: 500 });
  assert.equal(r.units, 0);
  assert.equal(r.skip, "min_size");
  assert.match(r.why, /minimum size 1 units/);
  // free margin: 90% of 200 at 2650 x 5% margin = 132.5/unit -> 1 unit (the budget alone would allow 11)
  r = S.calcUnits({ ...base, freeMargin: 200, marginPerUnit: 132.5 });
  assert.equal(r.units, 1);
  r = S.calcUnits({ ...base, freeMargin: 100, marginPerUnit: 132.5 });
  assert.equal(r.skip, "margin");
  assert.equal(S.calcUnits({ ...base, valuePerPriceUnit: 0 }).skip, "error");
  assert.equal(S.calcUnits({ ...base, equity: 1e9, vmax: 5000 }).units, 5000);           // broker maximum
  assert.equal(S.calcUnits({ ...base, vmin: 0.1, vstep: 0.1 }).units, 11.5);             // decimal units
});

test("instrument profile: pip size, lot size and costs per instrument type", () => {
  assert.deepEqual(S.instrumentProfile({ type: "CURRENCY", pipLocation: -4 }), { pip: 1e-4, lot: 100000, slipPips: 0.2, devPips: 2 });
  assert.equal(S.instrumentProfile({ type: "CURRENCY", pipLocation: -2 }).pip, 0.01);              // USD_JPY
  const g = S.instrumentProfile({ type: "METAL", pipLocation: -2 });                                // gold keeps the EA's $
  assert.ok(near(g.slipPips * g.pip, S.EST_SLIPPAGE_PER_SIDE) && near(g.devPips * g.pip, S.MAX_DEVIATION_PRICE));
  assert.equal(g.lot, 100);
});

test("step digits", () => {
  assert.equal(S.stepDigits(0.01), 2);
  assert.equal(S.stepDigits(0.1), 1);
  assert.equal(S.stepDigits(1), 0);
});

test("risk state: daily pause and drawdown halt", () => {
  const r = new S.RiskState();
  assert.deepEqual(r.update("2026-12-01", 10000, 1, 6), []);
  assert.equal(r.day_start_equity, 10000);
  let msgs = r.update("2026-12-01", 9900, 1, 6);
  assert.ok(r.daily_paused && msgs.some((m) => m.includes("DAILY LOSS PAUSE")));
  msgs = r.update("2026-12-02", 9900, 1, 6);
  assert.ok(!r.daily_paused && r.day_start_equity === 9900 && msgs[0].includes("cleared"));
  r.update("2026-12-02", 10500, 1, 6);
  assert.equal(r.peak_equity, 10500);
  r.update("2026-12-03", 10500 * 0.94, 1, 6);
  assert.ok(r.halted_dd);
  r.update("2026-12-04", 10500, 1, 6);
  assert.ok(r.halted_dd);                                     // a new day does not clear the halt
  const again = new S.RiskState(JSON.parse(JSON.stringify(r)));
  assert.ok(again.halted_dd && again.peak_equity === 10500);
});

test("server clock is New York + 7 h, through daylight saving", () => {
  // winter: New York UTC-5 -> server UTC+2
  assert.equal(S.fmtServer(S.toServer(Date.UTC(2026, 0, 15, 12, 0, 5))), "2026.01.15 14:00:05");
  // summer: New York UTC-4 -> server UTC+3
  assert.equal(S.fmtServer(S.toServer(Date.UTC(2026, 6, 15, 12, 0))), "2026.07.15 15:00:00");
  // the trading day rolls over at 17:00 New York
  assert.equal(S.tradingDay(S.toServer(Date.UTC(2026, 11, 4, 21, 59))), "2026-12-04");   // 16:59 NY
  assert.equal(S.tradingDay(S.toServer(Date.UTC(2026, 11, 4, 22, 0))), "2026-12-05");    // 17:00 NY
  // right after the US spring change (2026-03-08 07:00 UTC)
  assert.equal(S.newYorkOffsetMs(Date.UTC(2026, 2, 8, 6, 59)), -5 * 3_600_000);
  assert.equal(S.newYorkOffsetMs(Date.UTC(2026, 2, 8, 7, 0)), -4 * 3_600_000);
});
