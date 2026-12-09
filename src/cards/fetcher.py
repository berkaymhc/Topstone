import json
import os
import re
import threading
import time
import urllib.request
from typing import Dict, Any, Optional

from src.utils.i18n import get_card_db_locale, t
from src.utils.paths import get_data_dir, get_writable_data_path
from src.utils.atomic_io import atomic_write_text

DEFAULT_URL = "https://api.hearthstonejson.com/v1/latest/{locale}/cards.json"


class CardDatabase:
    """
    Hearthstone card database manager.
    Fetches localized card data from HearthstoneJSON, caches it locally per locale,
    and indexes by dbfId, cardId, and localized card name for O(1) lookup.
    """
    _shared_cards_by_dbfid: Dict[int, Dict[str, Any]] = {}
    _shared_cards_by_id: Dict[str, Dict[str, Any]] = {}
    _shared_cards_by_name: Dict[str, Dict[str, Any]] = {}
    _shared_locale: str = ""
    _is_loaded: bool = False

    def __init__(self, cache_file: str = "data/cards.json", locale: str = "enUS"):
        if not os.path.isabs(cache_file):
            fname = os.path.basename(cache_file)
            cache_file = get_writable_data_path(fname)
        self.base_cache_file = cache_file
        self.locale = get_card_db_locale(locale)
        self.cache_file = self._resolve_cache_file(cache_file, self.locale)
        self.cards_by_dbfid: Dict[int, Dict[str, Any]] = CardDatabase._shared_cards_by_dbfid
        self.cards_by_id: Dict[str, Dict[str, Any]] = CardDatabase._shared_cards_by_id
        self.cards_by_name: Dict[str, Dict[str, Any]] = CardDatabase._shared_cards_by_name
        if (not CardDatabase._is_loaded or CardDatabase._shared_locale != self.locale) and os.path.exists(self.cache_file):
            self.load()

    @staticmethod
    def _resolve_cache_file(base_cache_file: str, card_locale: str) -> str:
        if card_locale == "enUS":
            return base_cache_file
        directory = os.path.dirname(base_cache_file) or get_data_dir()
        return os.path.join(directory, f"cards_{card_locale}.json")

    def switch_locale(self, locale: str, force_update: bool = False) -> None:
        """Switches the active card database to the requested Battle.net locale."""
        new_loc = get_card_db_locale(locale)
        if new_loc == self.locale and CardDatabase._is_loaded and CardDatabase._shared_locale == new_loc and not force_update:
            return
        self.locale = new_loc
        self.cache_file = self._resolve_cache_file(self.base_cache_file, new_loc)
        CardDatabase._is_loaded = False
        self.load(force_update=force_update)

    def load(self, force_update: bool = False) -> None:
        """Loads cards from local cache or downloads from HearthstoneJSON if missing."""
        if (
            not force_update
            and CardDatabase._is_loaded
            and CardDatabase._shared_locale == self.locale
            and len(CardDatabase._shared_cards_by_id) > 0
        ):
            self.cards_by_dbfid = CardDatabase._shared_cards_by_dbfid
            self.cards_by_id = CardDatabase._shared_cards_by_id
            self.cards_by_name = CardDatabase._shared_cards_by_name
            return

        if force_update or not os.path.exists(self.cache_file):
            self._download()
        else:
            self._read_cache()

    def _download(self) -> None:
        os.makedirs(os.path.dirname(self.cache_file) or ".", exist_ok=True)
        url = DEFAULT_URL.format(locale=self.locale)
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) TopstoneTracker/1.0"}
        )
        print(t("console.carddb_downloading", locale=self.locale, url=url))
        with urllib.request.urlopen(req, timeout=30) as response:
            content = response.read().decode("utf-8")
            parsed = json.loads(content)  # validate before replacing the cached copy
            atomic_write_text(self.cache_file, content)
        self._index(parsed)
        print(t("console.carddb_cached", count=len(self.cards_by_dbfid), locale=self.locale))

    def refresh_in_background_if_stale(self, max_age_hours: float = 24.0, force: bool = False, on_updated=None) -> bool:
        """Refreshes cards JSON from HearthstoneJSON in background if cache is missing or older than max_age_hours."""
        if getattr(self, "_refresh_in_flight", False):
            return False
        is_stale = force or not os.path.exists(self.cache_file)
        if not is_stale:
            try:
                age_sec = time.time() - os.path.getmtime(self.cache_file)
                is_stale = age_sec > (float(max_age_hours) * 3600.0)
            except Exception:
                is_stale = True
        if not is_stale:
            return False

        self._refresh_in_flight = True

        def _worker():
            try:
                url = DEFAULT_URL.format(locale=self.locale)
                req = urllib.request.Request(
                    url,
                    headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) TopstoneTracker/1.3"},
                )
                with urllib.request.urlopen(req, timeout=30) as response:
                    content = response.read().decode("utf-8")
                parsed = json.loads(content)
                if isinstance(parsed, list) and len(parsed) > 1000:
                    old_sigs = {
                        cid: (
                            c.get("cost"),
                            c.get("attack"),
                            c.get("health"),
                            c.get("durability"),
                            c.get("armor"),
                            c.get("text"),
                        )
                        for cid, c in self.cards_by_id.items()
                    }
                    os.makedirs(os.path.dirname(self.cache_file) or ".", exist_ok=True)
                    tmp_path = self.cache_file + ".tmp"
                    with open(tmp_path, "w", encoding="utf-8") as f:
                        f.write(content)
                    os.replace(tmp_path, self.cache_file)
                    self._index(parsed)
                    changed_ids = [
                        cid
                        for cid, prev_sig in old_sigs.items()
                        if cid in self.cards_by_id
                        and (
                            self.cards_by_id[cid].get("cost"),
                            self.cards_by_id[cid].get("attack"),
                            self.cards_by_id[cid].get("health"),
                            self.cards_by_id[cid].get("durability"),
                            self.cards_by_id[cid].get("armor"),
                            self.cards_by_id[cid].get("text"),
                        ) != prev_sig
                    ]
                    if changed_ids:
                        try:
                            from src.cards.image_cache import CardImageManager
                            cim = CardImageManager._instance
                            if cim is not None:
                                cim.invalidate_renders(changed_ids, locale=self.locale)
                            else:
                                from src.cards.image_cache import RENDER_DIR
                                loc_dir = os.path.join(RENDER_DIR, self.locale)
                                for cid in changed_ids:
                                    for p in (os.path.join(loc_dir, f"{cid}.png"), os.path.join(RENDER_DIR, f"{cid}.png")):
                                        if os.path.exists(p):
                                            try:
                                                os.remove(p)
                                            except Exception:
                                                pass
                        except Exception:
                            pass
                    if on_updated:
                        on_updated(len(self.cards_by_dbfid))
            except Exception:
                pass
            finally:
                self._refresh_in_flight = False

        threading.Thread(target=_worker, daemon=True).start()
        return True

    def _read_cache(self) -> None:
        with open(self.cache_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        self._index(data)
        print(t("console.carddb_loaded", count=len(self.cards_by_dbfid), locale=self.locale))

    def _index(self, card_list: list) -> None:
        self.cards_by_dbfid.clear()
        self.cards_by_id.clear()
        self.cards_by_name.clear()
        for card in card_list:
            dbf = card.get("dbfId")
            cid = card.get("id")
            name = card.get("name")
            if dbf is not None:
                self.cards_by_dbfid[dbf] = card
            if cid:
                self.cards_by_id[cid] = card
            if name:
                norm_name = name.lower().strip()
                if norm_name not in self.cards_by_name or card.get("collectible", False):
                    self.cards_by_name[norm_name] = card

        CardDatabase._shared_cards_by_dbfid = self.cards_by_dbfid
        CardDatabase._shared_cards_by_id = self.cards_by_id
        CardDatabase._shared_cards_by_name = self.cards_by_name
        CardDatabase._shared_locale = self.locale
        CardDatabase._is_loaded = True

    def get_by_dbfid(self, dbf_id: int) -> Optional[Dict[str, Any]]:
        return self.cards_by_dbfid.get(dbf_id)

    def get_by_name(self, name: str) -> Optional[Dict[str, Any]]:
        if not name:
            return None
        norm = name.lower().replace("’", "'").replace("`", "'").strip()
        c = self.cards_by_name.get(norm)
        if c:
            return c
        norm_no_apos = norm.replace("'", "")
        return self.cards_by_name.get(norm_no_apos)

    def get_by_id(self, card_id: str) -> Optional[Dict[str, Any]]:
        if not card_id:
            return None

        # 1. Direct match (resolves localized Coin name when present in DB)
        c = self.cards_by_id.get(card_id)
        if c:
            return c

        if card_id == "GAME_005" or "COIN" in card_id.upper():
            coin_card = self.cards_by_id.get("GAME_005")
            if coin_card:
                return coin_card
            return {
                "id": card_id,
                "name": "The Coin",
                "cost": 0,
                "type": "SPELL",
                "cardClass": "NEUTRAL",
                "text": "Gain 1 Mana Crystal this turn only."
            }

        # 2. Ön Ek Varyasyonları (CORE_, VAN_, WON_, TB_Champs_, LEG_, TB_)
        prefixes = ["CORE_", "VAN_", "WON_", "TB_Champs_", "LEG_", "TB_"]
        raw_id = card_id
        for pfx in prefixes:
            if card_id.startswith(pfx):
                raw_id = card_id[len(pfx):]
                break

        # Ham kimlik ile ara
        c_raw = self.cards_by_id.get(raw_id)
        if c_raw:
            return c_raw

        # Diğer önekleri deneyerek ara
        for pfx in prefixes:
            alt = self.cards_by_id.get(pfx + raw_id)
            if alt:
                return alt

        # 3. Forged, Token, Mini, Gigantic ve Kopya Eklerini Temizleme
        # Örn: TTN_851t (Resistance Aura), TOY_370m (Mini), TTN_851_FORGED
        token_regex = re.compile(r'(_FORGED|_copy\d*|_tk\d*|tk\d*|_t\d*|t\d*|_m\d*|m\d*|_g\d*|g\d*|_e\d*|e\d*|_c\d*|c\d*|_d\d*)$', re.IGNORECASE)
        m_suf = token_regex.search(card_id)
        if m_suf:
            stripped_id = card_id[:m_suf.start()]
            if stripped_id and stripped_id != card_id:
                base_c = self.cards_by_id.get(stripped_id)
                if not base_c:
                    for pfx in prefixes:
                        alt = self.cards_by_id.get(pfx + stripped_id) or self.cards_by_id.get(stripped_id.replace(pfx, ""))
                        if alt:
                            base_c = alt
                            break
                if base_c:
                    cloned = dict(base_c)
                    cloned["id"] = card_id
                    suf_str = m_suf.group(0).lower()
                    # Miniaturize token (1-mana 1/1)
                    if suf_str.startswith("_m") or suf_str.startswith("m"):
                        cloned["cost"] = 1
                        if cloned.get("type") == "MINION":
                            cloned["attack"] = 1
                            cloned["health"] = 1
                    # Gigantify token (8-mana 8/8)
                    elif suf_str.startswith("_g") or suf_str.startswith("g"):
                        cloned["cost"] = 8
                        if cloned.get("type") == "MINION":
                            cloned["attack"] = 8
                            cloned["health"] = 8
                    return cloned

        return None

    def is_standard_card(self, card_id: str) -> bool:
        """Kartın güncel Standard formatında geçerli olup olmadığını doğrular."""
        if not card_id:
            return False
        STANDARD_SETS = {
            'CORE', 'CORE_HIDDEN', 'EVENT', 'BATTLE_OF_THE_BANDS', 'TITANS', 
            'WILD_WEST', 'WHIZBANGS_WORKSHOP', 'ISLAND_VACATION', 'SPACE', 
            'BE', 'CATACLYSM', 'EMERALD_DREAM', 'ESCAPEFROM_VIOLET_HOLD', 
            'TIME_TRAVEL', 'THE_LOST_CITY'
        }
        c = self.get_by_id(card_id)
        if c and c.get("set") in STANDARD_SETS:
            return True
        return False
