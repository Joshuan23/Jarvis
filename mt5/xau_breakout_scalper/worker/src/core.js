// The bot's Durable Object logic, kept free of Cloudflare-only imports so Node can test it.
// bot.js wraps it in the real Durable Object class.
//
// Storage keys: "state" (engine state), "token" (encrypted OANDA token), "session_key",
// "login_fails". Everything trading-related runs under one lock, so the minute timer, the
// exit timer and panel commands never act on the account at the same time.

import { Engine, InputError, newState, push, validateSettings, migrateSettings, zeroCounters, DEFAULTS, LIVE_PHRASE, COMMANDS, STRATEGIES,
  VERSION } from "./engine.js";
import { Oanda, PRACTICE_URL, LIVE_URL } from "./oanda.js";
import * as A from "./auth.js";
import * as S from "./strategy.js";

const COOKIE = "xaubot";
const MAX_BODY = 64 * 1024;
const STALE_MS = 150_000;              // no minute tick for this long => "Not responding"
const LIVE_REFRESH_MS = 5_000;         // panel open: refresh account and price at most this often

const json = (data, status = 200, headers = {}) =>
  new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json", ...headers } });

const errText = (e) => (e && e.message) || String(e);

export class BotCore {
  constructor(storage, env, { fetchImpl, now = () => Date.now(), sleep, retryMs } = {}) {
    this.storage = storage;
    this.env = env || {};
    this.fetchImpl = fetchImpl;
    this.now = now;
    this.sleep = sleep;
    this.retryMs = retryMs;
    this.mem = {};
    this.st = null;
    this.chain = Promise.resolve();
    this.tokenCache = null;
  }

  // ------------------------------------------------------------------ storage
  async load() {
    if (this.st) return;
    const st = (await this.storage.get("state")) || newState();
    this.st = { ...newState(), ...st };
    try { this.st.settings = migrateSettings(this.st.settings); } catch { this.st.settings = null; this.st.running = false; }
    this.saved = JSON.stringify(this.st);
    this.tokenBlob = (await this.storage.get("token")) || null;
    this.fails = (await this.storage.get("login_fails")) || [];
    let key = await this.storage.get("session_key");
    if (!key) {
      key = A.b64url(A.randomBytes(32));
      await this.storage.put("session_key", key);
    }
    this.sessionKey = A.unb64url(key);
  }

  async save() {
    const j = JSON.stringify(this.st);
    if (j === this.saved) return;
    await this.storage.put("state", this.st);
    this.saved = j;
  }

  /** Run fn after every earlier locked call has finished. */
  locked(fn) {
    const p = this.chain.then(() => fn());
    this.chain = p.catch(() => {});
    return p;
  }

  password() { return String(this.env.PANEL_PASSWORD || ""); }
  setupNeeded() { return this.password().length < 12; }
  baseUrl(envName) { return this.env.OANDA_TEST_URL || (envName === "live" ? LIVE_URL : PRACTICE_URL); }

  event(text) { push(this.st.events, `${S.fmtServer(S.toServer(this.now()))}  ${text}`); }

  async token() {
    if (this.tokenCache) return this.tokenCache;
    if (!this.tokenBlob) return null;
    this.tokenCache = await A.decryptSecret(this.password(), this.tokenBlob);
    return this.tokenCache;
  }

  client(token) {
    return new Oanda({ token, base: this.baseUrl(this.st.env), accountId: this.st.accountId, fetchImpl: this.fetchImpl });
  }

  engine(api) {
    const opts = { now: this.now, onTradeOpened: (ms) => this.storage.setAlarm(ms) };
    if (this.sleep) opts.sleep = this.sleep;
    if (this.retryMs !== undefined) opts.retryMs = this.retryMs;
    return new Engine(this.st, api, this.mem, opts);
  }

  /** The running bot's engine, or null after stopping it because the token is unusable. */
  async runningEngine() {
    const token = await this.token();
    if (!token) {
      this.st.running = false;
      this.st.lastError = "The saved OANDA token can't be read (was the panel password changed?). " +
        "The bot stopped. Open Connect, enter your OANDA token and start again.";
      this.event("Stopped: saved token unreadable");
      return null;
    }
    return this.engine(this.client(token));
  }

  async onTickError(eng, e) {
    const msg = errText(e);
    this.st.lastTickOk = false;
    if (msg !== this.st.lastError) eng.apiNote(`Error: ${msg}`);
    this.st.lastError = msg;
    if (e.status === 401 || e.status === 403) {        // revoked or wrong token: retrying is pointless
      this.st.running = false;
      this.st.lastError = "OANDA refused the API token (revoked or expired?). The bot stopped; open trades keep " +
        "their stop and target at OANDA. Make a new token and start again.";
      this.event("Stopped: OANDA refused the token");
    }
  }

