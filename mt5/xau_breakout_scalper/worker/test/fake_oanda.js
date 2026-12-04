// An in-memory stand-in for OANDA's v20 REST API: just the endpoints the bot uses, with the
// response shapes of OANDA's v20 OpenAPI spec (3.0.25). Usable as a fetch() replacement in unit
// tests, or as a local HTTP server for end-to-end runs against `wrangler dev` (OANDA_TEST_URL).
import http from "node:http";

const MIN = 60_000;
const unix = (ms) => `${(ms / 1000).toFixed(0)}.000000000`;
const fix = (v, d) => Number(v).toFixed(d);

export const ACCOUNT = "101-004-1234567-001";
export const TOKEN = "0123456789abcdef0123456789abcdef-fedcba9876543210fedcba9876543210";

// Instrument specs as OANDA's v20 Instrument definition gives them (values typical of a practice account).
export const SPECS = {
  XAU_USD: { name: "XAU_USD", type: "METAL", displayName: "Gold", pipLocation: -2, displayPrecision: 3,
    tradeUnitsPrecision: 0, minimumTradeSize: "1", maximumOrderUnits: "500000", marginRate: "0.05" },
  EUR_USD: { name: "EUR_USD", type: "CURRENCY", displayName: "EUR/USD", pipLocation: -4, displayPrecision: 5,
    tradeUnitsPrecision: 0, minimumTradeSize: "1", maximumOrderUnits: "100000000", marginRate: "0.02" },
  USD_JPY: { name: "USD_JPY", type: "CURRENCY", displayName: "USD/JPY", pipLocation: -2, displayPrecision: 3,
    tradeUnitsPrecision: 0, minimumTradeSize: "1", maximumOrderUnits: "100000000", marginRate: "0.02" },
};

export class FakeOanda {
  constructor({ now = () => Date.now(), accounts = [ACCOUNT], token = TOKEN, liveToken = null, currency = "USD",
    balance = 100_000, symbol = "XAU_USD", instruments = [symbol], bid = 2650.0, ask = 2650.25,
    conversions = { USD: 1 } } = {}) {
    this.now = now;
    this.accounts = accounts;
    this.tokens = { practice: token, live: liveToken };
    this.currency = currency;
    this.balance = balance;
    this.instruments = instruments;
    this.bid = bid;
    this.ask = ask;
    this.tradeable = true;
    this.m1 = [];             // [{t, open, high, low, close}] bid candles, any order
    this.m5 = [];
    this.m15 = [];
    this.h1 = [];
    this.candleSource = null; // optional (granularity, nowMs) => candles, for live end-to-end runs
    this.trades = new Map();
    this.nextId = 100;
    this.requests = [];
    this.orders = [];
    this.fillSlip = 0;        // add to the fill price (tests the re-anchor)
    this.cancelReason = null; // cancel the next market order with this reason
    this.failStatus = null;   // {match: RegExp, status} -> answer with this HTTP status
    this.spec = SPECS[symbol];   // the instrument candles, prices and fills use
    this.conversions = conversions; // currency -> account currency (homeConversions), e.g. {JPY: 0.0067}
  }

  // ---------------------------------------------------------------- test helpers
  quoteToHome() { return this.conversions[this.spec.name.split("_")[1]] ?? 1; }

  unrealized(t) {
    const close = t.units > 0 ? this.bid : this.ask;
    return (close - t.price) * t.units * this.quoteToHome();
  }

  nav() {
    let u = 0;
    for (const t of this.trades.values()) if (t.state === "OPEN") u += this.unrealized(t);
    return this.balance + u;
  }

  open() { return [...this.trades.values()].filter((t) => t.state === "OPEN"); }

  closeTrade(t, price, reason) {
    const pl = (price - t.price) * t.units * this.quoteToHome();
    this.balance += pl;
    Object.assign(t, { state: "CLOSED", realizedPL: pl, averageClosePrice: price, closeTime: this.now(), closeReason: reason });
  }

  /** Close a trade at its stop (as OANDA's server-side stop-loss order would). */
  hitStop(id) { const t = this.trades.get(String(id)); this.closeTrade(t, t.sl, "STOP_LOSS_ORDER"); }
  hitTarget(id) { const t = this.trades.get(String(id)); this.closeTrade(t, t.tp, "TAKE_PROFIT_ORDER"); }

