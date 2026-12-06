import json
import os
import threading
from typing import Any, Dict, List, Optional

from src.cards.deckstrings import parse_deckstring
from src.utils.paths import get_writable_data_path

CRAFT_COST_BY_RARITY = {
    "COMMON": 40,
    "RARE": 100,
    "EPIC": 400,
    "LEGENDARY": 1600,
    "FREE": 0,
}


class CollectionManager:
    """
    Tracks known owned cards (auto-synced from player's constructed decks + manual edits)
    and computes Missing Cards + Exact Arcane Dust craft cost for any deckstring or card list.
    """

    def __init__(self, card_db, data_file: Optional[str] = None):
        self.card_db = card_db
        self.data_file = data_file or get_writable_data_path("collection.json", seed_from_bundle=False)
        self.lock = threading.RLock()
        os.makedirs(os.path.dirname(self.data_file), exist_ok=True)
        self._store: Dict[str, Any] = self._load()

    def _load(self) -> Dict[str, Any]:
        if os.path.exists(self.data_file):
            try:
                with open(self.data_file, "r", encoding="utf-8") as f:
                    d = json.load(f)
                    if isinstance(d, dict) and isinstance(d.get("owned"), dict):
                        return d
            except Exception:
                pass
        return {"owned": {}, "last_sync": 0}

    def _save(self) -> None:
        try:
            with open(self.data_file, "w", encoding="utf-8") as f:
                json.dump(self._store, f, ensure_ascii=False, separators=(",", ":"))
        except Exception:
            pass

    def _norm_key(self, raw_key: Any) -> str:
        s = str(raw_key or "").strip()
        if not s:
            return ""
        if s.isdigit() and self.card_db:
            c = self.card_db.get_by_dbfid(int(s))
            if c and c.get("id"):
                return str(c["id"])
        return s

    def get_owned_count(self, card_id: str) -> int:
        if not card_id:
            return 0
        owned = self._store.get("owned", {})
        if card_id in owned:
            return int(owned[card_id] or 0)
        alt = card_id[5:] if card_id.startswith("CORE_") else f"CORE_{card_id}"
        return int(owned.get(alt, 0) or 0)

    def set_owned_count(self, card_id: str, count: int) -> None:
        cid = self._norm_key(card_id)
        if not cid:
            return
        with self.lock:
            c = max(0, min(2, int(count)))
            owned = self._store.setdefault("owned", {})
            if c == 0:
                owned.pop(cid, None)
            else:
                owned[cid] = c
            self._save()

    def sync_from_decks(self, decks: List[Dict[str, Any]]) -> Dict[str, int]:
        """Infers minimum guaranteed owned card copies from user's constructed Hearthstone decks."""
        import time

        added = 0
        with self.lock:
            owned = self._store.setdefault("owned", {})
            for d in decks or []:
                cards_map = d.get("cards") or {}
                if not cards_map and d.get("deckstring"):
                    try:
                        cards_map = parse_deckstring(d["deckstring"]).get("cards", {})
                    except Exception:
                        cards_map = {}
                for k, cnt in (cards_map or {}).items():
                    cid = self._norm_key(k)
                    if not cid:
                        continue
                    cur = int(owned.get(cid, 0) or 0)
                    need = max(cur, min(2, int(cnt or 1)))
                    if need > cur:
                        owned[cid] = need
                        added += 1
            self._store["last_sync"] = int(time.time())
            self._save()
        return self.get_summary()

    def get_summary(self) -> Dict[str, Any]:
        with self.lock:
            owned = self._store.get("owned", {})
            return {
                "unique_cards": len(owned),
                "total_copies": sum(int(v or 0) for v in owned.values()),
                "last_sync": int(self._store.get("last_sync", 0)),
            }

    @staticmethod
    def _is_uncraftable(cinfo: Optional[Dict[str, Any]]) -> bool:
        if not cinfo:
            return False
        cset = str(cinfo.get("set", "") or "").upper()
        rarity = str(cinfo.get("rarity", "") or "").upper()
        return rarity == "FREE" or cset in ("CORE", "LEGACY", "VANILLA", "BASIC", "EVENT")

    def analyze_card_map(self, cards_map: Dict[Any, int], deck_name: str = "") -> Dict[str, Any]:
        """Compares required cards against collection and calculates Arcane Dust cost."""
        owned_items: List[Dict[str, Any]] = []
        missing_items: List[Dict[str, Any]] = []
        total_req = 0
        total_owned = 0
        total_dust = 0

        with self.lock:
            for raw_k, req_cnt in (cards_map or {}).items():
                cid = self._norm_key(raw_k)
                req = max(1, int(req_cnt or 1))
                total_req += req
                cinfo = self.card_db.get_by_id(cid) if self.card_db else None
                name = cinfo.get("name", cid) if cinfo else cid
                cost = int(cinfo.get("cost", 0) or 0) if cinfo else 0
                rarity = str(cinfo.get("rarity", "COMMON") if cinfo else "COMMON").upper()
                unit_dust = 0 if self._is_uncraftable(cinfo) else CRAFT_COST_BY_RARITY.get(rarity, 40)

                have = min(req, self.get_owned_count(cid))
                # Free / Core cards are universally available in Standard collection
                if self._is_uncraftable(cinfo):
                    have = req

                miss = max(0, req - have)
                total_owned += have
                item_dust = miss * unit_dust
                total_dust += item_dust

                entry = {
                    "card_id": cid,
                    "name": name,
                    "cost": cost,
                    "rarity": rarity,
                    "required": req,
                    "owned": have,
                    "missing": miss,
                    "unit_dust": unit_dust,
                    "missing_dust": item_dust,
                }
                if miss > 0:
                    missing_items.append(entry)
                else:
                    owned_items.append(entry)

        missing_items.sort(key=lambda x: (-x["missing_dust"], x["cost"], x["name"]))
        owned_items.sort(key=lambda x: (x["cost"], x["name"]))
        pct = round((total_owned / total_req) * 100.0, 1) if total_req > 0 else 100.0
        return {
            "deck_name": deck_name or "Analyzed Deck",
            "total_cards": total_req,
            "owned_cards": total_owned,
            "missing_cards": max(0, total_req - total_owned),
            "completeness_pct": pct,
            "missing_dust": total_dust,
            "missing": missing_items,
            "owned": owned_items,
        }

    def quick_deck_dust(self, cards_map: Dict[Any, int]) -> Dict[str, Any]:
        """Fast Arcane Dust & completeness computation for ranking hundreds of live meta decks."""
        total_req = 0
        total_owned = 0
        total_dust = 0
        missing_dust = 0

        with self.lock:
            owned_dict = self._store.get("owned", {})
            for raw_k, req_cnt in (cards_map or {}).items():
                cid = str(raw_k or "").strip()
                if not cid:
                    continue
                req = max(1, int(req_cnt or 1))
                total_req += req
                cinfo = self.card_db.get_by_id(cid) if self.card_db else None
                rarity = str(cinfo.get("rarity", "COMMON") if cinfo else "COMMON").upper()
                uncraft = self._is_uncraftable(cinfo)
                unit_dust = 0 if uncraft else CRAFT_COST_BY_RARITY.get(rarity, 40)
                total_dust += req * unit_dust

                if uncraft:
                    have = req
                else:
                    raw_have = int(owned_dict.get(cid, 0) or 0)
                    if raw_have == 0:
                        alt = cid[5:] if cid.startswith("CORE_") else f"CORE_{cid}"
                        raw_have = int(owned_dict.get(alt, 0) or 0)
                    have = min(req, raw_have)

                total_owned += have
                missing_dust += max(0, req - have) * unit_dust

        pct = round((total_owned / total_req) * 100.0, 1) if total_req > 0 else 100.0
        return {
            "total_cards": total_req,
            "owned_cards": total_owned,
            "missing_cards": max(0, total_req - total_owned),
            "completeness_pct": pct,
            "total_dust": total_dust,
            "missing_dust": missing_dust,
        }

    def search_cards(self, query: str = "", owned_only: bool = False, limit: int = 40) -> List[Dict[str, Any]]:
        """Searches collectible Hearthstone cards with current owned counts for interactive Collection editing."""
        if not self.card_db:
            return []
        q = str(query or "").strip().lower()
        lim = max(1, min(100, int(limit or 40)))
        results: List[Dict[str, Any]] = []
        seen_names = set()

        with self.lock:
            if owned_only:
                owned_cids = list((self._store.get("owned", {}) or {}).keys())
                candidates = [self.card_db.get_by_id(cid) for cid in owned_cids]
            else:
                candidates = list((getattr(self.card_db, "cards_by_id", {}) or {}).values())

            for c in candidates:
                if not c or not c.get("collectible"):
                    continue
                ctype = str(c.get("type", "") or "").upper()
                if ctype not in ("MINION", "SPELL", "WEAPON", "LOCATION", "HERO"):
                    continue
                if ctype == "HERO" and str(c.get("set", "") or "").upper() == "HERO_SKINS":
                    continue
                cid = str(c.get("id", "") or "")
                name = str(c.get("name", "") or "")
                if not cid or not name:
                    continue
                if q and q not in name.lower() and q not in cid.lower() and q not in str(c.get("cardClass", "")).lower():
                    continue
                norm_n = (name.lower(), str(c.get("cardClass", "")).upper())
                if norm_n in seen_names:
                    continue
                seen_names.add(norm_n)
                rarity = str(c.get("rarity", "COMMON") or "COMMON").upper()
                max_copies = 1 if rarity == "LEGENDARY" else 2
                owned = self.get_owned_count(cid)
                if owned_only and owned <= 0:
                    continue
                results.append({
                    "card_id": cid,
                    "name": name,
                    "cost": int(c.get("cost", 0) or 0),
                    "rarity": rarity,
                    "card_class": str(c.get("cardClass", "NEUTRAL") or "NEUTRAL").upper(),
                    "max_copies": max_copies,
                    "owned": min(max_copies, owned),
                    "uncraftable": self._is_uncraftable(c),
                    "unit_dust": 0 if self._is_uncraftable(c) else CRAFT_COST_BY_RARITY.get(rarity, 40),
                })

        rarity_order = {"LEGENDARY": 0, "EPIC": 1, "RARE": 2, "COMMON": 3, "FREE": 4}
        results.sort(key=lambda x: (-x["owned"], rarity_order.get(x["rarity"], 4), x["cost"], x["name"]))
        return results[:lim]

    def analyze_deckstring(self, deckstring: str, deck_name: str = "") -> Dict[str, Any]:
        parsed = parse_deckstring(deckstring)
        cards = dict(parsed.get("cards", {}) or {})
        for sb in (parsed.get("sideboards") or {}).values():
            for dbfid, cnt in (sb or {}).items():
                cards[dbfid] = cards.get(dbfid, 0) + cnt
        res = self.analyze_card_map(cards, deck_name=deck_name)
        res["format"] = "STANDARD" if parsed.get("is_standard") else "WILD"
        return res