  // ------------------------------------------------------------------ timers
  /** Cloudflare's minute timer (cron trigger). */
  async tick() {
    await this.load();
    return this.locked(async () => {
      if (!this.st.running) return;
      const eng = await this.runningEngine();
      if (eng) {
        try {
          await eng.tick();
          this.st.lastTickOk = true;
          this.st.lastError = "";
        } catch (e) {
          await this.onTickError(eng, e);
        }
        this.st.lastTickMs = this.now();
      }
      await this.save();
    });
  }

  /** One-off timer set when a trade opens: its 10-minute time exit, on time. */
  async alarm() {
    await this.load();
    return this.locked(async () => {
      if (!this.st.running || !this.st.settings) return;
      const eng = await this.runningEngine();
      if (eng) {
        try {
          await eng.refresh();
          eng.adopt();
          await eng.manageTrades(1000);
          const next = eng.nextTimeExitMs();
          if (next) await this.storage.setAlarm(Math.max(next, this.now() + 1000));
        } catch (e) {
          eng.apiNote(`Exit timer: ${errText(e)} (the minute timer retries)`);
        }
      }
      await this.save();
    });
  }

  // ------------------------------------------------------------------ HTTP
  async fetch(request) {
    await this.load();
    const url = new URL(request.url);
    const path = url.pathname, method = request.method;
    try {
      if (path === "/healthz") return json({ ok: true });
      if (path === "/api/session" && method === "GET") return json(await this.sessionInfo(request));
      if (path === "/api/login" && method === "POST") return await this.login(request);
      const sess = await this.session(request);
      if (!sess) return json({ error: "Please log in" }, 401);
      if (method !== "GET" && !A.csrfMatches(request.headers.get("X-CSRF-Token"), sess.csrf)) {
        return json({ error: "Session expired, reload the page" }, 403);
      }
      const body = method === "POST" ? await this.body(request) : {};
      if (path === "/api/logout" && method === "POST") {
        return json({ ok: true }, 200, { "Set-Cookie": `${COOKIE}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Strict` });
      }
      if (path === "/api/state" && method === "GET") return json(await this.view());
      if (path === "/api/connect" && method === "POST") { await this.connect(body); return json({ ok: true }); }
      if (path === "/api/stop" && method === "POST") { await this.stop(body.close_positions !== false); return json({ ok: true }); }
      if (path === "/api/command" && method === "POST") return json({ ok: true, ...(await this.command(body)) });
      if (path === "/api/forget" && method === "POST") { await this.forget(); return json({ ok: true }); }
      return json({ error: "Not found" }, 404);
    } catch (e) {
      if (e instanceof InputError) return json({ error: e.message }, 400);
      console.error("request failed", e);
      return json({ error: "Server error" }, 500);
    }
  }

  async body(request) {
    const text = await request.text();
    if (text.length > MAX_BODY) throw new InputError("Request too large");
    try {
      const b = text ? JSON.parse(text) : {};
      return b && typeof b === "object" && !Array.isArray(b) ? b : {};
    } catch {
      throw new InputError("Bad request");
    }
  }

  async session(request) {
    if (this.setupNeeded()) return null;
    return A.readSession(this.sessionKey, A.cookieValue(request, COOKIE), await A.passwordTag(this.password()), this.now());
  }

  lockedFor() {
    const now = this.now();
    this.fails = this.fails.filter((t) => now - t < A.LOCK_MS);
    return this.fails.length >= A.MAX_FAILS ? Math.ceil((A.LOCK_MS - (now - this.fails[0])) / 1000) : 0;
  }

  async sessionInfo(request) {
    const sess = await this.session(request);
    return { authenticated: !!sess, csrf: sess ? sess.csrf : null, locked_for: this.lockedFor(),
      setup_needed: this.setupNeeded(), simulate: false, backend: "oanda" };
  }

  async login(request) {
    if (this.setupNeeded()) {
      return json({ error: "PANEL_PASSWORD is not set (or shorter than 12 characters) in Cloudflare. See step 3 of the setup guide." }, 503);
    }
    if (!(request.headers.get("Content-Type") || "").includes("application/json")) return json({ error: "Bad request" }, 400);
    const wait = this.lockedFor();
    if (wait) return json({ error: `Too many wrong passwords. Try again in ${Math.floor(wait / 60) + 1} min.` }, 429);
    const b = await this.body(request);
    if (!(await A.passwordMatches(String(b.password || ""), this.password()))) {
      this.fails.push(this.now());
      await this.storage.put("login_fails", this.fails);
      if (this.sleep) await this.sleep(1000); else await new Promise((r) => setTimeout(r, 1000));
      const left = A.MAX_FAILS - this.fails.length;
      return json({ error: `Wrong password${left > 0 && left <= 3 ? ` (${left} tries left)` : ""}` }, 401);
    }
    if (this.fails.length) { this.fails = []; await this.storage.put("login_fails", []); }
    const cookie = await A.makeSession(this.sessionKey, await A.passwordTag(this.password()), this.now());
    const sess = await A.readSession(this.sessionKey, cookie, await A.passwordTag(this.password()), this.now());
    return json({ ok: true, csrf: sess.csrf }, 200, {
      "Set-Cookie": `${COOKIE}=${cookie}; Path=/; Max-Age=${A.SESSION_HOURS * 3600}; HttpOnly; Secure; SameSite=Strict`,
    });
  }

