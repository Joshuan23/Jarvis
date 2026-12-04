// Minimal OANDA v20 REST client (fetch only), written against OANDA's v20 OpenAPI spec 3.0.25.
// Docs: https://developer.oanda.com/rest-live-v20/introduction/

export const PRACTICE_URL = "https://api-fxpractice.oanda.com";   // demo ("fxTrade Practice") accounts
export const LIVE_URL = "https://api-fxtrade.oanda.com";          // real-money accounts

export class OandaError extends Error {
  constructor(status, code, message) {
    super(message);
    this.status = status;      // HTTP status, 0 for network errors and timeouts
    this.code = code || "";    // OANDA errorCode or transaction reject/cancel reason
  }
}

/** UNIX-seconds string ("1733313840.000000000", see Accept-Datetime-Format) -> epoch ms. */
export const unixMs = (s) => Math.round(parseFloat(s) * 1000);

export class Oanda {
  constructor({ token, base, accountId = "", fetchImpl = (...a) => fetch(...a), timeoutMs = 10_000 }) {
    this.token = token;
    this.base = base.replace(/\/+$/, "");
    this.accountId = accountId;
    this.fetch = fetchImpl;
    this.timeoutMs = timeoutMs;
    this.calls = 0;
  }

  get acct() { return `/v3/accounts/${encodeURIComponent(this.accountId)}`; }

  async req(method, path, body) {
    this.calls++;
    let r;
    try {
      r = await this.fetch(this.base + path, {
        method,
        headers: {
          Authorization: `Bearer ${this.token}`,
          "Content-Type": "application/json",
          "Accept-Datetime-Format": "UNIX",
        },
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: AbortSignal.timeout(this.timeoutMs),
      });
    } catch (e) {
      throw new OandaError(0, "network", `Cannot reach OANDA (${e.name === "TimeoutError" ? "timeout" : e.message})`);
    }
    const text = await r.text();
    let data = {};
    try { data = text ? JSON.parse(text) : {}; } catch { /* not JSON */ }
    if (r.status >= 200 && r.status < 300) return data;
    const reject = data.orderRejectTransaction || data.orderCancelTransaction || {};
    const code = data.errorCode || reject.rejectReason || reject.reason || "";
    let msg = data.errorMessage || code || text.slice(0, 200) || `HTTP ${r.status}`;
    if (r.status === 401) msg = "OANDA refused the API token";
    throw new OandaError(r.status, code, msg);
  }

  accounts() { return this.req("GET", "/v3/accounts").then((d) => d.accounts || []); }
  summary() { return this.req("GET", `${this.acct}/summary`).then((d) => d.account); }

  instrument(name) {
    return this.req("GET", `${this.acct}/instruments?instruments=${encodeURIComponent(name)}`)
      .then((d) => (d.instruments || []).find((i) => i.name === name) || null);
  }

  /** {price: ClientPrice | null, homeConversions: [...]} */
  pricing(name) {
    return this.req("GET", `${this.acct}/pricing?instruments=${encodeURIComponent(name)}&includeHomeConversions=true`)
      .then((d) => ({ price: (d.prices || [])[0] || null, homeConversions: d.homeConversions || [] }));
  }

  /** Bid candles (MT5 charts are bid charts), oldest first, as {t, open, high, low, close, complete}. */
  candles(name, granularity, count) {
    const q = `price=B&granularity=${granularity}&count=${count}`;
    return this.req("GET", `/v3/instruments/${encodeURIComponent(name)}/candles?${q}`).then((d) =>
      (d.candles || []).filter((c) => c.bid).map((c) => ({
        t: unixMs(c.time), open: +c.bid.o, high: +c.bid.h, low: +c.bid.l, close: +c.bid.c, complete: !!c.complete,
      })));
  }

  openTrades() { return this.req("GET", `${this.acct}/openTrades`).then((d) => d.trades || []); }
  trade(id) { return this.req("GET", `${this.acct}/trades/${encodeURIComponent(id)}`).then((d) => d.trade); }

  /** Market order with broker-side stop and target. Returns the fill's tradeOpened {tradeID, units, price}.
   *  Throws OandaError when OANDA cancels or rejects it (code = OANDA's reason). */
  async marketOrder({ instrument, units, sl, tp, priceBound, tag, comment }) {
    const order = {
      type: "MARKET", instrument, units, timeInForce: "FOK", positionFill: "DEFAULT",
      stopLossOnFill: { price: sl, timeInForce: "GTC" },
      takeProfitOnFill: { price: tp, timeInForce: "GTC" },
      tradeClientExtensions: { tag, comment },
    };
    if (priceBound) order.priceBound = priceBound;
    const d = await this.req("POST", `${this.acct}/orders`, { order });
    const opened = d.orderFillTransaction && d.orderFillTransaction.tradeOpened;
    if (opened) return opened;
    const reason = (d.orderCancelTransaction && d.orderCancelTransaction.reason) || "NOT_FILLED";
    throw new OandaError(201, reason, `Order not filled: ${reason}`);
  }

  async closeTrade(id) {
    const d = await this.req("PUT", `${this.acct}/trades/${encodeURIComponent(id)}/close`, { units: "ALL" });
    if (d.orderCancelTransaction && !d.orderFillTransaction) {     // e.g. the market is closed
      const reason = d.orderCancelTransaction.reason || "NOT_FILLED";
      throw new OandaError(200, reason, `Close not filled: ${reason}`);
    }
    return d;
  }

  setStops(id, sl, tp) {
    return this.req("PUT", `${this.acct}/trades/${encodeURIComponent(id)}/orders`, {
      stopLoss: { price: sl, timeInForce: "GTC" }, takeProfit: { price: tp, timeInForce: "GTC" },
    });
  }
}
