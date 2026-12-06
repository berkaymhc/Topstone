import os
import re
import shutil
import threading
import time
import urllib.request
from typing import Optional, Callable, Dict, List
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QPixmap

from src.utils.i18n import get_card_db_locale
from src.utils.paths import get_data_dir, get_read_or_writable_data_path

CACHE_ROOT = os.path.join(get_data_dir(), "cache_images")
RENDER_DIR = os.path.join(CACHE_ROOT, "renders")
TILE_DIR = os.path.join(CACHE_ROOT, "tiles")

TILE_URL_TEMPLATES = [
    "https://art.hearthstonejson.com/v1/tiles/{cid}.png",
    "https://wsrv.nl/?url=art.hearthstonejson.com/v1/tiles/{cid}.png",
    "https://images.weserv.nl/?url=art.hearthstonejson.com/v1/tiles/{cid}.png",
    "https://cdn.jsdelivr.net/gh/HearthSim/hs-card-tiles@master/Tiles/{cid}.png",
    "https://raw.githubusercontent.com/HearthSim/hs-card-tiles/master/Tiles/{cid}.png",
]

RENDER_URL_TEMPLATES = [
    "https://art.hearthstonejson.com/v1/render/latest/{locale}/512x/{cid}.png",
    "https://art.hearthstonejson.com/v1/render/latest/{locale}/256x/{cid}.png",
    "https://wsrv.nl/?url=art.hearthstonejson.com/v1/render/latest/{locale}/512x/{cid}.png",
    "https://images.weserv.nl/?url=art.hearthstonejson.com/v1/render/latest/{locale}/512x/{cid}.png",
    "https://wsrv.nl/?url=art.hearthstonejson.com/v1/render/latest/{locale}/256x/{cid}.png",
    "https://art.hearthstonejson.com/v1/render/latest/enUS/512x/{cid}.png",
    "https://art.hearthstonejson.com/v1/256x/{cid}.jpg",
    "https://art.hearthstonejson.com/v1/orig/{cid}.png"
]

class ImageSignals(QObject):
    tile_ready = Signal(str, str)     # card_id, file_path
    render_ready = Signal(str, str)   # card_id, file_path