  // ------------------------------------------------------------------ bot control
  async connect(b) {
    const settings = validateSettings(b.settings || {});
    const live = b.mode === "live";
    if (live && String(b.live_phrase || "").trim() !== LIVE_PHRASE) {
      throw new InputError(`To trade a real-money account, type exactly: ${LIVE_PHRASE}`);
    }
    const envName = live ? "live" : "practice";
    let token = String(b.token || "").trim();
    const newToken = !!token;
    if (newToken) {
      if (!/^[A-Za-z0-9-]{20,200}$/.test(token)) {
        throw new InputError("That doesn't look like an OANDA API token. Copy the whole token again from OANDA.");
      }
    } else {
      if (!this.tokenBlob || this.st.tokenEnv !== envName) {
        throw new InputError(`Enter your OANDA API token (one made for your ${live ? "live" : "demo"} account)`);
      }
      token = await this.token();
      if (!token) throw new InputError("The saved token can't be read (was the panel password changed?). Enter it again.");
    }
    let accountId = String(b.account_id || "").trim();
    if (accountId && !/^[0-9A-Za-z-]{5,40}$/.test(accountId)) {
      throw new InputError("The account ID looks wrong. It looks like 101-004-1234567-001.");
    }

    const api = new Oanda({ token, base: this.baseUrl(envName), fetchImpl: this.fetchImpl });
    let ids;
    try {
      ids = (await api.accounts()).map((a) => a.id);
    } catch (e) {
      if (e.status === 401 || e.status === 403) {
        throw new InputError(live
          ? "OANDA refused this token for a real-money account. A token made in the demo (practice) area only works with Demo."
          : "OANDA refused the token. Make it while logged in to your DEMO (practice) account, and copy all of it.");
      }
      throw new InputError(`Could not reach OANDA: ${errText(e)}`);
    }
    if (!ids.length) throw new InputError("This token has no trading accounts.");
    if (!accountId) {
      if (ids.length > 1) throw new InputError(`Your token has ${ids.length} accounts: ${ids.join(", ")}. Copy one into Account ID.`);
      accountId = ids[0];
    }
    if (!ids.includes(accountId)) throw new InputError(`Account ${accountId} isn't on this token. Its accounts: ${ids.join(", ")}`);
    api.accountId = accountId;
    let spec, summary;
    try {
      [spec, summary] = await Promise.all([api.instrument(settings.symbol), api.summary()]);
    } catch (e) {
      // OANDA answers "The Instrument ID(s) specified are not tradeable" when the account's division doesn't
      // offer the instrument (seen on a US demo account for XAU_USD); other errors pass through.
      if (!/not tradeable|Invalid value specified for 'instruments'/i.test(errText(e))) throw new InputError(`OANDA: ${errText(e)}`);
      spec = null;
    }
    if (!spec) {
      throw new InputError(/^XA[UG]_/.test(settings.symbol)
        ? `Account ${accountId} can't trade ${settings.symbol}. OANDA doesn't offer gold and silver in some countries ` +
          "(for example to US residents). Use a currency pair such as EUR_USD instead (see the setup guide)."
        : `Account ${accountId} can't trade ${settings.symbol}. Check the instrument name: OANDA writes them like EUR_USD.`);
    }

    await this.locked(async () => {
      const st = this.st;
      if (newToken) {
        this.tokenBlob = await A.encryptSecret(this.password(), token);
        await this.storage.put("token", this.tokenBlob);
        this.tokenCache = token;
      }
      st.tokenEnv = envName;
      if (st.accountId !== accountId || st.env !== envName) {     // another account: fresh risk limits and history
        Object.assign(st, { risk: {}, trades: {}, closed: [], counters: zeroCounters() });
        this.mem = {};
      }
      const wasRunning = st.running;
      Object.assign(st, { settings, live, env: envName, accountId, running: true, lastError: "" });
      this.mem.spec = spec;
      this.mem.m5 = null;
      const eng = this.engine(this.client(token));
      if (!wasRunning) {
        st.lastSignalBar = S.floorMinutes(this.now(), 1);   // don't act on a candle that closed before the start
        st.startedMs = this.now();
        st.lastTickMs = 0;
        eng.note(`Started ${VERSION}, ${STRATEGIES[settings.strategy]}, risk ${settings.risk_percent.toFixed(2)}%/trade, ${settings.symbol}`);
      } else eng.note("Settings updated");
      eng.note(`Connected to ${live ? "REAL-MONEY" : "demo"} account ${accountId} (${summary.currency}) at OANDA`);
      if (live) eng.note("LIVE TRADING ENABLED: real money at risk.");
      this.event(wasRunning ? "Settings applied" : `Bot started (${live ? "LIVE" : "demo"})`);
      try {
        await eng.tick();
        st.lastTickOk = true;
      } catch (e) {
        await this.onTickError(eng, e);
      }
      st.lastTickMs = this.now();
      await this.save();
    });
  }

