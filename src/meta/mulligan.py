import re
from typing import Any, Callable, Dict, List, Optional

from src.utils.i18n import t


class MulliganAdvisor:
    """
    Local Heuristic Mulligan Advisor powered by card mana-curve, mechanics, keyword
    synergy, Coin adjustments, and win-condition priors. Runs 100% locally with zero
    third-party tracker API calls.
    """

    def __init__(self, card_db, cache_dir: Optional[str] = None):
        self.card_db = card_db
        self.cache_dir = cache_dir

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

    def sync_live_mulligan(
        self,
        deck_cards: Dict[str, int],
        game_format: str = "STANDARD",
        deckstring: str = "",
    ) -> Optional[Dict[str, Any]]:
        """No-op: Mulligan Advisor runs 100% locally without external stat endpoints."""
        return None

    def sync_live_mulligan_async(
        self,
        deck_cards: Dict[str, int],
        game_format: str = "STANDARD",
        deckstring: str = "",
        on_ready: Optional[Callable[[], None]] = None,
    ) -> bool:
        """No-op: Mulligan Advisor runs 100% locally without external stat endpoints."""
        return False

    def get_live_meta_info(self, opp_class: str = "") -> Dict[str, Any]:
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
            "is_live": False,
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
