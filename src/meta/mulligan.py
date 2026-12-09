import json
import os
import re
import threading
from typing import Any, Callable, Dict, List, Optional

from src.utils.i18n import t
from src.utils.paths import get_writable_data_path


def _norm_cid(cid: str) -> str:
    s = str(cid or "").strip()
    return s[5:] if s.startswith("CORE_") else s


class MulliganAdvisor:
    """
    Topstone Local + Personal Learning Mulligan Advisor.
    Combines a local mana-curve / synergy / Coin / Quest heuristic model with the
    player's own recorded Mulligan outcomes (Kept% and Winrate Impact per card & deck),
    persisted 100% locally in data/personal_mulligan.json. Zero third-party APIs.
    """

    def __init__(self, card_db, data_file: Optional[str] = None):
        self.card_db = card_db
        self.data_file = data_file or get_writable_data_path("personal_mulligan.json", seed_from_bundle=False)
        self._lock = threading.RLock()
        self._active_deck_key: str = ""
        os.makedirs(os.path.dirname(self.data_file), exist_ok=True)
        self._store: Dict[str, Any] = self._load()

        self.win_condition_cards = {
            "aya, lotus kingpin": {"kept": 99.0, "impact": 10.37},
            "the kingslayers": {"kept": 86.9, "impact": 3.76},
            "time admiral hooktusk": {"kept": 45.2, "impact": 2.27},
            "agent of the old ones": {"kept": 45.2, "impact": 2.04},
            "nightmare lord xavius": {"kept": 45.2, "impact": 1.64},
            "lotus bookie": {"kept": 78.5, "impact": 1.52},
            "shadow of demise": {"kept": 23.3, "impact": 1.26},
            "first portal to argus": {"kept": 94.0, "impact": 5.40},
            "axe of cenarius": {"kept": 91.5, "impact": 4.80},
            "wild growth": {"kept": 92.0, "impact": 4.60},
            "innervate": {"kept": 74.0, "impact": 2.10},
            "raza the chained": {"kept": 96.0, "impact": 6.20},
            "odyn, prime designate": {"kept": 88.0, "impact": 5.10},
            "prince renathal": {"kept": 99.0, "impact": 4.50},
            "sif": {"kept": 92.0, "impact": 5.80},
            "wheel of death": {"kept": 85.0, "impact": 4.20},
        }

    def _load(self) -> Dict[str, Any]:
        if os.path.exists(self.data_file):
            try:
                with open(self.data_file, "r", encoding="utf-8") as f:
                    d = json.load(f)
                if isinstance(d, dict) and isinstance(d.get("decks"), dict):
                    return d
            except Exception:
                pass
        return {"decks": {}}

    def _save(self) -> None:
        try:
            tmp = self.data_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._store, f, ensure_ascii=False, separators=(",", ":"))
            os.replace(tmp, self.data_file)
        except Exception:
            pass

    def set_active_deck(self, deck_key: str) -> None:
        with self._lock:
            self._active_deck_key = str(deck_key or "").strip()

    def record_match_mulligan(
        self,
        deck_key: str,
        offered_cards: List[str],
        kept_cards: List[str],
        is_win: bool,
        opp_class: str = "",
    ) -> None:
        """Records which opening-hand cards were kept vs. mulliganed and whether the match was won."""
        dkey = str(deck_key or self._active_deck_key or "").strip()
        if not dkey or not offered_cards:
            return
        with self._lock:
            decks = self._store.setdefault("decks", {})
            entry = decks.setdefault(dkey, {"games": 0, "wins": 0, "cards": {}})
            entry["games"] = int(entry.get("games", 0)) + 1
            if is_win:
                entry["wins"] = int(entry.get("wins", 0)) + 1

            kept_counts: Dict[str, int] = {}
            for kc in kept_cards or []:
                nk = _norm_cid(kc)
                if nk:
                    kept_counts[nk] = kept_counts.get(nk, 0) + 1

            cards_map = entry.setdefault("cards", {})
            for oc in offered_cards:
                nc = _norm_cid(oc)
                if not nc or nc == "GAME_005":
                    continue
                was_kept = kept_counts.get(nc, 0) > 0
                if was_kept:
                    kept_counts[nc] -= 1
                cs = cards_map.setdefault(nc, {"offered": 0, "kept": 0, "kept_wins": 0, "mull_wins": 0})
                cs["offered"] = int(cs.get("offered", 0)) + 1
                if was_kept:
                    cs["kept"] = int(cs.get("kept", 0)) + 1
                    if is_win:
                        cs["kept_wins"] = int(cs.get("kept_wins", 0)) + 1
                else:
                    if is_win:
                        cs["mull_wins"] = int(cs.get("mull_wins", 0)) + 1

            self._save()

    def sync_live_mulligan(
        self,
        deck_cards: Dict[str, int],
        game_format: str = "STANDARD",
        deckstring: str = "",
    ) -> Optional[Dict[str, Any]]:
        return None

    def sync_live_mulligan_async(
        self,
        deck_cards: Dict[str, int],
        game_format: str = "STANDARD",
        deckstring: str = "",
        on_ready: Optional[Callable[[], None]] = None,
    ) -> bool:
        return False

    def get_live_meta_info(self, opp_class: str = "") -> Dict[str, Any]:
        with self._lock:
            entry = (self._store.get("decks") or {}).get(self._active_deck_key)
            if entry and int(entry.get("games", 0)) >= 1:
                g = int(entry["games"])
                w = int(entry.get("wins", 0))
                wr = round((w / max(1, g)) * 100.0, 1)
                return {
                    "is_live": True,
                    "archetype_name": "Personal Mulligan Data",
                    "games": g,
                    "overall_games": g,
                    "winrate": wr,
                    "format": "Local",
                    "rank": "My Data",
                    "period": f"{g} game{'s' if g != 1 else ''}",
                    "last_updated": "",
                    "using_matchup": False,
                }
        return {
            "is_live": False,
            "archetype_name": "",
            "games": 0,
            "winrate": 0.0,
            "format": "Standard",
            "rank": "Local Model",
            "period": "Curve & Synergy",
            "last_updated": "",
            "using_matchup": False,
        }

    def _resolve_card(self, card_id: str) -> Optional[Dict[str, Any]]:
        if not self.card_db or not card_id:
            return None
        c = self.card_db.get_by_id(card_id)
        if not c:
            if card_id.startswith("CORE_"):
                c = self.card_db.get_by_id(card_id[5:])
            else:
                c = self.card_db.get_by_id("CORE_" + card_id)
        return c

    def evaluate_card(self, card_id: str, opp_class: str = "", has_coin: bool = False) -> Dict[str, Any]:
        cinfo = self._resolve_card(card_id) or {}
        name = cinfo.get("name", card_id)
        clean_name = name.lower().strip()
        cost = cinfo.get("cost", 0) or 0
        ctype = cinfo.get("type", "UNKNOWN")
        text = (cinfo.get("text", "") or "").lower()
        clean_text = re.sub(r"<[^>]+>", "", text).strip()
        rarity = cinfo.get("rarity", "COMMON")

        # 1. Local Curve / Synergy / Win-Condition prior
        found_data = None
        for key, val in self.win_condition_cards.items():
            if key in clean_name or clean_name in key:
                found_data = val
                break

        if found_data:
            kept_pct = found_data["kept"]
            impact = found_data["impact"]
            if has_coin and ("combo" in clean_text or "preparation" in clean_name):
                kept_pct = min(98.0, kept_pct + 12.0)
                impact = impact + 0.8
        elif "quest" in clean_text:
            kept_pct = 99.5
            impact = 8.50
        elif cost == 0:
            if "mana" in clean_text or "coin" in clean_text or "portal" in clean_name:
                kept_pct = 85.0
                impact = 3.20
            else:
                kept_pct = 32.0
                impact = -0.70
        elif cost == 1:
            if ctype == "MINION" or "weapon" in clean_text or "draw" in clean_text:
                kept_pct = 86.0
                impact = 3.10
            else:
                kept_pct = 65.0
                impact = 1.40
        elif cost == 2:
            if ctype == "WEAPON" or "ramp" in clean_text or "coin" in clean_text:
                kept_pct = 82.0
                impact = 2.60
            elif ctype == "MINION":
                kept_pct = 74.0
                impact = 1.60
            elif "combo" in clean_text:
                kept_pct = 38.0 if has_coin else 18.5
                impact = 0.5 if has_coin else -1.80
            elif "damage to all" in clean_text:
                kept_pct = 6.0
                impact = -2.80
            else:
                kept_pct = 48.0
                impact = -0.40
        elif cost == 3:
            if has_coin:
                kept_pct = 68.0
                impact = 1.80
            elif ctype in ("WEAPON", "LOCATION") or "draw" in clean_text:
                kept_pct = 54.0
                impact = 0.60
            elif "destroy" in clean_text or "damage to all" in clean_text:
                kept_pct = 14.0
                impact = -2.10
            else:
                kept_pct = 35.0
                impact = -1.10
        elif cost == 4:
            if has_coin and (ctype == "WEAPON" or "ramp" in clean_text):
                kept_pct = 58.0
                impact = 1.20
            elif rarity == "LEGENDARY":
                kept_pct = 36.0
                impact = 0.40
            else:
                kept_pct = 18.0
                impact = -1.90
        else:
            if rarity == "LEGENDARY" and ("battlecry" in clean_text or "titan" in clean_text):
                kept_pct = 16.0
                impact = 0.20
            else:
                kept_pct = max(2.5, 20.0 - (cost * 2.2))
                impact = max(-4.5, -0.8 - (cost * 0.4))

        # 2. Blend with Personal Mulligan Learning data (smoothly ramps to 100% weight by 8 samples)
        is_personal = False
        nc = _norm_cid(card_id)
        with self._lock:
            entry = (self._store.get("decks") or {}).get(self._active_deck_key)
            if entry and nc in (entry.get("cards") or {}):
                cs = entry["cards"][nc]
                offered = int(cs.get("offered", 0))
                kept = int(cs.get("kept", 0))
                kept_wins = int(cs.get("kept_wins", 0))
                if offered >= 1:
                    is_personal = True
                    w_kept = min(1.0, offered / 6.0)
                    p_kept_pct = (kept / float(offered)) * 100.0
                    kept_pct = (1.0 - w_kept) * kept_pct + w_kept * p_kept_pct

                    deck_games = max(1, int(entry.get("games", 1)))
                    deck_wr = (int(entry.get("wins", 0)) / float(deck_games)) * 100.0
                    if kept >= 2:
                        w_imp = min(1.0, kept / 8.0)
                        kept_wr = (kept_wins / float(kept)) * 100.0
                        p_impact = max(-15.0, min(15.0, kept_wr - deck_wr))
                        impact = (1.0 - w_imp) * impact + w_imp * p_impact

        kept_pct = max(1.0, min(99.9, kept_pct))
        impact = round(impact, 2)

        kept_color = "#34d399" if kept_pct >= 50.0 else "#f87171"
        impact_color = "#34d399" if impact >= 0.0 else "#f87171"
        impact_str = f"+{impact:.2f}" if impact > 0 else (f"{impact:.2f}" if impact < 0 else "0.00")

        return {
            "card_id": card_id,
            "name": name,
            "cost": cost,
            "rarity": rarity,
            "kept_pct": round(kept_pct, 1),
            "kept_str": f"{kept_pct:.1f}%",
            "impact": impact,
            "impact_str": impact_str,
            "kept_color": kept_color,
            "impact_color": impact_color,
            "is_live": is_personal,
            "keep_rate": round(kept_pct, 1),
            "status": "KEEP" if kept_pct >= 50.0 else "REPLACE",
            "color": kept_color,
            "reason": t("meta.high_priority") if kept_pct >= 70.0 else ("Situational" if kept_pct >= 40.0 else "Mulligan Away"),
        }

    def get_deck_mulligan_overview(self, deck_cards: Dict[str, int], opp_class: str = "", has_coin: bool = False) -> List[Dict[str, Any]]:
        """Evaluates every unique card in the deck and sorts by Mulligan Impact descending."""
        evaluated = []
        for cid in deck_cards.keys():
            data = self.evaluate_card(cid, opp_class=opp_class, has_coin=has_coin)
            evaluated.append(data)

        evaluated.sort(key=lambda x: (x["impact"], x["kept_pct"]), reverse=True)
        return evaluated