  // ---------------------------------------------------------------- views
  tradeJson(t) {
    const d = this.spec.displayPrecision;
    const out = { id: t.id, instrument: t.instrument, price: fix(t.price, d), openTime: unix(t.openTime), state: t.state,
      initialUnits: String(t.units), currentUnits: t.state === "OPEN" ? String(t.units) : "0",
      realizedPL: fix(t.realizedPL || 0, 4), financing: "0.0000", clientExtensions: t.clientExtensions };
    if (t.state === "OPEN") {
      out.unrealizedPL = fix(this.unrealized(t), 4);
      out.stopLossOrder = { id: `${t.id}1`, type: "STOP_LOSS", price: fix(t.sl, d), state: "PENDING" };
      out.takeProfitOrder = { id: `${t.id}2`, type: "TAKE_PROFIT", price: fix(t.tp, d), state: "PENDING" };
    } else {
      out.averageClosePrice = fix(t.averageClosePrice, d);
      out.closeTime = unix(t.closeTime);
    }
    return out;
  }

  candles(gran, count) {
    const dur = { M1: 1, M5: 5, M15: 15, H1: 60 }[gran] * MIN;
    const now = this.now();
    const src = this.candleSource ? this.candleSource(gran, now) : { M1: this.m1, M5: this.m5, M15: this.m15, H1: this.h1 }[gran];
    const list = src.filter((c) => c.t <= now).sort((a, b) => a.t - b.t).slice(-count);
    const d = this.spec.displayPrecision;
    return list.map((c) => ({ time: unix(c.t), volume: 10, complete: c.t + dur <= now,
      bid: { o: fix(c.open, d), h: fix(c.high, d), l: fix(c.low, d), c: fix(c.close, d) } }));
  }

  // ---------------------------------------------------------------- the API
  handle(method, urlStr, headers, bodyText) {
    const url = new URL(urlStr);
    const host = url.hostname.includes("fxtrade") ? "live" : "practice";
    this.requests.push({ method, path: url.pathname + url.search, host: url.hostname });
    const auth = headers.authorization || headers.Authorization || "";
    const want = this.tokens[host];
    if (!want || auth !== `Bearer ${want}`) return [401, { errorMessage: "Insufficient authorization to perform request." }];
    if (this.failStatus && this.failStatus.match.test(url.pathname)) return [this.failStatus.status, { errorMessage: "Injected failure" }];
    const p = url.pathname.split("/").filter(Boolean);       // v3 accounts {id} ...
    const q = url.searchParams;
    if (p[1] === "instruments" && p[3] === "candles") {
      if (!this.instruments.includes(p[2])) return [400, { errorMessage: "Invalid value specified for 'instrument'" }];
      return [200, { instrument: p[2], granularity: q.get("granularity"), candles: this.candles(q.get("granularity"), +q.get("count")) }];
    }
    if (p[1] !== "accounts") return [404, { errorMessage: "Not found" }];
    if (p.length === 2) return [200, { accounts: this.accounts.map((id) => ({ id, tags: [] })) }];
    const acct = p[2];
    if (!this.accounts.includes(acct)) return [404, { errorCode: "NO_SUCH_ACCOUNT", errorMessage: "The Account specified does not exist" }];
    const rest = p.slice(3).join("/");
    const d = this.spec.displayPrecision;
    if (method === "GET" && rest === "summary") {
      const nav = this.nav();
      const used = this.open().reduce((a, t) => a + Math.abs(t.units) * t.price * +this.spec.marginRate * this.quoteToHome(), 0);
      return [200, { account: { id: acct, currency: this.currency, balance: fix(this.balance, 4), NAV: fix(nav, 4),
        unrealizedPL: fix(nav - this.balance, 4), marginUsed: fix(used, 4), marginAvailable: fix(nav - used, 4),
        openTradeCount: this.open().length } }];
    }
    if (method === "GET" && rest === "instruments") {
      const names = (q.get("instruments") || "").split(",");
      // what a real US demo account answered for XAU_USD (2026-12); untradeableAsEmpty gives an empty list instead
      if (!this.untradeableAsEmpty && names.some((n) => !this.instruments.includes(n))) {
        return [400, { errorMessage: "The Instrument ID(s) specified are not tradeable" }];
      }
      return [200, { instruments: names.filter((n) => this.instruments.includes(n)).map((n) => SPECS[n] || { ...this.spec, name: n }) }];
    }
    if (method === "GET" && rest === "pricing") {
      const name = q.get("instruments");
      return [200, { time: unix(this.now()), prices: [{ type: "PRICE", instrument: name, time: unix(this.now()),
        tradeable: this.tradeable, bids: [{ price: fix(this.bid, d), liquidity: 1000000 }],
        asks: [{ price: fix(this.ask, d), liquidity: 1000000 }], closeoutBid: fix(this.bid, d), closeoutAsk: fix(this.ask, d) }],
      homeConversions: q.get("includeHomeConversions") === "true"
        ? Object.entries(this.conversions).map(([currency, f]) => ({ currency, accountGain: String(f), accountLoss: String(f),
          positionValue: String(f) })) : undefined }];
    }
    if (method === "GET" && rest === "openTrades") return [200, { trades: this.open().map((t) => this.tradeJson(t)) }];
    if (method === "GET" && p[3] === "trades" && p.length === 5) {
      const t = this.trades.get(p[4]);
      return t ? [200, { trade: this.tradeJson(t) }] : [404, { errorCode: "NO_SUCH_TRADE", errorMessage: "The Trade specified does not exist" }];
    }
    const body = bodyText ? JSON.parse(bodyText) : {};
    if (method === "POST" && rest === "orders") return this.order(body.order);
    if (method === "PUT" && p[3] === "trades" && p[5] === "close") {
      const t = this.trades.get(p[4]);
      if (!t || t.state !== "OPEN") return [404, { errorCode: "NO_SUCH_TRADE", errorMessage: "The Trade specified does not exist" }];
      if (!this.tradeable) return [200, { orderCancelTransaction: { reason: "MARKET_HALTED" } }];
      this.closeTrade(t, t.units > 0 ? this.bid : this.ask, "MARKET_ORDER_TRADE_CLOSE");
      return [200, { orderFillTransaction: { type: "ORDER_FILL", tradesClosed: [{ tradeID: t.id, units: String(-t.units) }] } }];
    }
    if (method === "PUT" && p[3] === "trades" && p[5] === "orders") {
      const t = this.trades.get(p[4]);
      if (!t || t.state !== "OPEN") return [404, { errorMessage: "The Trade specified does not exist" }];
      if (body.stopLoss) t.sl = +body.stopLoss.price;
      if (body.takeProfit) t.tp = +body.takeProfit.price;
      return [200, {}];
    }
    return [404, { errorMessage: `No route ${method} ${url.pathname}` }];
  }

