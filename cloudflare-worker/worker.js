/**
 * Topstone Free Community Telemetry & Live Meta Worker (Cloudflare Workers + KV)
 * Free tier: 100,000 requests/day — zero credit card required.
 *
 * Endpoints:
 *   POST /telemetry  -> Accepts {"matches": [...]} from src/engine/telemetry.py
 *   GET  /meta       -> Returns aggregated community deck stats (?format=standard|wild)
 *   GET  /health     -> Health check
 */

const VALID_CLASSES = new Set([
  "DEATHKNIGHT", "DEMONHUNTER", "DRUID", "HUNTER", "MAGE",
  "PALADIN", "PRIEST", "ROGUE", "SHAMAN", "WARLOCK", "WARRIOR",
]);

function jsonResponse(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Access-Control-Allow-Origin": "*",
      "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
      "Access-Control-Allow-Headers": "Content-Type",
    },
  });
}

export default {
  async fetch(request, env) {
    if (request.method === "OPTIONS") {
      return jsonResponse({ ok: true }, 204);
    }

    const url = new URL(request.url);
    const path = url.pathname.replace(/\/+$/, "") || "/";

    if (request.method === "GET" && path === "/health") {
      return jsonResponse({ ok: true, service: "topstone-telemetry" });
    }

    // 1. POST /telemetry (or POST /) -> Ingest anonymous match summaries
    if (request.method === "POST" && (path === "/telemetry" || path === "/")) {
      try {
        const body = await request.json();
        const matches = Array.isArray(body?.matches) ? body.matches.slice(0, 50) : [];
        if (matches.length === 0) {
          return jsonResponse({ ok: true, accepted: 0 });
        }

        const now = Math.floor(Date.now() / 1000);
        const buckets = new Map();

        for (const m of matches) {
          if (!m || typeof m !== "object") continue;
          const fmt = String(m.game_format || "STANDARD").toUpperCase() === "WILD" ? "WILD" : "STANDARD";
          const cls = String(m.friendly_class || "").toUpperCase();
          const sig = String(m.deck_signature || "").trim();
          const res = String(m.result || "").toUpperCase();
          if (!VALID_CLASSES.has(cls) || !sig || (res !== "WON" && res !== "LOST")) continue;

          const kvKey = `meta:${fmt}`;
          if (!buckets.has(kvKey)) buckets.set(kvKey, []);
          buckets.get(kvKey).push({ cls, sig, won: res === "WON", cards: m.deck_cards || {}, ts: now });
        }

        let accepted = 0;
        for (const [kvKey, items] of buckets.entries()) {
          const existing = (await env.TOPSTONE_KV.get(kvKey, { type: "json" })) || { decks: {}, updated_at: 0 };
          const decks = existing.decks || {};

          for (const it of items) {
            const dKey = `${it.cls}:${it.sig}`;
            if (!decks[dKey]) {
              decks[dKey] = {
                hero_class: it.cls,
                deck_signature: it.sig,
                games: 0,
                wins: 0,
                cards: it.cards,
                last_updated: it.ts,
              };
            }
            decks[dKey].games += 1;
            if (it.won) decks[dKey].wins += 1;
            decks[dKey].last_updated = it.ts;
            accepted += 1;
          }

          existing.decks = decks;
          existing.updated_at = now;
          await env.TOPSTONE_KV.put(kvKey, JSON.stringify(existing));
        }

        return jsonResponse({ ok: true, accepted });
      } catch (err) {
        return jsonResponse({ ok: false, error: "Invalid JSON payload" }, 400);
      }
    }

    // 2. GET /meta?format=standard -> Return aggregated community deck stats
    if (request.method === "GET" && path === "/meta") {
      const fmt = String(url.searchParams.get("format") || "STANDARD").toUpperCase() === "WILD" ? "WILD" : "STANDARD";
      const data = (await env.TOPSTONE_KV.get(`meta:${fmt}`, { type: "json" })) || { decks: {}, updated_at: 0 };
      const list = Object.values(data.decks || {})
        .filter((d) => d.games >= 1)
        .map((d) => ({
          hero_class: d.hero_class,
          deck_signature: d.deck_signature,
          games: d.games,
          wins: d.wins,
          winrate: Math.round((d.wins / Math.max(1, d.games)) * 1000) / 10,
          cards: d.cards || {},
          last_updated: d.last_updated || 0,
        }))
        .sort((a, b) => b.games - a.games || b.winrate - a.winrate)
        .slice(0, 100);

      return jsonResponse({
        source: "topstone_community_kv",
        format: fmt,
        updated_at: data.updated_at || 0,
        decks: list,
      });
    }

    return jsonResponse({ ok: false, error: "Not found" }, 404);
  },
};
