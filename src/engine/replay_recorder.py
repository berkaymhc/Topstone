import hashlib
import json
import os
import re
import time
from typing import Any, Dict, List, Optional
from src.utils.atomic_io import atomic_write_json


class ReplayRecorder:
    """
    Records compact turn-by-turn Hearthstone match replays as standalone JSON files
    for playback in the local Web Replay Viewer or sharing between players.
    """

    VERSION = 1
    MAX_STORED_REPLAYS = 100
    MAX_FRAMES_PER_MATCH = 450

    def __init__(self, replays_dir: Optional[str] = None):
        if replays_dir:
            self.replays_dir = replays_dir
        else:
            from src.utils.paths import get_writable_data_path
            self.replays_dir = get_writable_data_path("replays", seed_from_bundle=False)
        os.makedirs(self.replays_dir, exist_ok=True)
        self.reset_active_match()

    def reset_active_match(self) -> None:
        self._started_at: float = time.time()
        self._frames: List[Dict[str, Any]] = []
        self._last_sig: Optional[tuple] = None
        self._saved_id: Optional[str] = None
        self._meta: Dict[str, Any] = {
            "game_format": "STANDARD",
            "game_mode": "TOURNAMENT",
            "player": {},
            "opponent": {},
        }

    def start_match(self, state: Any = None) -> None:
        """Initializes replay buffer when CREATE_GAME begins."""
        self.reset_active_match()
        if state:
            self._sync_meta_from_state(state)

    def _sync_meta_from_state(self, state: Any) -> None:
        if not state:
            return
        f_hero = getattr(state, "friendly_hero", {}) or {}
        o_hero = getattr(state, "opponent_hero", {}) or {}
        pred = getattr(state, "prediction", {}) or {}
        self._meta["game_format"] = getattr(state, "game_format", "STANDARD") or "STANDARD"
        self._meta["game_mode"] = getattr(state, "game_mode", "TOURNAMENT") or "TOURNAMENT"
        self._meta["player"] = {
            "name": getattr(state, "friendly_name", "Player") or "Player",
            "hero_class": f_hero.get("class", "UNKNOWN"),
            "hero_card_id": f_hero.get("card_id", ""),
            "deck_name": getattr(state, "deck_name", "") or "Custom Deck",
            "deckstring": getattr(state, "deckstring", "") or "",
            "deck_signature": getattr(state, "deck_signature", "") or "",
        }
        raw_arch = ""
        if isinstance(pred, dict):
            cand_arch = pred.get("predicted_name") or pred.get("archetype") or ""
            if cand_arch and "Tespit Ediliyor" not in cand_arch and "Detecting" not in cand_arch:
                raw_arch = cand_arch
        self._meta["opponent"] = {
            "name": getattr(state, "opponent_name", "Opponent") or "Opponent",
            "hero_class": o_hero.get("class", "UNKNOWN"),
            "hero_card_id": o_hero.get("card_id", ""),
            "archetype": raw_arch,
        }

    def record_event(
        self,
        event_type: str,
        summary: str,
        actor: str = "friendly",
        card_id: str = "",
        target_card_id: str = "",
        board_snapshot: Optional[Dict[str, Any]] = None,
        state: Any = None,
    ) -> None:
        """Appends a concise replay keyframe with current board & hand state."""
        if self._saved_id or len(self._frames) >= self.MAX_FRAMES_PER_MATCH:
            return
        if state:
            self._sync_meta_from_state(state)

        turn = int(getattr(state, "turn", 0) or 0) if state else 0
        active = "friendly"
        if state:
            active = "friendly" if getattr(state, "active_player_id", 0) == getattr(state, "friendly_id", 0) else "opponent"

        dedup_sig = (turn, event_type, actor, card_id, target_card_id, summary)
        if dedup_sig == self._last_sig and event_type != "match_end":
            return
        self._last_sig = dedup_sig

        frame = {
            "step": len(self._frames),
            "turn": turn,
            "active": active,
            "event_type": event_type,
            "summary": summary,
            "actor": actor,
            "card_id": card_id,
            "target_card_id": target_card_id,
            "board": board_snapshot or {},
        }
        self._frames.append(frame)

    def finalize_match(
        self,
        result: str,
        state: Any = None,
        board_snapshot: Optional[Dict[str, Any]] = None,
        created_at_ts: Optional[float] = None,
        duration_sec_override: Optional[int] = None,
    ) -> Optional[str]:
        """Writes completed match replay JSON and returns its replay_id."""
        if self._saved_id:
            return self._saved_id
        if state:
            self._sync_meta_from_state(state)

        if not self._frames and not board_snapshot:
            return None

        res_norm = "WON" if str(result).upper() in ("WON", "WIN") else "LOST"
        game_seed = str(getattr(state, "current_game_seed", "") or "").strip() if state else ""
        if game_seed:
            try:
                for prev in self.list_replays(limit=200):
                    if str(prev.get("game_seed") or "").strip() == game_seed:
                        self._saved_id = prev.get("id")
                        return self._saved_id
            except Exception:
                pass

        self.record_event(
            "match_end",
            f"Match Finished ({res_norm})",
            actor="friendly",
            board_snapshot=board_snapshot,
            state=state,
        )

        now = float(created_at_ts) if created_at_ts else time.time()
        ts_str = time.strftime("%Y%m%d_%H%M%S", time.localtime(now))
        seed_raw = f"{game_seed or now}:{self._meta['player'].get('name')}:{self._meta['opponent'].get('name')}:{len(self._frames)}"
        short_hash = hashlib.sha1(seed_raw.encode("utf-8")).hexdigest()[:6]
        replay_id = f"rpl_{ts_str}_{short_hash}"

        turns = max((f.get("turn", 0) for f in self._frames), default=0)
        eff_dur = int(duration_sec_override) if (duration_sec_override is not None and duration_sec_override > 0) else max(1, int(now - self._started_at))
        payload = {
            "version": self.VERSION,
            "id": replay_id,
            "game_seed": game_seed,
            "play_order": ("COIN" if getattr(state, "has_coin", False) else "FIRST") if state else "",
            "created_at": int(now),
            "duration_sec": eff_dur,
            "game_format": self._meta.get("game_format", "STANDARD"),
            "game_mode": self._meta.get("game_mode", "TOURNAMENT"),
            "result": res_norm,
            "turns": turns,
            "player": dict(self._meta.get("player", {})),
            "opponent": dict(self._meta.get("opponent", {})),
            "frames": list(self._frames),
        }

        target_path = os.path.join(self.replays_dir, f"{replay_id}.json")
        try:
            atomic_write_json(target_path, payload, ensure_ascii=False, separators=(",", ":"))
            if created_at_ts:
                try:
                    os.utime(target_path, (float(created_at_ts), float(created_at_ts)))
                except Exception:
                    pass
            self._saved_id = replay_id
            self._prune_old_replays()
            return replay_id
        except Exception as e:
            print(f"[Replay] Failed to save replay: {e}")
            return None

    def _prune_old_replays(self) -> None:
        try:
            files = [
                os.path.join(self.replays_dir, fn)
                for fn in os.listdir(self.replays_dir)
                if fn.endswith(".json") and fn.startswith("rpl_")
            ]
            if len(files) <= self.MAX_STORED_REPLAYS:
                return
            files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
            for old in files[self.MAX_STORED_REPLAYS:]:
                try:
                    os.remove(old)
                except Exception:
                    pass
        except Exception:
            pass

    MAX_IMPORT_FRAMES = 5000
    _NUMERIC_KEYS = {
        "turn", "cost", "atk", "hp", "health", "attack", "armor", "durability", "count",
        "opponent_hp", "friendly_hp", "opponent_armor", "friendly_armor", "friendly_mana",
        "friendly_max_mana", "opponent_mana", "opponent_max_mana", "opponent_deck_size",
        "friendly_deck_size", "hand_size", "deck_size", "entity_id", "created_at", "duration_sec",
    }

    @classmethod
    def _sanitize_value(cls, v: Any, depth: int = 0, key: str = "") -> Any:
        if depth > 10:
            return None
        if key in cls._NUMERIC_KEYS and not isinstance(v, (dict, list)):
            try:
                n = float(v)
                if n != n or n in (float("inf"), float("-inf")):
                    return 0
                return int(n) if n == int(n) else round(n, 3)
            except (TypeError, ValueError):
                return 0
        if isinstance(v, bool) or v is None:
            return v
        if isinstance(v, (int, float)):
            return v if v == v and abs(v) < 1e12 else 0
        if isinstance(v, str):
            return v[:2000]
        if isinstance(v, list):
            return [cls._sanitize_value(x, depth + 1) for x in v[:5000]]
        if isinstance(v, dict):
            out = {}
            for i, (k, x) in enumerate(v.items()):
                if i >= 400:
                    break
                ks = str(k)[:64]
                out[ks] = cls._sanitize_value(x, depth + 1, ks)
            return out
        return None

    @staticmethod
    def _sanitize_id(replay_id: str) -> str:
        clean = re.sub(r"[^A-Za-z0-9_-]", "", str(replay_id or ""))
        return clean

    def list_replays(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Returns summary metadata of stored replays sorted newest-first."""
        if not os.path.isdir(self.replays_dir):
            return []
        items: List[Dict[str, Any]] = []
        try:
            files = [
                os.path.join(self.replays_dir, fn)
                for fn in os.listdir(self.replays_dir)
                if fn.endswith(".json")
            ]
            # Newest match first by the time in the name (rpl_[imp_]YYYYMMDD_HHMMSS_x); mtime changes
            # whenever a file is edited and must not reorder the list.
            def _match_time(p):
                m = re.search(r"(\d{8}_\d{6})", os.path.basename(p))
                return m.group(1) if m else time.strftime("%Y%m%d_%H%M%S", time.localtime(os.path.getmtime(p)))
            files.sort(key=_match_time, reverse=True)
            for path in files[:limit]:
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        d = json.load(f)
                    if not isinstance(d, dict) or "frames" not in d:
                        continue
                    items.append({
                        "id": d.get("id") or os.path.splitext(os.path.basename(path))[0],
                        "game_seed": d.get("game_seed", ""),
                        "play_order": d.get("play_order", ""),
                        "created_at": d.get("created_at", int(os.path.getmtime(path))),
                        "duration_sec": d.get("duration_sec", 0),
                        "result": d.get("result", "WON"),
                        "turns": d.get("turns", 0),
                        "game_format": d.get("game_format", "STANDARD"),
                        "game_mode": d.get("game_mode", "TOURNAMENT"),
                        "frame_count": len(d.get("frames", [])),
                        "player": d.get("player", {}),
                        "opponent": d.get("opponent", {}),
                    })
                except Exception:
                    continue
        except Exception:
            pass
        return items

    def load_replay(self, replay_id: str) -> Optional[Dict[str, Any]]:
        clean = self._sanitize_id(replay_id)
        if not clean:
            return None
        path = os.path.join(self.replays_dir, f"{clean}.json")
        if not os.path.exists(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def build_share_payload(self, replay_id: str) -> Optional[Dict[str, Any]]:
        """Copy of a replay that is safe to upload: no BattleTags/player names and no game seed."""
        data = self.load_replay(replay_id)
        if not data or not isinstance(data.get("frames"), list):
            return None
        clean = self._sanitize_value(data)
        clean.pop("game_seed", None)
        p = clean.get("player") if isinstance(clean.get("player"), dict) else {}
        o = clean.get("opponent") if isinstance(clean.get("opponent"), dict) else {}
        clean["player"] = {k: p.get(k, "") for k in ("hero_class", "hero_card_id", "deck_name", "deckstring")}
        clean["opponent"] = {k: o.get(k, "") for k in ("hero_class", "hero_card_id", "archetype")}
        return clean

    def import_replay(self, replay_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Validates and stores a shared Topstone Replay JSON file."""
        if not isinstance(replay_data, dict) or not isinstance(replay_data.get("frames"), list):
            return None
        # Imported files come from other people: keep only plain JSON values with sane sizes,
        # and force numeric fields the viewer renders to numbers.
        replay_data = self._sanitize_value(replay_data, depth=0)
        if not isinstance(replay_data, dict) or not isinstance(replay_data.get("frames"), list):
            return None
        frames = [f for f in replay_data["frames"][: self.MAX_IMPORT_FRAMES] if isinstance(f, dict)]
        if not frames:
            return None
        replay_data["frames"] = frames
        raw_id = self._sanitize_id(str(replay_data.get("id", ""))[:80])
        if not raw_id:
            ts_str = time.strftime("%Y%m%d_%H%M%S", time.localtime())
            short_hash = hashlib.sha1(json.dumps(replay_data.get("frames", [])[:3]).encode("utf-8")).hexdigest()[:6]
            raw_id = f"rpl_imp_{ts_str}_{short_hash}"
        replay_data = dict(replay_data)
        replay_data["id"] = raw_id
        replay_data.setdefault("version", self.VERSION)
        replay_data.setdefault("created_at", int(time.time()))
        # Never overwrite an existing replay with an imported file of the same id.
        base_id = raw_id
        suffix = 1
        while os.path.exists(os.path.join(self.replays_dir, f"{raw_id}.json")):
            suffix += 1
            raw_id = f"{base_id}_imp{suffix}"
        replay_data["id"] = raw_id
        path = os.path.join(self.replays_dir, f"{raw_id}.json")
        try:
            atomic_write_json(path, replay_data, ensure_ascii=False, separators=(",", ":"))
            return {"id": raw_id}
        except Exception:
            return None
