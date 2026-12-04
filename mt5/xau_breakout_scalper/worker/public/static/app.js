/* XauBot panel front end (Cloudflare + OANDA version). Plain JS, no dependencies.
   All text from the server is inserted with textContent (never innerHTML). */
"use strict";

const $ = (id) => document.getElementById(id);
const SETTING_KEYS = ["strategy", "symbol", "risk_percent", "session_start", "session_end", "max_spread_pips",
  "commission_per_lot", "daily_loss_percent", "peak_dd_percent", "breakout_bars", "atr_stop_mult", "reward_risk",
  "time_exit_minutes", "hourly_tp_pips", "hourly_stop_atr", "hourly_max_hours", "poi_rr", "poi_max_minutes",
  "poi_displacement_atr", "poi_lookback_hours", "allow_longs", "allow_shorts"];

let csrf = null;
let pollTimer = null;
let view = null;
let formFilled = false;

// ------------------------------------------------------------------ helpers
function el(tag, attrs = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") n.className = v; else n.setAttribute(k, v);
  }
  for (const k of kids) n.append(k instanceof Node ? k : document.createTextNode(String(k)));
  return n;
}

async function call(method, path, body) {
  const opts = { method, headers: {}, credentials: "same-origin" };
  if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
  if (method !== "GET" && csrf) opts.headers["X-CSRF-Token"] = csrf;
  const r = await fetch(path, opts);
  let data = {};
  try { data = await r.json(); } catch (_) { /* empty */ }
  if (r.status === 401 && path !== "/api/login") { showLogin(); throw new Error(data.error || "Please log in"); }
  if (!r.ok) throw new Error(data.error || `Request failed (${r.status})`);
  return data;
}

let toastTimer = null;
function toast(msg) {
  const t = $("toast");
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("show"), 4000);
}

function money(v, ccy) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "–";
  try {
    return new Intl.NumberFormat(undefined, { style: "currency", currency: ccy || "USD", maximumFractionDigits: 2 }).format(v);
  } catch (_) { return `${Number(v).toFixed(2)} ${ccy || ""}`.trim(); }
}
function moneyTile(v, ccy) {
  if (v === null || v === undefined || Math.abs(v) < 1000) return money(v, ccy);
  try { return new Intl.NumberFormat(undefined, { style: "currency", currency: ccy || "USD", maximumFractionDigits: 0 }).format(v); }
  catch (_) { return money(v, ccy); }
}
const signed = (v, ccy) => (v > 0 ? "+" : v < 0 ? "−" : "") + money(Math.abs(v), ccy);
const pct = (v, d = 2) => `${Number(v).toFixed(d)}%`;
function dirClass(v) { return v > 0 ? "up" : v < 0 ? "down" : "flat"; }

// ------------------------------------------------------------------ views
function showLogin(message) {
  stopPolling();
  $("app-view").hidden = true;
  $("login-view").hidden = false;
  if (message) $("login-error").textContent = message;
  setTimeout(() => $("login-password").focus(), 50);
}

function showApp() {
  $("login-view").hidden = true;
  $("app-view").hidden = false;
  startPolling();
}

function startPolling() {
  stopPolling();
  refresh();
  pollTimer = setInterval(() => { if (!document.hidden) refresh(); }, 5000);
}
function stopPolling() { if (pollTimer) clearInterval(pollTimer); pollTimer = null; }

async function refresh() {
  try { view = await call("GET", "/api/state"); render(view); } catch (e) { /* login screen or transient */ }
}

