# Topstone Community Telemetry Worker (100% Free)

This Cloudflare Worker collects anonymous match summaries from `src/engine/telemetry.py` and serves live community deck winrates (`GET /meta`).

## 5-Minute Setup
1. Create a free [Cloudflare](https://dash.cloudflare.com) account (no credit card required).
2. In `cloudflare-worker/`, run:
   ```powershell
   npx wrangler login
   npx wrangler kv:namespace create TOPSTONE_KV
   ```
3. Copy the `id` printed by Wrangler into `wrangler.toml` (`REPLACE_WITH_YOUR_KV_NAMESPACE_ID`).
4. Deploy:
   ```powershell
   npx wrangler deploy
   ```
5. Wrangler will print your Worker URL (e.g. `https://topstone-telemetry.<your-subdomain>.workers.dev`).
6. Set `"telemetry": { "enabled": true, "endpoint": "https://topstone-telemetry.<your-subdomain>.workers.dev/telemetry" }` in `config.json` (or as the default endpoint in `src/engine/telemetry.py`), and `Queued: 12` will flush to `Sent: 12` automatically!
