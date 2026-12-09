import re
from typing import Any, Dict, List, Optional

VALID_FORMATS = ("standard", "wild", "twist")
VALID_RANKS = ("all", "bronze-gold", "diamond", "legend-diamond", "legend", "top-2000-legend")
VALID_TIME_PERIODS = ("last-patch", "past-3", "past-7", "past-20", "current-season")

CLASS_NORMALIZE = {
    "deathknight": "DEATHKNIGHT",
    "demonhunter": "DEMONHUNTER",
    "druid": "DRUID",
    "hunter": "HUNTER",
    "mage": "MAGE",
    "paladin": "PALADIN",
    "priest": "PRIEST",
    "rogue": "ROGUE",
    "shaman": "SHAMAN",
    "warlock": "WARLOCK",
    "warrior": "WARRIOR",
}

ACRONYM_WORDS = {
    "dk": "DK",
    "dh": "DH",
    "bbu": "BBU",
    "bbb": "BBB",
    "bbr": "BBR",
    "ffu": "FFU",
    "uuu": "UUU",
    "bfu": "BFU",
    "buu": "BUU",
    "ffr": "FFR",
    "otk": "OTK",
    "xl": "XL",
    "cthun": "C'Thun",
    "nzoth": "N'Zoth",
    "yogg": "Yogg",
}


def format_archetype_name(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return "Unknown Archetype"
    if "-" not in s and "_" not in s and any(ch.isupper() for ch in s):
        return s
    parts = [p for p in re.split(r"[-_\s]+", s) if p]
    out = []
    for p in parts:
        pl = p.lower()
        if pl in ACRONYM_WORDS:
            out.append(ACRONYM_WORDS[pl])
        else:
            out.append(p.capitalize())
    return " ".join(out) if out else s


class LiveMetaClient:
    """
    Serves Topstone's curated meta archetypes dataset (from local/Topstone-Releases
    meta_archetypes.json) with filtering, sorting, and CollectionManager dust cost scoring.
    Uses zero third-party tracker APIs.
    """

    def __init__(self, card_db=None, cache_dir: Optional[str] = None):
        self.card_db = card_db
        self.cache_dir = cache_dir

    def get_live_meta(
        self,
        game_format: str = "standard",
        rank: str = "diamond",
        time_period: str = "last-patch",
        hero_class: str = "ALL",
        min_games: int = 0,
        min_winrate: float = 0.0,
        max_dust: Optional[int] = None,
        search_query: str = "",
        sort_by: str = "winrate",
        limit: int = 60,
        force_refresh: bool = False,
        collection_mgr=None,
        fallback_predictor=None,
    ) -> Dict[str, Any]:
        fmt = str(game_format or "standard").lower().strip()
        if fmt not in VALID_FORMATS:
            fmt = "standard"
        rk = str(rank or "diamond").lower().strip()
        if rk not in VALID_RANKS:
            rk = "diamond"
        tp = str(time_period or "last-patch").lower().strip()
        if tp not in VALID_TIME_PERIODS:
            tp = "last-patch"

        cls_filter = str(hero_class or "ALL").upper().strip()
        min_wr = float(min_winrate or 0.0)
        max_d = int(max_dust) if max_dust is not None else -1
        q_norm = str(search_query or "").strip().lower()
        lim = max(1, min(120, int(limit or 60)))

        if not fallback_predictor:
            return {
                "source": "topstone_local",
                "format": fmt,
                "rank": rk,
                "time_period": tp,
                "data_points": 0,
                "last_updated": "",
                "total_matching": 0,
                "decks": [],
            }

        if force_refresh and hasattr(fallback_predictor, "sync_remote_meta_async"):
            try:
                fallback_predictor.sync_remote_meta_async(max_age_hours=0.0)
            except Exception:
                pass

        fb = fallback_predictor.get_meta_explorer_data(game_format=fmt.upper())
        decks: List[Dict[str, Any]] = []
        for a in fb.get("tier_list", []):
            p_cls = str(a.get("hero_class", "NEUTRAL")).upper()
            if cls_filter != "ALL" and p_cls != cls_filter:
                continue
            wr_val = float(a.get("winrate_num", 50.0) or 50.0)
            if wr_val < min_wr:
                continue
            name = a.get("name", "Archetype")
            cards_list = a.get("cards") or []
            if q_norm:
                match_name = q_norm in name.lower() or q_norm in p_cls.lower()
                match_card = any(q_norm in str(c.get("name", "")).lower() for c in cards_list)
                if not match_name and not match_card:
                    continue

            cmap = {c["card_id"]: c["count"] for c in cards_list if c.get("card_id")}
            dust_info = (
                collection_mgr.quick_deck_dust(cmap)
                if collection_mgr and hasattr(collection_mgr, "quick_deck_dust")
                else {
                    "total_dust": 0,
                    "missing_dust": 0,
                    "missing_cards": 0,
                    "owned_cards": sum(cmap.values()),
                    "total_cards": sum(cmap.values()),
                    "completeness_pct": 100.0,
                }
            )
            if max_d >= 0 and dust_info["missing_dust"] > max_d:
                continue

            decks.append({
                "name": name,
                "hero_class": p_cls,
                "format": a.get("format", fmt.upper()),
                "rank": rk,
                "time_period": tp,
                "winrate": round(wr_val, 1),
                "total_games": 0,
                "total_wins": 0,
                "deckstring": a.get("deckcode", ""),
                "key_cards": a.get("signature_cards", [])[:5],
                "cards": cards_list,
                **dust_info,
            })

        sb = str(sort_by or "winrate").lower()
        if sb == "dust":
            decks.sort(key=lambda x: (x["missing_dust"], -x["winrate"]))
        elif sb == "completeness":
            decks.sort(key=lambda x: (-x["completeness_pct"], x["missing_dust"], -x["winrate"]))
        elif sb == "total_dust":
            decks.sort(key=lambda x: (x["total_dust"], -x["winrate"]))
        else:
            decks.sort(key=lambda x: (-x["winrate"], x["name"]))

        return {
            "source": "topstone_curated",
            "format": fmt,
            "rank": rk,
            "time_period": tp,
            "data_points": len(decks),
            "last_updated": str(fb.get("last_updated", "") or ""),
            "total_matching": len(decks),
            "decks": decks[:lim],
        }

    # Alias used by web_server.py (/api/meta/live)
    query_live_decks = get_live_meta
