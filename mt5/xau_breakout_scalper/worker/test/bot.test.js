// End-to-end tests of the bot core (login, connect, minute ticks, exit timer, commands) against the
// fake OANDA, with a controllable clock. No network.
import { test } from "node:test";
import assert from "node:assert/strict";
import { BotCore } from "../src/core.js";
import { DEFAULTS, LIVE_PHRASE } from "../src/engine.js";
import { FakeOanda, TOKEN, ACCOUNT } from "./fake_oanda.js";

const MIN = 60_000;
const GOLD = { symbol: "XAU_USD", max_spread_pips: 35 };   // the EA's defaults: $0.35/oz
const PASSWORD = "correct horse battery staple";
const ORIGIN = "https://xaubot.example.workers.dev";

class MemStorage {
  constructor() { this.map = new Map(); this.alarm = null; }
  async get(k) { const v = this.map.get(k); return v === undefined ? undefined : structuredClone(v); }
  async put(k, v) { this.map.set(k, structuredClone(v)); }
  async delete(k) { return this.map.delete(k); }
  async setAlarm(ms) { this.alarm = ms; }
  async deleteAlarm() { this.alarm = null; }
}

class Harness {
  constructor({ start = Date.UTC(2026, 11, 2, 10, 0, 30), password = PASSWORD, fake = {}, scale = { base: 2650, k: 1 },
    settings = GOLD } = {}) {
    this.clock = start;                                  // Wed 2 Dec 2026, 12:00:30 on the bot clock
    this.fake = new FakeOanda({ now: () => this.clock, bid: 2651.5, ask: 2651.75, ...fake });
    this.scale = scale;                                  // candle prices: base, and k = size of the gold test's $1
    this.settings = settings;
    this.storage = new MemStorage();
    this.env = { PANEL_PASSWORD: password };
    this.newCore();
    this.cookie = null;
    this.csrf = null;
  }

  newCore() {
    this.core = new BotCore(this.storage, this.env, { fetchImpl: this.fake.fetch, now: () => this.clock,
      sleep: async () => {}, retryMs: 0 });
  }

  async req(method, path, body, { csrf = true, cookie = true } = {}) {
    const headers = { "Content-Type": "application/json" };
    if (cookie && this.cookie) headers.Cookie = `xaubot=${this.cookie}`;
    if (csrf && this.csrf) headers["X-CSRF-Token"] = this.csrf;
    const r = await this.core.fetch(new Request(ORIGIN + path, { method, headers,
      body: body === undefined ? undefined : JSON.stringify(body) }));
    const data = await r.json();
    const set = r.headers.get("Set-Cookie");
    if (set && set.startsWith("xaubot=")) this.cookie = set.slice(7).split(";")[0] || null;
    return { status: r.status, data };
  }

  async login(password = PASSWORD) {
    const r = await this.req("POST", "/api/login", { password });
    if (r.status === 200) this.csrf = r.data.csrf;
    return r;
  }

  connect(extra = {}, settings = {}) {
    return this.req("POST", "/api/connect", { token: TOKEN, mode: "demo", settings: { ...DEFAULTS, ...this.settings, ...settings }, ...extra });
  }

  state() { return this.req("GET", "/api/state").then((r) => r.data); }

  /** Candles for a long (dir 1) or short (-1) breakout on the M1 candle that closed at `bar`. */
  breakout(bar, dir = 1, base = this.scale.base) {
    const k = this.scale.k;
    const flat = (t) => ({ t, open: base, high: base + 0.5 * k, low: base - 0.5 * k, close: base });
    const m1 = Array.from({ length: 30 }, (_, i) => flat(bar - (31 - i) * MIN));
    const close = base + dir * 1.5 * k;
    m1.push({ t: bar - MIN, open: base, high: Math.max(base, close) + 0.05 * k, low: Math.min(base, close) - 0.05 * k, close });
    const lastM5 = Math.floor((bar - 5 * MIN) / (5 * MIN)) * 5 * MIN;
    const m5 = Array.from({ length: 150 }, (_, i) => {
      const px = base - 50 * k + dir * i * 0.5 * k;
      return { t: lastM5 - (149 - i) * 5 * MIN, open: px, high: px + 0.3 * k, low: px - 0.3 * k, close: px };
    });
    this.fake.m1 = m1;
    this.fake.m5 = m5;
  }

  /** Move the clock to `seconds` past the next minute and set up a breakout there. */
  nextMinute(seconds = 3, dir = 1) {
    const bar = Math.floor(this.clock / MIN) * MIN + MIN;
    this.clock = bar + seconds * 1000;
    this.breakout(bar, dir);
    return bar;
  }

