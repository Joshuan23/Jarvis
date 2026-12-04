// Minimal service worker so the panel can be installed as an app.
// It never caches anything: account data must always come fresh from the bot.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", () => {});
