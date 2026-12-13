/**
 * Topstone Community Telemetry & Live Meta Worker (Cloudflare Workers + D1)
 *
 * Endpoints:
 *   POST /telemetry        {"matches":[...]}  -> dedup'd, validated, rate limited ingest
 *   GET  /meta             ?format=standard|wild&days=1..60&mode=ranked|all
 *   POST /ping             {"client_hash","app_version"} -> presence heartbeat (online counter)
 *   GET  /stats/public     -> {users_total, online_now, active_24h, matches_total, downloads_total}
 *   POST /replay           gzip(JSON replay) -> {"ok","id","url"}  (shareable replay link, 30 days)
 *   GET  /r/<id>           -> replay viewer page;  GET /r/<id>/data -> replay JSON
 *   GET  /health
 *   GET  /admin            -> stats dashboard (HTML; data needs ADMIN_TOKEN)
 *   GET  /admin/api/stats  -> JSON stats      (Authorization: Bearer <ADMIN_TOKEN>)
 *   POST /admin/api/cleanup -> run retention cleanup now
 *
 * Bindings: DB (D1). Secrets: ADMIN_TOKEN, IP_SALT (optional), GITHUB_TOKEN (optional, for download counts).
 * Cron: daily retention cleanup (see wrangler.toml).
 */

import REPLAY_VIEWER_HTML from "../web/replays.html";

const VALID_CLASSES = new Set([
  "DEATHKNIGHT", "DEMONHUNTER", "DRUID", "HUNTER", "MAGE",
  "PALADIN", "PRIEST", "ROGUE", "SHAMAN", "WARLOCK", "WARRIOR",
]);

const CFG = {
  MAX_BODY_BYTES: 512 * 1024,
  MAX_MATCHES_PER_REQUEST: 50,
  MAX_MATCHES_PER_CLIENT_DAY: 300,
  MAX_MATCHES_PER_IP_DAY: 1500,
  RETENTION_DAYS: 60,
  DEFAULT_META_DAYS: 30,
  META_LIMIT: 100,
  META_CACHE_SEC: 60,
  MAX_DECK_CARDS_ENTRIES: 45,
  MAX_DECK_TOTAL_CARDS: 45,
  // Presence: the app pings every 5 min while running; "online" = seen within ONLINE_WINDOW_SEC.
  ONLINE_WINDOW_SEC: 11 * 60,
  PING_MIN_INTERVAL_SEC: 60,
  MAX_NEW_INSTALLS_PER_IP_DAY: 5,
  PUBLIC_STATS_CACHE_SEC: 60,
  DOWNLOADS_REFRESH_SEC: 30 * 60,
  RELEASES_REPO: "berkaymhc/Topstone-Releases",
  // Shared replays
  REPLAY_MAX_GZ_BYTES: 512 * 1024,
  REPLAY_MAX_RAW_BYTES: 4 * 1024 * 1024,
  REPLAY_MAX_FRAMES: 3000,
  REPLAY_PER_IP_DAY: 30,
  REPLAY_RETENTION_DAYS: 30,
};

// D1 allows max 100 bound params per statement.
const MATCH_COLS = 14;
const MATCH_ROWS_PER_STMT = Math.floor(100 / MATCH_COLS); // 7
const DECK_COLS = 6;
const DECK_ROWS_PER_STMT = Math.floor(100 / DECK_COLS); // 16

const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type, Authorization",
  "Access-Control-Max-Age": "86400",
};

function jsonResponse(data, status = 200, extra = {}) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", ...CORS, ...extra },
  });
}

// ---------- helpers ----------

function dayOf(ts) {
  return new Date(ts * 1000).toISOString().slice(0, 10);
}

function daysAgo(nowSec, n) {
  return dayOf(nowSec - n * 86400);
}

async function sha256Hex(s) {
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s));
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function cleanStr(v, max, re) {
  const s = String(v ?? "").trim();
  if (!s || s.length > max) return "";
  if (re && !re.test(s)) return "";
  return s;
}

const RE_HASH = /^[A-Za-z0-9]{6,64}$/;
const RE_TOKEN = /^[A-Za-z0-9_\-:.]{1,64}$/;
const RE_CARD_KEY = /^[A-Za-z0-9_]{1,40}$/;
const RE_SIG = /^[\x21-\x7E]{1,128}$/; // printable ASCII, no spaces
const RE_VERSION = /^[0-9A-Za-z.\-+]{1,24}$/;

function cleanCards(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const entries = Object.entries(raw);
  if (entries.length === 0 || entries.length > CFG.MAX_DECK_CARDS_ENTRIES) return null;
  const out = {};
  let total = 0;
  for (const [k, v] of entries) {
    if (!RE_CARD_KEY.test(k)) return null;
    const n = Number(v);
    if (!Number.isInteger(n) || n < 1 || n > 3) return null;
    out[k] = n;
    total += n;
  }
  if (total > CFG.MAX_DECK_TOTAL_CARDS) return null;
  return out;
}

function normMode(m) {
  const s = String(m || "").toUpperCase();
  if (s === "RANKED") return "RANKED";
  if (s === "CASUAL") return "CASUAL";
  if (s === "TOURNAMENT" || s === "") return "OTHER"; // constructed, unknown ranked/casual
  return null; // ARENA, TAVERN_BRAWL, BATTLEGROUNDS, ... -> rejected
}

