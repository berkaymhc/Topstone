import re
from typing import Any, Dict, List, Optional


CLASS_STAPLE_THREATS: Dict[str, List[Dict[str, Any]]] = {
    "WARRIOR": [
        {"card_id": "CORE_EX1_407", "name": "Brawl", "cost": 5, "kind": "AOE"},
        {"card_id": "CORE_EX1_606", "name": "Shield Block", "cost": 3, "kind": "ARMOR"},
        {"card_id": "CORE_EX1_410", "name": "Shield Slam", "cost": 1, "kind": "REMOVAL"},
    ],
    "MAGE": [
        {"card_id": "CORE_CS2_032", "name": "Flamestrike", "cost": 7, "kind": "AOE"},
        {"card_id": "CORE_CS2_028", "name": "Blizzard", "cost": 6, "kind": "AOE"},
        {"card_id": "CORE_CS2_029", "name": "Fireball", "cost": 4, "kind": "BURST"},
    ],
    "PRIEST": [
        {"card_id": "CORE_EX1_622", "name": "Shadow Word: Death", "cost": 4, "kind": "REMOVAL"},
        {"card_id": "CORE_CS1_112", "name": "Holy Nova", "cost": 3, "kind": "AOE"},
    ],
    "WARLOCK": [
        {"card_id": "CORE_CS2_062", "name": "Hellfire", "cost": 4, "kind": "AOE"},
        {"card_id": "CORE_EX1_302", "name": "Mortal Coil", "cost": 1, "kind": "REMOVAL"},
    ],
    "PALADIN": [
        {"card_id": "CORE_CS2_093", "name": "Consecration", "cost": 3, "kind": "AOE"},
        {"card_id": "CORE_EX1_619", "name": "Equality", "cost": 2, "kind": "AOE"},
    ],
    "ROGUE": [
        {"card_id": "CORE_EX1_129", "name": "Fan of Knives", "cost": 2, "kind": "AOE"},
        {"card_id": "CORE_CS2_072", "name": "Backstab", "cost": 0, "kind": "REMOVAL"},
    ],
    "DRUID": [
        {"card_id": "CORE_CS2_012", "name": "Swipe", "cost": 4, "kind": "AOE"},
    ],
    "SHAMAN": [
        {"card_id": "CORE_EX1_259", "name": "Lightning Storm", "cost": 3, "kind": "AOE"},
        {"card_id": "CORE_EX1_246", "name": "Hex", "cost": 3, "kind": "REMOVAL"},
    ],
    "HUNTER": [
        {"card_id": "CORE_EX1_539", "name": "Kill Command", "cost": 3, "kind": "BURST"},
        {"card_id": "CORE_EX1_611", "name": "Explosive Trap", "cost": 2, "kind": "AOE"},
    ],
    "DEMONHUNTER": [
        {"card_id": "CORE_BT_491", "name": "Chaos Nova", "cost": 5, "kind": "AOE"},
        {"card_id": "CORE_BT_480", "name": "Eyebeam", "cost": 3, "kind": "REMOVAL"},
    ],
    "DEATHKNIGHT": [
        {"card_id": "CORE_RLK_018", "name": "Corpse Explosion", "cost": 5, "kind": "AOE"},
        {"card_id": "CORE_RLK_225", "name": "Blood Boil", "cost": 5, "kind": "AOE"},
    ],
}


class OpponentThreatAdvisor:
    """
    Predicts playable opponent removals, board clears (AOE), and burst threats
    for the opponent's upcoming turn based on mana budget, archetype predictions,
    and already-spent copies.
    """

    def __init__(self, card_db):
        self.card_db = card_db

    @staticmethod
    def _classify_card_text(text: str) -> Optional[str]:
        clean = re.sub(r"<[^>]+>", "", str(text or "")).lower()
        if any(k in clean for k in ("all minions", "all enemies", "all enemy minions")):
            return "AOE"
        if any(k in clean for k in ("destroy a", "destroy all", "silence", "transform")):
            return "REMOVAL"
        if any(k in clean for k in ("charge", "deal", "damage")) and "spell" in clean or "deal $" in clean:
            return "BURST"
        return None

    def get_next_turn_threats(
        self,
        opponent_class: str,
        next_mana: int,
        played_ids: List[str],
        prediction: Optional[Dict[str, Any]] = None,
        max_items: int = 3,
    ) -> Dict[str, Any]:
        cls_u = str(opponent_class or "UNKNOWN").upper()
        mana_cap = max(1, min(10, int(next_mana or 1)))
        played_counts: Dict[str, int] = {}
        for pid in played_ids or []:
            base = str(pid).replace("CORE_", "")
            played_counts[base] = played_counts.get(base, 0) + 1

        candidates: List[Dict[str, Any]] = []
        seen_cids = set()

        # 1. Prioritize predicted archetype likely_unplayed cards first
        for lc in (prediction or {}).get("likely_unplayed", []) or []:
            cid = str(lc.get("card_id", "") or "")
            if not cid or cid in seen_cids:
                continue
            cost = int(lc.get("cost", 0) or 0)
            if cost > mana_cap:
                continue
            cinfo = self.card_db.get_by_id(cid) if self.card_db else None
            kind = self._classify_card_text(cinfo.get("text", "") if cinfo else "")
            if not kind:
                continue
            seen_cids.add(cid.replace("CORE_", ""))
            candidates.append({
                "card_id": cid,
                "name": (cinfo.get("name") if cinfo else None) or lc.get("name", cid),
                "cost": cost,
                "kind": kind,
                "source": "archetype",
            })

        # 2. Supplement with class staple removals/AOE not yet exhausted
        for st in CLASS_STAPLE_THREATS.get(cls_u, []):
            cid = st["card_id"]
            base = cid.replace("CORE_", "")
            if base in seen_cids or played_counts.get(base, 0) >= 2:
                continue
            if st["cost"] > mana_cap:
                continue
            cinfo = self.card_db.get_by_id(cid) if self.card_db else None
            name = cinfo.get("name", st["name"]) if cinfo else st["name"]
            cost = int(cinfo.get("cost", st["cost"]) or st["cost"]) if cinfo else st["cost"]
            if cost > mana_cap:
                continue
            seen_cids.add(base)
            candidates.append({
                "card_id": cid,
                "name": name,
                "cost": cost,
                "kind": st["kind"],
                "source": "class",
            })

        candidates.sort(key=lambda x: (0 if x["source"] == "archetype" else 1, 0 if x["kind"] == "AOE" else 1, -x["cost"]))
        return {
            "next_mana": mana_cap,
            "items": candidates[:max_items],
        }
