"""Pack Advisor: ranks card packs by expected value for the player's own collection.

Model (normal, non-golden expansion packs):
- 5 cards per pack, per-card rarity odds as published/measured by the community.
- Duplicate protection (Hearthstone 2022+): while you are missing copies of a rarity in a set,
  every card of that rarity you open is a card you are missing. Once a rarity is complete you
  get duplicates, which are only worth their disenchant value.
- The value of a pack = expected dust you would otherwise spend crafting the cards it gives you.

Topstone reads no game memory, so the collection is only as complete as what was learned from
deck logs or imported. The result therefore includes a "coverage" figure the UI shows as a warning.
"""
from typing import Any, Dict, Iterable, List, Optional

from src.cards.fetcher import STANDARD_EXPANSION_SETS

CARDS_PER_PACK = 5
RARITY_ODDS = {"COMMON": 0.716, "RARE": 0.229, "EPIC": 0.044, "LEGENDARY": 0.011}
CRAFT_COST = {"COMMON": 40, "RARE": 100, "EPIC": 400, "LEGENDARY": 1600}
DISENCHANT = {"COMMON": 5, "RARE": 20, "EPIC": 100, "LEGENDARY": 400}
MAX_COPIES = {"COMMON": 2, "RARE": 2, "EPIC": 2, "LEGENDARY": 1}

# Sets that are sold as expansion packs. Core/Event/Legacy/Vanilla and cosmetic sets are excluded.
NON_PACK_SETS = {
    "CORE", "CORE_HIDDEN", "EVENT", "LEGACY", "VANILLA", "HERO_SKINS", "PATH_OF_ARTHAS",
    "DEMON_HUNTER_INITIATE", "YEAR_OF_THE_DRAGON", "TB", "PLACEHOLDER_202204", "BATTLEGROUNDS",
    "LETTUCE", "MERCENARIES", "WONDERS", "TAVERNS_OF_TIME", "CREDITS", "MISSIONS", "CHEAT",
    # Adventures (no packs)
    "NAXX", "BRM", "LOE", "KARA",
}
STANDARD_PACK_SETS = set(STANDARD_EXPANSION_SETS)
MIN_SET_SIZE = 100  # ignore mini-sets / odd buckets

SET_NAMES = {
    "EXPERT1": "Classic", "GVG": "Goblins vs Gnomes", "TGT": "The Grand Tournament",
    "OG": "Whispers of the Old Gods", "GANGS": "Mean Streets of Gadgetzan", "UNGORO": "Journey to Un'Goro",
    "ICECROWN": "Knights of the Frozen Throne", "LOOTAPALOOZA": "Kobolds & Catacombs", "GILNEAS": "The Witchwood",
    "BOOMSDAY": "The Boomsday Project", "TROLL": "Rastakhan's Rumble", "DALARAN": "Rise of Shadows",
    "ULDUM": "Saviors of Uldum", "DRAGONS": "Descent of Dragons", "BLACK_TEMPLE": "Ashes of Outland",
    "SCHOLOMANCE": "Scholomance Academy", "DARKMOON_FAIRE": "Madness at the Darkmoon Faire",
    "THE_BARRENS": "Forged in the Barrens", "STORMWIND": "United in Stormwind",
    "ALTERAC_VALLEY": "Fractured in Alterac Valley", "THE_SUNKEN_CITY": "Voyage to the Sunken City",
    "REVENDRETH": "Murder at Castle Nathria", "RETURN_OF_THE_LICH_KING": "March of the Lich King",
    "BATTLE_OF_THE_BANDS": "Festival of Legends", "TITANS": "TITANS", "WILD_WEST": "Showdown in the Badlands",
    "WHIZBANGS_WORKSHOP": "Whizbang's Workshop", "ISLAND_VACATION": "Perils in Paradise",
    "SPACE": "The Great Dark Beyond", "EMERALD_DREAM": "Into the Emerald Dream",
    "THE_LOST_CITY": "The Lost City of Un'Goro", "TIME_TRAVEL": "Across the Timeways",
    "CATACLYSM": "Cataclysm", "BE": "Reign of the Black Empire", "ESCAPEFROM_VIOLET_HOLD": "Escape from the Violet Hold",
}


def _iter_cards(card_db) -> Iterable[Dict[str, Any]]:
    cards = getattr(card_db, "cards_by_id", None)
    if isinstance(cards, dict):
        return cards.values()
    return []


def build_pack_advice(card_db, owned_count, standard_only: bool = False,
                      set_names: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """owned_count: callable(card_id) -> int (normal + golden copies, capped later)."""
    per_set: Dict[str, Dict[str, Any]] = {}
    for c in _iter_cards(card_db):
        if not c.get("collectible"):
            continue
        cset = c.get("set") or ""
        rarity = (c.get("rarity") or "").upper()
        if not cset or cset in NON_PACK_SETS or rarity not in RARITY_ODDS:
            continue
        if standard_only and cset not in STANDARD_PACK_SETS:
            continue
        st = per_set.setdefault(cset, {
            "set": cset, "total_cards": 0,
            "rarity": {r: {"total": 0, "missing": 0} for r in RARITY_ODDS},
        })
        cap = MAX_COPIES[rarity]
        have = max(0, min(cap, int(owned_count(c.get("id", "")) or 0)))
        st["total_cards"] += 1
        st["rarity"][rarity]["total"] += cap
        st["rarity"][rarity]["missing"] += cap - have

    rows: List[Dict[str, Any]] = []
    for cset, st in per_set.items():
        if st["total_cards"] < MIN_SET_SIZE:
            continue
        ev = 0.0
        new_cards = 0.0
        total_copies = sum(r["total"] for r in st["rarity"].values())
        missing_copies = sum(r["missing"] for r in st["rarity"].values())
        missing_dust = 0
        for rar, r in st["rarity"].items():
            expected = CARDS_PER_PACK * RARITY_ODDS[rar]
            missing_dust += r["missing"] * CRAFT_COST[rar]
            if r["missing"] > 0:
                ev += expected * CRAFT_COST[rar]
                new_cards += expected
            else:
                ev += expected * DISENCHANT[rar]
        rows.append({
            "set": cset,
            "name": (set_names or SET_NAMES).get(cset) or cset.replace("_", " ").title(),
            "standard": cset in STANDARD_PACK_SETS,
            "owned_pct": round(100.0 * (total_copies - missing_copies) / total_copies, 1) if total_copies else 0.0,
            "missing_copies": missing_copies,
            "missing_dust": missing_dust,
            "missing": {r: v["missing"] for r, v in st["rarity"].items()},
            "expected_new_cards": round(new_cards, 2),
            "expected_value": int(round(ev)),
        })
    rows.sort(key=lambda r: (-r["expected_value"], not r["standard"], -r["missing_dust"]))
    return {"rows": rows, "model": {"odds": RARITY_ODDS, "cards_per_pack": CARDS_PER_PACK}}