  order(o) {
    this.orders.push(o);
    if (!o || o.type !== "MARKET" || !this.instruments.includes(o.instrument)) return [400, { errorCode: "INVALID_ORDER", errorMessage: "bad order" }];
    const units = +o.units;
    if (!Number.isInteger(units) || Math.abs(units) < 1) return [400, { errorCode: "UNITS_INVALID", errorMessage: "bad units" }];
    if (this.cancelReason) {
      const reason = this.cancelReason;
      this.cancelReason = null;
      return [201, { orderCreateTransaction: { id: "1" }, orderCancelTransaction: { reason } }];
    }
    const price = (units > 0 ? this.ask : this.bid) + this.fillSlip;
    if (o.priceBound && (units > 0 ? price > +o.priceBound : price < +o.priceBound)) {
      return [201, { orderCreateTransaction: { id: "1" }, orderCancelTransaction: { reason: "BOUNDS_VIOLATION" } }];
    }
    const id = String(this.nextId++);
    this.trades.set(id, { id, instrument: o.instrument, units, price, openTime: this.now(), state: "OPEN",
      sl: +o.stopLossOnFill.price, tp: +o.takeProfitOnFill.price, clientExtensions: o.tradeClientExtensions });
    return [201, { orderCreateTransaction: { id: "1" }, orderFillTransaction: { id: "2", type: "ORDER_FILL",
      tradeOpened: { tradeID: id, units: String(units), price: fix(price, this.spec.displayPrecision) } } }];
  }

  /** fetch() replacement. */
  fetch = async (url, init = {}) => {
    const headers = Object.fromEntries(Object.entries(init.headers || {}).map(([k, v]) => [k.toLowerCase(), v]));
    const [status, body] = this.handle(init.method || "GET", String(url), headers, init.body);
    return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  };

  /** Serve on 127.0.0.1:port as plain HTTP (the URL host decides practice vs live: see handle()). */
  listen(port = 0) {
    const server = http.createServer((req, res) => {
      let data = "";
      req.on("data", (c) => { data += c; });
      req.on("end", () => {
        const [status, body] = this.handle(req.method, `http://practice.local${req.url}`, req.headers, data);
        res.writeHead(status, { "Content-Type": "application/json" });
        res.end(JSON.stringify(body));
      });
    });
    return new Promise((resolve) => server.listen(port, "127.0.0.1", () => resolve(server)));
  }
}
