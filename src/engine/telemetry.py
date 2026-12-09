import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request
import uuid
from typing import Any, Dict, List, Optional

from src.utils.paths import get_config_path, get_writable_data_path
from src.utils.updater import APP_VERSION
from src.utils.atomic_io import atomic_write_json, load_json_safe


class TelemetryManager:
    """
    Anonymous community match telemetry (on by default, can be disabled in settings or /stats).
    Zero personal identifiers (never collects Battletags, player names, or local file paths).
    """

    SCHEMA_VERSION = 2
    MAX_QUEUE_ITEMS = 200
    BATCH_SIZE = 50  # must not exceed the Worker's MAX_MATCHES_PER_REQUEST
    DEFAULT_ENDPOINT = "https://topstone-telemetry.berkaymhc37.workers.dev/telemetry"

    def __init__(self, queue_file: Optional[str] = None, config_path: Optional[str] = None):
        self.queue_file = queue_file or get_writable_data_path("telemetry_queue.json", seed_from_bundle=False)
        self.config_path = config_path or get_config_path()
        self.lock = threading.RLock()
        # Guards against overlapping flushes (startup flush + end-of-match flush), which used to
        # send the same matches twice and drop newer queued matches.
        self._flush_lock = threading.Lock()
        self._flush_again = False
        os.makedirs(os.path.dirname(self.queue_file), exist_ok=True)
        self._store: Dict[str, Any] = self._load_store()

    def _load_config(self) -> Dict[str, Any]:
        from src.utils.config_store import read_config
        return read_config(self.config_path)

    def _load_store(self) -> Dict[str, Any]:
        d = load_json_safe(self.queue_file, lambda: None, expected_type=dict)
        if isinstance(d, dict):
            d.setdefault("anonymous_id", uuid.uuid4().hex[:16])
            d.setdefault("sent_count", 0)
            d.setdefault("pending", [])
            return d
        return {
            "anonymous_id": uuid.uuid4().hex[:16],
            "sent_count": 0,
            "last_sent_at": 0,
            "pending": [],
        }

    def _save_store(self) -> None:
        try:
            atomic_write_json(self.queue_file, self._store, ensure_ascii=False, separators=(",", ":"))
        except Exception:
            pass

    def is_enabled(self) -> bool:
        cfg = self._load_config()
        tel = cfg.get("telemetry", {})
        if isinstance(tel, dict) and "enabled" in tel:
            return bool(tel.get("enabled"))
        return True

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