/** Returns a cleaned row or null if the match must be rejected. */
async function validateMatch(m, nowSec, fallbackClient) {
  if (!m || typeof m !== "object") return null;
  const fmtRaw = String(m.game_format || "STANDARD").toUpperCase();
  if (fmtRaw !== "STANDARD" && fmtRaw !== "WILD") return null;
  const mode = normMode(m.game_mode);
  if (!mode) return null;
  const cls = String(m.friendly_class || "").toUpperCase();
  if (!VALID_CLASSES.has(cls)) return null;
  const res = String(m.result || "").toUpperCase();
  if (res !== "WON" && res !== "LOST") return null;
  const sig = cleanStr(m.deck_signature, 128, RE_SIG);
  if (!sig || sig === "TAVERN_BRAWL") return null;
  const cards = cleanCards(m.deck_cards);
  if (!cards) return null;

  const client = cleanStr(m.client_hash, 64, RE_HASH) || fallbackClient;
  const opp = String(m.opponent_class || "").toUpperCase();
  let ts = Number(m.timestamp);
  if (!Number.isFinite(ts) || ts < nowSec - 30 * 86400 || ts > nowSec + 3600) ts = nowSec;
  ts = Math.floor(ts);

  const seed = cleanStr(m.game_seed, 64, RE_TOKEN);
  const matchId = cleanStr(m.match_id, 64, RE_TOKEN);
  // Legacy (schema 1) clients have neither; their timestamp is fixed at enqueue time, so it is
  // stable across retries and still dedups double sends.
  const idSource = seed
    ? `s|${client}|${seed}`
    : matchId
      ? `m|${client}|${matchId}`
      : `l|${client}|${Math.floor(Number(m.timestamp) || 0)}|${cls}|${sig}|${res}`;

  return {
    id: await sha256Hex(idSource),
    client,
    app_version: cleanStr(m.app_version, 24, RE_VERSION),
    fmt: fmtRaw,
    mode,
    cls,
    opp: VALID_CLASSES.has(opp) ? opp : "",
    sig,
    won: res === "WON" ? 1 : 0,
    turns: Math.max(0, Math.min(200, Math.floor(Number(m.turns) || 0))),
    has_coin: m.has_coin ? 1 : 0,
    ts,
    day: dayOf(ts),
    cards,
  };
}

function chunk(arr, n) {
  const out = [];
  for (let i = 0; i < arr.length; i += n) out.push(arr.slice(i, i + n));
  return out;
}

function counterStmt(db, day, counts) {
  const entries = Object.entries(counts).filter(([, n]) => n > 0);
  if (entries.length === 0) return null;
  const ph = entries.map(() => "(?, ?, ?)").join(", ");
  const params = entries.flatMap(([name, n]) => [day, name, n]);
  return db
    .prepare(`INSERT INTO counters (day, name, n) VALUES ${ph} ON CONFLICT (day, name) DO UPDATE SET n = n + excluded.n`)
    .bind(...params);
}

// ---------- POST /telemetry ----------

async function handleTelemetry(request, env) {
  const db = env.DB;
  const nowSec = Math.floor(Date.now() / 1000);
  const today = dayOf(nowSec);

  const len = Number(request.headers.get("Content-Length") || 0);
  if (len > CFG.MAX_BODY_BYTES) return jsonResponse({ ok: false, error: "Payload too large" }, 413);

  let body;
  try {
    const text = await request.text();
    if (text.length > CFG.MAX_BODY_BYTES) return jsonResponse({ ok: false, error: "Payload too large" }, 413);
    body = JSON.parse(text);
  } catch {
    return jsonResponse({ ok: false, error: "Invalid JSON payload" }, 400);
  }

  const all = Array.isArray(body?.matches) ? body.matches : [];
  const batch = all.slice(0, CFG.MAX_MATCHES_PER_REQUEST);
  // `processed` tells new clients exactly how many items they may drop from their queue.
  if (batch.length === 0) return jsonResponse({ ok: true, accepted: 0, processed: 0 });

  const ip = request.headers.get("CF-Connecting-IP") || "unknown";
  const ipKey = "ip:" + (await sha256Hex(`${env.IP_SALT || "topstone"}|${today}|${ip}`)).slice(0, 24);
  const fallbackClient = "ip" + ipKey.slice(3, 19);

  const rows = [];
  let invalid = 0;
  for (const m of batch) {
    const r = await validateMatch(m, nowSec, fallbackClient);
    if (r) rows.push(r);
    else invalid += 1;
  }

  const clientKey = rows.length ? "c:" + rows[0].client : null;

  // --- rate limit (read) ---
  try {
    const keys = [ipKey, clientKey].filter(Boolean);
    const ph = keys.map(() => "?").join(", ");
    const { results } = await db
      .prepare(`SELECT key, n FROM rate WHERE day = ? AND key IN (${ph})`)
      .bind(today, ...keys)
      .all();
    const used = Object.fromEntries((results || []).map((r) => [r.key, r.n]));
    const ipLeft = CFG.MAX_MATCHES_PER_IP_DAY - (used[ipKey] || 0);
    const cLeft = clientKey ? CFG.MAX_MATCHES_PER_CLIENT_DAY - (used[clientKey] || 0) : Infinity;
    const allowed = Math.max(0, Math.min(ipLeft, cLeft));
    if (allowed <= 0) {
      const s = counterStmt(db, today, { rate_limited: batch.length });
      if (s) await s.run();
      // 429 makes clients keep the queue and retry later (e.g. tomorrow).
      return jsonResponse({ ok: false, error: "Rate limited", processed: 0 }, 429, { "Retry-After": "3600" });
    }
    if (rows.length > allowed) rows.length = allowed;
  } catch (err) {
    return jsonResponse({ ok: false, error: "Storage unavailable" }, 503);
  }

  if (rows.length === 0) {
    const s = counterStmt(db, today, { invalid });
    if (s) await s.run().catch(() => {});
    return jsonResponse({ ok: true, accepted: 0, duplicates: 0, invalid, processed: batch.length });
  }

  // --- single transactional batch ---
  const stmts = [];
  const insertIdx = [];
  for (const part of chunk(rows, MATCH_ROWS_PER_STMT)) {
    const ph = part.map(() => "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)").join(", ");
    const params = part.flatMap((r) => [
      r.id, r.client, r.app_version, r.fmt, r.mode, r.cls, r.opp, r.sig,
      r.won, r.turns, r.has_coin, r.ts, r.day, nowSec,
    ]);
    insertIdx.push(stmts.length);
    stmts.push(
      db.prepare(
        `INSERT OR IGNORE INTO matches (id, client_hash, app_version, fmt, mode, hero_class, opp_class, deck_signature, won, turns, has_coin, ts, day, received_at) VALUES ${ph} RETURNING id`,
      ).bind(...params),
    );
  }

  // Latest card list per deck (idempotent, safe even for duplicates).
  const deckMap = new Map();
  for (const r of rows) deckMap.set(`${r.fmt}|${r.cls}|${r.sig}`, r);
  for (const part of chunk([...deckMap.values()], DECK_ROWS_PER_STMT)) {
    const ph = part.map(() => "(?, ?, ?, ?, ?, ?)").join(", ");
    const params = part.flatMap((r) => [r.fmt, r.cls, r.sig, JSON.stringify(r.cards), nowSec, nowSec]);
    stmts.push(
      db.prepare(
        `INSERT INTO decks (fmt, hero_class, deck_signature, cards, first_seen, last_seen) VALUES ${ph}
         ON CONFLICT (fmt, hero_class, deck_signature) DO UPDATE SET cards = excluded.cards, last_seen = excluded.last_seen`,
      ).bind(...params),
    );
  }

  // Rate counters count every attempted row (including duplicates).
  const rateKeys = [ipKey, clientKey].filter(Boolean);
  stmts.push(
    db.prepare(
      `INSERT INTO rate (key, day, n) VALUES ${rateKeys.map(() => "(?, ?, ?)").join(", ")}
       ON CONFLICT (key, day) DO UPDATE SET n = n + excluded.n`,
    ).bind(...rateKeys.flatMap((k) => [k, today, rows.length])),
  );

  let results;
  try {
    results = await db.batch(stmts);
  } catch (err) {
    // Whole batch rolled back -> client keeps its queue and retries.
    return jsonResponse({ ok: false, error: "Storage error" }, 503);
  }

  let accepted = 0;
  for (const i of insertIdx) accepted += (results[i]?.results || []).length;
  const duplicates = rows.length - accepted;
  const dropped = batch.length - invalid - rows.length; // cut by rate limit

  const cs = counterStmt(db, today, { accepted, duplicates, invalid, rate_limited: dropped });
  if (cs) await cs.run().catch(() => {});

  return jsonResponse({
    ok: true,
    accepted,
    duplicates,
    invalid,
    // Items cut by the rate limit are NOT reported as processed, so the client retries them later.
    processed: batch.length - dropped,
  });
}