// ------------------------------------------------------------------ render
function render(v) {
  const st = v.status;
  const chip = $("status-chip");
  chip.className = `chip ${v.phase}`;
  chip.textContent = v.label;

  renderBanners(v);
  $("dash").hidden = !(st && v.running);
  if (st && v.running) renderDash(v, st);

  const card = $("connect-card");
  $("connect-title").textContent = v.running ? "Change settings or account" : "Connect your OANDA account";
  $("btn-connect").textContent = v.running ? "Apply settings" : "Start bot";
  if (!card.dataset.touched) card.open = !v.running;

  fillForm(v);
  $("saved-note").hidden = !v.token_saved;
  $("saved-note").textContent = `A token for your ${v.token_env === "live" ? "live" : "demo"} account is saved on your bot (encrypted). Leave blank to use it.`;
  $("btn-forget").hidden = !v.token_saved || v.running;
  $("phrase-text").textContent = v.live_phrase;

  $("log-ea").textContent = (st && st.messages && st.messages.length) ? st.messages.slice().reverse().join("\n") : "No messages yet.";
  $("log-panel").textContent = v.events.slice().reverse().join("\n") || "–";
  $("log-terminal").textContent = v.terminal_log.slice().reverse().join("\n") || "No OANDA errors.";
}

function banner(kind, icon, text) {
  return el("div", { class: `banner ${kind}` }, el("span", { class: "icon", "aria-hidden": "true" }, icon), el("div", {}, text));
}

function renderBanners(v) {
  const b = $("banners");
  b.replaceChildren();
  const st = v.status;
  if (v.test_server) b.append(banner("info", "i", "Test mode: this bot talks to a test server (OANDA_TEST_URL is set), not to OANDA."));
  if (v.last_error) b.append(banner("critical", "!", v.last_error));
  if (v.running && v.label === "Not responding") {
    b.append(banner("warning", "▲", `No update from the minute timer for ${v.stale_minutes} min. Just after setup, Cloudflare can take up to 15 minutes to start it. If it stays like this, see Problems in the setup guide.`));
  }
  if (st && v.running) {
    if (st.trade_mode === "real") b.append(banner("critical", "$", `REAL MONEY: live trading on OANDA account ${st.login}.`));
    if (st.halted_dd) b.append(banner("critical", "■", `Halted: equity fell ${st.peak_dd_limit_pct}% below its peak. The bot will not trade until you reset it below.`));
    if (st.daily_paused) b.append(banner("warning", "▲", `Paused for today: the ${st.daily_limit_pct}% daily loss limit was hit. Trading resumes at the next trading day (17:00 New York).`));
  }
}

function renderDash(v, st) {
  const ccy = st.currency || "USD";
  const real = st.trade_mode === "real";
  const badge = $("acct-badge");
  badge.className = `badge ${real ? "real" : "demo"}`;
  badge.textContent = real ? "REAL" : "DEMO";
  $("equity").textContent = money(st.equity, ccy);
  const dayPnl = (st.equity ?? 0) - (st.day_start_equity ?? st.equity ?? 0);
  const dayPct = st.day_start_equity ? dayPnl / st.day_start_equity * 100 : 0;
  const d = $("today-delta");
  d.className = `delta ${dirClass(dayPnl)}`;
  d.textContent = `${dayPnl > 0 ? "▲" : dayPnl < 0 ? "▼" : "•"} ${signed(dayPnl, ccy)} (${dayPct >= 0 ? "+" : "−"}${pct(Math.abs(dayPct))}) today`;
  $("acct-line").textContent = `Account ${st.login} · ${st.server}`;
  $("balance").textContent = moneyTile(st.balance, ccy);
  const t = st.today || { trades: 0, net: 0 };
  $("today-net").textContent = `${t.net > 0 ? "+" : t.net < 0 ? "−" : ""}${moneyTile(Math.abs(t.net), ccy)}`;
  $("today-trades").textContent = `${t.trades} trade${t.trades === 1 ? "" : "s"}`;
  $("free-margin").textContent = moneyTile(st.free_margin, ccy);

  const dailyUsed = st.day_start_equity ? Math.max(0, (st.day_start_equity - st.equity) / st.day_start_equity * 100) : 0;
  const ddUsed = st.peak_equity ? Math.max(0, (st.peak_equity - st.equity) / st.peak_equity * 100) : 0;
  meter("meter-daily", dailyUsed, st.daily_limit_pct, st.daily_paused, "Paused until the next trading day");
  meter("meter-dd", ddUsed, st.peak_dd_limit_pct, st.halted_dd, "Halted - manual reset needed");

  renderPosition(st, ccy);
  renderTrades(st, ccy);
  renderMarket(v, st);

  $("btn-pause").hidden = !!st.remote_paused;
  $("btn-resume").hidden = !st.remote_paused;
  $("btn-close").hidden = !st.position;
  $("btn-reset").hidden = !st.halted_dd;
  for (const id of ["btn-pause", "btn-resume", "btn-close", "btn-reset", "btn-stop"]) $(id).disabled = !v.running;
}

