import json
import os
import threading
import time
import urllib.request
import uuid
from typing import Any, Dict, List, Optional

from src.utils.paths import get_config_path, get_writable_data_path
from src.utils.updater import APP_VERSION


class TelemetryManager:
    """
    Opt-in anonymous community match telemetry manager.
    Zero personal identifiers (never collects Battletags, player names, or local file paths).
    """

    SCHEMA_VERSION = 1
    MAX_QUEUE_ITEMS = 200
    DEFAULT_ENDPOINT = "https://topstone-telemetry.berkaymhc37.workers.dev/telemetry"

    def __init__(self, queue_file: Optional[str] = None, config_path: Optional[str] = None):
        self.queue_file = queue_file or get_writable_data_path("telemetry_queue.json", seed_from_bundle=False)
        self.config_path = config_path or get_config_path()
        self.lock = threading.RLock()
        os.makedirs(os.path.dirname(self.queue_file), exist_ok=True)
        self._store: Dict[str, Any] = self._load_store()

    def _load_config(self) -> Dict[str, Any]:
        if os.path.exists(self.config_path):
            try:
                with open(self.config_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        return data
            except Exception:
                pass
        return {}

    def _save_config(self, cfg: Dict[str, Any]) -> None:
        os.makedirs(os.path.dirname(self.config_path), exist_ok=True)
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)

    def _load_store(self) -> Dict[str, Any]:
        if os.path.exists(self.queue_file):
            try:
                with open(self.queue_file, "r", encoding="utf-8") as f:
                    d = json.load(f)
                    if isinstance(d, dict):
                        d.setdefault("anonymous_id", uuid.uuid4().hex[:16])
                        d.setdefault("sent_count", 0)
                        d.setdefault("pending", [])
                        return d
            except Exception:
                pass
        return {
            "anonymous_id": uuid.uuid4().hex[:16],
            "sent_count": 0,
            "last_sent_at": 0,
            "pending": [],
        }

    def _save_store(self) -> None:
        try:
            with open(self.queue_file, "w", encoding="utf-8") as f:
                json.dump(self._store, f, ensure_ascii=False, separators=(",", ":"))
        except Exception:
            pass

    def is_enabled(self) -> bool:
        cfg = self._load_config()
        tel = cfg.get("telemetry", {})
        if isinstance(tel, dict) and "enabled" in tel:
            return bool(tel.get("enabled"))
        return True

    def set_enabled(self, enabled: bool) -> bool:
        with self.lock:
            cfg = self._load_config()
            tel = cfg.setdefault("telemetry", {})
            tel["enabled"] = bool(enabled)
            self._save_config(cfg)
            return bool(tel["enabled"])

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
            "mulligan_kept": [c for c in (getattr(state, "mulligan_cards", []) or []) if c],
            "opponent_played_ids": list(getattr(state, "opponent_played_ids", []) or [])[:40],
            "result": "WON" if str(result).upper() in ("WON", "WIN") else "LOST",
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

        cfg = self._load_config()
        endpoint = str((cfg.get("telemetry") or {}).get("endpoint", "") or self.DEFAULT_ENDPOINT).strip()
        if endpoint.startswith("https://"):
            threading.Thread(target=self._flush_to_endpoint, args=(endpoint,), daemon=True).start()
        return payload

    def flush_pending_async(self) -> None:
        """Flushes any queued telemetry matches in the background (e.g. on app startup)."""
        if not self.is_enabled():
            return
        with self.lock:
            has_pending = bool(self._store.get("pending"))
        if not has_pending:
            return
        cfg = self._load_config()
        endpoint = str((cfg.get("telemetry") or {}).get("endpoint", "") or self.DEFAULT_ENDPOINT).strip()
        if endpoint.startswith("https://"):
            threading.Thread(target=self._flush_to_endpoint, args=(endpoint,), daemon=True).start()

    def _flush_to_endpoint(self, endpoint: str) -> int:
        sent_now = 0
        with self.lock:
            batch = list(self._store.get("pending", []))
        if not batch:
            return 0
        try:
            body = json.dumps({"matches": batch}, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(
                endpoint,
                data=body,
                headers={"Content-Type": "application/json", "User-Agent": f"Topstone/{APP_VERSION}"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                if 200 <= resp.status < 300:
                    sent_now = len(batch)
                    with self.lock:
                        self._store["pending"] = self._store["pending"][sent_now:]
                        self._store["sent_count"] = int(self._store.get("sent_count", 0)) + sent_now
                        self._store["last_sent_at"] = int(time.time())
                        self._save_store()
        except Exception:
            pass
        return sent_now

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
