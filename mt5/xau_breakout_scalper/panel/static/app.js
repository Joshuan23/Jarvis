/* XauBot panel front end. Plain JS, no dependencies.
   All text from the server is inserted with textContent (never innerHTML). */
"use strict";

const $ = (id) => document.getElementById(id);
const SETTING_KEYS = ["symbol", "risk_percent", "session_start", "session_end", "max_spread", "commission_per_lot",
  "daily_loss_percent", "peak_dd_percent", "breakout_bars", "atr_stop_mult", "reward_risk", "time_exit_minutes",
  "allow_longs", "allow_shorts"];

let csrf = null;
let pollTimer = null;
let view = null;
let formFilled = false;
let pendingCmd = null;
const isCloud = () => !!(view && view.backend === "cloud");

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
  toastTimer = setTimeout(() => t.classList.remove("show"), 3500);
}

function money(v, ccy) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "–";
  try {
    return new Intl.NumberFormat(undefined, { style: "currency", currency: ccy || "USD", maximumFractionDigits: 2 }).format(v);
  } catch (_) { return `${Number(v).toFixed(2)} ${ccy || ""}`.trim(); }
}
// tiles are narrow on phones: drop the cents once the amount has four digits
function moneyTile(v, ccy) {
  if (v === null || v === undefined || Math.abs(v) < 1000) return money(v, ccy);
  try { return new Intl.NumberFormat(undefined, { style: "currency", currency: ccy || "USD", maximumFractionDigits: 0 }).format(v); }
  catch (_) { return money(v, ccy); }
}
const signed = (v, ccy) => (v > 0 ? "+" : v < 0 ? "−" : "") + money(Math.abs(v), ccy);
const pct = (v, d = 2) => `${Number(v).toFixed(d)}%`;
function dirClass(v) { return v > 0 ? "up" : v < 0 ? "down" : "flat"; }

// ------------------------------------------------------------------ views
function showLogin() {
  stopPolling();
  $("app-view").hidden = true;
  $("login-view").hidden = false;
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
  pollTimer = setInterval(() => { if (!document.hidden) refresh(); }, 3000);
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

  const running = v.terminal_running || v.busy;
  $("dash").hidden = !st;
  if (st) renderDash(v, st);

  // connect card: open when stopped, collapsed (as "Change settings") when running
  const card = $("connect-card");
  $("connect-title").textContent = running ? "Change settings or account" : "Connect your MT5 account";
  $("btn-connect").textContent = running ? "Apply and restart bot" : "Start bot";
  if (!card.dataset.touched) card.open = !running;
  $("btn-connect").disabled = !!v.busy;

  fillForm(v);
  const cloud = v.backend === "cloud";
  $("saved-note").hidden = !v.remembered;
  $("saved-note").textContent = cloud ? "MetaApi already stores the password for this account. Leave blank to use it."
    : "A password for this account is saved on the bot computer (encrypted). Leave blank to use it.";
  $("btn-forget").hidden = !v.remembered;
  $("btn-forget").textContent = cloud ? "Remove this account from MetaApi" : "Delete saved password";
  $("btn-forget").disabled = cloud && (v.terminal_running || !!v.busy);
  $("remember-wrap").hidden = cloud;
  $("f-remember").disabled = !v.can_remember;
  $("btn-cancel").hidden = !(cloud && (v.terminal_running || v.desired_running) && !st);
  $("phrase-text").textContent = v.live_phrase;
  $("log-terminal-title").textContent = cloud ? "MetaApi" : "MT5 journal";

  $("log-ea").textContent = (st && st.messages && st.messages.length) ? st.messages.slice().reverse().join("\n") : "No messages yet.";
  $("log-panel").textContent = v.events.slice().reverse().join("\n") || "–";
  $("log-terminal").textContent = v.terminal_log.join("\n") || (cloud ? "No MetaApi messages yet." : "No MT5 journal lines for today.");

  if (pendingCmd && st && st.last_cmd_id === pendingCmd) { toast(st.last_cmd_result || "Done"); pendingCmd = null; }
}

function banner(kind, icon, text) {
  return el("div", { class: `banner ${kind}` }, el("span", { class: "icon", "aria-hidden": "true" }, icon), el("div", {}, text));
}