// ---------- GET /meta ----------

const metaCache = new Map(); // per-isolate cache (Cache API is a no-op on workers.dev)

async function queryMeta(db, fmt, days, mode, nowSec) {
  const since = daysAgo(nowSec, days - 1);
  // Old KV-imported rows (mode OTHER) were ranked games, so ranked includes them; CASUAL stays out.
  const modeSql = mode === "ranked" ? "AND mode IN ('RANKED', 'OTHER')" : "";
  const { results } = await db
    .prepare(
      `SELECT a.hero_class, a.deck_signature, a.games, a.wins, a.last_ts, COALESCE(k.cards, '{}') AS cards
       FROM (
         SELECT hero_class, deck_signature, SUM(games) AS games, SUM(wins) AS wins, MAX(last_ts) AS last_ts
         FROM deck_daily
         WHERE fmt = ? AND day >= ? ${modeSql}
         GROUP BY hero_class, deck_signature
       ) a
       LEFT JOIN decks k ON k.fmt = ? AND k.hero_class = a.hero_class AND k.deck_signature = a.deck_signature
       ORDER BY a.games DESC, (a.wins * 1.0 / a.games) DESC
       LIMIT ?`,
    )
    .bind(fmt, since, fmt, CFG.META_LIMIT)
    .all();
  return (results || []).map((d) => {
    let cards = {};
    try { cards = JSON.parse(d.cards); } catch { /* ignore */ }
    return {
      hero_class: d.hero_class,
      deck_signature: d.deck_signature,
      games: d.games,
      wins: d.wins,
      winrate: Math.round((d.wins / Math.max(1, d.games)) * 1000) / 10,
      cards,
      last_updated: d.last_ts || 0,
    };
  });
}

async function handleMeta(url, env, ctx) {
  const fmt = String(url.searchParams.get("format") || "STANDARD").toUpperCase() === "WILD" ? "WILD" : "STANDARD";
  let days = parseInt(url.searchParams.get("days") || "", 10);
  if (!Number.isFinite(days)) days = CFG.DEFAULT_META_DAYS;
  days = Math.max(1, Math.min(CFG.RETENTION_DAYS, days));
  // Default "all" keeps CASUAL/unknown constructed games; ranked-only is available on request.
  const mode = String(url.searchParams.get("mode") || "all").toLowerCase() === "ranked" ? "ranked" : "all";

  const key = `${fmt}|${days}|${mode}`;
  const nowMs = Date.now();
  const hit = metaCache.get(key);
  if (hit && nowMs - hit.at < CFG.META_CACHE_SEC * 1000) {
    return jsonResponse(hit.body, 200, { "Cache-Control": `public, max-age=${CFG.META_CACHE_SEC}`, "X-Cache": "HIT" });
  }

  const nowSec = Math.floor(nowMs / 1000);
  let decks;
  try {
    decks = await queryMeta(env.DB, fmt, days, mode, nowSec);
  } catch (err) {
    if (hit) return jsonResponse(hit.body, 200, { "X-Cache": "STALE" });
    return jsonResponse({ ok: false, error: "Storage unavailable" }, 503);
  }
  const body = {
    source: "topstone_community_d1",
    format: fmt,
    days,
    mode,
    updated_at: decks.reduce((m, d) => Math.max(m, d.last_updated || 0), 0),
    decks,
  };
  metaCache.set(key, { at: nowMs, body });
  if (metaCache.size > 200) metaCache.delete(metaCache.keys().next().value);

  const cs = counterStmt(env.DB, dayOf(nowSec), { meta_db_reads: 1 });
  if (cs && ctx?.waitUntil) ctx.waitUntil(cs.run().catch(() => {}));

  return jsonResponse(body, 200, { "Cache-Control": `public, max-age=${CFG.META_CACHE_SEC}`, "X-Cache": "MISS" });
}

// ---------- POST /ping (presence) ----------

