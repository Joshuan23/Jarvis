// XauBot on Cloudflare Workers: serves the phone panel and runs the bot every minute.
//   /api/*, /healthz  -> the Bot Durable Object (state, login, trading)
//   everything else   -> the panel's static files in ./public
//   cron "* * * * *"  -> Bot.tick()
import { Bot } from "./bot.js";

export { Bot };

const SECURITY_HEADERS = {
  "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; " +
    "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "DENY",
  "Referrer-Policy": "no-referrer",
  "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
  "X-Robots-Tag": "noindex, nofollow",
};

function secure(response, url, extra = {}) {
  const r = new Response(response.body, response);
  for (const [k, v] of Object.entries({ ...SECURITY_HEADERS, ...extra })) r.headers.set(k, v);
  if (url.protocol === "https:") r.headers.set("Strict-Transport-Security", "max-age=31536000");
  return r;
}

const bot = (env) => env.BOT.get(env.BOT.idFromName("xaubot"));

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname.startsWith("/api/") || url.pathname === "/healthz") {
      return secure(await bot(env).fetch(request), url, { "Cache-Control": "no-store" });
    }
    if (request.method !== "GET" && request.method !== "HEAD") {
      return secure(new Response(JSON.stringify({ error: "Not allowed" }), { status: 405 }), url);
    }
    const page = url.pathname === "/" || url.pathname === "/index.html" || url.pathname === "/sw.js";
    return secure(await env.ASSETS.fetch(request), url, page ? { "Cache-Control": "no-cache" } : {});
  },

  async scheduled(controller, env) {
    await bot(env).tick();
  },
};