  async started() {
    await this.login();
    const r = await this.connect();
    assert.equal(r.status, 200, JSON.stringify(r.data));
  }
}

test("a full trade: start, breakout entry with broker-side stops, time exit on the exit timer", async () => {
  const h = new Harness();
  await h.started();
  let v = await h.state();
  assert.equal(v.running, true);
  assert.equal(v.label, "Running");
  assert.equal(v.status.login, ACCOUNT);
  assert.equal(v.status.trade_mode, "demo");
  assert.equal(h.fake.orders.length, 0, "no entry in the minute the bot was started");

  h.nextMinute(3, 1);
  await h.core.tick();
  assert.equal(h.fake.orders.length, 1);
  const o = h.fake.orders[0];
  // ATR(14) = (13 x 1.0 + 1.6) / 14; entry at the ask 2651.75; SL rounded away, TP to the nearest tick
  assert.equal(o.units, "218");                       // 0.25% of 100,000 / (1.043 stop + 0.10 slippage)
  assert.equal(o.stopLossOnFill.price, "2650.707");
  assert.equal(o.takeProfitOnFill.price, "2653.314");
  assert.equal(o.priceBound, "2652.050");
  assert.equal(o.timeInForce, "FOK");
  assert.equal(o.tradeClientExtensions.tag, "xaubot");
  const trade = h.fake.open()[0];
  assert.equal(h.storage.alarm, trade.openTime + 10 * MIN, "exit timer set for 10 minutes after the entry");
  assert.ok(h.fake.requests.every((r) => r.host === "api-fxpractice.oanda.com"), "demo mode only talks to OANDA practice");

  v = await h.state();
  assert.equal(v.status.position.volume, 218);
  assert.equal(v.status.position.dir, 1);
  assert.equal(v.status.position.seconds_to_time_exit, 600);

  h.nextMinute(3, 1);                                  // another breakout, but a trade is open
  await h.core.tick();
  assert.equal(h.fake.orders.length, 1, "one position at a time");

  h.clock = trade.openTime + 10 * MIN;
  h.fake.bid = 2652.5; h.fake.ask = 2652.75;
  await h.core.alarm();
  assert.equal(h.fake.open().length, 0);
  v = await h.state();
  assert.equal(v.status.counters.time_exits, 1);
  assert.equal(v.status.recent_trades.length, 1);
  assert.equal(v.status.recent_trades[0].exit, "Time");
  assert.equal(v.status.recent_trades[0].net, Math.round((2652.5 - 2651.75) * 218 * 100) / 100);
  assert.equal(v.status.today.trades, 1);
});

test("the minute timer also does the time exit if the exit timer did not fire", async () => {
  const h = new Harness();
  await h.started();
  h.nextMinute(3);
  await h.core.tick();
  const trade = h.fake.open()[0];
  h.clock = trade.openTime + 10 * MIN - 2000;        // the tick lands 2 s before the 10 minutes are up
  await h.core.tick();
  assert.equal(h.fake.open().length, 0);
});

test("stop-loss hit at OANDA is recorded as SL", async () => {
  const h = new Harness();
  await h.started();
  h.nextMinute(3, -1);
  h.fake.bid = 2648.5; h.fake.ask = 2648.75;
  await h.core.tick();
  const t = h.fake.open()[0];
  assert.ok(t.units < 0, "short");
  h.fake.hitStop(t.id);
  h.nextMinute(3, 1);
  h.fake.tradeable = false;                          // no new entry in this minute
  await h.core.tick();
  const v = await h.state();
  assert.equal(v.status.recent_trades[0].exit, "SL");
  assert.ok(v.status.recent_trades[0].net < 0);
});

test("an old breakout candle is not traded again when no newer candle appears", async () => {
  const h = new Harness();
  await h.started();
  h.nextMinute(3);
  await h.core.tick();
  const t = h.fake.open()[0];
  h.fake.hitTarget(t.id);
  h.clock += MIN;                                     // next minute, but OANDA has no newer M1 candle
  await h.core.tick();
  assert.equal(h.fake.orders.length, 1);
  const v = await h.state();
  assert.equal(v.status.recent_trades[0].exit, "TP");
});

test("re-anchors stop and target to the actual fill", async () => {
  const h = new Harness();
  await h.started();
  h.fake.fillSlip = 0.05;
  h.nextMinute(3);
  await h.core.tick();
  const t = h.fake.open()[0];
  assert.equal(t.price, 2651.8);
  assert.equal(t.sl, 2650.757);                      // 2651.80 - 1.042857, rounded down
  assert.equal(t.tp, 2653.364);
});