async function handlePing(request, env) {
  const db = env.DB;
  const nowSec = Math.floor(Date.now() / 1000);
  const today = dayOf(nowSec);
  let body;
  try {
    const text = await request.text();
    if (text.length > 2048) return jsonResponse({ ok: false, error: "Payload too large" }, 413);
    body = JSON.parse(text || "{}");
  } catch {
    return jsonResponse({ ok: false, error: "Invalid JSON payload" }, 400);
  }
  const client = cleanStr(body?.client_hash, 64, RE_HASH);
  if (!client) return jsonResponse({ ok: false, error: "Invalid client" }, 400);
  const ver = cleanStr(body?.app_version, 24, RE_VERSION);

  try {
    const row = await db.prepare("SELECT last_seen FROM clients WHERE client_hash = ?").bind(client).first();
    if (row) {
      if (nowSec - (row.last_seen || 0) < CFG.PING_MIN_INTERVAL_SEC) return jsonResponse({ ok: true });
      await db
        .prepare(
          `UPDATE clients SET last_seen = ?, app_version = CASE WHEN ? <> '' THEN ? ELSE app_version END
           WHERE client_hash = ?`,
        )
        .bind(nowSec, ver, ver, client)
        .run();
      return jsonResponse({ ok: true });
    }
    // New install: cap how many new ids one IP can register per day (keeps the public user count honest).
    const ip = request.headers.get("CF-Connecting-IP") || "unknown";
    const newKey = "n:" + (await sha256Hex(`${env.IP_SALT || "topstone"}|${today}|${ip}`)).slice(0, 24);
    const used = await db.prepare("SELECT n FROM rate WHERE key = ? AND day = ?").bind(newKey, today).first();
    if ((used?.n || 0) >= CFG.MAX_NEW_INSTALLS_PER_IP_DAY) {
      return jsonResponse({ ok: false, error: "Rate limited" }, 429, { "Retry-After": "3600" });
    }
    await db.batch([
      db.prepare(
        `INSERT INTO clients (client_hash, first_seen, last_seen, app_version, matches) VALUES (?, ?, ?, ?, 0)
         ON CONFLICT (client_hash) DO UPDATE SET last_seen = MAX(last_seen, excluded.last_seen)`,
      ).bind(client, nowSec, nowSec, ver),
      db.prepare(
        `INSERT INTO rate (key, day, n) VALUES (?, ?, 1) ON CONFLICT (key, day) DO UPDATE SET n = n + 1`,
      ).bind(newKey, today),
    ]);
    return jsonResponse({ ok: true, new: true });
  } catch (err) {
    return jsonResponse({ ok: false, error: "Storage unavailable" }, 503);
  }
}

// ---------- GET /stats/public ----------

let publicStatsCache = null; // {at, body}

async function fetchReleaseDownloads(env) {
  // Counts installer + portable downloads (auto-updates download the same assets, so this is
  // "total downloads", not unique people). SHA256SUMS.txt is excluded.
  let total = 0;
  for (let page = 1; page <= 5; page++) {
    const res = await fetch(
      `https://api.github.com/repos/${CFG.RELEASES_REPO}/releases?per_page=100&page=${page}`,
      {
        headers: {
          "User-Agent": "topstone-telemetry-worker",
          Accept: "application/vnd.github+json",
          // Anonymous GitHub API calls from Cloudflare's shared egress IPs are usually rate limited (403).
          // Optional secret: npx wrangler secret put GITHUB_TOKEN (a fine-grained token with no extra scopes is enough).
          ...(env?.GITHUB_TOKEN ? { Authorization: `Bearer ${env.GITHUB_TOKEN}` } : {}),
        },
      },
    );
    if (!res.ok) throw new Error("github " + res.status + " " + (await res.text()).slice(0, 200));
    const rels = await res.json();
    if (!Array.isArray(rels) || rels.length === 0) break;
    for (const r of rels) {
      for (const a of r.assets || []) {
        if (/\.(exe|zip)$/i.test(a.name || "")) total += Number(a.download_count) || 0;
      }
    }
    if (rels.length < 100) break;
  }
  return total;
}

async function getDownloads(env, nowSec) {
  // Persisted in D1 so all isolates share one GitHub call per refresh window (GitHub's anonymous
  // API limit is 60 req/hour per egress IP).
  const row = await env.DB.prepare("SELECT n, day FROM counters WHERE day = '_meta' AND name = 'downloads_total'").first()
    .catch(() => null);
  const cached = row ? Number(row.n) || 0 : null;
  const upd = await env.DB.prepare("SELECT n FROM counters WHERE day = '_meta' AND name = 'downloads_updated_at'").first()
    .catch(() => null);
  const updatedAt = upd ? Number(upd.n) || 0 : 0;
  if (cached !== null && nowSec - updatedAt < CFG.DOWNLOADS_REFRESH_SEC) return cached;
  try {
    const total = await fetchReleaseDownloads(env);
    await env.DB.batch([
      env.DB.prepare(
        `INSERT INTO counters (day, name, n) VALUES ('_meta', 'downloads_total', ?)
         ON CONFLICT (day, name) DO UPDATE SET n = excluded.n`,
      ).bind(total),
      env.DB.prepare(
        `INSERT INTO counters (day, name, n) VALUES ('_meta', 'downloads_updated_at', ?)
         ON CONFLICT (day, name) DO UPDATE SET n = excluded.n`,
      ).bind(nowSec),
    ]);
    return total;
  } catch (err) {
    console.log("downloads refresh failed:", String(err?.message || err));
    return cached; // may be null if GitHub was never reachable
  }
}

async function handlePublicStats(env) {
  const nowMs = Date.now();
  if (publicStatsCache && nowMs - publicStatsCache.at < CFG.PUBLIC_STATS_CACHE_SEC * 1000) {
    return jsonResponse(publicStatsCache.body, 200, { "Cache-Control": `public, max-age=${CFG.PUBLIC_STATS_CACHE_SEC}` });
  }
  const nowSec = Math.floor(nowMs / 1000);
  const onlineCutoff = nowSec - CFG.ONLINE_WINDOW_SEC;
  try {
    // Ignore abandoned single-ping ghosts (0 matches, never seen again after first ping —
    // e.g. pre-1.4.11 installs that didn't persist anonymous_id before the first match).
    const t = await env.DB.prepare(
      `SELECT COUNT(*) AS users_total,
              SUM(last_seen >= ?) AS online_now,
              SUM(last_seen >= ?) AS active_24h,
              SUM(last_seen >= ?) AS active_7d,
              (SELECT COUNT(*) FROM matches) AS matches_total
       FROM clients
       WHERE matches > 0 OR last_seen > first_seen OR last_seen >= ?`,
    ).bind(onlineCutoff, nowSec - 86400, nowSec - 7 * 86400, onlineCutoff).first();
    const downloads = await getDownloads(env, nowSec);
    const body = {
      users_total: Number(t?.users_total) || 0,
      online_now: Number(t?.online_now) || 0,
      active_24h: Number(t?.active_24h) || 0,
      active_7d: Number(t?.active_7d) || 0,
      matches_total: Number(t?.matches_total) || 0,
      downloads_total: downloads,
      online_window_sec: CFG.ONLINE_WINDOW_SEC,
      generated_at: nowSec,
    };
    publicStatsCache = { at: nowMs, body };
    return jsonResponse(body, 200, { "Cache-Control": `public, max-age=${CFG.PUBLIC_STATS_CACHE_SEC}` });
  } catch (err) {
    if (publicStatsCache) return jsonResponse(publicStatsCache.body, 200, { "X-Cache": "STALE" });
    return jsonResponse({ ok: false, error: "Storage unavailable" }, 503);
  }
}

