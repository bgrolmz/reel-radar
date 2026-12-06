// Reel Radar webhook mailbox (Cloudflare Worker, free tier).
//
// Meta -> POST /webhook  : signature checked with APP_SECRET, raw event stored in KV for 30 days.
// Meta -> GET  /webhook  : one-time subscription check (hub.verify_token must equal VERIFY_TOKEN).
// PC   -> GET  /events   : list stored events   (Authorization: Bearer PULL_TOKEN)
// PC   -> POST /ack      : delete processed keys (same auth), body: {"keys": [...]}
//
// The Worker only stores; all analysis stays on the PC. Secrets are set with `wrangler secret put`.

const TTL = 60 * 60 * 24 * 30;

async function hmacHex(secret, body) {
  const key = await crypto.subtle.importKey(
    "raw", new TextEncoder().encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = await crypto.subtle.sign("HMAC", key, body);
  return [...new Uint8Array(sig)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function safeEqual(a, b) {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

function authorized(request, env) {
  const h = request.headers.get("Authorization") || "";
  return env.PULL_TOKEN && safeEqual(h, `Bearer ${env.PULL_TOKEN}`);
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (url.pathname === "/webhook" && request.method === "GET") {
      const ok = url.searchParams.get("hub.mode") === "subscribe" &&
        env.VERIFY_TOKEN && url.searchParams.get("hub.verify_token") === env.VERIFY_TOKEN;
      return ok ? new Response(url.searchParams.get("hub.challenge") || "") : new Response("forbidden", { status: 403 });
    }

    if (url.pathname === "/webhook" && request.method === "POST") {
      const body = await request.arrayBuffer();
      const given = (request.headers.get("X-Hub-Signature-256") || "").replace("sha256=", "");
      const expected = await hmacHex(env.APP_SECRET, body);
      if (!given || !safeEqual(given, expected)) return new Response("bad signature", { status: 401 });
      const key = `evt:${Date.now()}:${crypto.randomUUID().slice(0, 8)}`;
      await env.EVENTS.put(key, new TextDecoder().decode(body), { expirationTtl: TTL });
      return new Response("ok");
    }

    if (url.pathname === "/events" && request.method === "GET") {
      if (!authorized(request, env)) return new Response("unauthorized", { status: 401 });
      const list = await env.EVENTS.list({ prefix: "evt:", limit: 200 });
      const events = [];
      for (const k of list.keys) {
        const v = await env.EVENTS.get(k.name);
        if (v) events.push({ key: k.name, body: v });
      }
      return Response.json({ events, more: !list.list_complete });
    }

    if (url.pathname === "/ack" && request.method === "POST") {
      if (!authorized(request, env)) return new Response("unauthorized", { status: 401 });
      const { keys = [] } = await request.json();
      for (const k of keys.filter((k) => typeof k === "string" && k.startsWith("evt:")).slice(0, 200)) {
        await env.EVENTS.delete(k);
      }
      return Response.json({ deleted: keys.length });
    }

    return new Response("not found", { status: 404 });
  },
};
