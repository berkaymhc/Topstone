/**
 * Topstone Feedback Relay — Free Cloudflare Worker (100,000 req/day free tier)
 *
 * Keeps your private Discord Webhook URL 100% secret on Cloudflare (never exposed in Topstone.exe).
 * Setup (2 minutes):
 *   1. Create a free Cloudflare Worker at https://dash.cloudflare.com -> Workers & Pages
 *   2. Paste this file into the Worker editor & Deploy
 *   3. Add Secret Environment Variable: DISCORD_WEBHOOK_URL = https://discord.com/api/webhooks/...
 *   4. Paste your Worker URL (e.g. https://topstone-feedback.<subdomain>.workers.dev)
 *      into src/engine/feedback_manager.py -> DEFAULT_FEEDBACK_WEBHOOK_URL
 */

const CATEGORY_COLORS = {
  bug: 0xef4444,
  feature: 0x38bdf8,
  missing: 0xf59e0b,
  other: 0xa855f7,
};

// Best-effort abuse protection (per Worker instance): max 5 reports per IP per hour.
const RATE_LIMIT = 5;
const RATE_WINDOW_MS = 60 * 60 * 1000;
const MAX_BODY_BYTES = 7 * 1024 * 1024;
const recent = new Map();

function rateLimited(ip) {
  const now = Date.now();
  const list = (recent.get(ip) || []).filter((t) => now - t < RATE_WINDOW_MS);
  if (list.length >= RATE_LIMIT) {
    recent.set(ip, list);
    return true;
  }
  list.push(now);
  recent.set(ip, list);
  if (recent.size > 5000) recent.delete(recent.keys().next().value);
  return false;
}

export default {
  async fetch(request, env) {
    if (request.method !== "POST") {
      return new Response(JSON.stringify({ error: "Method not allowed" }), { status: 405 });
    }
    const len = Number(request.headers.get("content-length") || 0);
    if (len > MAX_BODY_BYTES) {
      return new Response(JSON.stringify({ error: "Payload too large" }), { status: 413 });
    }
    const ip = request.headers.get("CF-Connecting-IP") || "unknown";
    if (rateLimited(ip)) {
      return new Response(JSON.stringify({ error: "Too many reports, try again later" }), {
        status: 429,
        headers: { "Retry-After": "3600" },
      });
    }
    if (!env.DISCORD_WEBHOOK_URL) {
      return new Response(JSON.stringify({ error: "DISCORD_WEBHOOK_URL not configured" }), { status: 500 });
    }

    try {
      const ctype = request.headers.get("content-type") || "";
      let meta = {};
      let screenshotFile = null;

      if (ctype.includes("multipart/form-data")) {
        const form = await request.formData();
        meta = JSON.parse(String(form.get("payload") || "{}"));
        const f = form.get("screenshot");
        if (f && typeof f === "object" && f.size > 0 && f.size <= 5 * 1024 * 1024) {
          screenshotFile = f;
        }
      } else {
        meta = await request.json();
      }

      const title = String(meta.title || "Untitled Report").slice(0, 200);
      const description = String(meta.description || "").slice(0, 3500);
      const cat = String(meta.category || "bug").toLowerCase();
      const catLabel = String(meta.category_label || cat);
      const contact = String(meta.contact || "").slice(0, 120);
      const diag = meta.diagnostics || {};
      const appVer = String(meta.app_version || "unknown");

      const fields = [{ name: "Category", value: catLabel, inline: true }];
      if (contact) fields.push({ name: "Contact", value: contact, inline: true });
      const diagEntries = Object.entries(diag).filter(([, v]) => Boolean(v));
      if (diagEntries.length) {
        fields.push({
          name: "System Info",
          value: diagEntries.map(([k, v]) => `${k}: ${v}`).join(" | ").slice(0, 500),
          inline: false,
        });
      }

      const embed = {
        title: `Topstone Report: ${title}`,
        description,
        color: CATEGORY_COLORS[cat] || 0x38bdf8,
        fields,
        footer: { text: `Topstone v${appVer}` },
      };

      let discordResp;
      if (screenshotFile) {
        const fname = screenshotFile.name || "screenshot.png";
        embed.image = { url: `attachment://${fname}` };
        const outForm = new FormData();
        outForm.append("payload_json", JSON.stringify({ username: "Topstone Reports", embeds: [embed], allowed_mentions: { parse: [] } }));
        outForm.append("files[0]", screenshotFile, fname);
        discordResp = await fetch(env.DISCORD_WEBHOOK_URL, { method: "POST", body: outForm });
      } else {
        discordResp = await fetch(env.DISCORD_WEBHOOK_URL, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ username: "Topstone Reports", embeds: [embed], allowed_mentions: { parse: [] } }),
        });
      }

      if (!discordResp.ok) {
        return new Response(JSON.stringify({ error: `Discord HTTP ${discordResp.status}` }), { status: 502 });
      }
      return new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    } catch (err) {
      return new Response(JSON.stringify({ error: "Invalid report payload" }), { status: 400 });
    }
  },
};
