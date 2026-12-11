from datetime import datetime, timezone
import json
import re
import time
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from src.cards.deckstrings import DEFAULT_HERO_DBFID, FORMAT_BY_NAME, encode_deckstring

VALID_FORMATS = ("standard", "wild")
VALID_QUEUES = ("ranked", "all")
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

CLASS_DISPLAY = {
    "DEATHKNIGHT": "Death Knight",
    "DEMONHUNTER": "Demon Hunter",
    "DRUID": "Druid",
    "HUNTER": "Hunter",
    "MAGE": "Mage",
    "PALADIN": "Paladin",
    "PRIEST": "Priest",
    "ROGUE": "Rogue",
    "SHAMAN": "Shaman",
    "WARLOCK": "Warlock",
    "WARRIOR": "Warrior",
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

    COMMUNITY_META_URL = "https://topstone-telemetry.berkaymhc37.workers.dev/meta"
    CACHE_TTL_SEC = 180

    def __init__(self, card_db=None, cache_dir: Optional[str] = None):
        self.card_db = card_db
        self.cache_dir = cache_dir
        self._community_cache: Dict[str, Dict[str, Any]] = {}
        self._community_fail_ts = 0.0

    FAIL_BACKOFF_SEC = 60

    @staticmethod
    def _period_to_days(time_period: str) -> int:
        """Maps the UI time filter to the Worker's ?days= window (Worker keeps 60 days)."""
        tp = str(time_period or "").lower()
        if tp == "past-3":
            return 3
        if tp == "past-7":
            return 7
        if tp == "past-20":
            return 20
        if tp == "current-season":
            # Hearthstone ranked seasons follow calendar months (UTC).
            return max(1, datetime.now(timezone.utc).day)
        return 30  # last-patch: patch date unknown server-side, use a 30-day window

    def _fetch_community_meta(self, fmt: str, force_refresh: bool = False, days: int = 30, queue: str = "ranked") -> Optional[Dict[str, Any]]:
        """Fetches live community deck stats from the Cloudflare Worker /meta endpoint with a short TTL cache."""
        now = time.time()
        queue = queue if queue in VALID_QUEUES else "ranked"
        cache_key = f"{fmt}|{int(days)}|{queue}"
        cached = self._community_cache.get(cache_key)
        if not force_refresh and cached and (now - cached.get("ts", 0.0)) < self.CACHE_TTL_SEC:
            return cached.get("data")
        # After a network failure, don't block every UI request on a 3.5s timeout.
        if not force_refresh and (now - self._community_fail_ts) < self.FAIL_BACKOFF_SEC:
            return cached.get("data") if cached else None
        try:
            url = f"{self.COMMUNITY_META_URL}?format={fmt}&days={int(days)}&mode={queue}"
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                    "Accept": "application/json",
                },
            )
            with urllib.request.urlopen(req, timeout=3.5) as resp:
                if 200 <= resp.status < 300:
                    data = json.loads(resp.read().decode("utf-8"))
                    if isinstance(data, dict) and isinstance(data.get("decks"), list):
                        self._community_cache[cache_key] = {"ts": now, "data": data}
                        return data
        except Exception:
            pass
        self._community_fail_ts = now
        return cached.get("data") if cached else None

    def _resolve_card_entry(self, raw_key: Any) -> Tuple[str, Optional[int], Optional[Dict[str, Any]]]:
        s = str(raw_key or "").strip()
        if not s:
            return "", None, None
        cinfo = None
        dbf_id: Optional[int] = None
        if self.card_db:
            if s.isdigit():
                dbf_id = int(s)
                cinfo = self.card_db.get_by_dbfid(dbf_id)
            else:
                cinfo = self.card_db.get_by_id(s)
                if cinfo and cinfo.get("dbfId") is not None:
                    dbf_id = int(cinfo["dbfId"])
        cid = str(cinfo.get("id") if cinfo and cinfo.get("id") else s)
        return cid, dbf_id, cinfo

    @staticmethod
    def _build_key_cards(
        resolved_cards: List[Dict[str, Any]],
        card_infos_by_id: Dict[str, Dict[str, Any]],
        hero_class: str,
    ) -> List[Dict[str, Any]]:
        collectible_cards = []
        for c in resolved_cards:
            info = card_infos_by_id.get(c["card_id"]) or {}
            if not info.get("collectible"):
                continue
            rar = str(c.get("rarity") or "COMMON").upper()
            c_cls = str(info.get("cardClass") or "NEUTRAL").upper()
            collectible_cards.append((
                rar != "LEGENDARY",
                c_cls != hero_class,
                rar != "EPIC",
                -int(c.get("cost") or 0),
                str(c.get("name") or ""),
                c,
            ))
        collectible_cards.sort(key=lambda x: x[:5])
        return [
            {
                "card_id": item[5]["card_id"],
                "name": item[5]["name"],
                "cost": item[5]["cost"],
                "rarity": item[5]["rarity"],
            }
            for item in collectible_cards[:5]
        ]

    MERGE_SIMILARITY = 0.8  # share of cards two lists must have in common to be one archetype

    @staticmethod
    def _card_counts(deck: Dict[str, Any]) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for c in deck.get("cards") or []:
            cid = c.get("card_id")
            if cid:
                out[cid] = out.get(cid, 0) + int(c.get("count", 1) or 1)
        return out

    @classmethod
    def _merge_archetypes(cls, decks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Groups lists of the same class that share >= 80% of their cards. The most-played list
        represents the group (deck code / decklist); games and wins are pooled."""
        order = sorted(decks, key=lambda d: (-int(d.get("total_games", 0) or 0), not d.get("curated")))
        clusters: List[Dict[str, Any]] = []
        for d in order:
            cm = cls._card_counts(d)
            size = sum(cm.values()) or 1
            home = None
            for cl in clusters:
                if cl["hero_class"] != d["hero_class"] or cl.get("format") != d.get("format"):
                    continue
                lm = cl["_counts"]
                shared = sum(min(n, lm.get(cid, 0)) for cid, n in cm.items())
                if shared >= cls.MERGE_SIMILARITY * min(size, sum(lm.values()) or 1):
                    home = cl
                    break
            if home is None:
                cl = dict(d)
                cl["_counts"] = cm
                cl["variants"] = 1
                clusters.append(cl)
                continue
            home["variants"] += 1
            home["total_games"] = int(home.get("total_games", 0) or 0) + int(d.get("total_games", 0) or 0)
            home["total_wins"] = int(home.get("total_wins", 0) or 0) + int(d.get("total_wins", 0) or 0)
            if d.get("curated") and not home.get("curated"):
                home["name"] = d["name"]  # curated archetype names win over inferred ones
                home["curated"] = True
        for cl in clusters:
            g = int(cl.get("total_games", 0) or 0)
            if g > 0:
                cl["winrate"] = round(int(cl.get("total_wins", 0) or 0) * 100.0 / g, 1)
        # Same name on different archetypes: tell them apart by a key card of their own
        by_name: Dict[str, List[Dict[str, Any]]] = {}
        for cl in clusters:
            by_name.setdefault(f'{cl["hero_class"]}|{cl["name"]}', []).append(cl)
        for group in by_name.values():
            if len(group) < 2:
                continue
            first = group[0]["_counts"]
            for cl in group[1:]:
                own = [c for c in (cl.get("cards") or []) if c.get("card_id") not in first]
                own.sort(key=lambda c: (str(c.get("rarity", "")).upper() != "LEGENDARY", -int(c.get("cost", 0) or 0)))
                if own:
                    cl["name"] = f'{cl["name"]} · {str(own[0].get("name", "")).split(",")[0]}'
        for cl in clusters:
            cl.pop("_counts", None)
        return clusters

    @staticmethod
    def _infer_deck_name(
        hero_class: str,
        resolved_cards: List[Dict[str, Any]],
        card_infos_by_id: Dict[str, Dict[str, Any]],
        fallback_predictor,
        game_format: str,
        raw_name: str = "",
    ) -> str:
        rn = str(raw_name or "").strip()
        if rn and not rn.lower().startswith("community "):
            return format_archetype_name(rn)

        cls_display = CLASS_DISPLAY.get(hero_class, hero_class.title())
        dup_count = sum(1 for c in resolved_cards if int(c.get("count", 1) or 1) > 1)

        if fallback_predictor and hasattr(fallback_predictor, "predict"):
            try:
                pred = fallback_predictor.predict(
                    hero_class,
                    [c["card_id"] for c in resolved_cards],
                    game_format=game_format.upper(),
                )
                pname = str((pred or {}).get("predicted_name") or "").strip()
                prate = float((pred or {}).get("match_rate") or 0.0)
                low = pname.lower()
                invalid = any(
                    bad in low
                    for bad in ("tespit ediliyor", "detecting", "analyzing", "unknown", "bilinmeyen")
                )
                highlander_mismatch = ("highlander" in low or "reno" in low) and dup_count > 1
                if pname and prate >= 40.0 and not invalid and not highlander_mismatch:
                    return pname
            except Exception:
                pass

        # Named build-around themes
        theme_rules = [
            ("C'Thun", ("c'thun", "cthun")),
            ("N'Zoth", ("n'zoth", "nzoth")),
            ("Yogg", ("yogg",)),
            ("Starship", ("starship",)),
            ("Imbue", ("imbue",)),
            ("Jade", ("jade", "lotus")),
        ]
        for theme_name, keywords in theme_rules:
            match_cnt = 0
            has_leg = False
            for c in resolved_cards:
                info = card_infos_by_id.get(c["card_id"]) or {}
                txt = f"{c.get('name', '')} {info.get('text', '')}".lower()
                if any(kw in txt for kw in keywords):
                    match_cnt += 1
                    if str(c.get("rarity") or "").upper() == "LEGENDARY":
                        has_leg = True
            if match_cnt >= 2 or has_leg:
                return f"{theme_name} {cls_display}"

        # Quest check
        for c in resolved_cards:
            info = card_infos_by_id.get(c["card_id"]) or {}
            if not info.get("collectible"):
                continue
            if str(c.get("rarity") or "").upper() == "LEGENDARY" and str(info.get("type") or "").upper() == "SPELL":
                mechs = [str(m).upper() for m in (info.get("mechanics") or [])]
                if "QUEST" in mechs or "quest" in str(c.get("name") or "").lower():
                    return f"Quest {cls_display}"

        # Heavy spell check
        spell_copies = sum(
            int(c.get("count", 1) or 1)
            for c in resolved_cards
            if str((card_infos_by_id.get(c["card_id"]) or {}).get("type") or "").upper() == "SPELL"
        )
        if spell_copies >= 20:
            return f"Spell {cls_display}"

        # Tribal check (6+ copies sharing a race)
        race_counts: Dict[str, int] = {}
        for c in resolved_cards:
            info = card_infos_by_id.get(c["card_id"]) or {}
            races = list(info.get("races") or ([] if not info.get("race") else [info["race"]]))
            for r in races:
                ru = str(r).upper()
                if ru and ru not in ("ALL", "INVALID"):
                    race_counts[ru] = race_counts.get(ru, 0) + int(c.get("count", 1) or 1)
        if race_counts:
            top_race, top_cnt = max(race_counts.items(), key=lambda x: x[1])
            if top_cnt >= 6:
                return f"{top_race.title()} {cls_display}"

        # Class-specific collectible Legendary
        class_legs = []
        for c in resolved_cards:
            info = card_infos_by_id.get(c["card_id"]) or {}
            if (
                info.get("collectible")
                and str(c.get("rarity") or "").upper() == "LEGENDARY"
                and str(info.get("cardClass") or "").upper() == hero_class
            ):
                class_legs.append((int(c.get("cost") or 0), str(c.get("name") or "")))
        if class_legs:
            class_legs.sort(key=lambda x: (-x[0], x[1]))
            short_leg = class_legs[0][1].split(",")[0].strip()
            if short_leg:
                return f"{short_leg} {cls_display}"

        if dup_count == 0 and sum(int(c.get("count", 1) or 1) for c in resolved_cards) >= 28:
            return f"Highlander {cls_display}"

        total_copies = sum(int(c.get("count", 1) or 1) for c in resolved_cards) or 1
        avg_cost = sum(int(c.get("cost") or 0) * int(c.get("count", 1) or 1) for c in resolved_cards) / total_copies
        if avg_cost <= 2.7:
            return f"Aggro {cls_display}"
        if avg_cost >= 4.2:
            return f"Control {cls_display}"
        return f"Midrange {cls_display}"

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
        queue: str = "ranked",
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

        if force_refresh and fallback_predictor and hasattr(fallback_predictor, "sync_remote_meta_async"):
            try:
                fallback_predictor.sync_remote_meta_async(max_age_hours=0.0)
            except Exception:
                pass

        qu = str(queue or "ranked").lower().strip()
        if qu not in VALID_QUEUES:
            qu = "ranked"
        community_data = self._fetch_community_meta(fmt, force_refresh=force_refresh, days=self._period_to_days(tp), queue=qu)
        community_decks = (community_data or {}).get("decks") or []
        community_by_sig: Dict[str, Tuple[int, Dict[str, Any]]] = {}
        community_by_cards: Dict[tuple, Tuple[int, Dict[str, Any]]] = {}
        matched_community_ids = set()
        for idx, cd in enumerate(community_decks):
            if not isinstance(cd, dict):
                continue
            cd_cls = str(cd.get("hero_class", "")).upper()
            cd_sig = str(cd.get("deck_signature", "")).strip()
            if cd_cls and cd_sig:
                community_by_sig[f"{cd_cls}:{cd_sig}"] = (idx, cd)
            cd_cards = cd.get("cards") or {}
            if isinstance(cd_cards, dict) and cd_cards:
                resolved_keys = []
                for raw_k, cnt in cd_cards.items():
                    if not cnt:
                        continue
                    cid, _, _ = self._resolve_card_entry(raw_k)
                    if cid:
                        resolved_keys.append((cid, int(cnt)))
                if resolved_keys:
                    community_by_cards[(cd_cls, tuple(sorted(resolved_keys)))] = (idx, cd)

        fb = fallback_predictor.get_meta_explorer_data(game_format=fmt.upper()) if fallback_predictor else {"tier_list": []}
        min_g = int(min_games or 0)
        now_ts = time.time()
        tp_max_age = {"past-3": 3 * 86400, "past-7": 7 * 86400, "past-20": 20 * 86400}.get(tp)
        decks: List[Dict[str, Any]] = []

        # 1. Curated entries (only complete playable decks with >= 28 cards and a deckcode)
        for a in fb.get("tier_list", []):
            if int(a.get("total_cards", 0) or 0) < 28 or not str(a.get("deckcode", "") or "").strip():
                continue
            p_cls = str(a.get("hero_class", "NEUTRAL")).upper()
            if cls_filter != "ALL" and p_cls != cls_filter:
                continue

            cards_list = a.get("cards") or []
            cmap = {c["card_id"]: c["count"] for c in cards_list if c.get("card_id")}

            total_games = 0
            total_wins = 0
            wr_val = float(a.get("winrate_num", 50.0) or 50.0)

            sig_key = f"{p_cls}:{a.get('deck_signature', '')}".strip()
            cards_key = (p_cls, tuple(sorted((str(k), int(v)) for k, v in cmap.items() if v)))
            match = community_by_sig.get(sig_key) or community_by_cards.get(cards_key)
            if match:
                m_idx, m_cd = match
                matched_community_ids.add(m_idx)
                total_games = int(m_cd.get("games", 0) or 0)
                total_wins = int(m_cd.get("wins", 0) or 0)
                if total_games > 0:
                    wr_val = float(m_cd.get("winrate", wr_val) or wr_val)

            name = a.get("name", "Archetype")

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
            enriched_cards = []
            for c in cards_list:
                cid = c.get("card_id", "")
                cnt = int(c.get("count", 1) or 1)
                owned_cnt = collection_mgr.get_owned_count(cid) if collection_mgr and hasattr(collection_mgr, "get_owned_count") else cnt
                enriched_cards.append({**c, "missing": max(0, cnt - owned_cnt)})

            sig_cards = []
            for kc in (a.get("signature_cards") or [])[:5]:
                kcid = kc.get("card_id", "")
                kinfo = self.card_db.get_by_id(kcid) if self.card_db and kcid else None
                sig_cards.append({
                    "card_id": kcid,
                    "name": kc.get("name", kcid),
                    "cost": int(kc.get("cost", 0) or 0),
                    "rarity": str((kinfo or {}).get("rarity") or kc.get("rarity") or "COMMON").upper(),
                })

            decks.append({
                "name": name,
                "hero_class": p_cls,
                "format": a.get("format", fmt.upper()),
                "rank": rk,
                "time_period": tp,
                "winrate": round(wr_val, 1),
                "total_games": total_games,
                "total_wins": total_wins,
                "deckstring": a.get("deckcode", ""),
                "key_cards": sig_cards,
                "cards": enriched_cards,
                "curated": True,
                **dust_info,
            })

        # 2. Live community decks from Cloudflare D1
        for idx, cd in enumerate(community_decks):
            if idx in matched_community_ids or not isinstance(cd, dict):
                continue
            p_cls = str(cd.get("hero_class", "NEUTRAL")).upper()
            if cls_filter != "ALL" and p_cls != cls_filter:
                continue
            if tp_max_age is not None:
                lu = int(cd.get("last_updated", 0) or 0)
                if lu > 0 and (now_ts - lu) > tp_max_age:
                    continue

            total_games = int(cd.get("games", 0) or 0)
            total_wins = int(cd.get("wins", 0) or 0)
            wr_val = float(cd.get("winrate", 50.0) or 50.0)

            cmap: Dict[str, int] = {}
            dbf_map: Dict[int, int] = {}
            card_infos_by_id: Dict[str, Dict[str, Any]] = {}
            resolved_cards: List[Dict[str, Any]] = []
            total_cards_cnt = 0

            for raw_k, raw_cnt in (cd.get("cards") or {}).items():
                cnt = int(raw_cnt or 0)
                if cnt <= 0:
                    continue
                cid, dbf_id, cinfo = self._resolve_card_entry(raw_k)
                if not cid:
                    continue
                total_cards_cnt += cnt
                cmap[cid] = cmap.get(cid, 0) + cnt
                if dbf_id is not None:
                    dbf_map[dbf_id] = dbf_map.get(dbf_id, 0) + cnt
                if cinfo:
                    card_infos_by_id[cid] = cinfo

                rar = str((cinfo or {}).get("rarity") or "FREE").upper()
                cost = int((cinfo or {}).get("cost") or 0)
                cname = str((cinfo or {}).get("name") or cid)
                uncraft = (
                    collection_mgr._is_uncraftable(cinfo)
                    if collection_mgr and hasattr(collection_mgr, "_is_uncraftable")
                    else False
                )
                if uncraft or not collection_mgr:
                    missing_cnt = 0
                else:
                    owned_cnt = collection_mgr.get_owned_count(cid)
                    missing_cnt = max(0, cnt - owned_cnt)

                resolved_cards.append({
                    "card_id": cid,
                    "name": cname,
                    "cost": cost,
                    "rarity": rar,
                    "count": cnt,
                    "missing": missing_cnt,
                })

            if total_cards_cnt < 28:
                continue

            resolved_cards.sort(key=lambda x: (x["cost"], x["name"]))
            name = self._infer_deck_name(
                p_cls,
                resolved_cards,
                card_infos_by_id,
                fallback_predictor,
                fmt,
                raw_name=str(cd.get("name") or ""),
            )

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
            deckstring = ""
            if dbf_map:
                try:
                    hero_dbf = DEFAULT_HERO_DBFID.get(p_cls, 637)
                    fmt_id = FORMAT_BY_NAME.get(fmt, 2)
                    deckstring = encode_deckstring(dbf_map, hero_dbf, fmt_id)
                except Exception:
                    deckstring = ""

            key_cards = self._build_key_cards(resolved_cards, card_infos_by_id, p_cls)

            decks.append({
                "name": name,
                "hero_class": p_cls,
                "format": fmt.upper(),
                "rank": rk,
                "time_period": tp,
                "winrate": round(wr_val, 1),
                "total_games": total_games,
                "total_wins": total_wins,
                "deckstring": deckstring,
                "key_cards": key_cards,
                "cards": resolved_cards,
                **dust_info,
            })

        # Merge near-identical lists into one archetype, then filter on the pooled numbers
        decks = self._merge_archetypes(decks)
        filtered: List[Dict[str, Any]] = []
        for d in decks:
            if d["total_games"] < min_g or d["winrate"] < min_wr:
                continue
            if max_d >= 0 and d.get("missing_dust", 0) > max_d:
                continue
            if q_norm:
                p_cls = d["hero_class"]
                cls_disp = CLASS_DISPLAY.get(p_cls, p_cls).lower()
                match_name = q_norm in d["name"].lower() or q_norm in p_cls.lower() or q_norm in cls_disp
                match_card = any(q_norm in str(c.get("name", "")).lower() for c in d.get("cards") or [])
                if not match_name and not match_card:
                    continue
            filtered.append(d)
        decks = filtered

        sb = str(sort_by or "winrate").lower()
        if sb == "games":
            decks.sort(key=lambda x: (-x["total_games"], -x["winrate"], x["name"]))
        elif sb == "dust":
            decks.sort(key=lambda x: (x["missing_dust"], -x["winrate"], -x["total_games"]))
        elif sb == "completeness":
            decks.sort(key=lambda x: (-x["completeness_pct"], x["missing_dust"], -x["winrate"]))
        elif sb == "total_dust":
            decks.sort(key=lambda x: (x["total_dust"], -x["winrate"], -x["total_games"]))
        else:
            # Reliable decks (10+ games) first; a 3-game 100% deck must not top the tier list
            decks.sort(key=lambda x: (x["total_games"] < 10, -x["winrate"], -x["total_games"], x["name"]))

        total_games_points = sum(int(d.get("total_games", 0) or 0) for d in decks)
        raw_upd = (community_data or {}).get("updated_at") or fb.get("last_updated", "")
        last_upd = ""
        if isinstance(raw_upd, (int, float)) and raw_upd > 0:
            last_upd = datetime.fromtimestamp(int(raw_upd), tz=timezone.utc).isoformat()
        elif isinstance(raw_upd, str) and raw_upd.strip():
            s_upd = raw_upd.strip()
            if s_upd.isdigit() and int(s_upd) > 0:
                last_upd = datetime.fromtimestamp(int(s_upd), tz=timezone.utc).isoformat()
            else:
                last_upd = s_upd

        source_label = "topstone_community_d1" if community_data is not None else "topstone_offline"
        return {
            "source": source_label,
            "format": fmt,
            "rank": rk,
            "time_period": tp,
            "data_points": total_games_points,
            "last_updated": last_upd,
            "total_matching": len(decks),
            "decks": decks[:lim],
        }

    # Alias used by web_server.py (/api/meta/live)
    query_live_decks = get_live_meta