test("skips: wide spread, late timer, market closed, cancelled order", async () => {
  const h = new Harness();
  await h.started();

  h.nextMinute(3);
  h.fake.ask = h.fake.bid + 0.5;
  await h.core.tick();
  let v = await h.state();
  assert.equal(v.status.counters.skip_spread, 1);
  assert.equal(h.fake.orders.length, 0);

  h.fake.ask = h.fake.bid + 0.25;
  h.nextMinute(25);                                  // the timer ran 25 s after the candle closed
  await h.core.tick();
  v = await h.state();
  assert.equal(v.status.counters.skip_late, 1);
  assert.equal(h.fake.orders.length, 0);

  h.nextMinute(3);
  h.fake.tradeable = false;
  const before = h.fake.requests.length;
  await h.core.tick();
  assert.ok(!h.fake.requests.slice(before).some((r) => r.path.includes("candles")), "no signal check while closed");
  h.fake.tradeable = true;

  h.nextMinute(3);
  h.fake.cancelReason = "INSUFFICIENT_MARGIN";
  await h.core.tick();
  v = await h.state();
  assert.equal(v.status.counters.order_failures, 1);
  assert.ok(v.status.messages.some((m) => m.includes("INSUFFICIENT_MARGIN")));
  assert.equal(h.fake.open().length, 0);
});

test("daily loss limit closes the trade and pauses until the next trading day", async () => {
  const h = new Harness();
  await h.started();
  h.nextMinute(3);
  await h.core.tick();
  assert.equal(h.fake.open().length, 1);
  h.fake.bid = 2646.5; h.fake.ask = 2646.75;          // -5.25 x 218 = -1144.50 (> 1% of 100,000)
  h.nextMinute(3);
  await h.core.tick();
  let v = await h.state();
  assert.equal(h.fake.open().length, 0);
  assert.equal(v.status.daily_paused, true);
  assert.equal(v.label, "Paused: daily loss limit");
  assert.equal(v.status.recent_trades[0].exit, "Limit");
  h.nextMinute(3);
  await h.core.tick();
  assert.equal(h.fake.orders.length, 1, "no entries while paused");
  h.clock = Date.UTC(2026, 11, 2, 22, 0, 3);          // 17:00 New York: new trading day
  await h.core.tick();
  v = await h.state();
  assert.equal(v.status.daily_paused, false);
});

test("drawdown halt needs RESET to clear", async () => {
  const h = new Harness();
  await h.started();
  h.fake.balance = 93_900;                            // -6.1% from the 100,000 peak
  h.nextMinute(3);
  await h.core.tick();
  let v = await h.state();
  assert.equal(v.status.halted_dd, true);
  assert.equal(h.fake.orders.length, 0);
  let r = await h.req("POST", "/api/command", { command: "reset_dd", confirm: "nope" });
  assert.equal(r.status, 400);
  r = await h.req("POST", "/api/command", { command: "reset_dd", confirm: "reset" });
  assert.equal(r.status, 200);
  assert.match(r.data.result, /peak reset to 93900.00/);
  v = await h.state();
  assert.equal(v.status.halted_dd, false);
  assert.equal(v.status.peak_equity, 93900);
});

test("pause, resume and close from the panel", async () => {
  const h = new Harness();
  await h.started();
  let r = await h.req("POST", "/api/command", { command: "pause" });
  assert.equal(r.data.result, "New entries paused");
  h.nextMinute(3);
  await h.core.tick();
  assert.equal(h.fake.orders.length, 0);
  r = await h.req("POST", "/api/command", { command: "resume" });
  assert.equal(r.data.result, "New entries resumed");
  h.nextMinute(3);
  await h.core.tick();
  assert.equal(h.fake.open().length, 1);
  r = await h.req("POST", "/api/command", { command: "close_all" });
  assert.equal(r.data.result, "Positions closed");
  const v = await h.state();
  assert.equal(v.status.recent_trades[0].exit, "Panel");
  r = await h.req("POST", "/api/command", { command: "explode" });
  assert.equal(r.status, 400);
});

test("stop closes the position when asked, and the timer then does nothing", async () => {
  const h = new Harness();
  await h.started();
  h.nextMinute(3);
  await h.core.tick();
  assert.equal(h.fake.open().length, 1);
  const r = await h.req("POST", "/api/stop", { close_positions: true });
  assert.equal(r.status, 200);
  assert.equal(h.fake.open().length, 0);
  assert.equal(h.storage.alarm, null);
  const n = h.fake.requests.length;
  h.nextMinute(3);
  await h.core.tick();
  assert.equal(h.fake.requests.length, n, "a stopped bot makes no OANDA calls");
  const v = await h.state();
  assert.equal(v.label, "Stopped");
});

