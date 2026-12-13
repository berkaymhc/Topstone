import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request
import uuid
from typing import Any, Dict, List, Optional

from src.utils.paths import get_config_path, get_writable_data_path, is_frozen
from src.utils.updater import APP_VERSION
from src.utils.atomic_io import atomic_write_json, load_json_safe
from src.utils.errlog import log_exception


class TelemetryManager:
    """
    Anonymous community match telemetry (on by default, can be disabled in settings or /stats).
    Zero personal identifiers (never collects Battletags, player names, or local file paths).
    """

    SCHEMA_VERSION = 2
    MAX_QUEUE_ITEMS = 200
    BATCH_SIZE = 50  # must not exceed the Worker's MAX_MATCHES_PER_REQUEST
    DEFAULT_ENDPOINT = "https://topstone-telemetry.berkaymhc37.workers.dev/telemetry"
    HEARTBEAT_INTERVAL_SEC = 300  # Worker counts an install as "online" for 11 minutes after a ping
    PUBLIC_STATS_TTL_SEC = 60

    def __init__(self, queue_file: Optional[str] = None, config_path: Optional[str] = None):
        self.queue_file = queue_file or get_writable_data_path("telemetry_queue.json", seed_from_bundle=False)
        self.config_path = config_path or get_config_path()
        self.lock = threading.RLock()
        # Guards against overlapping flushes (startup flush + end-of-match flush), which used to
        # send the same matches twice and drop newer queued matches.
        self._flush_lock = threading.Lock()
        self._flush_again = False
        self._heartbeat_thread: Optional[threading.Thread] = None
        self._heartbeat_stop = threading.Event()
        self._public_stats: Optional[Dict[str, Any]] = None
        self._public_stats_at = 0.0
        self._public_stats_lock = threading.Lock()
        self._downloads: Optional[int] = None
        self._downloads_at = 0.0
        os.makedirs(os.path.dirname(os.path.abspath(self.queue_file)), exist_ok=True)
        self._store: Dict[str, Any] = self._load_store()

    def _load_config(self) -> Dict[str, Any]:
        from src.utils.config_store import read_config
        return read_config(self.config_path)

    def _load_store(self) -> Dict[str, Any]:
        d = load_json_safe(self.queue_file, lambda: None, expected_type=dict)
        if isinstance(d, dict):
            dirty = False
            if not d.get("anonymous_id"):
                d["anonymous_id"] = uuid.uuid4().hex[:16]
                dirty = True
            d.setdefault("sent_count", 0)
            d.setdefault("pending", [])
            if dirty:
                self._store = d
                self._save_store()
            return d
        d = {
            "anonymous_id": uuid.uuid4().hex[:16],
            "sent_count": 0,
            "last_sent_at": 0,
            "pending": [],
        }
        # Persist immediately so the heartbeat (/ping) reuses the same anonymous_id
        # across restarts even before the user finishes their first match.
        self._store = d
        self._save_store()
        return d

    def _save_store(self) -> None:
        try:
            atomic_write_json(self.queue_file, self._store, ensure_ascii=False, separators=(",", ":"))
        except Exception as _e:
            log_exception("telemetry._save_store", _e)

    def is_enabled(self) -> bool:
        cfg = self._load_config()
        tel = cfg.get("telemetry", {})
        if isinstance(tel, dict) and "enabled" in tel:
            return bool(tel.get("enabled"))
        # Packaged builds are opt-out (enabled by default). Dev/source runs and test scripts
        # default to off so local replays/tests don't register as extra users or send duplicate matches.
        return is_frozen()

    def set_enabled(self, enabled: bool) -> bool:
        from src.utils.config_store import update_config

        def _apply(cfg: Dict[str, Any]) -> None:
            tel = cfg.setdefault("telemetry", {})
            if not isinstance(tel, dict):
                tel = cfg["telemetry"] = {}
            tel["enabled"] = bool(enabled)

        with self.lock:
            update_config(_apply, self.config_path)
            return bool(enabled)

    def _hash_seed(self, seed: Any) -> str:
        raw = str(seed or "").strip()
        if not raw:
            return ""
        salt = str(self._store.get("anonymous_id", ""))
        return hashlib.sha256(f"{salt}|{raw}".encode("utf-8")).hexdigest()[:32]

    def build_match_summary(self, state: Any, result: str) -> Dict[str, Any]:
        """Constructs a strictly anonymized summary of a finished match."""
        f_hero = getattr(state, "friendly_hero", {}) or {}
        o_hero = getattr(state, "opponent_hero", {}) or {}
        pred = getattr(state, "prediction", {}) or {}
        deck_cards = getattr(state, "deck_cards_dict", {}) or {}

        cards_compact = {str(k): int(v) for k, v in deck_cards.items() if v}
        raw_arch = ""
        if isinstance(pred, dict):
            cand_arch = pred.get("predicted_name") or pred.get("archetype") or ""
            if cand_arch and "Tespit Ediliyor" not in cand_arch and "Detecting" not in cand_arch:
                raw_arch = cand_arch
        return {
            "schema": self.SCHEMA_VERSION,
            "match_id": uuid.uuid4().hex,
            # Only a hash of the game seed (dedup key), never the raw seed: the raw value is shared by
            # both players of a match and could be used to link two installs.
            "game_seed": self._hash_seed(getattr(state, "current_game_seed", "")),
            "app_version": APP_VERSION,
            "client_hash": self._store.get("anonymous_id", ""),
            "timestamp": int(time.time()),
            "game_format": getattr(state, "game_format", "STANDARD") or "STANDARD",
            "game_mode": getattr(state, "game_mode", "TOURNAMENT") or "TOURNAMENT",
            "friendly_class": str(f_hero.get("class") or "UNKNOWN").upper(),
            "opponent_class": str(o_hero.get("class") or "UNKNOWN").upper(),
            "opponent_archetype": raw_arch,
            "deck_signature": getattr(state, "deck_signature", "") or "",
            "deck_cards": cards_compact,
            "turns": int(getattr(state, "turn", 0) or 0),
            "has_coin": bool(getattr(state, "has_coin", False)),
            "result":"WON" if str(result).upper() in ("WON", "WIN") else "LOST",
        }

    def enqueue_match(self, state: Any, result: str) -> Optional[Dict[str, Any]]:
        """Queues an anonymized match payload if user opted in; optionally posts to configured endpoint."""
        if not self.is_enabled():
            return None
        payload = self.build_match_summary(state, result)
        with self.lock:
            pending: List[Dict[str, Any]] = self._store.setdefault("pending", [])
            pending.append(payload)
            if len(pending) > self.MAX_QUEUE_ITEMS:
                self._store["pending"] = pending[-self.MAX_QUEUE_ITEMS:]
            self._save_store()

        self._start_flush()
        return payload

    def flush_pending_async(self) -> None:
        """Flushes any queued telemetry matches in the background (e.g. on app startup)."""
        if not self.is_enabled():
            return
        with self.lock:
            has_pending = bool(self._store.get("pending"))
        if has_pending:
            self._start_flush()

    def _get_endpoint(self) -> str:
        cfg = self._load_config()
        return str((cfg.get("telemetry") or {}).get("endpoint", "") or self.DEFAULT_ENDPOINT).strip()

    def _service_url(self, path: str) -> str:
        """Builds another Worker URL (e.g. /ping) from the telemetry endpoint's origin."""
        endpoint = self._get_endpoint()
        if not endpoint.startswith("https://"):
            return ""
        from urllib.parse import urlsplit
        parts = urlsplit(endpoint)
        return f"{parts.scheme}://{parts.netloc}{path}"

    # ---------- presence heartbeat (online counter) ----------

    def start_heartbeat(self) -> None:
        """Pings the Worker every few minutes while the app runs (only when telemetry is enabled).
        Sends just the random anonymous id and app version, nothing else."""
        if self._heartbeat_thread and self._heartbeat_thread.is_alive():
            return
        self._heartbeat_stop.clear()
        self._heartbeat_thread = threading.Thread(target=self._heartbeat_loop, name="TelemetryHeartbeat", daemon=True)
        self._heartbeat_thread.start()

    def stop_heartbeat(self) -> None:
        self._heartbeat_stop.set()

    def _heartbeat_loop(self) -> None:
        while not self._heartbeat_stop.is_set():
            try:
                if self.is_enabled():
                    self.send_heartbeat()
            except Exception as e:
                try:
                    from src.utils.errlog import log_exception
                    log_exception("telemetry.heartbeat", e, interval=3600)
                except Exception:
                    pass
            self._heartbeat_stop.wait(self.HEARTBEAT_INTERVAL_SEC)

    def send_heartbeat(self) -> bool:
        url = self._service_url("/ping")
        if not url:
            return False
        body = json.dumps(
            {"client_hash": self._store.get("anonymous_id", ""), "app_version": APP_VERSION},
            separators=(",", ":"),
        ).encode("utf-8")
        req = urllib.request.Request(
            url, data=body, method="POST",
            headers={"Content-Type": "application/json", "User-Agent": f"Topstone/{APP_VERSION}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                return 200 <= resp.status < 300
        except Exception:
            return False

    # ---------- shareable replay links ----------

    def share_replay(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Uploads an already sanitized replay (see ReplayRecorder.build_share_payload) and returns
        {"ok": True, "url": ...}. This is an explicit user action, so it works with telemetry off."""
        import gzip
        url = self._service_url("/replay")
        if not url:
            return {"ok": False, "error": "no_service"}
        body = gzip.compress(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        req = urllib.request.Request(
            url, data=body, method="POST",
            headers={"Content-Type": "application/gzip", "User-Agent": f"Topstone/{APP_VERSION}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read(65536).decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            return {"ok": False, "error": "rate_limited" if e.code == 429 else f"http_{e.code}"}
        except Exception as e:
            log_exception("telemetry.share_replay", e)
            return {"ok": False, "error": "network"}
        share_url = str(data.get("url") or "")
        if not data.get("ok") or not share_url.startswith("https://"):
            return {"ok": False, "error": str(data.get("error") or "invalid_response")[:80]}
        return {"ok": True, "url": share_url, "id": str(data.get("id") or "")[:32]}

    # ---------- public community stats (users / online / downloads) ----------

    def get_public_stats(self, force: bool = False) -> Dict[str, Any]:
        """Returns the Worker's public counters, cached for a minute. Works even with telemetry off
        (it only reads public numbers). On failure returns the last good value with ok=False."""
        with self._public_stats_lock:
            now = time.time()
            if not force and self._public_stats and now - self._public_stats_at < self.PUBLIC_STATS_TTL_SEC:
                return dict(self._public_stats)
            url = self._service_url("/stats/public")
            data: Optional[Dict[str, Any]] = None
            if url:
                req = urllib.request.Request(url, headers={"User-Agent": f"Topstone/{APP_VERSION}"})
                try:
                    with urllib.request.urlopen(req, timeout=6) as resp:
                        if 200 <= resp.status < 300:
                            raw = json.loads(resp.read().decode("utf-8") or "{}")
                            if isinstance(raw, dict) and "users_total" in raw:
                                data = raw
                except Exception:
                    data = None
            if data is None:
                stale = dict(self._public_stats or {})
                stale["ok"] = False
                # Retry sooner than the normal TTL, but not on every request.
                self._public_stats_at = now - self.PUBLIC_STATS_TTL_SEC + 15
                return stale
            keys = ("users_total", "online_now", "active_24h", "active_7d", "matches_total", "downloads_total", "generated_at")
            clean = {k: (int(data[k]) if isinstance(data.get(k), (int, float)) else None) for k in keys}
            if clean["downloads_total"] is None:
                # The Worker's GitHub calls are often rate limited on Cloudflare's shared IPs; ask GitHub
                # directly from this PC instead (cached for 30 min, well under the 60/hour anonymous limit).
                clean["downloads_total"] = self._fetch_downloads_direct()
            clean["ok"] = True
            self._public_stats = clean
            self._public_stats_at = now
            return dict(clean)

    DOWNLOADS_TTL_SEC = 30 * 60

    def _fetch_downloads_direct(self) -> Optional[int]:
        now = time.time()
        if self._downloads_at and now - self._downloads_at < self.DOWNLOADS_TTL_SEC:
            return self._downloads
        self._downloads_at = now
        try:
            from src.utils.updater import DEFAULT_GITHUB_REPO
            total = 0
            for page in range(1, 6):
                req = urllib.request.Request(
                    f"https://api.github.com/repos/{DEFAULT_GITHUB_REPO}/releases?per_page=100&page={page}",
                    headers={"User-Agent": f"Topstone/{APP_VERSION}", "Accept": "application/vnd.github+json"},
                )
                with urllib.request.urlopen(req, timeout=6) as resp:
                    rels = json.loads(resp.read().decode("utf-8") or "[]")
                if not isinstance(rels, list) or not rels:
                    break
                for r in rels:
                    for a in (r.get("assets") or []):
                        name = str(a.get("name") or "").lower()
                        if name.endswith((".exe", ".zip")):
                            total += int(a.get("download_count") or 0)
                if len(rels) < 100:
                    break
            self._downloads = total
        except Exception:
            pass  # keep the previous value; network/rate-limit failures are expected here
        return self._downloads

    def _start_flush(self) -> None:
        endpoint = self._get_endpoint()
        if not endpoint.startswith("https://"):
            return
        # If a flush is already running, ask it to do one more pass instead of starting a second one.
        if not self._flush_lock.acquire(blocking=False):
            self._flush_again = True
            return
        threading.Thread(target=self._flush_worker, args=(endpoint,), daemon=True).start()

    def _flush_worker(self, endpoint: str) -> None:
        try:
            while True:
                self._flush_again = False
                self._flush_to_endpoint(endpoint)
                if not self._flush_again:
                    break
        finally:
            self._flush_lock.release()
        # A match may have been queued between the last check and the release.
        if self._flush_again:
            self._start_flush()

    @staticmethod
    def _item_key(item: Dict[str, Any]) -> str:
        mid = item.get("match_id")
        if mid:
            return f"m:{mid}"
        # Legacy (schema 1) items have no match_id.
        return f"l:{item.get('timestamp')}:{item.get('deck_signature')}:{item.get('result')}:{item.get('friendly_class')}"

    def _post_batch(self, endpoint: str, batch: List[Dict[str, Any]]) -> Optional[int]:
        """POSTs one batch. Returns how many leading items the server processed, or None on failure."""
        body = json.dumps({"matches": batch}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=body,
            headers={"Content-Type": "application/json", "User-Agent": f"Topstone/{APP_VERSION}"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                if not (200 <= resp.status < 300):
                    return None
                try:
                    data = json.loads(resp.read().decode("utf-8") or "{}")
                except Exception:
                    data = {}
                processed = data.get("processed") if isinstance(data, dict) else None
                if isinstance(processed, int) and 0 <= processed <= len(batch):
                    return processed
                return len(batch)  # older Worker without "processed"
        except urllib.error.HTTPError:
            return None  # 4xx/5xx/429: keep the queue, retry on next flush
        except Exception:
            return None

    def _flush_to_endpoint(self, endpoint: str) -> int:
        """Sends queued matches in batches; removes exactly the items the server processed."""
        total_sent = 0
        while True:
            with self.lock:
                batch = list(self._store.get("pending", []))[: self.BATCH_SIZE]
            if not batch:
                break
            processed = self._post_batch(endpoint, batch)
            if not processed:
                break
            done = {self._item_key(it) for it in batch[:processed]}
            with self.lock:
                self._store["pending"] = [it for it in self._store.get("pending", []) if self._item_key(it) not in done]
                self._store["sent_count"] = int(self._store.get("sent_count", 0)) + processed
                self._store["last_sent_at"] = int(time.time())
                self._save_store()
            total_sent += processed
            if processed < len(batch):
                break  # server rate limited part of the batch; retry later
        return total_sent

    def clear_queue(self) -> None:
        with self.lock:
            self._store["pending"] = []
            self._save_store()

    def get_status(self) -> Dict[str, Any]:
        with self.lock:
            pending = list(self._store.get("pending", []))
            return {
                "enabled": self.is_enabled(),
                "anonymous_id": self._store.get("anonymous_id", ""),
                "pending_count": len(pending),
                "sent_count": int(self._store.get("sent_count", 0)),
                "last_sent_at": int(self._store.get("last_sent_at", 0)),
                "last_payload_preview": pending[-1] if pending else None,
            }
