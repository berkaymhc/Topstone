import json
import os
import re
import urllib.request
from typing import Dict, Any, Optional

DEFAULT_URL = "https://api.hearthstonejson.com/v1/latest/{locale}/cards.json"

class CardDatabase:
    """
    Hearthstone kart veritabanı yönetim sınıfı.
    HearthstoneJSON'dan kartları çeker, yerel diske önbelleğe alır ve
    dbfId / cardId (string) / name üzerinden O(1) hızında arama yapılmasını sağlar.
    Tüm setler, Core, Classic (VAN_), Caverns of Time (WON_), Token ve Forged varyasyonlarını destekler.
    """
    _shared_cards_by_dbfid: Dict[int, Dict[str, Any]] = {}
    _shared_cards_by_id: Dict[str, Dict[str, Any]] = {}
    _shared_cards_by_name: Dict[str, Dict[str, Any]] = {}
    _is_loaded: bool = False

    def __init__(self, cache_file: str = "data/cards.json", locale: str = "enUS"):
        self.cache_file = cache_file
        self.locale = locale
        self.cards_by_dbfid: Dict[int, Dict[str, Any]] = CardDatabase._shared_cards_by_dbfid
        self.cards_by_id: Dict[str, Dict[str, Any]] = CardDatabase._shared_cards_by_id
        self.cards_by_name: Dict[str, Dict[str, Any]] = CardDatabase._shared_cards_by_name
        if not CardDatabase._is_loaded and os.path.exists(self.cache_file):
            self.load()

    def load(self, force_update: bool = False) -> None:
        """Önbellekten yükler, yoksa internetten indirir."""
        if not force_update and CardDatabase._is_loaded and len(CardDatabase._shared_cards_by_id) > 0:
            self.cards_by_dbfid = CardDatabase._shared_cards_by_dbfid
            self.cards_by_id = CardDatabase._shared_cards_by_id
            self.cards_by_name = CardDatabase._shared_cards_by_name
            return

        if force_update or not os.path.exists(self.cache_file):
            self._download()
        else:
            self._read_cache()

    def _download(self) -> None:
        os.makedirs(os.path.dirname(self.cache_file), exist_ok=True)
        url = DEFAULT_URL.format(locale=self.locale)
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) HearthstoneTracker/1.0"}
        )
        print(f"[CardDB] Kartlar indiriliyor: {url}...")
        with urllib.request.urlopen(req, timeout=30) as response:
            content = response.read().decode("utf-8")
            with open(self.cache_file, "w", encoding="utf-8") as f:
                f.write(content)
        self._index(json.loads(content))
        print(f"[CardDB] {len(self.cards_by_dbfid)} kart önbelleğe kaydedildi.")

    def _read_cache(self) -> None:
        with open(self.cache_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        self._index(data)
        print(f"[CardDB] {len(self.cards_by_dbfid)} kart önbellekten yüklendi.")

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
                # Tercihen oynanabilir (collectible) kartları isim indeksinde öncelikli tut
                if norm_name not in self.cards_by_name or card.get("collectible", False):
                    self.cards_by_name[norm_name] = card

        CardDatabase._shared_cards_by_dbfid = self.cards_by_dbfid
        CardDatabase._shared_cards_by_id = self.cards_by_id
        CardDatabase._shared_cards_by_name = self.cards_by_name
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
        # Apostrof tamamen kaldırılmış arama
        norm_no_apos = norm.replace("'", "")
        return self.cards_by_name.get(norm_no_apos)

    def get_by_id(self, card_id: str) -> Optional[Dict[str, Any]]:
        if not card_id:
            return None
        if card_id == "GAME_005" or "COIN" in card_id.upper():
            return {
                "id": card_id,
                "name": "The Coin",
                "cost": 0,
                "type": "SPELL",
                "cardClass": "NEUTRAL",
                "text": "Gain 1 Mana Crystal this turn only."
            }

        # 1. Doğrudan Eşleşme
        c = self.cards_by_id.get(card_id)
        if c:
            return c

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