// ---------- retention ----------

async function runCleanup(env) {
  const nowSec = Math.floor(Date.now() / 1000);
  const cutoffDay = daysAgo(nowSec, CFG.RETENTION_DAYS);
  const cutoffTs = nowSec - CFG.RETENTION_DAYS * 86400;
  const res = await env.DB.batch([
    env.DB.prepare("DELETE FROM matches WHERE day < ?").bind(cutoffDay),
    env.DB.prepare("DELETE FROM deck_daily WHERE day < ?").bind(cutoffDay),
    env.DB.prepare("DELETE FROM decks WHERE last_seen < ?").bind(cutoffTs),
    env.DB.prepare("DELETE FROM rate WHERE day < ?").bind(daysAgo(nowSec, 2)),
    env.DB.prepare("DELETE FROM counters WHERE day < ?").bind(daysAgo(nowSec, 180)),
    env.DB.prepare("DELETE FROM shared_replays WHERE expires_at < ?").bind(nowSec),
    env.DB.prepare("DELETE FROM clients WHERE matches = 0 AND last_seen = first_seen AND last_seen < ?").bind(nowSec - 86400),
  ]);
  const names = ["matches", "deck_daily", "decks", "rate", "counters", "shared_replays", "ghost_clients"];
  return Object.fromEntries(names.map((n, i) => [n, res[i]?.meta?.changes ?? 0]));
}

// ---------- shareable replays ----------

const RE_REPLAY_ID = /^[A-Za-z0-9]{10}$/;
const RE_SAFE_KEY = /^[A-Za-z0-9_]{1,40}$/;

async function readStreamCapped(stream, maxBytes) {
  const reader = stream.getReader();
  const chunks = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > maxBytes) {
      try { await reader.cancel(); } catch {}
      return null;
    }
    chunks.push(value);
  }
  const out = new Uint8Array(total);
  let off = 0;
  for (const c of chunks) { out.set(c, off); off += c.byteLength; }
  return out;
}

async function gzipBytes(bytes) {
  const cs = new Blob([bytes]).stream().pipeThrough(new CompressionStream("gzip"));
  return new Uint8Array(await new Response(cs).arrayBuffer());
}

