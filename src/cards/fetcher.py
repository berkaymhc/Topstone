import email.utils
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Callable, Dict, Any, List, Optional

from src.utils.i18n import get_card_db_locale, t
from src.utils.paths import get_data_dir, get_writable_data_path
from src.utils.atomic_io import atomic_write_json, atomic_write_text, load_json_safe

DEFAULT_URL = "https://api.hearthstonejson.com/v1/latest/{locale}/cards.json"


# Standard rotation 2026 (Year of the Raptor + 2026 sets). Update on every April rotation.
STANDARD_EXPANSION_SETS = {
    'EMERALD_DREAM', 'THE_LOST_CITY', 'TIME_TRAVEL',
    'CATACLYSM', 'BE', 'ESCAPEFROM_VIOLET_HOLD',
}
STANDARD_SETS = {'CORE', 'CORE_HIDDEN', 'EVENT'} | STANDARD_EXPANSION_SETS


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
        self._update_listeners: List[Callable[[int], None]] = []
        self._refresh_lock = threading.Lock()
        self._refresh_in_flight: bool = False
        self._last_update_check_ts: float = 0.0
        if (not CardDatabase._is_loaded or CardDatabase._shared_locale != self.locale) and os.path.exists(self.cache_file):
            self.load()

    def add_update_listener(self, callback: Callable[[int], None]) -> None:
        """Registers a callback invoked with card count whenever the DB refreshes in the background."""
        if callback and callback not in self._update_listeners:
            self._update_listeners.append(callback)

    def _meta_path(self) -> str:
        directory = os.path.dirname(self.cache_file) or get_data_dir()
        return os.path.join(directory, f"cards_meta_{self.locale}.json")

    def _save_http_meta(self, etag: Optional[str], last_modified: Optional[str]) -> None:
        meta: Dict[str, Any] = {}
        if etag:
            meta["etag"] = etag
        if last_modified:
            meta["last_modified"] = last_modified
        if meta:
            try:
                atomic_write_json(self._meta_path(), meta)
            except Exception:
                pass

    def _load_http_meta(self) -> Dict[str, Any]:
        try:
            data = load_json_safe(self._meta_path(), dict)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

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
            self._save_http_meta(response.headers.get("ETag"), response.headers.get("Last-Modified"))
        self._index(parsed)
        print(t("console.carddb_cached", count=len(self.cards_by_dbfid), locale=self.locale))

    def check_for_update_in_background(
        self,
        min_interval_sec: float = 300.0,
        force: bool = False,
        on_updated=None,
    ) -> bool:
        """
        Checks HearthstoneJSON for a newer cards.json using HTTP conditional headers
        (If-None-Match / If-Modified-Since). Returns 304 Not Modified (0 bytes) when
        unchanged, and downloads + re-indexes + syncs renders immediately when a balance
        patch or expansion lands.
        """
        now = time.time()
        with self._refresh_lock:
            if self._refresh_in_flight:
                return False
            if not force and os.path.exists(self.cache_file) and (now - self._last_update_check_ts) < float(min_interval_sec):
                return False
            self._refresh_in_flight = True
            self._last_update_check_ts = now

        def _worker():
            try:
                url = DEFAULT_URL.format(locale=self.locale)
                headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) TopstoneTracker/1.4"}
                if not force and os.path.exists(self.cache_file):
                    meta = self._load_http_meta()
                    etag = meta.get("etag")
                    last_mod = meta.get("last_modified")
                    if etag:
                        headers["If-None-Match"] = str(etag)
                    if last_mod:
                        headers["If-Modified-Since"] = str(last_mod)
                    elif not etag:
                        try:
                            mtime = os.path.getmtime(self.cache_file)
                            headers["If-Modified-Since"] = email.utils.formatdate(mtime, usegmt=True)
                        except OSError:
                            pass

                req = urllib.request.Request(url, headers=headers)
                try:
                    with urllib.request.urlopen(req, timeout=30) as response:
                        content = response.read().decode("utf-8")
                        resp_etag = response.headers.get("ETag")
                        resp_lm = response.headers.get("Last-Modified")
                except urllib.error.HTTPError as e:
                    if e.code == 304:
                        return
                    raise

                parsed = json.loads(content)
                if isinstance(parsed, list) and len(parsed) > 1000:
                    os.makedirs(os.path.dirname(self.cache_file) or ".", exist_ok=True)
                    atomic_write_text(self.cache_file, content)
                    self._save_http_meta(resp_etag, resp_lm)
                    self._index(parsed)
                    print(f"[CardDB] Updated cards database ({len(self.cards_by_dbfid)} cards, locale={self.locale})")
                    self.sync_renders()
                    callbacks = list(self._update_listeners)
                    if on_updated and on_updated not in callbacks:
                        callbacks.append(on_updated)
                    for cb in callbacks:
                        try:
                            cb(len(self.cards_by_dbfid))
                        except Exception:
                            pass
            except Exception:
                pass
            finally:
                with self._refresh_lock:
                    self._refresh_in_flight = False

        threading.Thread(target=_worker, daemon=True, name="carddb-update").start()
        return True

    def refresh_in_background_if_stale(
        self,
        max_age_hours: float = 24.0,
        force: bool = False,
        on_updated=None,
        conditional: bool = True,
    ) -> bool:
        """Refreshes cards JSON from HearthstoneJSON in background.

        When conditional=True (default), always performs a lightweight If-None-Match /
        If-Modified-Since check (rate-limited by min_interval_sec) so balance patches
        are picked up immediately instead of waiting 24 hours.
        """
        if conditional:
            min_interval = 0.0 if (force or float(max_age_hours) <= 0.0) else 300.0
            return self.check_for_update_in_background(
                min_interval_sec=min_interval,
                force=force,
                on_updated=on_updated,
            )
        is_stale = force or not os.path.exists(self.cache_file)
        if not is_stale:
            try:
                age_sec = time.time() - os.path.getmtime(self.cache_file)
                is_stale = age_sec > (float(max_age_hours) * 3600.0)
            except Exception:
                is_stale = True
        if not is_stale:
            return False
        return self.check_for_update_in_background(min_interval_sec=0.0, force=True, on_updated=on_updated)

    def sync_renders(self) -> None:
        """Deletes cached card renders whose card changed (balance patch). Safe to call from any thread."""
        try:
            from src.cards.render_sync import sync_render_cache
            mtime = os.path.getmtime(self.cache_file) if os.path.exists(self.cache_file) else 0.0
            res = sync_render_cache(dict(self.cards_by_id), self.locale, cards_file_mtime=mtime)
            if res.get("changed") or res.get("removed"):
                print(f"[CardDB] Render cache: {len(res['changed'])} changed cards, {res['removed']} renders refreshed")
        except Exception as e:
            from src.utils.errlog import log_exception
            log_exception("fetcher.sync_renders", e)

    def _read_cache(self) -> None:
        with open(self.cache_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        self._index(data)
        print(t("console.carddb_loaded", count=len(self.cards_by_dbfid), locale=self.locale))

    def _index(self, card_list: list) -> None:
        new_dbf: Dict[int, Dict[str, Any]] = {}
        new_id: Dict[str, Dict[str, Any]] = {}
        new_name: Dict[str, Dict[str, Any]] = {}
        for card in card_list:
            dbf = card.get("dbfId")
            cid = card.get("id")
            name = card.get("name")
            if dbf is not None:
                new_dbf[dbf] = card
            if cid:
                new_id[cid] = card
            if name:
                norm_name = name.lower().strip()
                if norm_name not in new_name or card.get("collectible", False):
                    new_name[norm_name] = card

        # Update shared dicts in-place without clearing first so concurrent readers never see empty maps.
        self.cards_by_dbfid.update(new_dbf)
        for k in list(self.cards_by_dbfid.keys()):
            if k not in new_dbf:
                self.cards_by_dbfid.pop(k, None)

        self.cards_by_id.update(new_id)
        for k in list(self.cards_by_id.keys()):
            if k not in new_id:
                self.cards_by_id.pop(k, None)

        self.cards_by_name.update(new_name)
        for k in list(self.cards_by_name.keys()):
            if k not in new_name:
                self.cards_by_name.pop(k, None)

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
        c = self.get_by_id(card_id)
        if c and c.get("set") in STANDARD_SETS:
            return True
        return False
