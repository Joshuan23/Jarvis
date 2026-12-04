// Panel login sessions and encryption of the stored OANDA token. WebCrypto only, so the same
// code runs in Cloudflare Workers and in Node (tests).

const enc = new TextEncoder();
const dec = new TextDecoder();

export const SESSION_HOURS = 12;
export const MAX_FAILS = 5;
export const LOCK_MS = 15 * 60_000;

export function b64url(bytes) {
  let s = "";
  for (const b of new Uint8Array(bytes)) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function unb64url(str) {
  const s = atob(str.replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(s, (c) => c.charCodeAt(0));
}

export const randomBytes = (n) => crypto.getRandomValues(new Uint8Array(n));

function equalBytes(a, b) {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a[i] ^ b[i];
  return diff === 0;
}

const sha256 = async (text) => new Uint8Array(await crypto.subtle.digest("SHA-256", enc.encode(text)));

/** Constant-time password check (compares SHA-256 digests). */
export async function passwordMatches(given, actual) {
  return equalBytes(await sha256(`xaubot:${given}`), await sha256(`xaubot:${actual}`));
}

/** Short tag of the panel password: changing PANEL_PASSWORD logs out every session. */
export async function passwordTag(password) {
  return b64url((await sha256(`xaubot-session:${password}`)).slice(0, 12));
}

async function hmac(keyBytes, text) {
  const key = await crypto.subtle.importKey("raw", keyBytes, { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return new Uint8Array(await crypto.subtle.sign("HMAC", key, enc.encode(text)));
}

/** Signed, stateless session cookie value: base64url(JSON) + "." + base64url(HMAC). */
export async function makeSession(keyBytes, pwTag, nowMs) {
  const payload = b64url(enc.encode(JSON.stringify({ exp: nowMs + SESSION_HOURS * 3_600_000, pw: pwTag,
    csrf: b64url(randomBytes(18)) })));
  return `${payload}.${b64url(await hmac(keyBytes, payload))}`;
}

/** Returns the session ({exp, pw, csrf}) or null if missing, forged, expired or from an old password. */
export async function readSession(keyBytes, value, pwTag, nowMs) {
  if (!value || typeof value !== "string" || value.length > 600) return null;
  const [payload, sig] = value.split(".");
  if (!payload || !sig) return null;
  try {
    if (!equalBytes(unb64url(sig), await hmac(keyBytes, payload))) return null;
    const s = JSON.parse(dec.decode(unb64url(payload)));
    if (!(s.exp > nowMs) || s.pw !== pwTag || typeof s.csrf !== "string") return null;
    return s;
  } catch {
    return null;
  }
}

export function cookieValue(request, name) {
  const header = request.headers.get("Cookie") || "";
  for (const part of header.split(";")) {
    const i = part.indexOf("=");
    if (i > 0 && part.slice(0, i).trim() === name) return part.slice(i + 1).trim();
  }
  return null;
}

/** CSRF header check without timing leaks. */
export function csrfMatches(given, expected) {
  if (!given || !expected) return false;
  return equalBytes(enc.encode(given), enc.encode(expected));
}

// ------------------------------------------------------------------ token at rest
// The OANDA token is stored AES-256-GCM encrypted with a key derived (HKDF-SHA-256) from
// PANEL_PASSWORD, which lives in Cloudflare's secret store, not in the bot's storage.
// Changing PANEL_PASSWORD therefore makes the stored token unreadable: enter it again.
async function tokenKey(password, salt) {
  const base = await crypto.subtle.importKey("raw", enc.encode(password), "HKDF", false, ["deriveKey"]);
  return crypto.subtle.deriveKey({ name: "HKDF", hash: "SHA-256", salt, info: enc.encode("xaubot/oanda-token/v1") },
    base, { name: "AES-GCM", length: 256 }, false, ["encrypt", "decrypt"]);
}

export async function encryptSecret(password, plaintext) {
  const salt = randomBytes(16), iv = randomBytes(12);
  const ct = await crypto.subtle.encrypt({ name: "AES-GCM", iv }, await tokenKey(password, salt), enc.encode(plaintext));
  return { v: 1, salt: b64url(salt), iv: b64url(iv), ct: b64url(ct) };
}

/** Returns the plaintext, or null if the password is different or the blob was altered. */
export async function decryptSecret(password, blob) {
  try {
    const pt = await crypto.subtle.decrypt({ name: "AES-GCM", iv: unb64url(blob.iv) },
      await tokenKey(password, unb64url(blob.salt)), unb64url(blob.ct));
    return dec.decode(pt);
  } catch {
    return null;
  }
}