function meter(id, used, limit, tripped, trippedText) {
  const m = $(id);
  const ratio = limit > 0 ? Math.min(1, used / limit) : 0;
  const sev = tripped || ratio >= 0.8 ? "critical" : ratio >= 0.5 ? "warning" : "ok";
  m.className = `meter ${sev === "ok" ? "" : sev}`;
  m.querySelector(".meter-value").textContent = `${pct(used)} of ${pct(limit)}`;
  m.querySelector(".meter-fill").style.width = `${(ratio * 100).toFixed(1)}%`;
  m.querySelector(".meter-track").setAttribute("role", "meter");
  m.querySelector(".meter-track").setAttribute("aria-valuenow", used.toFixed(2));
  m.querySelector(".meter-track").setAttribute("aria-valuemax", String(limit));
  m.querySelector(".meter-state").textContent = tripped ? `✕ ${trippedText}` : sev === "critical" ? "! Close to the limit"
    : sev === "warning" ? "! Over half of the limit used" : "✓ Within limit";
}

function renderPosition(st, ccy) {
  const box = $("position");
  box.replaceChildren();
  const p = st.position;
  if (!p) {
    let why = "No open position.";
    if (st.remote_paused) why += " New trades are paused.";
    else if (!st.market_open) why += " The market is closed.";
    else if (!st.in_session) why += " Outside trading hours.";
    else why += " Waiting for a breakout signal (checked every minute).";
    box.append(el("p", { class: "empty" }, why));
    return;
  }
  const pnlClass = p.profit > 0 ? "up-text" : p.profit < 0 ? "down-text" : "";
  box.append(el("div", { class: "pos-head" },
    el("span", { class: "side" }, p.dir > 0 ? "BUY ▲" : "SELL ▼"),
    el("span", {}, `${p.volume} units`),
    el("span", { class: `pos-pnl ${pnlClass}` }, signed(p.profit, ccy))));
  const left = p.seconds_to_time_exit;
  const kv = el("dl", { class: "kv" });
  const add = (k, val) => kv.append(el("dt", {}, k), el("dd", {}, val));
  add("Entry", p.price_open); add("Stop-loss", p.sl || "–"); add("Take-profit", p.tp || "–");
  add("Opened", p.open_time);
  if (left !== undefined && left >= 0) add("Time exit in", `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`);
  box.append(kv);
}

function renderTrades(st, ccy) {
  const box = $("trades");
  box.replaceChildren();
  const rows = st.recent_trades || [];
  if (!rows.length) { box.append(el("p", { class: "empty" }, "No closed trades in the last 7 days.")); return; }
  const tb = el("tbody");
  for (const r of rows) {
    tb.append(el("tr", {},
      el("td", {}, String(r.close_time).slice(5, 16)),
      el("td", {}, r.dir > 0 ? "Buy" : "Sell"),
      el("td", { class: "num" }, String(r.volume)),
      el("td", {}, r.exit),
      el("td", { class: `num ${r.net > 0 ? "up-text" : r.net < 0 ? "down-text" : ""}` }, signed(r.net, ccy))));
  }
  box.append(el("table", {}, el("thead", {}, el("tr", {}, el("th", {}, "Closed"), el("th", {}, "Side"),
    el("th", { class: "num" }, "Units"), el("th", {}, "Exit"), el("th", { class: "num" }, "Net"))), tb));
}

