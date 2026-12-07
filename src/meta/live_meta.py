import gzip
import json
import os
import re
import threading
import time
import urllib.request
from typing import Any, Dict, List, Optional

from src.cards.deckstrings import parse_deckstring
from src.utils.paths import get_writable_data_path

LIVE_META_BASE_URL = "https://static.zerotoheroes.com/api/constructed/stats/decks"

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
    Fetches live hourly Hearthstone constructed meta deck statistics from the open
    ZeroToHeroes / Firestone community telemetry feed (same underlying meta dataset
    shared with HSGuru) with local disk + memory caching and CollectionManager dust scoring.
    """

    CACHE_TTL_SEC = 1800  # 30 minutes

    def __init__(self, card_db=None, cache_dir: Optional[str] = None):
        self.card_db = card_db
        self.cache_dir = cache_dir or get_writable_data_path("live_meta_cache", seed_from_bundle=False)
        os.makedirs(self.cache_dir, exist_ok=True)
        self._mem_cache: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.RLock()

    def _cache_key(self, fmt: str, rank: str, time_period: str) -> str:
        return f"{fmt}_{rank}_{time_period}"

    def _cache_file(self, key: str) -> str:
        return os.path.join(self.cache_dir, f"{key}.json")

    def _fetch_raw_dataset(self, fmt: str, rank: str, time_period: str, force_refresh: bool = False) -> Optional[Dict[str, Any]]:
        key = self._cache_key(fmt, rank, time_period)
        now = time.time()

        with self._lock:
            mem = self._mem_cache.get(key)
            if not force_refresh and mem and (now - mem.get("_fetched_at", 0)) < self.CACHE_TTL_SEC:
                return mem

        cfile = self._cache_file(key)
        if not force_refresh and os.path.exists(cfile):
            try:
                age = now - os.path.getmtime(cfile)
                if age < self.CACHE_TTL_SEC:
                    with open(cfile, "r", encoding="utf-8") as f:
                        disk_data = json.load(f)
                    if isinstance(disk_data, dict) and isinstance(disk_data.get("deckStats"), list):
                        disk_data["_fetched_at"] = os.path.getmtime(cfile)
                        with self._lock:
                            self._mem_cache[key] = disk_data
                        return disk_data
            except Exception:
                pass

        url = f"{LIVE_META_BASE_URL}/{fmt}/{rank}/{time_period}/overview-from-hourly.gz.json"
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "TopstoneTracker/1.4 (+https://github.com/berkaymhc/Topstone-Releases)"},
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read()
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            parsed = json.loads(raw.decode("utf-8"))
            if isinstance(parsed, dict) and isinstance(parsed.get("deckStats"), list):
                parsed["_fetched_at"] = now
                try:
                    tmp = cfile + ".tmp"
                    with open(tmp, "w", encoding="utf-8") as f:
                        json.dump(parsed, f, ensure_ascii=False, separators=(",", ":"))
                    os.replace(tmp, cfile)
                except Exception:
                    pass
                with self._lock:
                    self._mem_cache[key] = parsed
                return parsed
        except Exception:
            pass

        # Fallback to stale disk cache if network fails
        if os.path.exists(cfile):
            try:
                with open(cfile, "r", encoding="utf-8") as f:
                    disk_data = json.load(f)
                if isinstance(disk_data, dict) and isinstance(disk_data.get("deckStats"), list):
                    disk_data["_fetched_at"] = os.path.getmtime(cfile)
                    disk_data["_stale"] = True
                    return disk_data
            except Exception:
                pass
        return None

    def _reconstruct_cards_map(self, raw_deck: Dict[str, Any]) -> Dict[str, int]:
        core = list(raw_deck.get("archetypeCoreCards") or [])
        var = raw_deck.get("cardVariations") or {}
        added = list(var.get("added") or [])
        removed = list(var.get("removed") or [])

        cards_list = core + added
        for rem in removed:
            if rem in cards_list:
                cards_list.remove(rem)

        counts: Dict[str, int] = {}
        for cid in cards_list:
            if cid:
                counts[cid] = counts.get(cid, 0) + 1

        if counts:
            return counts

        # Fallback: decode decklist deckstring directly
        ds = raw_deck.get("decklist") or ""
        if ds:
            try:
                parsed = parse_deckstring(ds)
                for dbfid, cnt in (parsed.get("cards") or {}).items():
                    cinfo = self.card_db.get_by_dbfid(int(dbfid)) if self.card_db else None
                    cid = cinfo.get("id") if cinfo else str(dbfid)
                    if cid:
                        counts[cid] = counts.get(cid, 0) + int(cnt or 1)
                for sb in (parsed.get("sideboards") or {}).values():
                    for dbfid, cnt in (sb or {}).items():
                        cinfo = self.card_db.get_by_dbfid(int(dbfid)) if self.card_db else None
                        cid = cinfo.get("id") if cinfo else str(dbfid)
                        if cid:
                            counts[cid] = counts.get(cid, 0) + int(cnt or 1)
            except Exception:
                pass
        return counts

    def query_live_decks(
        self,
        game_format: str = "standard",
        rank: str = "diamond",
        time_period: str = "last-patch",
        hero_class: str = "ALL",
        min_games: int = 200,
        min_winrate: float = 0.0,
        max_dust: int = -1,
        sort_by: str = "winrate",
        search_query: str = "",
        limit: int = 60,
        force_refresh: bool = False,
        collection_mgr=None,
        fallback_predictor=None,
    ) -> Dict[str, Any]:
        fmt = str(game_format or "standard").lower()
        if fmt not in VALID_FORMATS:
            fmt = "standard"
        rk = str(rank or "diamond").lower()
        if rk not in VALID_RANKS:
            rk = "diamond"
        tp = str(time_period or "last-patch").lower()
        if tp not in VALID_TIME_PERIODS:
            tp = "last-patch"

        cls_filter = str(hero_class or "ALL").upper()
        min_g = max(0, int(min_games or 0))
        min_wr = float(min_winrate or 0.0)
        max_d = int(max_dust) if max_dust is not None else -1
        q_norm = str(search_query or "").strip().lower()
        lim = max(1, min(120, int(limit or 60)))

        raw = self._fetch_raw_dataset(fmt, rk, tp, force_refresh=force_refresh)
        if not raw:
            # Graceful fallback to local ArchetypePredictor when offline
            if fallback_predictor:
                fb = fallback_predictor.get_meta_explorer_data(game_format=fmt.upper())
                fb_decks = []
                for a in fb.get("tier_list", []):
                    wr_val = float(a.get("winrate_num", 50.0) or 50.0)
                    cmap = {c["card_id"]: c["count"] for c in (a.get("cards") or []) if c.get("card_id")}
                    dust_info = collection_mgr.quick_deck_dust(cmap) if collection_mgr else {
                        "total_dust": 0, "missing_dust": 0, "missing_cards": 0, "owned_cards": sum(cmap.values()), "total_cards": sum(cmap.values()), "completeness_pct": 100.0
                    }
                    fb_decks.append({
                        "name": a.get("name", "Archetype"),
                        "hero_class": a.get("hero_class", "NEUTRAL"),
                        "format": a.get("format", fmt.upper()),
                        "rank": rk,
                        "time_period": tp,
                        "winrate": round(wr_val, 1),
                        "total_games": 0,
                        "total_wins": 0,
                        "deckstring": a.get("deckcode", ""),
                        "key_cards": a.get("signature_cards", [])[:5],
                        "cards": a.get("cards", []),
                        **dust_info,
                    })
                return {
                    "source": "local_fallback",
                    "format": fmt,
                    "rank": rk,
                    "time_period": tp,
                    "data_points": 0,
                    "last_updated": "",
                    "total_matching": len(fb_decks),
                    "decks": fb_decks[:lim],
                }
            return {
                "source": "unavailable",
                "format": fmt,
                "rank": rk,
                "time_period": tp,
                "data_points": 0,
                "last_updated": "",
                "total_matching": 0,
                "decks": [],
            }

        raw_decks = raw.get("deckStats") or []
        pre_filtered: List[Dict[str, Any]] = []

        for d in raw_decks:
            games = int(d.get("totalGames", 0) or 0)
            if games < min_g:
                continue
            wr_raw = float(d.get("winrate", 0.0) or 0.0)
            wr_pct = round(wr_raw * 100.0, 2) if wr_raw <= 1.0 else round(wr_raw, 2)
            if wr_pct < min_wr:
                continue
            p_cls = CLASS_NORMALIZE.get(str(d.get("playerClass", "")).lower(), str(d.get("playerClass", "NEUTRAL")).upper())
            if cls_filter != "ALL" and p_cls != cls_filter:
                continue

            arch_name = format_archetype_name(d.get("archetypeName", ""))
            cards_map = self._reconstruct_cards_map(d)

            if q_norm:
                match_name = q_norm in arch_name.lower() or q_norm in p_cls.lower()
                if not match_name and self.card_db:
                    match_card = any(
                        q_norm in str((self.card_db.get_by_id(cid) or {}).get("name", "")).lower()
                        for cid in cards_map.keys()
                    )
                    if not match_card:
                        continue
                elif not match_name:
                    continue

            dust_info = (
                collection_mgr.quick_deck_dust(cards_map)
                if collection_mgr and hasattr(collection_mgr, "quick_deck_dust")
                else {
                    "total_dust": 0,
                    "missing_dust": 0,
                    "missing_cards": 0,
                    "owned_cards": sum(cards_map.values()),
                    "total_cards": sum(cards_map.values()),
                    "completeness_pct": 100.0,
                }
            )
            if max_d >= 0 and dust_info["missing_dust"] > max_d:
                continue

            pre_filtered.append({
                "_raw": d,
                "_cards_map": cards_map,
                "name": arch_name,
                "archetype_id": d.get("archetypeId"),
                "hero_class": p_cls,
                "format": fmt.upper(),
                "rank": rk,
                "time_period": tp,
                "winrate": round(wr_pct, 1),
                "total_games": games,
                "total_wins": int(d.get("totalWins", 0) or 0),
                "deckstring": str(d.get("decklist", "") or ""),
                "last_update": str(d.get("lastUpdate", "") or ""),
                **dust_info,
            })

        # Sort filtered results
        sb = str(sort_by or "winrate").lower()
        if sb == "games":
            pre_filtered.sort(key=lambda x: (-x["total_games"], -x["winrate"]))
        elif sb == "dust":
            pre_filtered.sort(key=lambda x: (x["missing_dust"], -x["winrate"], -x["total_games"]))
        elif sb == "completeness":
            pre_filtered.sort(key=lambda x: (-x["completeness_pct"], x["missing_dust"], -x["winrate"]))
        elif sb == "total_dust":
            pre_filtered.sort(key=lambda x: (x["total_dust"], -x["winrate"]))
        else:
            pre_filtered.sort(key=lambda x: (-x["winrate"], -x["total_games"]))

        total_matching = len(pre_filtered)
        rarity_rank = {"LEGENDARY": 0, "EPIC": 1, "RARE": 2, "COMMON": 3, "FREE": 4}
        decks_out: List[Dict[str, Any]] = []

        for item in pre_filtered[:lim]:
            cmap = item.pop("_cards_map")
            item.pop("_raw", None)
            card_rows = []
            for cid, cnt in cmap.items():
                cinfo = self.card_db.get_by_id(cid) if self.card_db else None
                cname = cinfo.get("name", cid) if cinfo else cid
                ccost = int(cinfo.get("cost", 0) or 0) if cinfo else 0
                crarity = str(cinfo.get("rarity", "COMMON") if cinfo else "COMMON").upper()
                owned = cnt
                if collection_mgr:
                    if collection_mgr._is_uncraftable(cinfo):
                        owned = cnt
                    else:
                        owned = min(cnt, collection_mgr.get_owned_count(cid))
                card_rows.append({
                    "card_id": cid,
                    "name": cname,
                    "cost": ccost,
                    "count": cnt,
                    "rarity": crarity,
                    "owned": owned,
                    "missing": max(0, cnt - owned),
                })

            card_rows.sort(key=lambda c: (c["cost"], c["name"]))
            key_cards = sorted(
                card_rows,
                key=lambda c: (rarity_rank.get(c["rarity"], 4), -c["cost"], c["name"]),
            )[:5]

            item["cards"] = card_rows
            item["key_cards"] = key_cards
            decks_out.append(item)

        return {
            "source": "live_firestone_hsguru",
            "format": fmt,
            "rank": rk,
            "time_period": tp,
            "data_points": int(raw.get("dataPoints", 0) or 0),
            "last_updated": str(raw.get("lastUpdated", "") or ""),
            "stale": bool(raw.get("_stale", False)),
            "total_matching": total_matching,
            "decks": decks_out,
        }
