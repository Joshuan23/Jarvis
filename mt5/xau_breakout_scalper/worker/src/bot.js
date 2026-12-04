// The Durable Object: one instance ("xaubot") holds the bot's state in its SQLite storage
// (available on Cloudflare's free plan) and runs every tick, timer and panel request.
import { DurableObject } from "cloudflare:workers";
import { BotCore } from "./core.js";

export class Bot extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.core = new BotCore(ctx.storage, env);
  }

  fetch(request) { return this.core.fetch(request); }

  /** Called by the Worker's minute timer (RPC). */
  async tick() { await this.core.tick(); }

  /** Durable Object alarm: a trade's time exit. */
  async alarm() { await this.core.alarm(); }
}