function renderMarket(v, st) {
  const kv = $("market");
  kv.replaceChildren();
  const add = (k, val) => kv.append(el("dt", {}, k), el("dd", {}, val));
  add("Strategy", st.strategy_name || "–");
  add("Instrument", st.symbol || "–");
  add("Bid / Ask", st.bid != null ? `${st.bid} / ${st.ask}` : "–");
  add("Spread", st.spread_pips != null
    ? `${st.spread_pips} pips (max ${st.max_spread_pips})${st.spread_pips > st.max_spread_pips ? " – too wide" : ""}` : "–");
  add("Market", st.market_open ? "Open" : "Closed");
  add("Trading hours", st.in_session ? "Open" : "Closed");
  add("Risk per trade", pct(st.risk_pct));
  add("Bot clock", st.server_time || "–");
  add("Last minute check", v.status_age != null ? `${v.status_age} s ago` : "–");
}

// ------------------------------------------------------------------ form
function fillForm(v) {
  if (formFilled) return;
  const s = v.settings || v.defaults;
  if (v.account) $("f-account").value = v.account.id;
  for (const k of SETTING_KEYS) {
    const input = $(`s-${k}`);
    if (input.type === "checkbox") input.checked = !!s[k]; else input.value = s[k];
  }
  document.querySelector(`input[name=mode][value=${v.live ? "live" : "demo"}]`).checked = true;
  syncLive();
  syncStrategy();
  formFilled = true;
}

function syncStrategy() {
  const s = $("s-strategy").value;
  $("hourly-box").hidden = s !== "hourly";
  $("poi-box").hidden = s !== "poi";
  $("breakout-box").hidden = s !== "breakout";
}

function syncLive() {
  $("live-box").hidden = document.querySelector("input[name=mode]:checked").value !== "live";
}

function readSettings() {
  const out = {};
  for (const k of SETTING_KEYS) {
    const input = $(`s-${k}`);
    out[k] = input.type === "checkbox" ? input.checked : input.type === "number" ? Number(input.value) : input.value.trim();
  }
  return out;
}

async function onConnect(ev) {
  ev.preventDefault();
  $("connect-error").textContent = "";
  const mode = document.querySelector("input[name=mode]:checked").value;
  const body = { token: $("f-token").value.trim(), account_id: $("f-account").value.trim(), mode,
    live_phrase: $("f-phrase").value, settings: readSettings() };
  if (mode === "live") {
    const ok = await ask({ title: "Trade real money?", body: `The bot will place real orders at ${body.settings.risk_percent}% of equity per trade.`, ok: "Start live" });
    if (!ok) return;
  }
  const btn = $("btn-connect");
  btn.disabled = true;
  const label = btn.textContent;
  btn.textContent = "Checking with OANDA…";
  try {
    await call("POST", "/api/connect", body);
    $("f-token").value = "";
    $("f-phrase").value = "";
    toast(view && view.running ? "Settings applied" : body.settings.strategy === "hourly"
      ? "Bot started. It opens a trade at the start of each hour in the trading hours."
      : body.settings.strategy === "poi" ? "Bot started. It watches for price turning at a zone every minute."
      : "Bot started. It checks for a signal every minute.");
    $("connect-card").open = false;
    $("connect-card").dataset.touched = "1";
    formFilled = false;
    refresh();
  } catch (e) { $("connect-error").textContent = e.message; }
  finally { btn.disabled = false; btn.textContent = label; }
}