// Recursive whitelist sanitizer: plain data only, no markup characters, bounded size.
function sanitizeReplayValue(v, depth = 0) {
  if (depth > 8) return null;
  if (v === null || typeof v === "boolean") return v;
  if (typeof v === "number") return Number.isFinite(v) && Math.abs(v) < 1e12 ? v : 0;
  if (typeof v === "string") return v.replace(/[<>&"`\\]/g, "").slice(0, 300);
  if (Array.isArray(v)) return v.slice(0, 80).map((x) => sanitizeReplayValue(x, depth + 1));
  if (typeof v === "object") {
    const out = {};
    let n = 0;
    for (const [k, x] of Object.entries(v)) {
      if (++n > 60) break;
      if (!RE_SAFE_KEY.test(k)) continue;
      out[k] = sanitizeReplayValue(x, depth + 1);
    }
    return out;
  }
  return null;
}

function sanitizeReplay(raw) {
  if (!raw || typeof raw !== "object" || !Array.isArray(raw.frames) || raw.frames.length === 0) return null;
  if (raw.frames.length > CFG.REPLAY_MAX_FRAMES) return null;
  const top = {};
  for (const k of ["version", "id", "play_order", "created_at", "duration_sec", "game_format", "game_mode", "result", "turns"]) {
    if (k in raw) top[k] = sanitizeReplayValue(raw[k], 1);
  }
  const p = raw.player || {};
  const o = raw.opponent || {};
  // Never store player names / BattleTags.
  top.player = sanitizeReplayValue({ hero_class: p.hero_class, hero_card_id: p.hero_card_id, deck_name: p.deck_name, deckstring: p.deckstring }, 1);
  top.opponent = sanitizeReplayValue({ hero_class: o.hero_class, hero_card_id: o.hero_card_id, archetype: o.archetype }, 1);
  top.frames = raw.frames.map((f) => sanitizeReplayValue(f, 1));
  return top;
}

function randomId(len = 10) {
  const abc = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789";
  const buf = new Uint8Array(len);
  crypto.getRandomValues(buf);
  return [...buf].map((b) => abc[b % abc.length]).join("");
}

async function handleReplayUpload(request, env, url) {
  const db = env.DB;
  const nowSec = Math.floor(Date.now() / 1000);
  const today = dayOf(nowSec);
  const ip = request.headers.get("CF-Connecting-IP") || "unknown";
  const rateKey = "r:" + (await sha256Hex(`${env.IP_SALT || "topstone"}|${today}|${ip}`)).slice(0, 24);
  const used = await db.prepare("SELECT n FROM rate WHERE key = ? AND day = ?").bind(rateKey, today).first();
  if ((used?.n || 0) >= CFG.REPLAY_PER_IP_DAY) {
    return jsonResponse({ ok: false, error: "rate_limited" }, 429, { "Retry-After": "3600" });
  }
  if (!request.body) return jsonResponse({ ok: false, error: "empty" }, 400);
  const gz = await readStreamCapped(request.body, CFG.REPLAY_MAX_GZ_BYTES);
  if (!gz) return jsonResponse({ ok: false, error: "too_large" }, 413);
  let raw;
  try {
    const plain = await readStreamCapped(
      new Blob([gz]).stream().pipeThrough(new DecompressionStream("gzip")), CFG.REPLAY_MAX_RAW_BYTES);
    if (!plain) return jsonResponse({ ok: false, error: "too_large" }, 413);
    raw = JSON.parse(new TextDecoder().decode(plain));
  } catch {
    return jsonResponse({ ok: false, error: "invalid_payload" }, 400);
  }
  const clean = sanitizeReplay(raw);
  if (!clean) return jsonResponse({ ok: false, error: "invalid_replay" }, 400);
  const stored = await gzipBytes(new TextEncoder().encode(JSON.stringify(clean)));
  const id = randomId();
  await db.batch([
    db.prepare("INSERT INTO shared_replays (id, created_at, expires_at, size, views, data) VALUES (?, ?, ?, ?, 0, ?)")
      .bind(id, nowSec, nowSec + CFG.REPLAY_RETENTION_DAYS * 86400, stored.byteLength, stored),
    db.prepare("INSERT INTO rate (key, day, n) VALUES (?, ?, 1) ON CONFLICT (key, day) DO UPDATE SET n = n + 1")
      .bind(rateKey, today),
  ]);
  return jsonResponse({ ok: true, id, url: `${url.origin}/r/${id}` });
}

async function handleReplayData(id, env) {
  if (!RE_REPLAY_ID.test(id)) return jsonResponse({ ok: false, error: "Not found" }, 404);
  const nowSec = Math.floor(Date.now() / 1000);
  const row = await env.DB.prepare("SELECT data, expires_at FROM shared_replays WHERE id = ?").bind(id).first();
  if (!row || row.expires_at < nowSec) return jsonResponse({ ok: false, error: "Not found" }, 404);
  const bytes = row.data instanceof ArrayBuffer ? new Uint8Array(row.data) : new Uint8Array(row.data);
  const plain = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
  return new Response(plain, {
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "public, max-age=3600",
      "X-Content-Type-Options": "nosniff",
      ...CORS,
    },
  });
}

function replayViewerResponse() {
  return new Response(REPLAY_VIEWER_HTML, {
    headers: {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "public, max-age=600",
      "X-Content-Type-Options": "nosniff",
      "Referrer-Policy": "no-referrer",
      "Content-Security-Policy":
        "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline' https://fonts.googleapis.com; " +
        "font-src https://fonts.gstatic.com; img-src 'self' data: https://art.hearthstonejson.com; " +
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    },
  });
}

// ---------- one-time import of the old KV aggregates ----------

async function importLegacyKv(env) {
  const db = env.DB;
  if (!env.TOPSTONE_KV) return { ok: false, error: "TOPSTONE_KV binding missing" };
  const done = await db.prepare("SELECT n FROM counters WHERE day = 'once' AND name = 'kv_imported'").first();
  if (done) return { ok: true, already_imported: true };

  const nowSec = Math.floor(Date.now() / 1000);
  const dailyRows = [];
  const deckRows = [];
  for (const fmt of ["STANDARD", "WILD"]) {
    const data = await env.TOPSTONE_KV.get(`meta:${fmt}`, { type: "json" });
    for (const d of Object.values((data && data.decks) || {})) {
      const cls = String(d.hero_class || "").toUpperCase();
      const sig = String(d.deck_signature || "");
      const games = Math.max(0, Math.floor(Number(d.games) || 0));
      const wins = Math.max(0, Math.min(games, Math.floor(Number(d.wins) || 0)));
      if (!VALID_CLASSES.has(cls) || !RE_SIG.test(sig) || sig === "TAVERN_BRAWL" || games === 0) continue;
      let ts = Math.floor(Number(d.last_updated) || nowSec);
      if (ts < nowSec - (CFG.RETENTION_DAYS - 1) * 86400 || ts > nowSec) ts = nowSec;
      // Old KV data has no game mode -> "OTHER" (shown with the default mode=all).
      dailyRows.push([fmt, "OTHER", cls, sig, dayOf(ts), games, wins, ts]);
      const cards = cleanCards(d.cards) || {};
      deckRows.push([fmt, cls, sig, JSON.stringify(cards), ts, ts]);
    }
  }

  const stmts = [];
  for (const part of chunk(dailyRows, 12)) {
    stmts.push(
      db.prepare(
        `INSERT INTO deck_daily (fmt, mode, hero_class, deck_signature, day, games, wins, last_ts) VALUES ${part.map(() => "(?, ?, ?, ?, ?, ?, ?, ?)").join(", ")}
         ON CONFLICT (fmt, mode, day, hero_class, deck_signature) DO UPDATE SET games = games + excluded.games, wins = wins + excluded.wins, last_ts = MAX(last_ts, excluded.last_ts)`,
      ).bind(...part.flat()),
    );
  }
  for (const part of chunk(deckRows, DECK_ROWS_PER_STMT)) {
    stmts.push(
      db.prepare(
        `INSERT INTO decks (fmt, hero_class, deck_signature, cards, first_seen, last_seen) VALUES ${part.map(() => "(?, ?, ?, ?, ?, ?)").join(", ")}
         ON CONFLICT (fmt, hero_class, deck_signature) DO NOTHING`,
      ).bind(...part.flat()),
    );
  }
  stmts.push(db.prepare("INSERT INTO counters (day, name, n) VALUES ('once', 'kv_imported', ?)").bind(dailyRows.length));
  await db.batch(stmts); // single transaction: all or nothing, and the 'once' flag prevents double import
  metaCache.clear();
  return { ok: true, imported_decks: dailyRows.length, imported_games: dailyRows.reduce((s, r) => s + r[5], 0) };
}

// ---------- admin ----------

async function isAdmin(request, env) {
  const token = env.ADMIN_TOKEN;
  if (!token || token.length < 16) return false;
  const auth = request.headers.get("Authorization") || "";
  const given = auth.startsWith("Bearer ") ? auth.slice(7) : "";
  const a = new TextEncoder().encode(await sha256Hex(given));
  const b = new TextEncoder().encode(await sha256Hex(token));
  if (crypto.subtle.timingSafeEqual) return crypto.subtle.timingSafeEqual(a, b);
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a[i] ^ b[i];
  return diff === 0;
}

async function adminStats(env) {
  const db = env.DB;
  const nowSec = Math.floor(Date.now() / 1000);
  const today = dayOf(nowSec);
  const d7 = daysAgo(nowSec, 6);
  const d14 = daysAgo(nowSec, 13);
  const d30 = daysAgo(nowSec, 29);
  const onlineCutoff = nowSec - CFG.ONLINE_WINDOW_SEC;

  const [totals, active, perDay, byFmtMode, versions, classes, counters, topDecks] = await db.batch([
    db.prepare(
      `SELECT (SELECT COUNT(*) FROM matches) AS matches,
              (SELECT COUNT(*) FROM matches WHERE day = ?) AS matches_today,
              (SELECT COUNT(*) FROM clients WHERE matches > 0 OR last_seen > first_seen OR last_seen >= ?) AS clients,
              (SELECT COUNT(*) FROM decks) AS decks`,
    ).bind(today, onlineCutoff),
    db.prepare(
      `SELECT SUM(last_seen >= ?) AS online, SUM(last_seen >= ?) AS d1, SUM(last_seen >= ?) AS d7,
              SUM(last_seen >= ?) AS d30, SUM(first_seen >= ?) AS new_7d
       FROM clients
       WHERE matches > 0 OR last_seen > first_seen OR last_seen >= ?`,
    ).bind(onlineCutoff, nowSec - 86400, nowSec - 7 * 86400, nowSec - 30 * 86400, nowSec - 7 * 86400, onlineCutoff),
    db.prepare(
      `SELECT day, COUNT(*) AS matches, COUNT(DISTINCT client_hash) AS clients
       FROM matches WHERE day >= ? GROUP BY day ORDER BY day`,
    ).bind(d14),
    db.prepare(
      `SELECT fmt, mode, COUNT(*) AS matches FROM matches WHERE day >= ? GROUP BY fmt, mode ORDER BY matches DESC`,
    ).bind(d30),
    db.prepare(
      `SELECT CASE WHEN app_version = '' THEN '?' ELSE app_version END AS version, COUNT(*) AS clients
       FROM clients WHERE last_seen >= ? AND (matches > 0 OR last_seen > first_seen OR last_seen >= ?)
       GROUP BY version ORDER BY clients DESC LIMIT 20`,
    ).bind(nowSec - 30 * 86400, onlineCutoff),
    db.prepare(
      `SELECT hero_class, SUM(games) AS games, SUM(wins) AS wins
       FROM deck_daily WHERE day >= ? GROUP BY hero_class ORDER BY games DESC`,
    ).bind(d7),
    db.prepare(
      `SELECT name, SUM(n) AS n, SUM(CASE WHEN day = ? THEN n ELSE 0 END) AS today
       FROM counters WHERE day >= ? AND day <> '_meta' GROUP BY name ORDER BY name`,
    ).bind(today, d7),
    db.prepare(
      `SELECT fmt, hero_class, deck_signature, SUM(games) AS games, SUM(wins) AS wins
       FROM deck_daily WHERE day >= ? GROUP BY fmt, hero_class, deck_signature
       ORDER BY games DESC LIMIT 15`,
    ).bind(d7),
  ]);

  const downloads = await getDownloads(env, nowSec);
  return {
    generated_at: nowSec,
    downloads_total: downloads,
    totals: totals.results[0],
    active_clients: active.results[0],
    per_day: perDay.results,
    by_format_mode_30d: byFmtMode.results,
    versions_30d: versions.results,
    classes_7d: classes.results,
    counters_7d: counters.results,
    top_decks_7d: topDecks.results,
  };
}

const ADMIN_HTML = `<!doctype html>
<html lang="tr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>Topstone Telemetry Admin</title>
<style>
:root{color-scheme:dark;--bg:#14110f;--card:#1f1a16;--line:#3a3029;--fg:#efe6dc;--mut:#a89a8c;--acc:#e0a040}
*{box-sizing:border-box}body{margin:0;font:14px/1.45 system-ui,Segoe UI,sans-serif;background:var(--bg);color:var(--fg)}
main{max-width:1100px;margin:0 auto;padding:24px}h1{font-size:20px;margin:0 0 16px}h2{font-size:14px;color:var(--mut);margin:0 0 10px;font-weight:600}
.row{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:16px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px}
.k{color:var(--mut);font-size:12px}.v{font-size:24px;font-weight:700;margin-top:2px}
table{width:100%;border-collapse:collapse;font-size:13px}td,th{padding:5px 6px;border-bottom:1px solid var(--line);text-align:left}
th{color:var(--mut);font-weight:500}td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}
.bar{display:flex;align-items:flex-end;gap:4px;height:120px;margin-top:6px}.bar div{flex:1;background:var(--acc);border-radius:3px 3px 0 0;min-height:2px;position:relative}
.bar span{position:absolute;bottom:-18px;left:50%;transform:translateX(-50%);font-size:10px;color:var(--mut);white-space:nowrap}
form{display:flex;gap:8px;margin-bottom:16px}input{flex:1;padding:8px 10px;border-radius:8px;border:1px solid var(--line);background:#0f0c0a;color:var(--fg)}
button{padding:8px 14px;border-radius:8px;border:0;background:var(--acc);color:#1a1208;font-weight:600;cursor:pointer}
.mut{color:var(--mut)}.err{color:#ff8a7a}code{font-size:12px;color:var(--mut)}
</style></head><body><main>
<h1>Topstone Telemetry</h1>
<form id="f"><input id="t" type="password" placeholder="ADMIN_TOKEN" autocomplete="current-password"><button>Yükle</button></form>
<div id="out" class="mut">Token girip "Yükle"ye bas. Token yalnızca bu tarayıcı sekmesinde tutulur.</div>
</main><script>
const $=s=>document.querySelector(s);const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const wr=(w,g)=>g?(w*100/g).toFixed(1)+'%':'-';
const tbl=(cols,rows)=>'<table><tr>'+cols.map(c=>'<th class="'+(c[2]||'')+'">'+c[0]+'</th>').join('')+'</tr>'+(rows.length?rows.map(r=>'<tr>'+cols.map(c=>'<td class="'+(c[2]||'')+'">'+esc(typeof c[1]==='function'?c[1](r):r[c[1]])+'</td>').join('')+'</tr>').join(''):'<tr><td class="mut" colspan="'+cols.length+'">Veri yok</td></tr>')+'</table>';
const stat=(k,v)=>'<div class="card"><div class="k">'+k+'</div><div class="v">'+esc(v??0)+'</div></div>';
async function load(){const tok=sessionStorage.getItem('tk')||'';if(!tok)return;$('#out').textContent='Yükleniyor...';
 try{const r=await fetch('/admin/api/stats',{headers:{Authorization:'Bearer '+tok}});
  if(r.status===401){$('#out').innerHTML='<span class="err">Token hatalı.</span>';return}
  if(!r.ok){$('#out').innerHTML='<span class="err">Hata: '+r.status+'</span>';return}
  const d=await r.json();const t=d.totals,a=d.active_clients;const max=Math.max(1,...d.per_day.map(x=>x.matches));
  $('#out').innerHTML='<div class="row">'+stat('Toplam maç',t.matches)+stat('Bugün maç',t.matches_today)+stat('Toplam kurulum',t.clients)+stat('Şu an çevrimiçi',a.online)+stat('İndirme (GitHub)',d.downloads_total??'-')+stat('Aktif (24s)',a.d1)+stat('Aktif (7g)',a.d7)+stat('Aktif (30g)',a.d30)+stat('Yeni (7g)',a.new_7d)+stat('Deste',t.decks)+'</div>'+
  '<div class="grid">'+
  '<div class="card"><h2>Günlük maç (14 gün)</h2><div class="bar">'+d.per_day.map(x=>'<div title="'+x.day+': '+x.matches+' maç, '+x.clients+' kurulum" style="height:'+(x.matches*100/max)+'%"><span>'+x.day.slice(5)+'</span></div>').join('')+'</div><div style="height:20px"></div></div>'+
  '<div class="card"><h2>Sayaçlar (7 gün)</h2>'+tbl([['Ad','name'],['Bugün','today','n'],['7 gün','n','n']],d.counters_7d)+'</div>'+
  '<div class="card"><h2>Sürümler (aktif, 30 gün)</h2>'+tbl([['Sürüm','version'],['Kurulum','clients','n']],d.versions_30d)+'</div>'+
  '<div class="card"><h2>Format / mod (30 gün)</h2>'+tbl([['Format','fmt'],['Mod','mode'],['Maç','matches','n']],d.by_format_mode_30d)+'</div>'+
  '<div class="card"><h2>Sınıflar (7 gün)</h2>'+tbl([['Sınıf','hero_class'],['Maç','games','n'],['WR',r=>wr(r.wins,r.games),'n']],d.classes_7d)+'</div>'+
  '<div class="card"><h2>En çok oynanan desteler (7 gün)</h2>'+tbl([['Sınıf','hero_class'],['Format','fmt'],['İmza',r=>String(r.deck_signature).slice(0,14)],['Maç','games','n'],['WR',r=>wr(r.wins,r.games),'n']],d.top_decks_7d)+'</div>'+
  '</div><p class="mut" style="margin-top:16px">Oluşturulma: '+new Date(d.generated_at*1000).toLocaleString('tr-TR')+'</p>';
 }catch(e){$('#out').innerHTML='<span class="err">'+esc(e.message)+'</span>'}}
$('#f').onsubmit=e=>{e.preventDefault();sessionStorage.setItem('tk',$('#t').value.trim());$('#t').value='';load()};load();
</script></body></html>`;

// ---------- router ----------

export default {
  async fetch(request, env, ctx) {
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: CORS });
    }

    const url = new URL(request.url);
    const path = url.pathname.replace(/\/+$/, "") || "/";

    try {
      if (request.method === "GET" && path === "/health") {
        return jsonResponse({ ok: true, service: "topstone-telemetry", storage: "d1" });
      }

      if (request.method === "POST" && (path === "/telemetry" || path === "/")) {
        return await handleTelemetry(request, env);
      }

      if (request.method === "POST" && path === "/ping") {
        return await handlePing(request, env);
      }

      if (request.method === "GET" && path === "/stats/public") {
        return await handlePublicStats(env);
      }

      if (request.method === "POST" && path === "/replay") {
        return await handleReplayUpload(request, env, url);
      }

      const mReplay = path.match(/^\/r\/([A-Za-z0-9]{1,32})(\/data)?$/);
      if (request.method === "GET" && mReplay) {
        if (mReplay[2]) return await handleReplayData(mReplay[1], env);
        if (!RE_REPLAY_ID.test(mReplay[1])) return jsonResponse({ ok: false, error: "Not found" }, 404);
        return replayViewerResponse();
      }

      if (request.method === "GET" && path === "/meta") {
        return await handleMeta(url, env, ctx);
      }

      if (path === "/admin" && request.method === "GET") {
        return new Response(ADMIN_HTML, {
          headers: {
            "Content-Type": "text/html; charset=utf-8",
            "X-Robots-Tag": "noindex",
            "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'",
          },
        });
      }

      if (path.startsWith("/admin/api/")) {
        if (!env.ADMIN_TOKEN) return jsonResponse({ ok: false, error: "ADMIN_TOKEN not configured" }, 503);
        if (!(await isAdmin(request, env))) return jsonResponse({ ok: false, error: "Unauthorized" }, 401);
        if (request.method === "GET" && path === "/admin/api/stats") {
          return jsonResponse(await adminStats(env), 200, { "Cache-Control": "no-store" });
        }
        if (request.method === "POST" && path === "/admin/api/cleanup") {
          return jsonResponse({ ok: true, deleted: await runCleanup(env) });
        }
        if (request.method === "POST" && path === "/admin/api/import-kv") {
          return jsonResponse(await importLegacyKv(env));
        }
      }

      return jsonResponse({ ok: false, error: "Not found" }, 404);
    } catch (err) {
      return jsonResponse({ ok: false, error: "Internal error" }, 500);
    }
  },

  async scheduled(event, env, ctx) {
    ctx.waitUntil(runCleanup(env));
  },
};

// Exported for local tests only.
export const _internal = { validateMatch, CFG, metaCache };