  async stop(closePositions) {
    await this.locked(async () => {
      const st = this.st;
      if (closePositions && st.running) {
        const eng = await this.runningEngine();
        if (eng) {
          try {
            await eng.refresh();
            await eng.closeAll("bot stopped", "Stopped");
          } catch (e) { eng.note(`Close on stop failed: ${errText(e)}`); }
        }
      }
      if (st.running) this.event("Bot stopped");
      st.running = false;
      st.lastError = "";
      this.engine(null).note("Bot stopped");
      try { await this.storage.deleteAlarm(); } catch { /* none set */ }
      await this.save();
    });
  }

  async command(b) {
    const cmd = String(b.command || "");
    if (!COMMANDS.has(cmd)) throw new InputError("Unknown command");
    if (cmd === "reset_dd" && String(b.confirm || "").trim().toUpperCase() !== "RESET") throw new InputError("Type RESET to confirm");
    if (!this.st.running) throw new InputError("The bot is not running");
    return this.locked(async () => {
      const eng = await this.runningEngine();
      if (!eng) { await this.save(); throw new InputError(this.st.lastError); }
      let result;
      try {
        result = await eng.command(cmd);
      } catch (e) {
        if (e instanceof InputError) throw e;
        result = `Failed: ${errText(e)}`;
        eng.note(`Panel: ${result}`);
      }
      this.event(`Command ${cmd}: ${result}`);
      await this.save();
      return { result };
    });
  }

  async forget() {
    await this.locked(async () => {
      if (this.st.running) throw new InputError("Stop the bot first");
      this.tokenBlob = null;
      this.tokenCache = null;
      this.st.tokenEnv = "";
      await this.storage.delete("token");
      this.event("Saved token deleted");
      await this.save();
    });
  }

  // ------------------------------------------------------------------ view
  async view() {
    const st = this.st, now = this.now();
    // While the panel is open, keep the numbers fresh between minute ticks (display only).
    if (st.running && st.settings && !this.refreshing && now - (this.mem.updatedMs || 0) > LIVE_REFRESH_MS) {
      const token = await this.token();
      if (token) {
        this.refreshing = true;
        try { await this.engine(this.client(token)).refresh(); } catch { /* the tick reports errors */ }
        finally { this.refreshing = false; }
      }
    }
    const eng = this.engine(null);
    const status = st.settings ? eng.status() : null;
    const age = st.lastTickMs ? Math.round((now - st.lastTickMs) / 1000) : null;
    const r = st.risk || {};
    let phase, label;
    if (!st.running) [phase, label] = st.lastError ? ["error", "Stopped"] : ["stopped", "Stopped"];
    else if (!st.lastTickMs) [phase, label] = ["busy", "Starting..."];
    else if (now - st.lastTickMs > STALE_MS) [phase, label] = ["error", "Not responding"];
    else if (!st.lastTickOk) [phase, label] = ["warning", "Not connected"];
    else if (r.halted_dd) [phase, label] = ["critical", "Halted: drawdown limit"];
    else if (r.daily_paused) [phase, label] = ["warning", "Paused: daily loss limit"];
    else if (r.remote_paused) [phase, label] = ["warning", "Paused"];
    else if (status && !status.market_open) [phase, label] = ["good", "Running · market closed"];
    else [phase, label] = ["good", "Running"];
    return {
      backend: "oanda", simulate: false, test_server: !!this.env.OANDA_TEST_URL, phase, label, busy: "",
      running: st.running, terminal_running: st.running, desired_running: st.running, status, status_age: age,
      settings: st.settings, defaults: DEFAULTS, account: st.accountId ? { id: st.accountId, env: st.env } : null,
      live: st.live, live_phrase: LIVE_PHRASE, token_saved: !!this.tokenBlob, token_env: st.tokenEnv,
      remembered: !!this.tokenBlob, last_error: st.lastError, events: st.events.slice(-15), terminal_log: st.apiLog.slice(-30),
      stale_minutes: st.running && st.lastTickMs ? Math.floor((now - st.lastTickMs) / 60_000) : 0,
    };
  }
}
