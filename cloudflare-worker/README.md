# Topstone Community Telemetry Worker (Cloudflare Workers + D1, free tier)

Collects anonymous match summaries from `src/engine/telemetry.py` and serves live community
deck winrates (`GET /meta`) to `src/meta/live_meta.py`.

## Endpoints
| Method | Path | Notes |
|---|---|---|
| POST | `/telemetry` | `{"matches":[...]}`, max 50 per request. Returns `accepted`, `duplicates`, `invalid`, `processed`. |
| GET | `/meta` | `?format=standard\|wild&days=1..60&mode=all\|ranked` (default 30 days, all constructed modes). 60 s cache. |
| GET | `/health` | Health check |
| GET | `/admin` | Stats dashboard. Data requires the `ADMIN_TOKEN` secret. |
| GET | `/admin/api/stats` | JSON stats (`Authorization: Bearer <ADMIN_TOKEN>`) |
| POST | `/admin/api/cleanup` | Run retention cleanup now |

## What it guarantees
- **No lost updates:** every match is one row; per-deck daily totals are updated by a SQLite trigger in the same transaction.
- **No double counting:** match id = `sha256(client_hash | game_seed)` (or `match_id`, or legacy fields for old app versions); duplicates are ignored.
- **Validation:** only STANDARD/WILD constructed games (Arena, Brawl and Battlegrounds are rejected), valid class/result, sane card lists, 512 KB body limit.
- **Rate limits:** 300 matches/day per install, 1500/day per IP (hashed). Over the limit -> `429`; the app keeps its queue and retries later.
- **Retention:** daily cron deletes data older than 60 days.

## Setup / deploy
Run these in `cloudflare-worker/`:
```powershell
npx wrangler login
npx wrangler d1 create topstone                     # copy database_id into wrangler.toml
npx wrangler d1 execute topstone --remote --file=schema.sql
npx wrangler secret put ADMIN_TOKEN                 # paste a long random string
npx wrangler deploy
```
Generate a token, e.g. in PowerShell: `[guid]::NewGuid().ToString("N") + [guid]::NewGuid().ToString("N")`

Optional: `npx wrangler secret put IP_SALT` (random string used when hashing IPs for rate limiting).

## Free-tier budget
D1 free: 5M rows read/day, 100k rows written/day. One new match writes roughly 6-8 rows
(match + index + trigger aggregates + deck + counters), so ~12k matches/day fit in the write budget.
`/meta` reads only the daily aggregate table and is cached for 60 s per Worker instance.
