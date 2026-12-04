// End-to-end run inside Cloudflare's real runtime: starts the fake OANDA on 127.0.0.1:8788 and
// `wrangler dev` on 127.0.0.1:8787 (OANDA_TEST_URL points the Worker at the fake), then drives the
// panel API and the minute timer like Cloudflare would. Takes about a minute (it waits for the
// next minute boundary). Run: npm run e2e
import { spawn } from "node:child_process";
import assert from "node:assert/strict";
import { FakeOanda, TOKEN } from "./fake_oanda.js";

const MIN = 60_000;
const BASE = "http://127.0.0.1:8787";
const PASSWORD = "e2e panel password 1234";

// Live candles: every minute the candle that just closed breaks out above the 30 before it,
// in an M5 uptrend, so each minute after the start has a BUY signal.
function liveCandles(gran, now) {
  const bar = Math.floor(now / MIN) * MIN;
  if (gran === "M1") {
    const out = Array.from({ length: 30 }, (_, i) => ({ t: bar - (31 - i) * MIN, open: 2650, high: 2650.5, low: 2649.5, close: 2650 }));
    out.push({ t: bar - MIN, open: 2650, high: 2651.55, low: 2649.95, close: 2651.5 });
    out.push({ t: bar, open: 2651.5, high: 2651.6, low: 2651.4, close: 2651.5 });
    return out;
  }
  const last = Math.floor(now / (5 * MIN)) * 5 * MIN;
  return Array.from({ length: 151 }, (_, i) => {
    const px = 2600 + i * 0.3;
    return { t: last - (150 - i) * 5 * MIN, open: px, high: px + 0.2, low: px - 0.2, close: px };
  });
}

const fake = new FakeOanda({ bid: 2651.5, ask: 2651.75 });
fake.candleSource = liveCandles;
const server = await fake.listen(8788);

const env = { ...process.env, WRANGLER_SEND_METRICS: "false", NO_PROXY: "127.0.0.1,localhost", no_proxy: "127.0.0.1,localhost" };
const wr = spawn("node_modules/.bin/wrangler", ["dev", "--ip", "127.0.0.1", "--port", "8787", "--test-scheduled",
  "--var", `PANEL_PASSWORD:${PASSWORD}`, "--var", "OANDA_TEST_URL:http://127.0.0.1:8788"], { env, stdio: ["ignore", "pipe", "pipe"], detached: true });
let log = "";
wr.stdout.on("data", (d) => { log += d; });
wr.stderr.on("data", (d) => { log += d; });

let cookie = "", csrf = "";
async function call(method, path, body) {
  const headers = { "Content-Type": "application/json" };
  if (cookie) headers.Cookie = cookie;
  if (csrf) headers["X-CSRF-Token"] = csrf;
  const r = await fetch(BASE + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(30_000) });
  const set = r.headers.get("set-cookie");
  if (set) cookie = set.split(";")[0];
  const text = await r.text();
  let data = text;
  try { data = JSON.parse(text); } catch { /* html */ }
  return { status: r.status, data, headers: r.headers };
}