test("connect checks: live phrase, live token, several accounts, instrument", async () => {
  const h = new Harness({ fake: { accounts: [ACCOUNT, "101-004-1234567-002"] } });
  await h.login();
  let r = await h.connect({ mode: "live" });
  assert.equal(r.status, 400);
  assert.match(r.data.error, new RegExp(LIVE_PHRASE));
  r = await h.connect({ mode: "live", live_phrase: LIVE_PHRASE });       // a practice token on the live API
  assert.equal(r.status, 400);
  assert.match(r.data.error, /refused this token for a real-money account/);
  assert.ok(h.fake.requests.some((x) => x.host === "api-fxtrade.oanda.com"));
  r = await h.connect();
  assert.match(r.data.error, /2 accounts/);
  r = await h.connect({ account_id: "101-004-1234567-009" });
  assert.match(r.data.error, /isn't on this token/);
  r = await h.connect({ token: "x" });
  assert.match(r.data.error, /doesn't look like an OANDA API token/);
  r = await h.connect({ token: "f".repeat(65) });
  assert.match(r.data.error, /OANDA refused the token/);
  r = await h.connect({ account_id: ACCOUNT }, { risk_percent: 5 });
  assert.match(r.data.error, /Risk percent must be between/);
  h.fake.instruments = ["EUR_USD"];
  r = await h.connect({ account_id: ACCOUNT });                // OANDA's "not tradeable" error
  assert.match(r.data.error, /can't trade XAU_USD.*US residents/);
  h.fake.untradeableAsEmpty = true;
  r = await h.connect({ account_id: ACCOUNT });                // an empty instrument list
  assert.match(r.data.error, /can't trade XAU_USD.*US residents/);
  h.fake.untradeableAsEmpty = false;
  h.fake.instruments = ["XAU_USD"];
  r = await h.connect({ account_id: ACCOUNT });
  assert.equal(r.status, 200);
});

test("live mode with the phrase and a live token trades on OANDA's live API", async () => {
  const h = new Harness({ fake: { liveToken: TOKEN, token: "other" } });
  await h.login();
  const r = await h.connect({ mode: "live", live_phrase: LIVE_PHRASE });
  assert.equal(r.status, 200, JSON.stringify(r.data));
  const v = await h.state();
  assert.equal(v.status.trade_mode, "real");
  assert.ok(v.status.messages.some((m) => m.includes("LIVE TRADING ENABLED")));
  assert.ok(h.fake.requests.every((x) => x.host === "api-fxtrade.oanda.com"));
});

test("the token is stored encrypted, survives a restart, and a new panel password stops the bot", async () => {
  const h = new Harness();
  await h.started();
  const raw = JSON.stringify([...h.storage.map.entries()]);
  assert.ok(!raw.includes(TOKEN), "token never stored in plain text");
  h.newCore();                                        // Cloudflare unloaded and reloaded the bot
  h.nextMinute(3);
  await h.core.tick();
  assert.equal(h.fake.orders.length, 1, "trades after a reload with the saved token");
  h.env.PANEL_PASSWORD = "a different password!";
  h.newCore();
  h.nextMinute(3);
  await h.core.tick();
  const st = await h.storage.get("state");
  assert.equal(st.running, false);
  assert.match(st.lastError, /saved OANDA token can't be read/);
});

test("connect reuses the saved token when the field is left empty", async () => {
  const h = new Harness();
  await h.started();
  await h.req("POST", "/api/stop", { close_positions: true });
  const r = await h.connect({ token: "" });
  assert.equal(r.status, 200, JSON.stringify(r.data));
  let f = await h.req("POST", "/api/forget", {});
  assert.equal(f.status, 400, "can't delete the token while running");
  await h.req("POST", "/api/stop", {});
  f = await h.req("POST", "/api/forget", {});
  assert.equal(f.status, 200);
  const again = await h.connect({ token: "" });
  assert.match(again.data.error, /Enter your OANDA API token/);
});

test("OANDA refusing the token during a tick stops the bot; other errors only report", async () => {
  const h = new Harness();
  await h.started();
  h.fake.failStatus = { match: /summary/, status: 503 };
  h.nextMinute(3);
  await h.core.tick();
  let v = await h.state();
  assert.equal(v.running, true);
  assert.equal(v.label, "Not connected");
  h.fake.failStatus = null;
  h.nextMinute(3);
  await h.core.tick();
  v = await h.state();
  assert.equal(v.label, "Running");
  h.fake.tokens.practice = "revoked";
  h.nextMinute(3);
  await h.core.tick();
  v = await h.state();
  assert.equal(v.running, false);
  assert.match(v.last_error, /OANDA refused the API token/);
});

test("not responding when the minute timer stops", async () => {
  const h = new Harness();
  await h.started();
  h.clock += 5 * MIN;
  h.fake.tokens.practice = "x";                       // keep the panel refresh from hiding the problem
  const v = await h.state();
  assert.equal(v.label, "Not responding");
  assert.equal(v.stale_minutes, 5);
});

test("adopts the bot's open trade after its storage was lost", async () => {
  const h = new Harness();
  await h.started();
  h.nextMinute(3);
  await h.core.tick();
  const st = await h.storage.get("state");
  st.trades = {};
  await h.storage.put("state", st);
  h.newCore();
  h.clock += 11 * MIN;
  await h.core.tick();                                 // adopts it and applies the time exit
  assert.equal(h.fake.open().length, 0);
});

test("login: wrong passwords lock, sessions need the cookie and the CSRF token", async () => {
  const h = new Harness();
  let r = await h.req("GET", "/api/state");
  assert.equal(r.status, 401);
  for (let i = 0; i < 5; i++) assert.equal((await h.login("wrong password")).status, 401);
  r = await h.login();
  assert.equal(r.status, 429, "locked after 5 wrong tries");
  h.clock += 16 * MIN;
  r = await h.login();
  assert.equal(r.status, 200);
  r = await h.req("GET", "/api/session");
  assert.equal(r.data.authenticated, true);
  r = await h.req("POST", "/api/command", { command: "pause" }, { csrf: false });
  assert.equal(r.status, 403);
  const good = h.cookie;
  h.cookie = good.slice(0, -2) + (good.endsWith("A") ? "BB" : "AA");
  r = await h.req("GET", "/api/state");
  assert.equal(r.status, 401, "forged cookie");
  h.cookie = good;
  h.clock += 13 * 3_600_000;
  r = await h.req("GET", "/api/state");
  assert.equal(r.status, 401, "session expired after 12 h");
  await h.login();
  h.env.PANEL_PASSWORD = "the new panel password";
  r = await h.req("GET", "/api/state");
  assert.equal(r.status, 401, "changing PANEL_PASSWORD logs everyone out");
});

test("setup needed when PANEL_PASSWORD is missing or short", async () => {
  const h = new Harness({ password: "short" });
  const s = await h.req("GET", "/api/session");
  assert.equal(s.data.setup_needed, true);
  const r = await h.login("short");
  assert.equal(r.status, 503);
});


test("EUR/USD: spread in pips, pip-sized costs and price bound, lot = 100,000 units", async () => {
  const h = new Harness({ fake: { symbol: "EUR_USD", bid: 1.08016, ask: 1.08028 }, scale: { base: 1.08, k: 0.0002 },
    settings: {} });                                   // the panel's defaults: EUR_USD, max spread 2.0 pips
  await h.started();
  h.nextMinute(3, 1);
  await h.core.tick();
  assert.equal(h.fake.orders.length, 1);
  const o = h.fake.orders[0];
  // ATR = 14.6/14 x 0.0002 = 0.00020857; entry at the ask 1.08028
  assert.equal(o.stopLossOnFill.price, "1.08007");
  assert.equal(o.takeProfitOnFill.price, "1.08059");
  assert.equal(o.priceBound, "1.08048");             // 2 pips
  // 0.25% of 100,000 / (0.00021 stop + 2 x 0.2 pip slippage) = 250 / 0.00025
  assert.equal(o.units, "1000000");
  let v = await h.state();
  assert.equal(v.status.spread_pips, 1.2);
  assert.equal(v.status.max_spread_pips, 2);
  h.fake.hitTarget([...h.fake.trades.keys()][0]);
  h.clock += 30_000;
  await h.core.tick();
  v = await h.state();
  assert.equal(v.status.recent_trades[0].exit, "TP");
  assert.equal(v.status.recent_trades[0].net, 310);  // +0.00031 x 1,000,000 units = $310

  // a 2.5-pip spread is skipped
  h.fake.bid = 1.08016; h.fake.ask = 1.08041;
  h.nextMinute(3, 1);
  await h.core.tick();
  assert.equal(h.fake.orders.length, 1);
  v = await h.state();
  assert.match(v.status.messages.at(-1), /spread 2\.5 pips > max 2\.0/);

  // commission per lot of 100,000 units: $5 round turn -> 0.00005 per unit
  const r = await h.req("POST", "/api/connect", { mode: "demo", settings: { ...DEFAULTS, commission_per_lot: 5 } });
  assert.equal(r.status, 200, JSON.stringify(r.data));
  h.fake.bid = 1.08016; h.fake.ask = 1.08028;
  h.nextMinute(3, 1);
  await h.core.tick();
  assert.equal(h.fake.orders.length, 2);
  assert.equal(h.fake.orders[1].units, "835916");    // 0.25% of 100,310 / (0.00021 + 0.00004 + 0.00005)
});

test("USD/JPY: P/L in yen converted to the account's dollars", async () => {
  const h = new Harness({ fake: { symbol: "USD_JPY", bid: 149.516, ask: 149.528, conversions: { USD: 1, JPY: 0.0067 } },
    scale: { base: 149.5, k: 0.02 }, settings: { symbol: "USD_JPY" } });
  await h.started();
  h.nextMinute(3, 1);
  await h.core.tick();
  const o = h.fake.orders[0];
  assert.equal(o.stopLossOnFill.price, "149.507");
  assert.equal(o.takeProfitOnFill.price, "149.559");
  assert.equal(o.priceBound, "149.548");
  // per unit: (0.021 + 2 x 0.002) x 0.0067 USD = 0.0001675 -> 250 / 0.0001675
  assert.equal(o.units, "1492537");
});

test("settings saved before pips: gold's $ spread converts, other instruments get the default", async () => {
  const { migrateSettings } = await import("../src/engine.js");
  const old = { ...DEFAULTS, symbol: "XAU_USD", max_spread: 0.35 };
  delete old.max_spread_pips;
  const g = migrateSettings(old);
  assert.equal(g.max_spread_pips, 35);
  assert.equal("max_spread" in g, false);
  const e = migrateSettings({ ...old, symbol: "EUR_USD" });
  assert.equal(e.max_spread_pips, 2);
  assert.equal(migrateSettings(null), null);
  // a stored state with old settings still loads and trades
  const h = new Harness();
  await h.started();
  const st = await h.storage.get("state");
  st.settings = old;
  await h.storage.put("state", st);
  h.newCore();
  h.nextMinute(3, 1);
  await h.core.tick();
  assert.equal(h.fake.orders.length, 1);
  assert.equal((await h.state()).status.max_spread_pips, 35);
});

// ------------------------------------------------------------------ hourly take-profit strategy
const HOUR = 60 * MIN;
const HOURLY = { strategy: "hourly" };

/** 300 completed H1 candles before `hour`, trending up (dir 1) or down (-1), each 10.37 pips high-low. */
function hourlyCandles(h, hour, dir = 1) {
  const range = 0.001037, base = 1.08;
  h.fake.h1 = Array.from({ length: 300 }, (_, i) => {
    const px = base - dir * (299 - i) * 0.00005;
    return { t: hour - (300 - i) * HOUR, open: px, high: px + range / 2, low: px - range / 2, close: px };
  });
}

function hourlyHarness(settings = {}) {
  return new Harness({ fake: { symbol: "EUR_USD", bid: 1.08016, ask: 1.08028 }, scale: { base: 1.08, k: 0.0002 },
    settings: { ...HOURLY, ...settings } });
}

/** Move the clock to `seconds` past the next full hour, with H1 candles up to it. */
function nextHour(h, seconds = 5, dir = 1) {
  const hour = Math.floor(h.clock / HOUR) * HOUR + HOUR;
  h.clock = hour + seconds * 1000;
  hourlyCandles(h, hour, dir);
  return hour;
}

test("hourly: one trade at the top of the hour, in the H1 trend, with OANDA's take profit a few pips away", async () => {
  const h = hourlyHarness();
  await h.started();
  // later minutes of the start hour: nothing
  h.clock += 5 * MIN;
  hourlyCandles(h, Math.floor(h.clock / HOUR) * HOUR);
  await h.core.tick();
  assert.equal(h.fake.orders.length, 0);

  const hour = nextHour(h, 5, 1);
  await h.core.tick();
  assert.equal(h.fake.orders.length, 1);
  const o = h.fake.orders[0];
  assert.equal(+o.units > 0, true, "buy in an uptrend");
  // ATR(14) of H1 = 0.001037; stop 2 x ATR = 0.002074 below the ask 1.08028 -> 1.078206, rounded away -> 1.07820
  assert.equal(o.stopLossOnFill.price, "1.07820");
  assert.equal(o.takeProfitOnFill.price, "1.08078");    // +5 pips: OANDA closes it the moment it gets there
  assert.equal(o.priceBound, "1.08048");
  assert.equal(o.units, "117924");                      // 250 / (0.00208 stop + 0.00004 slippage)
  assert.equal(o.tradeClientExtensions.comment.startsWith("XBH L"), true);
  let v = await h.state();
  assert.equal(v.status.strategy, "hourly");
  assert.equal(v.status.position.seconds_to_time_exit, -1, "no time exit by default");
  assert.equal(h.storage.alarm, null);

  // the rest of the hour, and the next hour while the trade is still open: no new trade
  h.clock = hour + 30 * MIN;
  await h.core.tick();
  nextHour(h, 5, 1);
  await h.core.tick();
  assert.equal(h.fake.orders.length, 1);
  v = await h.state();
  assert.match(v.status.messages.at(-1), /still in trade/);

  // take profit hit at OANDA; the next hour opens a new trade
  h.fake.hitTarget([...h.fake.trades.keys()][0]);
  h.clock += 10 * MIN;
  await h.core.tick();
  v = await h.state();
  assert.equal(v.status.recent_trades[0].exit, "TP");
  assert.equal(v.status.recent_trades[0].net, 58.96);  // +0.0005 x 117,924 units
  nextHour(h, 5, 1);
  await h.core.tick();
  assert.equal(h.fake.orders.length, 2);
});

test("hourly: sells in a downtrend, skips a late hour, respects allow_shorts", async () => {
  const h = hourlyHarness();
  await h.started();
  nextHour(h, 5, -1);
  await h.core.tick();
  assert.equal(h.fake.orders.length, 1);
  const o = h.fake.orders[0];
  assert.equal(+o.units < 0, true);
  assert.equal(o.takeProfitOnFill.price, "1.07966");    // bid 1.08016 - 5 pips
  assert.equal(o.stopLossOnFill.price, "1.08224");      // 1.08016 + 0.002074, rounded away
  h.fake.hitStop([...h.fake.trades.keys()][0]);

  nextHour(h, 6 * 60, -1);                             // the timer ran 6 minutes into the hour
  await h.core.tick();
  assert.equal(h.fake.orders.length, 1);
  assert.match((await h.state()).status.messages.at(-1), /skipped this hour.*6 min/);

  const r = await h.req("POST", "/api/connect", { mode: "demo", settings: { ...DEFAULTS, ...HOURLY, allow_shorts: false } });
  assert.equal(r.status, 200, JSON.stringify(r.data));
  nextHour(h, 5, -1);
  await h.core.tick();
  assert.equal(h.fake.orders.length, 1);
  assert.match((await h.state()).status.messages.at(-1), /no trade this hour \(trend direction not allowed\)/);
});

test("hourly: optional close after N hours, by the exit timer", async () => {
  const h = hourlyHarness({ hourly_max_hours: 2 });
  await h.started();
  const hour = nextHour(h, 5, 1);
  await h.core.tick();
  assert.equal(h.fake.orders.length, 1);
  assert.equal(h.storage.alarm, hour + 5000 + 2 * HOUR);
  assert.equal((await h.state()).status.position.seconds_to_time_exit, 2 * 3600);
  h.clock = h.storage.alarm;
  await h.core.alarm();
  assert.equal(h.fake.open().length, 0);
  const v = await h.state();
  assert.equal(v.status.recent_trades[0].exit, "Time");
  assert.match(v.status.messages.join("\n"), /Time exit: closed #\d+ after 2 h/);
});

test("hourly settings are checked", async () => {
  const h = hourlyHarness();
  await h.login();
  let r = await h.connect({}, { strategy: "every_second" });
  assert.equal(r.status, 400);
  assert.match(r.data.error, /Strategy must be one of: breakout, hourly/);
  r = await h.connect({}, { hourly_tp_pips: 0.1 });
  assert.match(r.data.error, /Hourly tp pips must be between 0.5 and 500/);
  r = await h.connect({}, { hourly_max_hours: 1.5 });
  assert.match(r.data.error, /whole number/);
});

// ------------------------------------------------------------------ trend + POI scalper
/** Candles for a POI buy (dir 1) or sell (-1) on the M1 candle that closes at `bar`: an M15 trend, an M5
 *  order block (zone 1.0797-1.0802 for buys, 1.0798-1.0803 for sells), and a touch-and-reject M1 candle. */
function poiSetup(h, bar, dir = 1, { touch = true, keepZones = false } = {}) {
  const sigT = bar - MIN, last5 = Math.floor(sigT / (5 * MIN)) * 5 * MIN - 5 * MIN, last15 = Math.floor(bar / (15 * MIN)) * 15 * MIN - 15 * MIN;
  const c = (t, o, hi, lo, cl) => ({ t, open: o, high: hi, low: lo, close: cl });
  const flat = (t, px) => c(t, px, px + 0.00021, px - 0.00021, px);
  const after = dir > 0 ? 1.0808 : 1.0792;
  if (!keepZones) h.fake.m5 = Array.from({ length: 60 }, (_, i) => {
    const t = last5 - (59 - i) * 5 * MIN;
    if (i < 40) return flat(t, 1.08);
    if (i === 40) return dir > 0 ? c(t, 1.0801, 1.0802, 1.0797, 1.0798) : c(t, 1.0799, 1.0803, 1.0798, 1.0802);
    if (i === 41) return dir > 0 ? c(t, 1.0798, 1.0809, 1.07975, after) : c(t, 1.0802, 1.08025, 1.0791, after);
    return flat(t, after);
  });
  if (!keepZones) h.fake.m15 = Array.from({ length: 300 }, (_, i) => {
    const px = 1.08 - dir * (299 - i) * 0.00003;
    return c(last15 - (299 - i) * 15 * MIN, px, px + 0.0002, px - 0.0002, px);
  });
  const m1 = Array.from({ length: 30 }, (_, i) => flat(sigT - (30 - i) * MIN, dir > 0 ? 1.0804 : 1.0796));
  m1.push(dir > 0
    ? c(sigT, 1.0804, 1.08055, touch ? 1.08015 : 1.08035, 1.0805)
    : c(sigT, 1.0796, 1.07985, 1.07945, 1.0795));
  h.fake.m1 = m1;
}

function poiHarness(settings = {}) {
  return new Harness({ fake: { symbol: "EUR_USD", bid: 1.08048, ask: 1.0806 }, scale: { base: 1.08, k: 0.0002 },
    settings: { strategy: "poi", ...settings } });
}

/** Next minute boundary that is 1 minute after an M5 boundary (so the signal candle opens an M5 candle). */
function nextPoiMinute(h, seconds = 3) {
  let bar = Math.floor(h.clock / MIN) * MIN + MIN;
  while ((bar - MIN) % (5 * MIN) !== 0) bar += MIN;
  h.clock = bar + seconds * 1000;
  return bar;
}

test("POI scalper: buys when a 1-minute candle turns up inside a demand zone, stop below the zone, target 2x", async () => {
  const h = poiHarness();
  await h.started();
  const bar = nextPoiMinute(h);
  poiSetup(h, bar, 1);
  await h.core.tick();
  assert.equal(h.fake.orders.length, 1, JSON.stringify((await h.state()).status.messages.slice(-3)));
  const o = h.fake.orders[0];
  assert.equal(+o.units > 0, true);
  // stop: zone low 1.0797 - 0.25 x ATR(M5) 0.00042 = 1.079595, rounded away -> 1.07959 (10.1 pips below the ask)
  assert.equal(o.stopLossOnFill.price, "1.07959");
  assert.equal(o.takeProfitOnFill.price, "1.08261");    // ask 1.0806 + 2 x 0.001005 (the planned stop distance)
  assert.equal(o.units, "238095");                      // 250 / (0.00101 + 0.00004)
  assert.equal(o.tradeClientExtensions.comment.startsWith("XBP L"), true);
  let v = await h.state();
  assert.match(v.status.messages.join("\n"), /POI: BUY signal, price turned at the demand zone 1\.07970–1\.08020/);
  assert.equal(v.status.position.seconds_to_time_exit, 3600);       // 60 min from the fill
  assert.equal(h.storage.alarm, bar + 3000 + 60 * MIN);

  // stopped out; the same zone touched again later: not traded twice
  h.fake.hitStop([...h.fake.trades.keys()][0]);
  const bar2 = nextPoiMinute(h);
  poiSetup(h, bar2, 1, { keepZones: true });          // same zones, a new touch-and-reject candle
  await h.core.tick();
  assert.equal(h.fake.orders.length, 1);
  // ...while a zone that wasn't traded yet would still be taken (control for the line above)
  const h2 = poiHarness();
  await h2.started();
  const b = nextPoiMinute(h2);
  poiSetup(h2, b, 1);
  h2.clock = b + 5 * MIN + 3000;                       // first seen 5 minutes later
  poiSetup(h2, b + 5 * MIN, 1, { keepZones: true });
  await h2.core.tick();
  assert.equal(h2.fake.orders.length, 1);
  v = await h.state();
  assert.equal(v.status.recent_trades[0].exit, "SL");
});

test("POI scalper: sells at a supply zone in a downtrend; no trade without a touch", async () => {
  const h = poiHarness();
  await h.started();
  let bar = nextPoiMinute(h);
  poiSetup(h, bar, 1, { touch: false });
  await h.core.tick();
  assert.equal(h.fake.orders.length, 0);
  h.fake.bid = 1.0795; h.fake.ask = 1.07962;
  h.clock += 15 * MIN;                                  // a new 15-minute candle, now in a downtrend
  bar = nextPoiMinute(h);
  poiSetup(h, bar, -1);
  await h.core.tick();
  assert.equal(h.fake.orders.length, 1);
  const o = h.fake.orders[0];
  assert.equal(+o.units < 0, true);
  assert.equal(o.stopLossOnFill.price, "1.08041");      // zone high 1.0803 + 0.000105, rounded away
  assert.equal(o.takeProfitOnFill.price, "1.07769");    // bid 1.0795 - 2 x 0.000905 (the planned stop distance)
});