function renderBanners(v) {
  const b = $("banners");
  b.replaceChildren();
  const st = v.status;
  const cloud = v.backend === "cloud";
  if (v.simulate) b.append(banner("info", "i", cloud ? "Simulation mode: no MetaApi, no broker. Prices and trades are random."
    : "Simulation mode: no MetaTrader, no broker. Prices and trades are random."));
  if (v.token_missing) b.append(banner("critical", "!", "METAAPI_TOKEN is not set on the server. On Render: your service → Environment → add METAAPI_TOKEN."));
  if (v.last_error) b.append(banner("critical", "!", v.last_error));
  if (st && st.state !== "running" && st.message && v.phase === "error") b.append(banner("critical", "!", st.message));
  if (st && st.state === "running") {
    if (st.trade_mode === "real") b.append(banner("critical", "$", `REAL MONEY: live trading on account ${st.login}.`));
    if (!st.connected) b.append(banner("warning", "▲", cloud ? "The cloud MT5 terminal is not connected to the broker right now. MetaApi reconnects by itself; if this lasts, check the account details."
      : "MT5 is not connected to the broker. Check the account number, password and server, or the bot computer's internet."));
    if (st.connected && !st.algo_allowed) b.append(banner("warning", "▲", st.investor_mode
      ? "This is the investor (read-only) password, which cannot trade. Enter the trading (master) password and start again."
      : cloud ? "The broker does not allow trading on this account right now, so the bot cannot place orders."
      : "Algo trading is switched off in MT5 or for this account, so the bot cannot place orders."));
    if (st.halted_dd) b.append(banner("critical", "■", `Halted: equity fell ${st.peak_dd_limit_pct}% below its peak. The bot will not trade until you reset it below.`));
    if (st.daily_paused) b.append(banner("warning", "▲", `Paused for today: the ${st.daily_limit_pct}% daily loss limit was hit. Trading resumes at the next broker day.`));
  }
  if (v.phase === "error" && v.label === "Not responding" && v.terminal_running)
    b.append(banner("warning", "▲", cloud ? "The bot has not updated for a while. Tap Stop bot, then Start bot. See Logs."
      : "MT5 is running but the bot has not reported in. The EA may have been removed, or algo trading is off. See Logs."));
  const authFail = v.terminal_log.some((l) => /authoriz.*failed|invalid account/i.test(l));
  if (authFail && (!st || !st.connected)) b.append(banner("critical", "!", "MT5 says the login failed. Re-enter the account number, password and server below."));
}

function renderDash(v, st) {
  const ccy = st.currency || "USD";
  const real = st.trade_mode === "real";
  const badge = $("acct-badge");
  badge.className = `badge ${real ? "real" : "demo"}`;
  badge.textContent = real ? "REAL" : (st.trade_mode || "demo").toUpperCase();
  $("equity").textContent = money(st.equity, ccy);
  const dayPnl = (st.equity ?? 0) - (st.day_start_equity ?? st.equity ?? 0);
  const dayPct = st.day_start_equity ? dayPnl / st.day_start_equity * 100 : 0;
  const d = $("today-delta");
  d.className = `delta ${dirClass(dayPnl)}`;
  d.textContent = `${dayPnl > 0 ? "▲" : dayPnl < 0 ? "▼" : "•"} ${signed(dayPnl, ccy)} (${dayPct >= 0 ? "+" : "−"}${pct(Math.abs(dayPct))}) today`;
  $("acct-line").textContent = `Account ${st.login} · ${st.server || ""}${st.company ? " · " + st.company : ""}`;
  $("balance").textContent = moneyTile(st.balance, ccy);
  const t = st.today || { trades: 0, net: 0 };
  $("today-net").textContent = `${t.net > 0 ? "+" : t.net < 0 ? "−" : ""}${moneyTile(Math.abs(t.net), ccy)}`;
  $("today-trades").textContent = `${t.trades} trade${t.trades === 1 ? "" : "s"}`;
  $("free-margin").textContent = moneyTile(st.free_margin, ccy);

  const dailyUsed = st.day_start_equity ? Math.max(0, (st.day_start_equity - st.equity) / st.day_start_equity * 100) : 0;
  const ddUsed = st.peak_equity ? Math.max(0, (st.peak_equity - st.equity) / st.peak_equity * 100) : 0;
  meter("meter-daily", dailyUsed, st.daily_limit_pct, st.daily_paused, "Paused until tomorrow");
  meter("meter-dd", ddUsed, st.peak_dd_limit_pct, st.halted_dd, "Halted - manual reset needed");

  renderPosition(st, ccy);
  renderTrades(st, ccy);
  renderMarket(st);

  const ok = st.state === "running" && !v.busy && v.status_age !== null && v.status_age < 15;
  $("btn-pause").hidden = !!st.remote_paused;
  $("btn-resume").hidden = !st.remote_paused;
  $("btn-close").hidden = !st.position;
  $("btn-reset").hidden = !st.halted_dd;
  for (const id of ["btn-pause", "btn-resume", "btn-close", "btn-reset"]) $(id).disabled = !ok;
  $("btn-stop").disabled = !!v.busy || !(v.terminal_running || v.desired_running);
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
    else if (!st.in_session) why += " Outside trading hours.";
    else why += " Waiting for a breakout signal.";
    box.append(el("p", { class: "empty" }, why));
    return;
  }
  const pnlClass = p.profit > 0 ? "up-text" : p.profit < 0 ? "down-text" : "";
  box.append(el("div", { class: "pos-head" },
    el("span", { class: "side" }, p.dir > 0 ? "BUY ▲" : "SELL ▼"),
    el("span", {}, `${Number(p.volume).toFixed(2)} lots`),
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
      el("td", { class: "num" }, Number(r.volume).toFixed(2)),
      el("td", {}, r.exit),
      el("td", { class: `num ${r.net > 0 ? "up-text" : r.net < 0 ? "down-text" : ""}` }, signed(r.net, ccy))));
  }
  box.append(el("table", {}, el("thead", {}, el("tr", {}, el("th", {}, "Closed"), el("th", {}, "Side"),
    el("th", { class: "num" }, "Lots"), el("th", {}, "Exit"), el("th", { class: "num" }, "Net"))), tb));
}