class CardImageManager:
    """
    Hearthstone kart görsellerini (Render & Tile Art) yöneten, önbelleğe alan ve
    Qt GUI thread'ine güvenli Signal ile aktaran sınıf.
    """
    _instance = None

    def __init__(self):
        self.locale = get_card_db_locale()
        os.makedirs(self._render_dir_for_locale(self.locale), exist_ok=True)
        os.makedirs(TILE_DIR, exist_ok=True)
        self.lock = threading.Lock()
        self.downloading = set()
        self.signals = ImageSignals()
        self.callbacks: Dict[str, List[Callable[[str, str], None]]] = {}
        # GUI thread için yüksek hızlı in-memory QPixmap önbelleği
        self._tile_pixmaps: Dict[str, QPixmap] = {}
        self._render_pixmaps: Dict[str, QPixmap] = {}
        self._preloader_started = False

    def _render_dir_for_locale(self, loc: Optional[str] = None) -> str:
        eff_loc = get_card_db_locale(loc or self.locale)
        return os.path.join(RENDER_DIR, eff_loc)

    def set_locale(self, locale: str) -> None:
        new_loc = get_card_db_locale(locale)
        with self.lock:
            if new_loc == self.locale:
                return
            self.locale = new_loc
            self._render_pixmaps.clear()
        os.makedirs(self._render_dir_for_locale(new_loc), exist_ok=True)

    def invalidate_renders(self, card_ids: List[str], locale: Optional[str] = None) -> int:
        """Removes cached render PNGs and in-memory pixmaps for buffed/nerfed cards."""
        if not card_ids:
            return 0
        removed = 0
        loc_dir = self._render_dir_for_locale(locale or self.locale)
        with self.lock:
            for cid in card_ids:
                for cand in self._get_candidate_ids(cid):
                    self._render_pixmaps.pop(cand, None)
                    for path in (
                        os.path.join(loc_dir, f"{cand}.png"),
                        os.path.join(RENDER_DIR, f"{cand}.png"),
                    ):
                        if os.path.exists(path):
                            try:
                                os.remove(path)
                                removed += 1
                            except Exception:
                                pass
        return removed

    @classmethod
    def get_instance(cls):
        if cls._instance is None:
            cls._instance = CardImageManager()
            cls._instance.start_standard_preloader()
        return cls._instance

    def _get_candidate_ids(self, card_id: str) -> List[str]:
        """Kart kimliği varyantlarını üretir (Örn: CORE_SW_063 -> SW_063 ve tersi)."""
        if not card_id:
            return []
        base_id = card_id
        for pfx in ("CORE_", "VAN_", "WON_"):
            if base_id.startswith(pfx):
                base_id = base_id[len(pfx):]
                break
        cids = [base_id]
        if card_id != base_id:
            cids.append(card_id)
        else:
            cids.append("CORE_" + card_id)
        return cids

    def get_tile_path(self, card_id: str) -> str:
        p = os.path.join(TILE_DIR, f"{card_id}.png")
        if os.path.exists(p) and os.path.getsize(p) > 1000:
            return p
        # Varyant kontrolü: Eğer ana varyant diskte varsa kopyala ve kullan
        for alt_id in self._get_candidate_ids(card_id):
            if alt_id == card_id:
                continue
            alt_p = os.path.join(TILE_DIR, f"{alt_id}.png")
            if os.path.exists(alt_p) and os.path.getsize(alt_p) > 1000:
                try:
                    shutil.copyfile(alt_p, p)
                    return p
                except Exception:
                    return alt_p
        return p

    def get_render_path(self, card_id: str) -> str:
        loc_dir = self._render_dir_for_locale()
        os.makedirs(loc_dir, exist_ok=True)
        p = os.path.join(loc_dir, f"{card_id}.png")
        if os.path.exists(p) and os.path.getsize(p) > 1000:
            return p
        # Backwards compatibility: check legacy flat renders/ for enUS
        if self.locale == "enUS":
            legacy_p = os.path.join(RENDER_DIR, f"{card_id}.png")
            if os.path.exists(legacy_p) and os.path.getsize(legacy_p) > 1000:
                return legacy_p
        for alt_id in self._get_candidate_ids(card_id):
            if alt_id == card_id:
                continue
            alt_p = os.path.join(loc_dir, f"{alt_id}.png")
            if not (os.path.exists(alt_p) and os.path.getsize(alt_p) > 1000) and self.locale == "enUS":
                alt_p = os.path.join(RENDER_DIR, f"{alt_id}.png")
            if os.path.exists(alt_p) and os.path.getsize(alt_p) > 1000:
                try:
                    shutil.copyfile(alt_p, p)
                    return p
                except Exception:
                    return alt_p
        return p

    def has_tile(self, card_id: str) -> bool:
        p = self.get_tile_path(card_id)
        return os.path.exists(p) and os.path.getsize(p) > 1000

    def has_render(self, card_id: str) -> bool:
        p = self.get_render_path(card_id)
        return os.path.exists(p) and os.path.getsize(p) > 1000

    def get_cached_tile_pixmap(self, card_id: str) -> Optional[QPixmap]:
        if not card_id:
            return None
        pix = self._tile_pixmaps.get(card_id)
        if pix and not pix.isNull():
            return pix
        for alt_id in self._get_candidate_ids(card_id):
            pix = self._tile_pixmaps.get(alt_id)
            if pix and not pix.isNull():
                self._tile_pixmaps[card_id] = pix
                return pix
        return None

    def cache_tile_pixmap(self, card_id: str, pixmap: QPixmap):
        if card_id and pixmap and not pixmap.isNull():
            self._tile_pixmaps[card_id] = pixmap
            for alt_id in self._get_candidate_ids(card_id):
                self._tile_pixmaps[alt_id] = pixmap

    def get_cached_render_pixmap(self, card_id: str) -> Optional[QPixmap]:
        if not card_id:
            return None
        pix = self._render_pixmaps.get(card_id)
        if pix and not pix.isNull():
            return pix
        for alt_id in self._get_candidate_ids(card_id):
            pix = self._render_pixmaps.get(alt_id)
            if pix and not pix.isNull():
                self._render_pixmaps[card_id] = pix
                return pix
        return None

    def cache_render_pixmap(self, card_id: str, pixmap: QPixmap):
        if card_id and pixmap and not pixmap.isNull():
            self._render_pixmaps[card_id] = pixmap
            for alt_id in self._get_candidate_ids(card_id):
                self._render_pixmaps[alt_id] = pixmap

    # Geriye dönük uyumluluk
    def get_local_path(self, card_id: str) -> str:
        return self.get_render_path(card_id)

    def has_image(self, card_id: str) -> bool:
        return self.has_render(card_id)

    def get_image(self, card_id: str, on_ready: Optional[Callable[[str, str], None]] = None) -> Optional[str]:
        return self.get_render(card_id, on_ready)

    def get_tile(self, card_id: str, on_ready: Optional[Callable[[str, str], None]] = None) -> Optional[str]:
        """Kart şerit görselini döner veya arka planda indirir."""
        if not card_id:
            return None
        local = self.get_tile_path(card_id)
        if self.has_tile(card_id):
            return local

        key = f"tile_{card_id}"
        with self.lock:
            if on_ready:
                self.callbacks.setdefault(key, []).append(on_ready)
            if key in self.downloading:
                return None
            self.downloading.add(key)

        threading.Thread(
            target=self._download_worker,
            args=("tile", card_id, local, key),
            daemon=True
        ).start()
        return None

    def get_render(self, card_id: str, on_ready: Optional[Callable[[str, str], None]] = None) -> Optional[str]:
        """Tam kart popup görselini döner veya arka planda indirir."""
        if not card_id:
            return None
        local = self.get_render_path(card_id)
        if self.has_render(card_id):
            return local

        cur_loc = self.locale
        key = f"render_{cur_loc}_{card_id}"
        with self.lock:
            if on_ready:
                self.callbacks.setdefault(key, []).append(on_ready)
            if key in self.downloading:
                return None
            self.downloading.add(key)

        threading.Thread(
            target=self._download_worker,
            args=("render", card_id, local, key, cur_loc),
            daemon=True
        ).start()
        return None

    def preload_cards(self, card_ids: List[str]):
        """Belirtilen kartların hem Tile hem Render görsellerini arka planda yüksek hızlı paralel havuzla önbelleğe alır."""
        import concurrent.futures

        def _fetch_one(cid: str):
            if cid:
                if not self.has_tile(cid):
                    self.get_tile(cid)
                if not self.has_render(cid):
                    self.get_render(cid)

        def _worker():
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
                list(executor.map(_fetch_one, [c for c in card_ids if c]))

        threading.Thread(target=_worker, daemon=True).start()

    def start_standard_preloader(self):
        """Arka planda Standart ve popüler meta kartlarını sessizce ve paralel olarak önbelleğe indirir."""
        if getattr(self, "_preloader_started", False):
            return
        self._preloader_started = True

        def _bg_loader():
            try:
                cards_p = get_read_or_writable_data_path("cards.json")
                if not os.path.exists(cards_p):
                    cards_p = get_read_or_writable_data_path("cards_all.json")
                if not os.path.exists(cards_p):
                    return
                import json
                import concurrent.futures
                with open(cards_p, "r", encoding="utf-8") as f:
                    all_cards = json.load(f)
                
                std_sets = {
                    "CORE", "RETURN_OF_THE_LICH_KING", "BATTLE_OF_THE_BANDS", "TITANS",
                    "WILD_WEST", "WHIZBANGS_WORKSHOP", "ISLAND_VACATION", "SPACE",
                    "THE_GREAT_DARK_BEYOND", "ESCAPEFROM_VIOLET_HOLD", "EVENT", "STARCRAFT",
                    "EMERALD_DREAM", "CATACLYSM", "TIME_TRAVEL", "BE"
                }
                cids_to_fetch = []
                for c in all_cards:
                    cid = str(c.get("id", ""))
                    is_special_prefix = cid.startswith(("BE_", "EDR_", "GDB_", "JAIL_", "TIME_", "SC_", "END_", "CATA_", "CAP_"))
                    is_std_set = c.get("set") in std_sets
                    is_token = cid.endswith(("t", "t1", "t2", "t3", "t4", "t5", "t6", "t7", "te"))
                    is_special_or_std = is_special_prefix or (is_std_set and (c.get("collectible") or is_token))
                    if is_special_or_std:
                        if cid and (not self.has_tile(cid) or not self.has_render(cid)):
                            cids_to_fetch.append(cid)
                
                def _fetch_std(cid: str):
                    try:
                        cur_loc = self.locale
                        if not self.has_tile(cid):
                            local_t = self.get_tile_path(cid)
                            self._download_worker("tile", cid, local_t, f"tile_{cid}")
                        if not self.has_render(cid):
                            local_r = self.get_render_path(cid)
                            self._download_worker("render", cid, local_r, f"render_{cur_loc}_{cid}", cur_loc)
                    except Exception:
                        pass

                with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
                    list(executor.map(_fetch_std, cids_to_fetch))
            except Exception:
                pass

        threading.Thread(target=_bg_loader, daemon=True).start()

    def _download_worker(self, kind: str, card_id: str, dest_path: str, key: str, locale: Optional[str] = None):
        eff_loc = get_card_db_locale(locale or self.locale)
        candidates = self._get_candidate_ids(card_id)
        templates = TILE_URL_TEMPLATES if kind == "tile" else RENDER_URL_TEMPLATES
        downloaded = False

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) HearthstoneTracker/2.0"
        }

        os.makedirs(os.path.dirname(dest_path) or ".", exist_ok=True)
        alt_dir = TILE_DIR if kind == "tile" else self._render_dir_for_locale(eff_loc)

        for cid in candidates:
            if downloaded:
                break
            for tmpl in templates:
                url = tmpl.format(cid=cid, locale=eff_loc)
                try:
                    req = urllib.request.Request(url, headers=headers)
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        if resp.status == 200:
                            data = resp.read()
                            if len(data) > 1000:
                                temp_p = dest_path + ".tmp"
                                with open(temp_p, "wb") as f:
                                    f.write(data)
                                os.replace(temp_p, dest_path)
                                downloaded = True
                                # Sync variant files
                                for alt in candidates:
                                    if alt != card_id:
                                        alt_p = os.path.join(alt_dir, f"{alt}.png")
                                        if not os.path.exists(alt_p):
                                            try:
                                                shutil.copyfile(dest_path, alt_p)
                                            except Exception:
                                                pass
                                break
                except Exception:
                    continue

        with self.lock:
            self.downloading.discard(key)
            cbs = self.callbacks.pop(key, [])

        if downloaded and os.path.exists(dest_path) and os.path.getsize(dest_path) > 1000:
            # 1. Qt GUI Thread'ine Signal ile güvenli bildirim gönder (Queued Connection)
            try:
                if kind == "tile":
                    self.signals.tile_ready.emit(card_id, dest_path)
                else:
                    self.signals.render_ready.emit(card_id, dest_path)
            except Exception:
                pass

            # 2. Varsa callback fonksiyonlarını GUI thread'inde güvenle çağır
            for cb in cbs:
                try:
                    from PySide6.QtCore import QTimer
                    QTimer.singleShot(0, lambda c=cb, cid=card_id, dp=dest_path: c(cid, dp))
                except Exception:
                    try:
                        cb(card_id, dest_path)
                    except Exception:
                        pass