// ------------------------------------------------------------------ dialog
function ask({ title, body, ok, check, type }) {
  return new Promise((resolve) => {
    const d = $("confirm");
    $("confirm-title").textContent = title;
    $("confirm-body").textContent = body;
    $("confirm-ok").textContent = ok;
    $("confirm-check-wrap").hidden = !check;
    if (check) { $("confirm-check-label").textContent = check; $("confirm-check").checked = true; }
    $("confirm-type-wrap").hidden = !type;
    if (type) { $("confirm-type-label").textContent = `Type ${type} to confirm`; $("confirm-type").value = ""; }
    d.returnValue = "";
    d.onclose = () => {
      if (d.returnValue !== "ok") return resolve(false);
      resolve({ checked: $("confirm-check").checked, typed: $("confirm-type").value });
    };
    d.showModal();
  });
}

async function sendCommand(command, extra = {}) {
  toast("Sending…");
  try {
    const r = await call("POST", "/api/command", { command, ...extra });
    toast(r.result || "Done");
    refresh();
  } catch (e) { toast(e.message); }
}

// ------------------------------------------------------------------ wiring
document.addEventListener("DOMContentLoaded", async () => {
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});

  $("login-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    $("login-error").textContent = "";
    try {
      const r = await call("POST", "/api/login", { password: $("login-password").value });
      csrf = r.csrf;
      $("login-password").value = "";
      formFilled = false;
      showApp();
    } catch (e) { $("login-error").textContent = e.message; }
  });

  $("logout").addEventListener("click", async () => {
    try { await call("POST", "/api/logout", {}); } catch (_) { /* ignore */ }
    csrf = null;
    showLogin();
  });

  $("connect-form").addEventListener("submit", onConnect);
  document.querySelectorAll("input[name=mode]").forEach((r) => r.addEventListener("change", syncLive));
  $("s-strategy").addEventListener("change", syncStrategy);
  $("connect-card").addEventListener("toggle", () => { $("connect-card").dataset.touched = "1"; });

  $("btn-pause").addEventListener("click", () => sendCommand("pause"));
  $("btn-resume").addEventListener("click", () => sendCommand("resume"));
  $("btn-close").addEventListener("click", async () => {
    if (await ask({ title: "Close the position now?", body: "The bot's open trade is closed at the market price.", ok: "Close position" }))
      sendCommand("close_all");
  });
  $("btn-reset").addEventListener("click", async () => {
    const r = await ask({ title: "Reset the drawdown halt?", body: "The bot resumes trading and today's equity becomes the new peak. Do this only after you've worked out why it lost.", ok: "Reset", type: "RESET" });
    if (r) sendCommand("reset_dd", { confirm: r.typed });
  });
  $("btn-stop").addEventListener("click", async () => {
    const hasPos = view && view.status && view.status.position;
    const r = await ask({ title: "Stop the bot?", body: "The bot places no new trades until you start it again. Your token stays saved.",
      ok: "Stop bot", check: hasPos ? "Also close the open position" : null });
    if (!r) return;
    try {
      await call("POST", "/api/stop", { close_positions: hasPos ? r.checked : true });
      toast("Bot stopped");
      formFilled = false;
      refresh();
    } catch (e) { toast(e.message); }
  });
  $("btn-forget").addEventListener("click", async () => {
    if (!(await ask({ title: "Delete the saved token?", body: "You'll need to paste a token again to start the bot.", ok: "Delete" }))) return;
    try { await call("POST", "/api/forget", {}); toast("Saved token deleted"); refresh(); } catch (e) { toast(e.message); }
  });
  document.addEventListener("visibilitychange", () => { if (!document.hidden && csrf) refresh(); });

  try {
    const s = await call("GET", "/api/session");
    if (s.setup_needed) showLogin("Setup isn't finished: add the PANEL_PASSWORD secret in Cloudflare (step 3 of the guide), then reload.");
    else if (s.authenticated) { csrf = s.csrf; showApp(); } else showLogin();
  } catch (_) { showLogin(); }
});