function renderMarket(st) {
  const kv = $("market");
  kv.replaceChildren();
  const add = (k, val) => kv.append(el("dt", {}, k), el("dd", {}, val));
  add("Symbol", st.symbol || "–");
  add("Bid / Ask", st.bid != null ? `${st.bid} / ${st.ask}` : "–");
  add("Spread", st.spread != null ? `${st.spread} (max ${st.max_spread})${st.spread > st.max_spread ? " – too wide" : ""}` : "–");
  add("Trading hours", st.in_session ? "Open" : "Closed");
  add("Risk per trade", pct(st.risk_pct));
  add("Server time", st.server_time || "–");
  add("Last update", view && view.status_age != null ? `${Math.round(view.status_age)} s ago` : "–");
}

// ------------------------------------------------------------------ form
function fillForm(v) {
  if (formFilled) return;
  const s = v.settings || v.defaults;
  if (v.account) { $("f-login").value = v.account.login; $("f-server").value = v.account.server; }
  for (const k of SETTING_KEYS) {
    const input = $(`s-${k}`);
    if (input.type === "checkbox") input.checked = !!s[k]; else input.value = s[k];
  }
  $("f-remember").checked = !!v.remembered;
  document.querySelector(`input[name=mode][value=${v.live ? "live" : "demo"}]`).checked = true;
  syncLive();
  formFilled = true;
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
  const body = {
    login: $("f-login").value.trim(), password: $("f-password").value, server: $("f-server").value.trim(),
    remember: $("f-remember").checked, mode, live_phrase: $("f-phrase").value, settings: readSettings(),
  };
  if (view && view.terminal_running) {
    const ok = await ask({ title: "Restart the bot?", body: isCloud() ? "The bot reconnects with these settings. An open trade keeps its broker-side stop and target."
      : "MT5 will close and start again with these settings. An open trade keeps its broker-side stop and target.", ok: "Restart" });
    if (!ok) return;
  }
  if (mode === "live") {
    const ok = await ask({ title: "Trade real money?", body: `The bot will place real orders at ${body.settings.risk_percent}% of equity per trade.`, ok: "Start live" });
    if (!ok) return;
  }
  try {
    await call("POST", "/api/connect", body);
    $("f-password").value = "";
    $("f-phrase").value = "";
    toast(isCloud() ? "Connecting… the first start can take 2–5 minutes" : "Starting MT5… this takes up to a minute");
    $("connect-card").open = false;
    $("connect-card").dataset.touched = "1";
    setTimeout(refresh, 800);
  } catch (e) { $("connect-error").textContent = e.message; }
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
  try {
    const r = await call("POST", "/api/command", { command, ...extra });
    pendingCmd = r.id;
    toast("Sent. Waiting for the bot…");
    setTimeout(refresh, 1200);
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
    const r = await ask({ title: "Stop the bot?", body: isCloud() ? "The bot stops and its cloud MT5 terminal is shut down. No new trades until you start it again."
      : "MT5 is closed. The bot places no new trades until you start it again.", ok: "Stop bot",
      check: hasPos ? "Also close the open position" : null });
    if (!r) return;
    try {
      await call("POST", "/api/stop", { close_positions: hasPos ? r.checked : true });
      toast("Stopping…");
      setTimeout(refresh, 800);
    } catch (e) { toast(e.message); }
  });
  $("btn-forget").addEventListener("click", async () => {
    const q = isCloud()
      ? { title: "Remove the account from MetaApi?", body: "MetaApi deletes this account's cloud terminal and its copy of your MT5 password. You'll need the password to start again.", ok: "Remove" }
      : { title: "Delete the saved password?", body: "The bot then can't reconnect by itself after a restart.", ok: "Delete" };
    if (!(await ask(q))) return;
    try { await call("POST", "/api/forget", {}); toast(isCloud() ? "Removing the account…" : "Saved password deleted"); refresh(); } catch (e) { toast(e.message); }
  });
  $("btn-cancel").addEventListener("click", async () => {
    if (!(await ask({ title: "Cancel the start?", body: "The bot stops connecting and its cloud terminal is shut down.", ok: "Cancel start" }))) return;
    try { await call("POST", "/api/stop", { close_positions: false }); toast("Stopping…"); setTimeout(refresh, 800); } catch (e) { toast(e.message); }
  });
  document.addEventListener("visibilitychange", () => { if (!document.hidden && csrf) refresh(); });

  try {
    const s = await call("GET", "/api/session");
    if (s.authenticated) { csrf = s.csrf; showApp(); } else showLogin();
  } catch (_) { showLogin(); }
});