const step = (s) => console.log(`- ${new Date().toISOString().slice(11, 19)} ${s}`);
try {
  for (let i = 0; ; i++) {
    try { if ((await fetch(BASE + "/healthz", { signal: AbortSignal.timeout(2000) })).ok) break; } catch { /* starting */ }
    if (i > 120) throw new Error(`wrangler dev did not start:\n${log}`);
    await new Promise((r) => setTimeout(r, 500));
  }
  step("wrangler dev is up");

  let r = await call("GET", "/");
  assert.equal(r.status, 200);
  assert.match(r.data, /Connect your OANDA account/);
  assert.match(r.headers.get("content-security-policy"), /default-src 'self'/);
  assert.equal(r.headers.get("x-frame-options"), "DENY");
  r = await call("GET", "/static/app.js");
  assert.equal(r.status, 200);
  step("panel page and script served with security headers");

  r = await call("GET", "/api/state");
  assert.equal(r.status, 401);
  r = await call("POST", "/api/login", { password: "wrong password!!" });
  assert.equal(r.status, 401);
  r = await call("POST", "/api/login", { password: PASSWORD });
  assert.equal(r.status, 200);
  csrf = r.data.csrf;
  step("login (wrong password refused, right one accepted)");

  r = await call("POST", "/api/connect", { token: TOKEN, mode: "demo", settings: { symbol: "XAU_USD", max_spread_pips: 35, session_start: "00:00", session_end: "00:00" } });
  assert.equal(r.status, 200, JSON.stringify(r.data));
  r = await call("GET", "/api/state");
  assert.equal(r.data.running, true);
  assert.equal(r.data.status.trade_mode, "demo");
  assert.equal(r.data.test_server, true);
  step(`connected: ${r.data.label}, equity ${r.data.status.equity} ${r.data.status.currency}`);

  const wait = MIN - (Date.now() % MIN) + 1500;
  step(`waiting ${Math.round(wait / 1000)} s for the next minute`);
  await new Promise((res) => setTimeout(res, wait));
  r = await fetch(`${BASE}/__scheduled?cron=*+*+*+*+*`, { signal: AbortSignal.timeout(30_000) });
  assert.equal(r.status, 200, await r.text());
  assert.equal(fake.orders.length, 1, `no order placed:\n${JSON.stringify((await call("GET", "/api/state")).data, null, 1)}`);
  const o = fake.orders[0];
  step(`minute timer fired: ${o.units} units, SL ${o.stopLossOnFill.price}, TP ${o.takeProfitOnFill.price}, tag ${o.tradeClientExtensions.tag}`);

  r = await call("GET", "/api/state");
  assert.equal(r.data.status.position.volume, +o.units);
  assert.ok(r.data.status.position.seconds_to_time_exit > 590);
  step(`panel shows the position, time exit in ${r.data.status.position.seconds_to_time_exit} s`);

  r = await call("POST", "/api/command", { command: "close_all" });
  assert.equal(r.data.result, "Positions closed");
  assert.equal(fake.open().length, 0);
  r = await call("GET", "/api/state");
  assert.equal(r.data.status.recent_trades[0].exit, "Panel");
  step("close from the panel recorded");

  // The exit timer (a Durable Object alarm) must close the trade by itself: use a 1-minute time exit.
  r = await call("POST", "/api/connect", { token: "", mode: "demo",
    settings: { symbol: "XAU_USD", max_spread_pips: 35, session_start: "00:00", session_end: "00:00", time_exit_minutes: 1 } });
  assert.equal(r.status, 200, JSON.stringify(r.data));
  await new Promise((res) => setTimeout(res, MIN - (Date.now() % MIN) + 1500));
  await fetch(`${BASE}/__scheduled?cron=*+*+*+*+*`, { signal: AbortSignal.timeout(30_000) });
  assert.equal(fake.open().length, 1, "second entry");
  step("second entry with a 1-minute time exit; waiting for the exit timer");
  for (let i = 0; i < 90 && fake.open().length; i++) await new Promise((res) => setTimeout(res, 1000));
  assert.equal(fake.open().length, 0, "the exit timer did not close the trade");
  r = await call("GET", "/api/state");
  assert.equal(r.data.status.recent_trades[0].exit, "Time");
  step(`exit timer closed it: ${r.data.status.messages.filter((m) => m.includes("Time exit")).at(-1)}`);

  r = await call("POST", "/api/stop", { close_positions: true });
  assert.equal(r.status, 200);
  r = await call("GET", "/api/state");
  assert.equal(r.data.running, false);
  step("stopped");
  console.log("E2E PASSED");
} catch (e) {
  console.error("E2E FAILED:", e);
  console.error(log.slice(-4000));
  process.exitCode = 1;
} finally {
  // wrangler and its workerd children share a process group: stop them all and wait (5 s, then force).
  const exited = wr.exitCode !== null ? Promise.resolve() : new Promise((r) => wr.once("exit", r));
  try { process.kill(-wr.pid, "SIGTERM"); } catch { /* already gone */ }
  await Promise.race([exited, new Promise((r) => setTimeout(r, 5000))]);
  await new Promise((r) => setTimeout(r, 500));
  try { process.kill(-wr.pid, "SIGKILL"); } catch { /* all gone */ }
  server.close();
}
