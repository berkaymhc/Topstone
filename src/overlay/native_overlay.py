import os
import sys
import threading
import time
import json
import ctypes
from ctypes import wintypes
from typing import Optional, Dict, Any, List, Tuple

user32 = ctypes.windll.user32

from PySide6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLayout, QLabel, 
    QScrollArea, QFrame, QSizePolicy, QSizeGrip, QComboBox, QPushButton, 
    QToolTip, QDialog, QCheckBox, QSlider, QProgressBar, QMenu, QSystemTrayIcon
)
from PySide6.QtCore import Qt, QPoint, QRect, QSize, QTimer, QObject, Signal
from PySide6.QtGui import (
    QAction, QColor, QFont, QPixmap, QPainter, QLinearGradient, QRadialGradient, 
    QBrush, QPen, QCursor, QPainterPath, QIcon, QRegion
)

from src.cards.image_cache import CardImageManager
from src.engine.synergy import CardSynergyDetector
from src.engine.card_impact import CardImpactDetector
from src.engine.game_state import GameState
from src.utils.errlog import log_exception
from src.utils.i18n import BATTLE_NET_LOCALES, load_locale_from_config, set_locale, t
from src.utils.paths import detect_hearthstone_logs_path, ensure_user_config, get_asset_path, get_read_or_writable_data_path, get_writable_data_path

# Nadirlik Renkleri (Hearthstone Standard)
RARITY_COLORS = {
    "COMMON": "#64748b",
    "RARE": "#0284c7",
    "EPIC": "#a855f7",
    "LEGENDARY": "#f59e0b"
}

# Windows API Sabitleri (WM_NCHITTEST)
WM_NCHITTEST = 0x0084
HTCLIENT = 1
HTCAPTION = 2
HTLEFT = 10
HTRIGHT = 11
HTTOP = 12
HTTOPLEFT = 13
HTTOPRIGHT = 14
HTBOTTOM = 15
HTBOTTOMLEFT = 16
HTBOTTOMRIGHT = 17


class _UiInvoker(QObject):
    """Runs callables on the Qt GUI thread.

    QTimer.singleShot() called from a plain Python thread has no event loop to fire in, so
    callbacks scheduled that way from background threads (update checks, locale switch,
    image downloads) silently never ran. A queued signal to an object living in the GUI thread
    is the supported way to hop threads.
    """
    call = Signal(object)

    def __init__(self):
        super().__init__()
        self.call.connect(self._run, Qt.QueuedConnection)

    @staticmethod
    def _run(fn):
        try:
            fn()
        except RuntimeError:
            pass  # widget already deleted
        except Exception as ex:
            print(f"[UI] callback error: {ex}")


_ui_invoker: Optional[_UiInvoker] = None


def init_ui_invoker() -> None:
    """Must be called once from the GUI thread after QApplication exists."""
    global _ui_invoker
    if _ui_invoker is None:
        _ui_invoker = _UiInvoker()


def run_on_ui_thread(fn) -> None:
    """Schedules fn on the GUI thread (deferred, like QTimer.singleShot(0, fn)) from any thread."""
    if threading.current_thread() is threading.main_thread():
        QTimer.singleShot(0, lambda: _UiInvoker._run(fn))
        return
    inv = _ui_invoker
    if inv is not None:
        inv.call.emit(fn)


def _open_release_page_if_unverified(upd) -> None:
    """If an update could not be verified (no/mismatching SHA-256), let the user update manually."""
    try:
        if getattr(upd, "last_error", "") in ("no_checksum", "verification_failed") and getattr(upd, "release_page_url", None):
            import webbrowser
            webbrowser.open(upd.release_page_url)
    except Exception:
        pass

def get_config() -> Dict[str, Any]:
    """Reads config.json from the writable user data directory."""
    from src.utils.config_store import config_exists, read_config
    if not config_exists():
        try:
            return ensure_user_config()
        except Exception:
            pass
    cfg = read_config()
    if cfg:
        return cfg
    return {
        "overlay": {
            "opacity": 0.85,
            "show_player_deck": True,
            "show_opponent_played": True,
            "show_probabilities": True,
            "show_in_hand": True,
            "show_mulligan_on_screen": True,
            "show_end_turn_timer": True,
            "show_quests": False,
            "show_synergies": True,
            "show_opponent_hand_turns": False,
            "only_when_hearthstone_focused": True,
            "hide_on_main_menu": True
        }
    }

def save_config(cfg: Dict[str, Any]):
    """Saves settings to config.json in the writable user data directory."""
    from src.utils.config_store import write_config
    try:
        write_config(cfg)
    except Exception as ex:
        print(f"[Config] save failed: {ex}")

_hs_pid_cache = {"pid": None, "at": 0.0}


def get_hearthstone_pid() -> Optional[int]:
    """Hearthstone.exe PID, cached for 1.5 s (the overlay polls this 4x per second and a full
    process snapshot each time is wasted CPU)."""
    now = time.monotonic()
    if now - _hs_pid_cache["at"] < 1.5:
        return _hs_pid_cache["pid"]
    pid = _scan_hearthstone_pid()
    _hs_pid_cache["pid"] = pid
    _hs_pid_cache["at"] = now
    return pid


def _scan_hearthstone_pid() -> Optional[int]:
    """Hearthstone.exe sürecinin PID numarasını bulur."""
    # Private kernel32 instance: setting restype/argtypes on the shared ctypes.windll.kernel32
    # would change behaviour for every other module that calls these functions.
    kernel32 = ctypes.WinDLL("kernel32")
    TH32CS_SNAPPROCESS = 0x00000002

    class PROCESSENTRY32(ctypes.Structure):
        _fields_ = [
            ('dwSize', wintypes.DWORD),
            ('cntUsage', wintypes.DWORD),
            ('th32ProcessID', wintypes.DWORD),
            ('th32DefaultHeapID', ctypes.c_size_t),
            ('th32ModuleID', wintypes.DWORD),
            ('cntThreads', wintypes.DWORD),
            ('th32ParentProcessID', wintypes.DWORD),
            ('pcPriClassBase', ctypes.c_long),
            ('dwFlags', wintypes.DWORD),
            ('szExeFile', ctypes.c_char * 260)
        ]

    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32First.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32)]
    kernel32.Process32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32)]
    hSnap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not hSnap or hSnap == wintypes.HANDLE(-1).value:
        return None
    pe = PROCESSENTRY32()
    pe.dwSize = ctypes.sizeof(PROCESSENTRY32)
    hs_pid = None
    if kernel32.Process32First(hSnap, ctypes.byref(pe)):
        while True:
            if pe.szExeFile.decode('utf-8', errors='ignore').lower() == 'hearthstone.exe':
                hs_pid = pe.th32ProcessID
                break
            if not kernel32.Process32Next(hSnap, ctypes.byref(pe)):
                break
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle(hSnap)
    return hs_pid

_last_hs_pid = None
_last_hs_hwnd = None
_tray_menu_open = False

def is_hearthstone_active(only_when_focused: bool = True) -> bool:
    """
    Hearthstone çalışıyorken ve simge durumuna küçültülmemişken True döner.
    only_when_focused=True ise Hearthstone VEYA Tracker penceresi öndeyken True döner.
    Kullanıcı başka bir uygulamaya (Chrome vb.) tıkladığında False döner.
    """
    global _last_hs_pid, _last_hs_hwnd
    hs_pid = get_hearthstone_pid()
    if not hs_pid:
        _last_hs_pid = None
        _last_hs_hwnd = None
        return False
        
    user32 = ctypes.windll.user32
    if hs_pid != _last_hs_pid or not _last_hs_hwnd or not user32.IsWindow(_last_hs_hwnd):
        _last_hs_pid = hs_pid
        _last_hs_hwnd = None
        def enum_cb(hwnd, extra):
            global _last_hs_hwnd
            if user32.IsWindowVisible(hwnd):
                wpid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
                if wpid.value == hs_pid:
                    length = user32.GetWindowTextLengthW(hwnd)
                    buff = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buff, length + 1)
                    if "hearthstone" in buff.value.lower():
                        _last_hs_hwnd = hwnd
                        return False
            return True
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows(WNDENUMPROC(enum_cb), 0)

    if _last_hs_hwnd and user32.IsIconic(_last_hs_hwnd):
        return False

    # Sadece Hearthstone veya Tracker pencereleri öndeyken göster
    if only_when_focused:
        fg_hwnd = user32.GetForegroundWindow()
        if not fg_hwnd:
            return False
        fg_pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(fg_hwnd, ctypes.byref(fg_pid))
        
        # Eğer odaklanan pencere Hearthstone veya Deck Tracker'ın kendisi ise göster;
        # ANCAK kullanıcı Alt+Tab'dayken sadece Sistem Tepsisi sağ-tık menüsünü açtıysa overlay'i uyandırma!
        current_pid = os.getpid()
        if fg_pid.value == current_pid:
            if _tray_menu_open:
                return False
            app_inst = QApplication.instance()
            if app_inst is not None and isinstance(app_inst.activePopupWidget(), QMenu):
                return False
        elif fg_pid.value != hs_pid:
            return False
        
    return True


def get_hearthstone_window_rect() -> Optional[tuple]:
    """Hearthstone penceresinin Qt mantıksal piksel cinsinden (left, top, width, height) değerlerini döner."""
    global _last_hs_hwnd
    if not is_hearthstone_active(only_when_focused=False):
        return None
    if _last_hs_hwnd and user32.IsWindow(_last_hs_hwnd):
        client_rect = wintypes.RECT()
        user32.GetClientRect(_last_hs_hwnd, ctypes.byref(client_rect))
        pt = wintypes.POINT(client_rect.left, client_rect.top)
        user32.ClientToScreen(_last_hs_hwnd, ctypes.byref(pt))
        w = client_rect.right - client_rect.left
        h = client_rect.bottom - client_rect.top
        if w > 400 and h > 300:
            app = QApplication.instance()
            dpr = app.primaryScreen().devicePixelRatio() if (app and app.primaryScreen()) else 1.0
            return (int(pt.x / dpr), int(pt.y / dpr), int(w / dpr), int(h / dpr))
    return None

def get_screen_bounds() -> QRect:
    """Aktif monitörün veya Hearthstone'un bulunduğu ekranın sınırlarını döner."""
    app = QApplication.instance()
    hs_rect = get_hearthstone_window_rect()
    if hs_rect and app:
        wx, wy, ww, wh = hs_rect
        hs_qrect = QRect(wx, wy, ww, wh)
        for screen in app.screens():
            if screen.geometry().intersects(hs_qrect):
                return screen.geometry()
    if app and app.primaryScreen():
        return app.primaryScreen().geometry()
    return QRect(0, 0, user32.GetSystemMetrics(0), user32.GetSystemMetrics(1))

def auto_position_overlays(player_overlay, opponent_overlay):
    """
    Tüm panelleri ekran çözünürlüğüne (Laptop 1536x864, 1080p, 2K/4K 27" monitör vb.)
    veya Hearthstone penceresine göre otomatik olarak orantılayıp konumlandırır.
    """
    s_rect = get_screen_bounds()
    hs_rect = get_hearthstone_window_rect()

    if hs_rect:
        wx, wy, ww, wh = hs_rect
    else:
        wx, wy, ww, wh = s_rect.x(), s_rect.y(), s_rect.width(), s_rect.height()

    scale_w = ww / 1920.0
    panel_w = int(max(215, min(270, 240 * scale_w)))
    panel_h = int(min(wh * 0.88, wh - 55))
    panel_y = wy + int(wh * 0.05)

    # 1. Oyuncu Destesi (Sağ Taraf)
    if player_overlay:
        player_x = wx + ww - panel_w - int(12 * scale_w)
        player_x = max(s_rect.x(), min(s_rect.x() + s_rect.width() - panel_w - 6, player_x))
        player_y = max(s_rect.y(), min(s_rect.y() + s_rect.height() - panel_h - 10, panel_y))
        def_player_rect = QRect(player_x, player_y, panel_w, panel_h)
        if not player_overlay.restore_panel_geometry(def_player_rect):
            player_overlay.setGeometry(def_player_rect)

    # 2. Rakip Destesi (Sol Taraf)
    if opponent_overlay:
        opponent_x = wx + int(12 * scale_w)
        opponent_x = max(s_rect.x() + 6, min(s_rect.x() + s_rect.width() - panel_w, opponent_x))
        def_opp_rect = QRect(opponent_x, panel_y, panel_w, panel_h)
        if not opponent_overlay.restore_panel_geometry(def_opp_rect):
            opponent_overlay.setGeometry(def_opp_rect)

def ensure_within_screen(overlay, is_right_aligned: bool = False):
    """Monitör veya laptop ekran değişiminde panellerin ekran dışına taşmasını önler ve içeri çeker."""
    if not overlay or getattr(overlay, "is_moving", False):
        return
    s_rect = get_screen_bounds()
    x = overlay.x()
    y = overlay.y()
    w = overlay.width()
    h = overlay.height()

    needs_update = False
    new_w = w
    new_h = h
    new_x = x
    new_y = y

    # Yükseklik ekran sınırını aşıyorsa sığdır
    if new_h > s_rect.height() - 40:
        new_h = max(260, s_rect.height() - 50)
        needs_update = True

    # Genişlik ekranın %45'ini aşıyorsa sığdır
    if new_w > s_rect.width() * 0.45:
        new_w = int(max(215, s_rect.width() * 0.25))
        needs_update = True

    # Yalnızca pencere ekran sınırlarının tamamen dışına taşmışsa içeri çek
    # (Örnek: 27 inç monitörden 1536 laptopa geçince x=1650 > 1536 kalmışsa)
    if new_x > s_rect.x() + s_rect.width() - 40:
        new_x = s_rect.x() + s_rect.width() - new_w - 10
        needs_update = True
    elif new_x + new_w < s_rect.x() + 40:
        new_x = s_rect.x() + 10
        needs_update = True

    if new_y > s_rect.y() + s_rect.height() - 40:
        new_y = s_rect.y() + s_rect.height() - new_h - 10
        needs_update = True
    elif new_y < s_rect.y():
        new_y = s_rect.y() + 20
        needs_update = True

    if needs_update:
        overlay.setGeometry(new_x, new_y, new_w, new_h)


class CardPreviewPopup(QWidget):
    """
    Kartın üzerine gelindiğinde açılan yüksek çözünürlüklü 256x tam kart önizleme penceresi.
    Görsel inmediğinde veya bulunamadığında zengin bir Hearthstone kart mockup'ı gösterir.
    """
    def __init__(self, card_db=None):
        super().__init__()
        self.card_db = card_db
        if not self.card_db:
            try:
                from src.cards.fetcher import CardDatabase
                self.card_db = CardDatabase()
                self.card_db.load()
            except Exception:
                pass

        self.setWindowFlags(
            Qt.WindowStaysOnTopHint | 
            Qt.FramelessWindowHint | 
            Qt.Tool | 
            Qt.WindowTransparentForInput
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setStyleSheet("background: transparent; border: none;")
        self._base_w = 225
        self._base_h = 315
        self.setFixedSize(self._base_w, self._base_h)
        
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        self.header_lbl = QLabel(self)
        self.header_lbl.setAlignment(Qt.AlignCenter)
        self.header_lbl.setWordWrap(True)
        self.header_lbl.setStyleSheet(
            "background: rgba(15, 23, 42, 240); color: #fde68a; "
            "border: 1.5px solid #f59e0b; border-radius: 7px; "
            "padding: 4px 6px; font-family: 'Segoe UI'; font-size: 10px; font-weight: 700;"
        )
        self.header_lbl.hide()
        layout.addWidget(self.header_lbl)
        
        self.img_lbl = QLabel(self)
        self.img_lbl.setAlignment(Qt.AlignCenter)
        self.img_lbl.setStyleSheet("background: transparent; border: none;")
        layout.addWidget(self.img_lbl)
        
        self.current_card_id = None
        self.img_mgr = CardImageManager.get_instance()
        self.img_mgr.signals.render_ready.connect(self._on_render_signal)

    def _generate_card_mockup_pixmap(self, card_id: str) -> QPixmap:
        """Kart görseli henüz indirilmediğinde veya indirilemediğinde zengin bir kart önizlemesi çizer."""
        cinfo = self.card_db.get_by_id(card_id) if self.card_db else None
        
        w, h = self.width(), self.height()
        pix = QPixmap(w, h)
        pix.fill(Qt.transparent)
        
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.TextAntialiasing)
        
        c_name = cinfo.get("name", card_id) if cinfo else card_id
        c_cost = cinfo.get("cost", 0) if cinfo else 0
        c_type = cinfo.get("type", "CARD") if cinfo else "CARD"
        c_rarity = cinfo.get("rarity", "COMMON") if cinfo else "COMMON"
        c_race = cinfo.get("race", "") or cinfo.get("cardClass", "") if cinfo else ""
        c_text = cinfo.get("text", "") if cinfo else ""
        clean_text = c_text.replace("<b>", "").replace("</b>", "").replace("<i>", "").replace("</i>", "").replace("$", "").replace("[x]", "").replace("@", "").strip()
        atk = cinfo.get("attack") if cinfo else None
        health = cinfo.get("health") or cinfo.get("durability") if cinfo else None

        rarity_colors = {
            "COMMON": "#94a3b8",
            "RARE": "#38bdf8",
            "EPIC": "#c084fc",
            "LEGENDARY": "#fbbf24",
            "FREE": "#94a3b8"
        }
        border_col = rarity_colors.get(c_rarity, "#94a3b8")

        # Kart Gövdesi (Koyu Hearthstone çerçevesi)
        card_rect = QRect(6, 6, w - 12, h - 12)
        grad = QLinearGradient(0, 0, 0, h)
        grad.setColorAt(0.0, QColor(24, 30, 46, 252))
        grad.setColorAt(1.0, QColor(13, 17, 28, 254))
        painter.setBrush(grad)
        painter.setPen(QPen(QColor(border_col), 2.2))
        painter.drawRoundedRect(card_rect, 14, 14)

        # Üst Küçük Başlık
        painter.setFont(QFont("Segoe UI", 7, QFont.Bold))
        painter.setPen(QColor("#64748b"))
        painter.drawText(QRect(10, 10, w - 20, 14), Qt.AlignCenter, t("app.preview_title"))

        # Kart İsmi
        painter.setFont(QFont("Segoe UI", 10, QFont.Bold))
        name_col = "#fde047" if c_rarity == "LEGENDARY" else "#f8fafc"
        painter.setPen(QColor(name_col))
        painter.drawText(QRect(42, 26, w - 50, 36), Qt.AlignLeft | Qt.TextWordWrap, c_name)

        # Kart Türü & Sınıfı
        type_str = f"{c_type}" + (f" • {c_race}" if c_race else "")
        painter.setFont(QFont("Segoe UI", 7, QFont.DemiBold))
        painter.setPen(QColor("#94a3b8"))
        painter.drawText(QRect(14, 64, w - 28, 16), Qt.AlignLeft, type_str.upper())

        # Varsa Tile görselini çiz
        tile_path = self.img_mgr.get_tile_path(card_id)
        has_tile = self.img_mgr.has_tile(card_id)
        if has_tile and os.path.exists(tile_path):
            t_pix = QPixmap(tile_path)
            if not t_pix.isNull():
                art_rect = QRect(14, 82, w - 28, 70)
                painter.save()
                clip_p = QPainterPath()
                clip_p.addRoundedRect(art_rect, 6, 6)
                painter.setClipPath(clip_p)
                scaled_art = t_pix.scaled(art_rect.width(), art_rect.height(), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                painter.drawPixmap(art_rect.x(), art_rect.y(), scaled_art)
                painter.restore()
                
                painter.setPen(QPen(QColor(border_col).darker(120), 1.0))
                painter.drawRoundedRect(art_rect, 6, 6)
                
                # Metin Kutusu alt yarıya yerleşir
                inner_rect = QRect(14, 156, w - 28, 80)
                desc_rect = QRect(18, 158, w - 36, 76)
            else:
                inner_rect = QRect(14, 84, w - 28, 150)
                desc_rect = QRect(20, 90, w - 40, 138)
        else:
            inner_rect = QRect(14, 84, w - 28, 150)
            desc_rect = QRect(20, 90, w - 40, 138)

        painter.setBrush(QColor(10, 14, 22, 240))
        painter.setPen(QPen(QColor(border_col).darker(140), 1.2))
        painter.drawRoundedRect(inner_rect, 8, 8)

        # Kart Açıklaması
        painter.setFont(QFont("Segoe UI", 8, QFont.Normal))
        painter.setPen(QColor("#e2e8f0"))
        painter.drawText(desc_rect, Qt.AlignCenter | Qt.TextWordWrap, clean_text if clean_text else "—")

        # Sol Üst: Mana Kristali
        mana_center = QPoint(24, 34)
        painter.setBrush(QColor(2, 132, 199))
        painter.setPen(QPen(QColor("#38bdf8"), 2.0))
        painter.drawEllipse(mana_center, 15, 15)
        painter.setFont(QFont("Segoe UI", 12, QFont.Bold))
        painter.setPen(QColor("#ffffff"))
        painter.drawText(QRect(9, 19, 30, 30), Qt.AlignCenter, str(c_cost))

        # Alt Bilgiler: Atk & Health (Minyon veya Silah ise)
        if atk is not None:
            atk_center = QPoint(30, h - 30)
            painter.setBrush(QColor(217, 119, 6))
            painter.setPen(QPen(QColor("#fde047"), 2.0))
            painter.drawEllipse(atk_center, 16, 16)
            painter.setFont(QFont("Segoe UI", 12, QFont.Bold))
            painter.setPen(QColor("#ffffff"))
            painter.drawText(QRect(14, h - 46, 32, 32), Qt.AlignCenter, str(atk))

        if health is not None:
            hp_center = QPoint(w - 30, h - 30)
            painter.setBrush(QColor(220, 38, 38))
            painter.setPen(QPen(QColor("#f87171"), 2.0))
            painter.drawEllipse(hp_center, 16, 16)
            painter.setFont(QFont("Segoe UI", 12, QFont.Bold))
            painter.setPen(QColor("#ffffff"))
            painter.drawText(QRect(w - 46, h - 46, 32, 32), Qt.AlignCenter, str(health))

        painter.end()
        return pix

    def _on_render_signal(self, card_id: str, path: str):
        if not self.current_card_id:
            return
        curr = self.current_card_id.replace("CORE_", "").replace("VAN_", "").replace("WON_", "")
        cid = card_id.replace("CORE_", "").replace("VAN_", "").replace("WON_", "")
        if curr == cid or card_id == self.current_card_id:
            target_cid = self.current_card_id
            run_on_ui_thread(lambda p=path, tc=target_cid: self._render_pixmap_if_current(tc, p))

    def _render_pixmap_if_current(self, target_cid: str, path: str):
        if self.current_card_id != target_cid:
            return
        self._render_pixmap(path)

    def show_preview(
        self,
        card_id: str,
        item_global_pos: QPoint,
        item_w: int,
        item_h: int,
        side: str = "left",
        allow_hero_power: bool = False,
        header_badge: str = "",
        header_accent: str = "#f59e0b",
    ):
        if not card_id:
            return

        cinfo = self.card_db.get_by_id(card_id) if self.card_db else None
        blocked_types = ("ENCHANTMENT", "GAME_MODE_BUTTON", "INVALID") if allow_hero_power else ("ENCHANTMENT", "HERO_POWER", "GAME_MODE_BUTTON", "INVALID")
        if cinfo and (cinfo.get("type") or "").upper() in blocked_types:
            self.hide_preview()
            return
            
        self.current_card_id = card_id
        if header_badge:
            self.header_lbl.setStyleSheet(
                f"background: rgba(15, 23, 42, 244); color: #f8fafc; "
                f"border: 1.5px solid {header_accent}; border-radius: 7px; "
                f"padding: 4px 6px; font-family: 'Segoe UI'; font-size: 10px; font-weight: 700;"
            )
            self.header_lbl.setText(header_badge)
            self.header_lbl.show()
            extra_h = max(36, self.header_lbl.sizeHint().height() + 4)
            self.setFixedSize(self._base_w, self._base_h + extra_h)
        else:
            self.header_lbl.clear()
            self.header_lbl.hide()
            self.setFixedSize(self._base_w, self._base_h)
        
        screen = QApplication.primaryScreen()
        screen_geo = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)
        
        if item_global_pos.y() < screen_geo.top() + 140:
            # Top-of-screen opponent hand badges: anchor cleanly BELOW the badge so hand cards stay unobstructed
            x = item_global_pos.x() + (item_w // 2) - (self.width() // 2)
            x = max(screen_geo.left() + 8, min(x, screen_geo.right() - self.width() - 8))
            y = item_global_pos.y() + item_h + 10
        else:
            if side == "left":
                x = item_global_pos.x() - self.width() - 8
                if x < screen_geo.left():
                    x = item_global_pos.x() + item_w + 8
            else:
                x = item_global_pos.x() + item_w + 8
                if x + self.width() > screen_geo.right():
                    x = item_global_pos.x() - self.width() - 8
            y = item_global_pos.y() - 50
        y = max(screen_geo.top() + 10, min(y, screen_geo.bottom() - self.height() - 10))
        
        self.move(x, y)
        
        cached_pix = self.img_mgr.get_cached_render_pixmap(card_id)
        if cached_pix and not cached_pix.isNull():
            self._display_pixmap(cached_pix)
            self.show()
        else:
            local_path = self.img_mgr.get_render_path(card_id)
            if self.img_mgr.has_render(card_id):
                self._render_pixmap(local_path)
            else:
                # Görseli olmayan/indirilmemiş kartlar için uydurma mockup çizme;
                # gerçek kart görseli gelirse pencereyi aç, yoksa gizli kal.
                self.img_lbl.setPixmap(QPixmap())
                self.img_lbl.setText("")
                self.hide()
                self.img_mgr.get_render(card_id, on_ready=self._on_render_signal)

    def _display_pixmap(self, pix: QPixmap):
        if pix and not pix.isNull():
            scaled = pix.scaled(
                self._base_w, self._base_h,
                Qt.KeepAspectRatio, Qt.SmoothTransformation
            )
            self.img_lbl.setStyleSheet("background: transparent; border: none;")
            self.img_lbl.setText("")
            self.img_lbl.setPixmap(scaled)

    def _render_pixmap(self, path: str):
        if path and os.path.exists(path):
            pix = QPixmap(path)
            if not pix.isNull():
                self._display_pixmap(pix)
                if self.current_card_id:
                    self.img_mgr.cache_render_pixmap(self.current_card_id, pix)
                    self.show()
                return
        self.img_lbl.setPixmap(QPixmap())
        self.img_lbl.setText("")
        self.hide()

    def _on_image_downloaded(self, card_id: str, path: str):
        if self.isVisible() and self.current_card_id == card_id:
            run_on_ui_thread(lambda: self._render_pixmap(path))

    def hide_preview(self, keep_impact: bool = False):
        self.current_card_id = None
        self.header_lbl.clear()
        self.header_lbl.hide()
        self.setFixedSize(self._base_w, self._base_h)
        self.img_lbl.setPixmap(QPixmap())
        self.img_lbl.setText("")
        self.hide()
        if not keep_impact and _shared_impact_popup and _shared_impact_popup.isVisible():
            _shared_impact_popup.hide_impact()


_shared_preview_popup: Optional[CardPreviewPopup] = None

def get_shared_preview_popup(card_db=None) -> CardPreviewPopup:
    global _shared_preview_popup
    if _shared_preview_popup is None:
        _shared_preview_popup = CardPreviewPopup(card_db)
    elif card_db and not getattr(_shared_preview_popup, "card_db", None):
        _shared_preview_popup.card_db = card_db
    return _shared_preview_popup


class CardImpactPopup(QWidget):
    """
    Firestone stili Kart Etki / Mezarlık / Dirilme / Reborn Havuzu Açılır Penceresi.
    Reborn, Resurrect, Deathrattle veya Oynanan Büyüler gibi havuz etkileşimli
    kartların üzerine gelindiğinde tam kart önizlemesinin yanında açılır.
    """
    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowStaysOnTopHint | 
            Qt.FramelessWindowHint | 
            Qt.Tool | 
            Qt.WindowTransparentForInput
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setFixedWidth(240)
        self.setMaximumHeight(400)
        self.img_mgr = CardImageManager.get_instance()
        self._row_entries: List[Tuple[QFrame, str, str]] = []
        self._hovered_row_idx: int = -1
        self._pending_hide: bool = False
        self._ctrl_locked: bool = False
        self._inspect_timer = QTimer(self)
        self._inspect_timer.setInterval(45)
        self._inspect_timer.timeout.connect(self._on_ctrl_inspect_tick)

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        
        self.container = QFrame(self)
        self.container.setObjectName("ImpactContainer")
        self.container.setStyleSheet("""
            QFrame#ImpactContainer {
                background-color: rgba(10, 15, 26, 0.94);
                border: 1px solid rgba(56, 189, 248, 0.40);
                border-radius: 8px;
            }
        """)
        c_layout = QVBoxLayout(self.container)
        c_layout.setContentsMargins(8, 8, 8, 8)
        c_layout.setSpacing(5)

        # Başlık ve Alt Başlık
        self.header_frame = QFrame()
        self.header_frame.setStyleSheet("background: transparent; border: none;")
        h_box = QHBoxLayout(self.header_frame)
        h_box.setContentsMargins(0, 0, 0, 0)
        
        v_title = QVBoxLayout()
        v_title.setSpacing(1)
        self.title_lbl = QLabel(t("impact.pool_title"))
        self.title_lbl.setStyleSheet("color: #38bdf8; font-size: 11px; font-weight: 800; letter-spacing: 0.5px; border: none; background: transparent;")
        self.subtitle_lbl = QLabel(t("impact.died_cards"))
        self.subtitle_lbl.setWordWrap(True)
        self.subtitle_lbl.setStyleSheet("color: #94a3b8; font-size: 9px; font-weight: 600; border: none; background: transparent;")
        v_title.addWidget(self.title_lbl)
        v_title.addWidget(self.subtitle_lbl)
        h_box.addLayout(v_title, 1)

        self.count_badge = QLabel("0")
        self.count_badge.setStyleSheet("""
            background: rgba(56, 189, 248, 0.15);
            color: #38bdf8;
            border: 1px solid rgba(56, 189, 248, 0.35);
            border-radius: 10px;
            font-size: 9.5px;
            font-weight: 700;
            padding: 2px 6px;
        """)
        self.count_badge.setAlignment(Qt.AlignCenter)
        h_box.addWidget(self.count_badge, 0, Qt.AlignRight | Qt.AlignVCenter)
        c_layout.addWidget(self.header_frame)

        # Ayırıcı çizgi
        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet("background: rgba(255, 255, 255, 0.10); border: none;")
        c_layout.addWidget(sep)

        # Kart listesi scroll alanı
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("""
            QScrollArea { border: none; background: transparent; }
            QScrollBar:vertical {
                border: none;
                background: rgba(0, 0, 0, 0.1);
                width: 4px;
                margin: 0px;
            }
            QScrollBar::handle:vertical {
                background: rgba(255, 255, 255, 0.2);
                border-radius: 2px;
                min-height: 15px;
            }
        """)
        self.items_box = QWidget()
        self.items_box.setStyleSheet("background: transparent;")
        self.items_layout = QVBoxLayout(self.items_box)
        self.items_layout.setContentsMargins(0, 2, 0, 2)
        self.items_layout.setSpacing(3)
        self.scroll.setWidget(self.items_box)
        c_layout.addWidget(self.scroll)

        # Boş durumu etiketi
        self.empty_lbl = QLabel("")
        self.empty_lbl.setAlignment(Qt.AlignCenter)
        self.empty_lbl.setStyleSheet("color: #64748b; font-size: 10px; font-style: italic; padding: 12px 4px; border: none; background: transparent;")
        self.empty_lbl.setVisible(False)
        c_layout.addWidget(self.empty_lbl)

        # CTRL kilitleme & kart görseli inceleme ipucu
        self.ctrl_hint_lbl = QLabel(t("ui.ctrl_hint"))
        self.ctrl_hint_lbl.setAlignment(Qt.AlignCenter)
        self.ctrl_hint_lbl.setStyleSheet(
            "color: #64748b; font-size: 8.5px; font-weight: 700; "
            "padding: 2px 4px; border-top: 1px solid rgba(255,255,255,0.08); background: transparent;"
        )
        c_layout.addWidget(self.ctrl_hint_lbl)

        main_layout.addWidget(self.container)

    @staticmethod
    def is_ctrl_held() -> bool:
        try:
            return bool(ctypes.windll.user32.GetAsyncKeyState(0x11) & 0x8000)
        except Exception:
            return False

    def _set_ctrl_visual(self, locked: bool):
        if locked == self._ctrl_locked:
            return
        self._ctrl_locked = locked
        if locked:
            self.container.setStyleSheet("""
                QFrame#ImpactContainer {
                    background-color: rgba(10, 15, 26, 0.97);
                    border: 1.5px solid rgba(56, 189, 248, 0.92);
                    border-radius: 8px;
                }
            """)
            self.ctrl_hint_lbl.setText(t("ui.ctrl_locked"))
            self.ctrl_hint_lbl.setStyleSheet(
                "color: #38bdf8; font-size: 8.5px; font-weight: 800; "
                "padding: 2px 4px; border-top: 1px solid rgba(56,189,248,0.35); background: transparent;"
            )
        else:
            self.container.setStyleSheet("""
                QFrame#ImpactContainer {
                    background-color: rgba(10, 15, 26, 0.94);
                    border: 1px solid rgba(56, 189, 248, 0.40);
                    border-radius: 8px;
                }
            """)
            self.ctrl_hint_lbl.setText(t("ui.ctrl_hint"))
            self.ctrl_hint_lbl.setStyleSheet(
                "color: #64748b; font-size: 8.5px; font-weight: 700; "
                "padding: 2px 4px; border-top: 1px solid rgba(255,255,255,0.08); background: transparent;"
            )

    def _style_row(self, row: QFrame, hovered: bool):
        if hovered:
            row.setStyleSheet("""
                QFrame {
                    background: rgba(56, 189, 248, 0.22);
                    border: 1px solid rgba(56, 189, 248, 0.85);
                    border-radius: 3px;
                }
            """)
        else:
            row.setStyleSheet("""
                QFrame {
                    background: rgba(255, 255, 255, 0.04);
                    border: 1px solid rgba(255, 255, 255, 0.06);
                    border-radius: 3px;
                }
            """)

    def _on_ctrl_inspect_tick(self):
        if not self.isVisible():
            self._inspect_timer.stop()
            return
        ctrl = self.is_ctrl_held()
        self._set_ctrl_visual(ctrl)

        if ctrl:
            cur = QCursor.pos()
            hit_idx = -1
            for idx, (row, cid, _cname) in enumerate(self._row_entries):
                if not cid:
                    continue
                try:
                    r_rect = QRect(row.mapToGlobal(QPoint(0, 0)), row.size())
                    if r_rect.contains(cur):
                        hit_idx = idx
                        break
                except RuntimeError:
                    continue

            if hit_idx != self._hovered_row_idx:
                if 0 <= self._hovered_row_idx < len(self._row_entries):
                    try:
                        self._style_row(self._row_entries[self._hovered_row_idx][0], False)
                    except RuntimeError:
                        pass
                self._hovered_row_idx = hit_idx
                if hit_idx >= 0:
                    row, cid, _cname = self._row_entries[hit_idx]
                    try:
                        self._style_row(row, True)
                        g_pt = row.mapToGlobal(QPoint(0, 0))
                        get_shared_preview_popup().show_preview(
                            cid, g_pt, row.width(), row.height(), side="right", allow_hero_power=True
                        )
                    except RuntimeError:
                        pass
                else:
                    get_shared_preview_popup().hide_preview(keep_impact=True)
        else:
            if 0 <= self._hovered_row_idx < len(self._row_entries):
                try:
                    self._style_row(self._row_entries[self._hovered_row_idx][0], False)
                except RuntimeError:
                    pass
                self._hovered_row_idx = -1
            if self._pending_hide:
                self._pending_hide = False
                get_shared_preview_popup().hide_preview(keep_impact=True)
                self.hide_impact(force=True)

    def show_impact(self, impact_data: Dict[str, Any], global_pos: QPoint, preview_x: int, preview_w: int, preview_y: int):
        if not impact_data:
            self.hide_impact()
            return
        # While CTRL is held and the popup is already visible, keep the locked pool frozen so sliding mouse over other deck rows doesn't replace it
        if self.isVisible() and self.is_ctrl_held():
            return
        self._pending_hide = False
        self._hovered_row_idx = -1
        self._row_entries.clear()

        self.title_lbl.setText(impact_data.get("title", t("impact.pool_title")))
        self.subtitle_lbl.setText(impact_data.get("subtitle", ""))
        total = impact_data.get("total_count", 0)
        self.count_badge.setText(t("impact.total_badge", total=total))

        # Listeyi temizle
        while self.items_layout.count() > 0:
            it = self.items_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

        cards = impact_data.get("cards", [])
        if not cards:
            self.empty_lbl.setText(impact_data.get("empty_msg", t("impact.none_died")))
            self.empty_lbl.setVisible(True)
            self.scroll.setVisible(False)
            self.setFixedHeight(120)
        else:
            self.empty_lbl.setVisible(False)
            self.scroll.setVisible(True)
            for c in cards:
                row = QFrame()
                row.setFixedHeight(22)
                row.setStyleSheet("""
                    QFrame {
                        background: rgba(255, 255, 255, 0.04);
                        border: 1px solid rgba(255, 255, 255, 0.06);
                        border-radius: 3px;
                    }
                """)
                r_box = QHBoxLayout(row)
                r_box.setContentsMargins(4, 0, 4, 0)
                r_box.setSpacing(5)

                mana_lbl = QLabel(str(c.get("cost", 0)))
                mana_lbl.setFixedSize(16, 16)
                mana_lbl.setAlignment(Qt.AlignCenter)
                mana_lbl.setStyleSheet("background: #0284c7; color: #ffffff; font-size: 8.5px; font-weight: 800; border-radius: 8px; border: none;")
                r_box.addWidget(mana_lbl)

                # Dairesel görsel baloncuk (Önizleme / Art Bubble)
                cid = c.get("card_id", "")
                if cid:
                    art_lbl = QLabel()
                    art_lbl.setFixedSize(18, 18)
                    art_lbl.setStyleSheet("background: transparent; border: none;")
                    pix = self.img_mgr.get_cached_tile_pixmap(cid)
                    if not pix or pix.isNull():
                        t_path = self.img_mgr.get_tile_path(cid)
                        if self.img_mgr.has_tile(cid):
                            pix = QPixmap(t_path)
                        else:
                            self.img_mgr.get_tile(cid)
                    if pix and not pix.isNull():
                        circ = QPixmap(18, 18)
                        circ.fill(Qt.transparent)
                        p = QPainter(circ)
                        p.setRenderHint(QPainter.Antialiasing)
                        p.setRenderHint(QPainter.SmoothPixmapTransform)
                        pth = QPainterPath()
                        pth.addEllipse(0, 0, 18, 18)
                        p.setClipPath(pth)
                        p.drawPixmap(0, 0, 18, 18, pix.scaled(18, 18, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation))
                        p.end()
                        art_lbl.setPixmap(circ)
                    r_box.addWidget(art_lbl)

                name_lbl = QLabel(c.get("name", ""))
                name_lbl.setStyleSheet("color: #f1f5f9; font-size: 9.5px; font-weight: 600; border: none; background: transparent;")
                r_box.addWidget(name_lbl, 1)

                cnt = c.get("count", 1)
                prob = c.get("prob", 0.0)
                badge_text = f"×{cnt} ({prob}%)" if prob > 0 else f"×{cnt}"

                cnt_lbl = QLabel(badge_text)
                cnt_lbl.setStyleSheet("color: #38bdf8; font-size: 8.5px; font-weight: 700; border: none; background: transparent;")
                r_box.addWidget(cnt_lbl, 0, Qt.AlignRight)

                self.items_layout.addWidget(row)
                self._row_entries.append((row, cid, c.get("name", "")))
            self.items_layout.addStretch()

            target_h = min(380, 82 + len(cards) * 26)
            self.setFixedHeight(target_h)

        screen = QApplication.primaryScreen()
        screen_geo = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)

        if preview_x == -2:
            x = max(screen_geo.left() + 8, min(global_pos.x() - (self.width() // 2) + 14, screen_geo.right() - self.width() - 8))
            y = max(screen_geo.top() + 10, min(global_pos.y() + 34, screen_geo.bottom() - self.height() - 10))
        elif preview_w <= 0 or preview_x <= 0:
            x = global_pos.x() - self.width() - 8
            if x < screen_geo.left():
                x = global_pos.x() + 150 + 8
            y = max(screen_geo.top() + 10, min(global_pos.y() - 30, screen_geo.bottom() - self.height() - 10))
        else:
            x = preview_x - self.width() - 8
            if x < screen_geo.left():
                x = preview_x + preview_w + 8
            y = max(screen_geo.top() + 10, min(preview_y, screen_geo.bottom() - self.height() - 10))
        self.move(x, y)
        self._set_ctrl_visual(self.is_ctrl_held())
        self.show()
        if not self._inspect_timer.isActive():
            self._inspect_timer.start()

    def hide_impact(self, force: bool = False):
        if not force and self.isVisible() and self.is_ctrl_held():
            self._pending_hide = True
            if not self._inspect_timer.isActive():
                self._inspect_timer.start()
            return
        self._pending_hide = False
        self._hovered_row_idx = -1
        self._set_ctrl_visual(False)
        if self._inspect_timer.isActive():
            self._inspect_timer.stop()
        self.hide()


_shared_impact_popup: Optional[CardImpactPopup] = None

def get_shared_impact_popup() -> CardImpactPopup:
    global _shared_impact_popup
    if _shared_impact_popup is None:
        _shared_impact_popup = CardImpactPopup()
    return _shared_impact_popup


class ResizableOverlay(QWidget):
    """
    Sürüklenebilir (taşınabilir), alt sağ köşedeki QSizeGrip ve tüm 4 kenar/köşesinden
    tutularak serbestçe boyutu ayarlanabilir, şeffaf HUD penceresi.
    Tüm ekran çözünürlükleri ve DPI değerlerinde %100 pürüzsüz ve kararlıdır.
    Kullanıcının ayarladığı boyut ve koordinatları config.json dosyasına otomatik kaydeder.
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowStaysOnTopHint | 
            Qt.FramelessWindowHint | 
            Qt.Tool
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_AlwaysShowToolTips, True)
        self.setMouseTracking(True)
        
        self.panel_key: Optional[str] = None
        self._save_geo_timer: Optional[QTimer] = None
        self._margin = 8
        self.is_moving = False
        self.is_resizing = False
        self.resize_edge: Optional[str] = None
        self.drag_position: Optional[QPoint] = None
        self.drag_start_geo = QRect()
        self.drag_start_pos = QPoint()
        self.setMinimumSize(180, 80)

    def nativeEvent(self, eventType, message):
        """
        Windows işletim sistemi seviyesinde (WM_NCHITTEST) 4 kenar ve 4 köşe boyutlandırma yakalaması.
        Child widget'lar fareyi yakalasa bile Windows bu mesajı en üst pencere seviyesinde değerlendirir.
        Böylece pencere tüm 4 köşesinden ve tüm 4 kenarından donanımsal akıcılıkta büyütülüp küçültülebilir.
        """
        try:
            if eventType == b"windows_generic_MSG":
                addr = int(message)
                msg = wintypes.MSG.from_address(addr)
                if msg.message == WM_NCHITTEST:
                    # Windows WM_NCHITTEST fiziksel piksel gönderir.
                    # QCursor.pos() ise Qt'nin DPR ölçekli mantıksal koordinatını verir.
                    local_pos = self.mapFromGlobal(QCursor.pos())
                    lx, ly = local_pos.x(), local_pos.y()
                    w, h = self.width(), self.height()
                    m = self._margin
                    
                    if 0 <= lx < w and 0 <= ly < h:
                        on_left = lx < m
                        on_right = lx >= w - m
                        on_top = ly < m
                        on_bottom = ly >= h - m
                        
                        if on_top and on_left:
                            return True, HTTOPLEFT
                        if on_top and on_right:
                            return True, HTTOPRIGHT
                        if on_bottom and on_left:
                            return True, HTBOTTOMLEFT
                        if on_bottom and on_right:
                            return True, HTBOTTOMRIGHT
                        if on_left:
                            return True, HTLEFT
                        if on_right:
                            return True, HTRIGHT
                        if on_top:
                            return True, HTTOP
                        if on_bottom:
                            return True, HTBOTTOM
                elif msg.message == 0x0232:  # WM_EXITSIZEMOVE
                    self.save_panel_geometry()
        except Exception:
            pass
        return super().nativeEvent(eventType, message)

    def save_panel_geometry(self):
        """Panel boyut ve konumunu config.json dosyasına kalıcı olarak yazar."""
        if not getattr(self, "panel_key", None):
            return
        if getattr(self, "is_minimized", False):
            return
        geo = self.geometry()
        if geo.width() < 100 or geo.height() < 50:
            return
        try:
            cfg = get_config()
            overlay_cfg = cfg.setdefault("overlay", {})
            geos = overlay_cfg.setdefault("panel_geometries", {})
            geos[self.panel_key] = {
                "x": geo.x(),
                "y": geo.y(),
                "w": geo.width(),
                "h": geo.height()
            }
            save_config(cfg)
        except Exception:
            pass

    def restore_panel_geometry(self, default_rect: Optional[QRect] = None) -> bool:
        """Kayıtlı boyut ve konumu config.json dosyasından okuyup panele uygular."""
        if not getattr(self, "panel_key", None):
            if default_rect:
                self.setGeometry(default_rect)
            return False
        try:
            cfg = get_config()
            geos = cfg.get("overlay", {}).get("panel_geometries", {})
            saved = geos.get(self.panel_key)
            if not saved or not isinstance(saved, dict):
                if default_rect:
                    self.setGeometry(default_rect)
                return False
            
            gx = saved.get("x")
            gy = saved.get("y")
            gw = saved.get("w")
            gh = saved.get("h")
            if gx is None or gy is None or gw is None or gh is None:
                if default_rect:
                    self.setGeometry(default_rect)
                return False

            s_rect = get_screen_bounds()
            gw = max(self.minimumWidth(), min(int(s_rect.width() * 0.60), int(gw)))
            gh = max(self.minimumHeight(), min(s_rect.height() - 30, int(gh)))
            gx = max(s_rect.x(), min(s_rect.x() + s_rect.width() - 80, int(gx)))
            gy = max(s_rect.y(), min(s_rect.y() + s_rect.height() - 80, int(gy)))

            self.setGeometry(gx, gy, gw, gh)
            return True
        except Exception:
            if default_rect:
                self.setGeometry(default_rect)
            return False

    def _schedule_save_geometry(self):
        if not getattr(self, "panel_key", None) or getattr(self, "is_minimized", False):
            return
        if not hasattr(self, "_save_geo_timer") or self._save_geo_timer is None:
            self._save_geo_timer = QTimer(self)
            self._save_geo_timer.setSingleShot(True)
            self._save_geo_timer.timeout.connect(self.save_panel_geometry)
        self._save_geo_timer.start(800)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._schedule_save_geometry()

    def moveEvent(self, event):
        super().moveEvent(event)
        self._schedule_save_geometry()

    def start_window_drag(self, global_pos: QPoint):
        self.is_moving = True
        self.drag_position = global_pos - self.pos()

    def update_window_drag(self, global_pos: QPoint):
        if getattr(self, "is_moving", False) and self.drag_position is not None:
            self.move(global_pos - self.drag_position)

    def end_window_drag(self):
        self.is_moving = False
        self.drag_position = None
        self.save_panel_geometry()

    def _get_resize_edge(self, pos: QPoint) -> Optional[str]:
        w = self.width()
        h = self.height()
        m = self._margin
        px = pos.x()
        py = pos.y()
        if not (0 <= px < w and 0 <= py < h):
            return None
        on_left = px < m
        on_right = px >= w - m
        on_top = py < m
        on_bottom = py >= h - m

        if on_top and on_left:
            return "TOPLEFT"
        elif on_top and on_right:
            return "TOPRIGHT"
        elif on_bottom and on_left:
            return "BOTTOMLEFT"
        elif on_bottom and on_right:
            return "BOTTOMRIGHT"
        elif on_left:
            return "LEFT"
        elif on_right:
            return "RIGHT"
        elif on_top:
            return "TOP"
        elif on_bottom:
            return "BOTTOM"
        return None

    def _update_cursor_for_edge(self, edge: Optional[str]):
        if edge in ("TOPLEFT", "BOTTOMRIGHT"):
            self.setCursor(Qt.SizeFDiagCursor)
        elif edge in ("TOPRIGHT", "BOTTOMLEFT"):
            self.setCursor(Qt.SizeBDiagCursor)
        elif edge in ("LEFT", "RIGHT"):
            self.setCursor(Qt.SizeHorCursor)
        elif edge in ("TOP", "BOTTOM"):
            self.setCursor(Qt.SizeVerCursor)
        else:
            self.unsetCursor()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            pos = event.position().toPoint()
            edge = self._get_resize_edge(pos)
            if edge:
                self.is_resizing = True
                self.resize_edge = edge
                self.drag_start_geo = self.geometry()
                self.drag_start_pos = event.globalPosition().toPoint()
                event.accept()
                return
            elif pos.y() <= 38 and pos.x() >= 14 and pos.x() <= self.width() - 14 and pos.y() >= 8:
                # Başlık alanından sürükleme (kenarlardan uzakta)
                self.is_moving = True
                self.drag_position = event.globalPosition().toPoint() - self.pos()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        gpos = event.globalPosition().toPoint()
        if self.is_resizing and self.resize_edge:
            delta = gpos - self.drag_start_pos
            orig = self.drag_start_geo
            min_w = self.minimumWidth()
            min_h = self.minimumHeight()

            new_x = orig.x()
            new_y = orig.y()
            new_w = orig.width()
            new_h = orig.height()

            edge = self.resize_edge
            if "RIGHT" in edge:
                new_w = max(min_w, orig.width() + delta.x())
            elif "LEFT" in edge:
                calc_w = orig.width() - delta.x()
                if calc_w >= min_w:
                    new_w = calc_w
                    new_x = orig.x() + delta.x()
                else:
                    new_w = min_w
                    new_x = orig.right() - min_w + 1

            if "BOTTOM" in edge:
                new_h = max(min_h, orig.height() + delta.y())
            elif "TOP" in edge:
                calc_h = orig.height() - delta.y()
                if calc_h >= min_h:
                    new_h = calc_h
                    new_y = orig.y() + delta.y()
                else:
                    new_h = min_h
                    new_y = orig.bottom() - min_h + 1

            self.setGeometry(new_x, new_y, new_w, new_h)
            event.accept()
            return
        elif self.is_moving:
            if self.drag_position is not None:
                self.move(gpos - self.drag_position)
            event.accept()
            return
        else:
            edge = self._get_resize_edge(event.position().toPoint())
            self._update_cursor_for_edge(edge)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        was_resizing = self.is_resizing
        was_moving = self.is_moving
        if self.is_resizing:
            self.is_resizing = False
            self.resize_edge = None
            self.unsetCursor()
        if self.is_moving:
            self.is_moving = False
            self.drag_position = None
            self.unsetCursor()
        if was_resizing or was_moving:
            self.save_panel_geometry()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event):
        if not self.is_resizing and not self.is_moving:
            self.unsetCursor()
        super().leaveEvent(event)


class MinimalCardItem(QFrame):
    """
    Kompakt HDT stili (21px yükseklik) orijinal Tile Art şeriti + Sinerji Işıltısı ve [🎁] badge.
    Çizim QPainter ile yüksek performanslı ve akıcı yapılır.
    """
    def __init__(self, card_id, name, cost, count, prob=None, rarity="COMMON", 
                 is_drawn=False, is_created=False, is_hint=False, side="left", parent_overlay=None):
        super().__init__()
        self.card_id = card_id
        self.card_name = name
        self.cost = cost
        self.count = count
        self.prob = prob
        self.rarity = rarity
        self.is_drawn = is_drawn
        self.is_created = is_created
        self.is_hint = is_hint
        self.side = side
        self.parent_overlay = parent_overlay
        
        self.is_synergy = False
        self.bottom_count = 0
        self.is_dimmed = False
        # Kullanıcı isteği doğrultusunda kompakt 21px yükseklik
        self.setFixedHeight(21)
        self.setMouseTracking(True)
        
        self.preview_popup = get_shared_preview_popup()
        self.img_mgr = CardImageManager.get_instance()
        self.tile_pixmap: Optional[QPixmap] = None
        self.is_hovered = False
        
        if self.card_id:
            cached_pix = self.img_mgr.get_cached_tile_pixmap(self.card_id)
            if cached_pix and not cached_pix.isNull():
                self.tile_pixmap = cached_pix
            else:
                tile_path = self.img_mgr.get_tile_path(self.card_id)
                if self.img_mgr.has_tile(self.card_id):
                    self._load_tile(tile_path)
                else:
                    self.img_mgr.signals.tile_ready.connect(self._on_tile_signal)
                    self.img_mgr.get_tile(self.card_id, on_ready=self._on_tile_ready)

    def set_synergy(self, active: bool):
        """Sinerji/tetikleme vurgusunu günceller."""
        if self.is_synergy != active:
            self.is_synergy = active
            self.update()

    def set_dimmed(self, dimmed: bool):
        """Sinerji araması sırasında eşleşmeyen kartları hafifçe karartır."""
        if self.is_dimmed != dimmed:
            self.is_dimmed = dimmed
            self.update()

    def _on_tile_signal(self, card_id: str, path: str):
        if self.card_id:
            c1 = self.card_id.replace("CORE_", "").replace("VAN_", "").replace("WON_", "")
            c2 = card_id.replace("CORE_", "").replace("VAN_", "").replace("WON_", "")
            if self.card_id == card_id or c1 == c2:
                self._load_tile(path)
                self.update()

    def _on_tile_ready(self, card_id, path):
        if card_id == self.card_id and os.path.exists(path):
            run_on_ui_thread(lambda: self._on_tile_signal(card_id, path))

    def _load_tile(self, path):
        if path and os.path.exists(path):
            pix = QPixmap(path)
            if not pix.isNull():
                self.tile_pixmap = pix
                if self.card_id:
                    self.img_mgr.cache_tile_pixmap(self.card_id, pix)

    def enterEvent(self, event):
        self.is_hovered = True
        self.update()
        if self.preview_popup and self.card_id and not self.card_id.startswith("CREATED_"):
            g_pos = self.mapToGlobal(QPoint(0, 0))
            self.preview_popup.show_preview(
                self.card_id, g_pos, self.width(), self.height(), side=self.side
            )
        if self.parent_overlay and hasattr(self.parent_overlay, "on_card_hovered"):
            self.parent_overlay.on_card_hovered(self.card_id)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.is_hovered = False
        self.update()
        if self.preview_popup:
            self.preview_popup.hide_preview()
        if self.parent_overlay and hasattr(self.parent_overlay, "on_card_unhovered"):
            self.parent_overlay.on_card_unhovered()
        super().leaveEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.setRenderHint(QPainter.TextAntialiasing)

            w = self.width()
            h = self.height()
            mana_w = 21
            count_w = 20

            # Güvenlik önlemi: Eğer tile henüz yüklenmemişse disk veya hafıza önbelleğine bak
            if (not self.tile_pixmap or self.tile_pixmap.isNull()) and self.card_id:
                cached = self.img_mgr.get_cached_tile_pixmap(self.card_id)
                if cached and not cached.isNull():
                    self.tile_pixmap = cached
                elif self.img_mgr.has_tile(self.card_id):
                    self._load_tile(self.img_mgr.get_tile_path(self.card_id))

            # 1. Tile Arka Planı veya Koyu Gradyan
            if self.tile_pixmap and not self.tile_pixmap.isNull():
                tw = self.tile_pixmap.width()
                th = self.tile_pixmap.height()
                draw_w = w - mana_w
                target_rect = QRect(mana_w, 0, draw_w, h)
                src_rect = QRect(0, 0, tw, th)
                painter.drawPixmap(target_rect, self.tile_pixmap, src_rect)

                fade_grad = QLinearGradient(mana_w, 0, mana_w + int(draw_w * 0.70), 0)
                fade_grad.setColorAt(0.0, QColor(10, 15, 26, 240))
                fade_grad.setColorAt(0.55, QColor(10, 15, 26, 160))
                fade_grad.setColorAt(1.0, QColor(10, 15, 26, 40))
                painter.fillRect(target_rect, fade_grad)
            else:
                bg_grad = QLinearGradient(0, 0, w, 0)
                bg_grad.setColorAt(0.0, QColor(15, 23, 42, 220))
                bg_grad.setColorAt(1.0, QColor(30, 41, 59, 180))
                painter.fillRect(self.rect(), bg_grad)

            # 2. Firestone Sinerji / Tetikleme Işıltısı
            if self.is_synergy:
                painter.fillRect(self.rect().adjusted(1, 1, -1, -1), QColor(56, 189, 248, 60))
                glow_pen = QPen(QColor("#38bdf8"), 2)
                painter.setPen(glow_pen)
                painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 2, 2)
            elif self.is_dimmed:
                painter.fillRect(self.rect(), QColor(0, 0, 0, 160))
            elif self.is_hovered:
                painter.fillRect(self.rect(), QColor(255, 255, 255, 25))
                painter.setPen(QPen(QColor(255, 255, 255, 60), 1))
                painter.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 2, 2)
            elif self.is_hint:
                painter.fillRect(self.rect(), QColor(56, 189, 248, 15))
            else:
                painter.setPen(QPen(QColor(255, 255, 255, 12), 1))
                painter.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 2, 2)

            if self.is_drawn:
                painter.fillRect(self.rect(), QColor(0, 0, 0, 150))

            # 3. Sol Mana Kutusu
            mana_rect = QRect(0, 0, mana_w, h)
            mana_color = QColor(2, 132, 199, 230) if not self.is_drawn else QColor(30, 41, 59, 180)
            if self.is_synergy:
                mana_color = QColor(14, 165, 233, 250)
            painter.fillRect(mana_rect, mana_color)

            painter.setPen(QColor("#ffffff") if not self.is_drawn else QColor("#94a3b8"))
            f_mana = QFont("Segoe UI", 9, QFont.Bold)
            painter.setFont(f_mana)
            painter.drawText(mana_rect, Qt.AlignCenter, str(self.cost))

            # 4. Sağ Taraf (Adet Kutusu, Hediye Rozeti, Efsanevi Yıldız)
            right_offset = w - count_w
            count_rect = QRect(right_offset, 0, count_w, h)
            painter.fillRect(count_rect, QColor(10, 15, 26, 210))

            # Nadirlik Çizgisi
            rarity_color = RARITY_COLORS.get(self.rarity, "#64748b")
            painter.fillRect(QRect(right_offset - 2, 0, 2, h), QColor(rarity_color))

            # [🎁] Hediye Rozeti
            gift_w = 0
            if self.is_created:
                gift_w = 16
                gift_rect = QRect(right_offset - gift_w - 3, 2, gift_w, h - 4)
                painter.fillRect(gift_rect, QColor(217, 119, 6, 220))
                painter.setPen(QPen(QColor("#fbbf24"), 1))
                painter.drawRoundedRect(gift_rect, 2, 2)
                painter.setFont(QFont("Segoe UI Emoji", 7))
                painter.drawText(gift_rect, Qt.AlignCenter, "🎁")

            # Efsanevi Yıldız ★ veya Adet Sayısı
            painter.setFont(QFont("Segoe UI", 8.5, QFont.Bold))
            if self.rarity == "LEGENDARY":
                painter.setPen(QColor("#f59e0b"))
                painter.drawText(count_rect, Qt.AlignCenter, "★")
            else:
                painter.setPen(QColor("#f8fafc") if not self.is_drawn else QColor("#64748b"))
                painter.drawText(count_rect, Qt.AlignCenter, str(self.count))

            # 5. Çekme Olasılığı Rozeti (Obsidyen cam kapsülü & Canlı Altın/Buz Mavisi Renkler)
            prob_w = 0
            cfg = get_config().get("overlay", {})
            show_prob = cfg.get("show_probabilities", True)
            if show_prob and self.prob is not None and self.prob > 0 and not self.is_drawn and not self.is_created:
                p_text = f"{self.prob:.1f}%" if self.prob < 10.0 else f"{self.prob:.0f}%"
                prob_w = 34
                badge_h = h - 6
                badge_y = 3
                prob_rect = QRect(right_offset - gift_w - prob_w - 3, badge_y, prob_w, badge_h)
                
                # Koyu yüksek kontrastlı cam kapsül arka planı (Kart görseliyle ASLA karışmaz)
                painter.fillRect(prob_rect, QColor(10, 15, 26, 225))
                
                # Olasılığa göre premium renk kademelendirmesi
                if self.prob >= 20.0:
                    text_col = QColor("#34d399") # Yüksek çekme şansı: Canlı Zümrüt Yeşili
                    border_col = QColor(52, 211, 153, 110)
                elif self.prob >= 10.0:
                    text_col = QColor("#38bdf8") # Güçlü çekme şansı: Kristal Buz Mavisi
                    border_col = QColor(56, 189, 248, 100)
                else:
                    text_col = QColor("#f1f5f9") # Standart çekme şansı: Parlak Beyaz
                    border_col = QColor(255, 255, 255, 40)
                    
                painter.setPen(QPen(border_col, 1))
                painter.drawRoundedRect(prob_rect, 3, 3)
                
                painter.setFont(QFont("Segoe UI", 8, QFont.Bold))
                painter.setPen(text_col)
                painter.drawText(prob_rect, Qt.AlignCenter, p_text)
                prob_w += 3

            # Known to be at the bottom of the deck (Waveshaping): drawn last
            b_cnt = getattr(self, "bottom_count", 0)
            if b_cnt > 0 and not self.is_drawn:
                partial_bottom = b_cnt < max(1, int(getattr(self, "count", 1) or 1))
                b_text = f"⤓{b_cnt}" if partial_bottom else "⤓"
                b_w = 22 if partial_bottom else 16
                b_rect = QRect(right_offset - gift_w - prob_w - b_w - 3, 3, b_w, h - 6)
                painter.fillRect(b_rect, QColor(10, 15, 26, 225))
                painter.setPen(QPen(QColor(251, 191, 36, 140), 1))
                painter.drawRoundedRect(b_rect, 3, 3)
                b_font = QFont()
                b_font.setFamilies(["Segoe UI Symbol", "Segoe UI"])
                b_font.setPointSize(8)
                b_font.setWeight(QFont.Bold)
                painter.setFont(b_font)
                painter.setPen(QColor("#fbbf24"))
                painter.drawText(b_rect, Qt.AlignCenter, b_text)
                prob_w += b_w + 3

            # 6. Kart İsmi
            text_x = mana_w + 5
            text_w = right_offset - gift_w - prob_w - text_x - 4
            text_rect = QRect(text_x, 0, max(20, text_w), h)

            painter.setFont(QFont("Segoe UI", 8.5, QFont.Bold))
            display_name = self.card_name
            if self.is_synergy:
                display_name = f"✨ {display_name}"
                painter.setPen(QColor("#e0f2fe"))
            elif self.is_drawn:
                painter.setPen(QColor("#64748b"))
            elif self.is_hint:
                painter.setPen(QColor("#93c5fd"))
            else:
                painter.setPen(QColor("#f8fafc"))

            metrics = painter.fontMetrics()
            elided_text = metrics.elidedText(display_name, Qt.ElideRight, text_rect.width())
            painter.drawText(text_rect, Qt.AlignLeft | Qt.AlignVCenter, elided_text)
        finally:
            painter.end()


class CollapsibleSection(QWidget):
    """
    Firestone stili Açılır/Kapanır Bölüm (Collapsible Section).
    """
    def __init__(self, title: str, default_expanded: bool = True):
        super().__init__()
        self.title_text = title
        self.is_expanded = default_expanded
        
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 1, 0, 1)
        layout.setSpacing(1)
        
        self.header_btn = QFrame()
        self.header_btn.setCursor(Qt.PointingHandCursor)
        self.header_btn.setStyleSheet("""
            QFrame {
                background: rgba(15, 23, 42, 0.65);
                border-top: 1px solid rgba(255, 255, 255, 0.08);
                border-bottom: 1px solid rgba(255, 255, 255, 0.08);
                border-radius: 3px;
                padding: 1px 4px;
            }
            QFrame:hover {
                background: rgba(30, 41, 59, 0.85);
                border-color: rgba(56, 189, 248, 0.35);
            }
        """)
        h_layout = QHBoxLayout(self.header_btn)
        h_layout.setContentsMargins(4, 1, 4, 1)
        
        self.title_lbl = QLabel(self.title_text)
        self.title_lbl.setStyleSheet("color: #94a3b8; font-size: 8.5px; font-weight: 700; border: none; background: transparent; letter-spacing: 0.5px;")
        h_layout.addWidget(self.title_lbl)
        h_layout.addStretch()
        
        self.arrow_lbl = QLabel("▾" if self.is_expanded else "▸")
        self.arrow_lbl.setStyleSheet("color: #64748b; font-size: 10px; font-weight: 700; border: none; background: transparent;")
        h_layout.addWidget(self.arrow_lbl)
        
        layout.addWidget(self.header_btn)
        
        self.content_widget = QWidget()
        self.content_widget.setStyleSheet("background: transparent;")
        self.content_layout = QVBoxLayout(self.content_widget)
        self.content_layout.setContentsMargins(0, 1, 0, 1)
        self.content_layout.setSpacing(1)
        layout.addWidget(self.content_widget)
        
        self.content_widget.setVisible(self.is_expanded)
        self.header_btn.mousePressEvent = self._toggle_expanded

    def set_title(self, text: str):
        self.title_text = text
        self.title_lbl.setText(text)

    def _toggle_expanded(self, event):
        self.is_expanded = not self.is_expanded
        self.content_widget.setVisible(self.is_expanded)
        self.arrow_lbl.setText("▾" if self.is_expanded else "▸")

    def clear_content(self):
        while self.content_layout.count() > 0:
            it = self.content_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

    def add_widget(self, widget: QWidget):
        self.content_layout.addWidget(widget)


class EndTurnTimerOverlay(QWidget):
    """
    Hearthstone 'END TURN' butonunun tam üzerine konumlandırılan canlı süre sayacı.
    Tıklamaları yutmaz (WindowTransparentForInput), butona basmayı engellemez.
    """
    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowStaysOnTopHint | 
            Qt.FramelessWindowHint | 
            Qt.Tool | 
            Qt.WindowTransparentForInput
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFixedSize(94, 28)
        self.update_position()
        
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        
        self.pill = QFrame(self)
        self.pill.setStyleSheet("""
            QFrame {
                background-color: rgba(10, 15, 26, 0.92);
                border: 1px solid rgba(56, 189, 248, 0.60);
                border-radius: 14px;
            }
        """)
        p_layout = QHBoxLayout(self.pill)
        p_layout.setContentsMargins(6, 2, 6, 2)
        
        self.time_lbl = QLabel("⏳ 75s")
        self.time_lbl.setAlignment(Qt.AlignCenter)
        self.time_lbl.setStyleSheet("color: #38bdf8; font-size: 10.5px; font-weight: 800; border: none; background: transparent;")
        p_layout.addWidget(self.time_lbl)
        layout.addWidget(self.pill)

    def apply_config(self, cfg: Dict[str, Any] = None):
        if cfg is None:
            cfg = get_config().get("overlay", {})
        op = max(0.2, min(1.0, cfg.get("opacity", 0.85)))
        self.setWindowOpacity(op)
        if not cfg.get("show_end_turn_timer", True):
            self.hide()

    def update_position(self, is_discover_active: bool = False):
        try:
            hs_rect = get_hearthstone_window_rect()
            if hs_rect:
                wx, wy, ww, wh = hs_rect
            else:
                s_geo = get_screen_bounds()
                wx, wy, ww, wh = s_geo.x(), s_geo.y(), s_geo.width(), s_geo.height()

            target_ratio = 16.0 / 9.0
            current_ratio = ww / max(1, wh)
            if current_ratio > target_ratio:
                game_w = wh * target_ratio
                game_h = wh
                game_x = wx + (ww - game_w) / 2.0
                game_y = wy
            else:
                game_w = ww
                game_h = ww / target_ratio
                game_x = wx
                game_y = wy + (wh - game_h) / 2.0

            # Hearthstone 16:9 tahtasında 'END TURN' / 'ENEMY TURN' butonu:
            # Buton sol kenarı: game_x + game_w * 0.785, dikey merkezi: game_y + game_h * 0.460
            if is_discover_active:
                # Discover/Choose One sırasında 3. kartın üzerine binmemesi için sayacı butonun hemen üst kısmına güvenle yerleştir
                tx = int(game_x + game_w * 0.785)
                ty = int(game_y + game_h * 0.380)
            else:
                # Canlı süre sayacı tam butonun sol bitişiğinde yer alır (ASLA deste listesiyle çakışmaz):
                tx = int(game_x + game_w * 0.782 - self.width() - 8)
                ty = int(game_y + game_h * 0.460 - (self.height() / 2))
            self.move(tx, ty)
        except Exception:
            pass

    def update_time(self, turn_start: float, is_friendly: bool, turn_timeout: int = 75):
        if turn_start <= 0:
            self.hide()
            return
            
        elapsed = time.time() - turn_start
        effective_timeout = max(15, min(90, turn_timeout))
        remaining = max(0, int(effective_timeout - elapsed))
        
        if is_friendly:
            if remaining <= 20:
                color = "#ef4444"
                border = "rgba(239, 68, 68, 0.9)"
                txt = t("timer.rope_burning") if remaining == 0 else t("timer.rope_countdown", sec=remaining)
            else:
                color = "#38bdf8"
                border = "rgba(56, 189, 248, 0.6)"
                txt = f"⏳ {remaining}s"
        else:
            if remaining <= 20:
                color = "#f97316"
                border = "rgba(249, 115, 22, 0.9)"
                txt = t("timer.opp_rope") if remaining == 0 else t("timer.rope_countdown", sec=remaining)
            else:
                color = "#fbbf24"
                border = "rgba(245, 158, 11, 0.6)"
                txt = t("timer.opp_countdown", sec=remaining)
            
        self.time_lbl.setText(txt)
        self.time_lbl.setStyleSheet(f"color: {color}; font-size: 11px; font-weight: 800; border: none; background: transparent;")
        self.pill.setStyleSheet(f"background-color: rgba(10, 15, 26, 0.90); border: 1px solid {border}; border-radius: 16px;")
        if not self.isVisible():
            self.show()


class MulliganScreenOverlay(QWidget):
    """
    Firestone stili Kart Üstü Mulligan İstatistikleri (Kept% & Impact Rozetleri).
    Mulligan sırasında ekrandaki kartların hemen üstünde iki sütunlu olarak
    oyuncuların tutma yüzdesini (Kept%) ve kazanma etkisini (Impact +/-) gösterir.
    Tıklamaları engellemez (WindowTransparentForInput).
    """
    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowStaysOnTopHint | 
            Qt.FramelessWindowHint | 
            Qt.Tool | 
            Qt.WindowTransparentForInput
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.advice_items: List[Dict[str, Any]] = []

    def update_advice(self, advice_list: List[Dict[str, Any]], has_coin: bool = False):
        is_4_cards = has_coin or (advice_list and len(advice_list) >= 4)
        max_allowed = 4 if is_4_cards else 3
        self.advice_items = advice_list[:max_allowed] if advice_list else []
        self.has_coin = is_4_cards
        
        hs_rect = get_hearthstone_window_rect()
        if hs_rect:
            wx, wy, ww, wh = hs_rect
        else:
            s_geo = get_screen_bounds()
            wx, wy, ww, wh = s_geo.x(), s_geo.y(), s_geo.width(), s_geo.height()

        # Hearthstone 16:9 Gerçek Oyun Görüş Alanı (Viewport) Hesaplaması
        # Laptop veya monitör 16:10 / 21:9 veya farklı en-boy oranına sahip olsa dahi
        # rozetler fiziksel kartların tam üstüne oturur.
        target_ratio = 16.0 / 9.0
        current_ratio = ww / max(1, wh)
        if current_ratio > target_ratio:
            game_w = wh * target_ratio
            game_h = wh
            game_x = wx + (ww - game_w) / 2.0
            game_y = wy
        else:
            game_w = ww
            game_h = ww / target_ratio
            game_x = wx
            game_y = wy + (wh - game_h) / 2.0

        # Rozet barı kartların üst kenarının hemen üstünde (Hearthstone kartları 0.35 * game_h civarında başlar)
        oy = int(game_y + game_h * 0.245)
        oh = int(max(48, min(95, game_h * 0.12)))
        self.setGeometry(int(game_x), oy, int(game_w), oh)
        self.game_w = game_w
        self.game_h = game_h
        self.update()

    def paintEvent(self, event):
        if not self.advice_items:
            return
            
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setRenderHint(QPainter.TextAntialiasing)
            
            w = self.width()
            h = self.height()
            ref_h = getattr(self, "game_h", h)
            scale = min(1.0, max(0.68, ref_h / 900.0))
            badge_w = int(135 * scale)
            badge_h = int(42 * scale)
            badge_y = max(2, int((h - badge_h) / 2))
            
            # Ekran genişliği ne olursa olsun kartların tam merkezine hizalanır
            is_4_cards = getattr(self, "has_coin", False) or len(self.advice_items) >= 4
            if is_4_cards:
                # 4 kart (Coin var / 2. başlayan oyuncu): Ekran x oranları
                centers_ratio = [0.286, 0.427, 0.573, 0.714]
            else:
                # 3 kart (Coin yok / 1. başlayan oyuncu): Ekran x oranları
                centers_ratio = [0.354, 0.500, 0.646]
            
            for idx, adv in enumerate(self.advice_items):
                slot_idx = adv.get("slot_idx", idx)
                if slot_idx is None or slot_idx >= len(centers_ratio):
                    continue
                cx = int(w * centers_ratio[slot_idx])
                rx = cx - (badge_w // 2)
                rect = QRect(rx, badge_y, badge_w, badge_h)
                
                kept_str = adv.get("kept_str", f"{adv.get('keep_rate', 50):.1f}%")
                impact_str = adv.get("impact_str", "+0.00")
                kept_col = QColor(adv.get("kept_color", "#34d399"))
                imp_col = QColor(adv.get("impact_color", "#34d399"))
                
                # 1. Rozet Arka Planı (Koyu cam efektli)
                painter.setPen(QPen(QColor(255, 255, 255, 45), 1.0))
                painter.setBrush(QColor(10, 15, 26, 235))
                painter.drawRoundedRect(rect, 6, 6)
                
                # 2. Dikey Ayırıcı Çizgi (İki sütun arası)
                mid_x = rx + (badge_w // 2)
                painter.setPen(QPen(QColor(255, 255, 255, 30), 1.0))
                painter.drawLine(mid_x, badge_y + 6, mid_x, badge_y + badge_h - 6)
                
                # 3. Sol Sütun: Kept%
                f_hdr_sz = max(6.5, 7.5 * scale)
                f_val_sz = max(8.5, 10.0 * scale)
                
                left_hdr_rect = QRect(rx + 4, badge_y + 3, (badge_w // 2) - 8, int(15 * scale))
                painter.setFont(QFont("Segoe UI", f_hdr_sz, QFont.DemiBold))
                painter.setPen(QColor("#94a3b8"))
                painter.drawText(left_hdr_rect, Qt.AlignCenter, "Kept%")
                
                left_val_rect = QRect(rx + 4, badge_y + int(18 * scale), (badge_w // 2) - 8, int(19 * scale))
                painter.setFont(QFont("Segoe UI", f_val_sz, QFont.Bold))
                painter.setPen(kept_col)
                painter.drawText(left_val_rect, Qt.AlignCenter, kept_str)
                
                # 4. Sağ Sütun: Impact
                right_hdr_rect = QRect(mid_x + 4, badge_y + 3, (badge_w // 2) - 8, int(15 * scale))
                painter.setFont(QFont("Segoe UI", f_hdr_sz, QFont.DemiBold))
                painter.setPen(QColor("#94a3b8"))
                painter.drawText(right_hdr_rect, Qt.AlignCenter, "Impact")
                
                right_val_rect = QRect(mid_x + 4, badge_y + int(18 * scale), (badge_w // 2) - 8, int(19 * scale))
                painter.setFont(QFont("Segoe UI", f_val_sz, QFont.Bold))
                painter.setPen(imp_col)
                painter.drawText(right_val_rect, Qt.AlignCenter, impact_str)
        finally:
            painter.end()


class DeckMulliganOverviewOverlay(ResizableOverlay):
    """
    Firestone stili Sol Taraf 'Deck mulligan overview' Tablosu (Görsel 1).
    Mulligan başladığında sol tarafta açılır; destedeki tüm kartların
    Kept% ve Impact sıralamasını detaylı bir tablo halinde sunar.
    Mulligan bittiğinde otomatik kapanır.
    """
    def __init__(self, game_state):
        super().__init__()
        self.game_state = game_state
        self.panel_key = "mulligan_overview"
        self.setWindowTitle("Topstone Deck Mulligan Overview")
        s_rect = get_screen_bounds()
        w = int(max(265, min(310, 278 * (s_rect.width() / 1920.0))))
        h = int(min(s_rect.height() * 0.70, 500))
        def_rect = QRect(s_rect.x() + 12, s_rect.y() + int(s_rect.height() * 0.08), w, h)
        if not self.restore_panel_geometry(def_rect):
            self.setGeometry(def_rect)
        
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(6, 6, 6, 6)
        
        self.container = QFrame(self)
        self.container.setStyleSheet("""
            QFrame#MulliganOverviewContainer {
                background-color: rgba(10, 15, 26, 0.90);
                border: 1px solid rgba(255, 255, 255, 0.14);
                border-radius: 8px;
            }
        """)
        self.container.setObjectName("MulliganOverviewContainer")
        c_layout = QVBoxLayout(self.container)
        c_layout.setContentsMargins(8, 6, 8, 8)
        c_layout.setSpacing(4)
        
        # 1. Başlık ve Üst Bilgiler
        self.header_frame = QFrame()
        self.header_frame.setStyleSheet("background: transparent; border: none;")
        h_layout = QVBoxLayout(self.header_frame)
        h_layout.setContentsMargins(0, 0, 0, 0)
        h_layout.setSpacing(1)
        
        top_title_row = QHBoxLayout()
        title_lbl = QLabel(t("mull_ov.title"))
        title_lbl.setStyleSheet("color: #f8fafc; font-size: 11px; font-weight: 800; border: none; background: transparent;")
        top_title_row.addWidget(title_lbl)
        top_title_row.addStretch()
        
        close_btn = QPushButton("✕")
        close_btn.setFixedSize(16, 16)
        close_btn.setStyleSheet("color: #94a3b8; font-size: 10px; font-weight: 700; background: transparent; border: none;")
        close_btn.clicked.connect(self.hide)
        top_title_row.addWidget(close_btn)
        h_layout.addLayout(top_title_row)
        
        self.deck_sub_lbl = QLabel("Custom Rogue")
        self.deck_sub_lbl.setStyleSheet("color: #38bdf8; font-size: 10px; font-weight: 700; border: none; background: transparent;")
        h_layout.addWidget(self.deck_sub_lbl)
        
        # Meta Alt Bilgi Çipleri (Canlı Topluluk Verisi)
        self.chips_lbl = QLabel(t("mull_ov.syncing"))
        self.chips_lbl.setStyleSheet("color: #94a3b8; font-size: 7.5px; font-weight: 500; border: none; background: transparent; line-height: 1.2;")
        h_layout.addWidget(self.chips_lbl)
        c_layout.addWidget(self.header_frame)
        
        self.header_frame.mousePressEvent = lambda e: self.start_window_drag(e.globalPosition().toPoint()) if e.button() == Qt.LeftButton else None
        self.header_frame.mouseMoveEvent = lambda e: self.update_window_drag(e.globalPosition().toPoint())
        self.header_frame.mouseReleaseEvent = lambda e: self.end_window_drag()
        
        # 2. Tablo Başlık Satırı (Kept% | Card | Impact)
        th_frame = QFrame()
        th_frame.setStyleSheet("""
            QFrame {
                background: rgba(15, 23, 42, 0.75);
                border-bottom: 1px solid rgba(255, 255, 255, 0.12);
                padding: 2px 4px;
            }
        """)
        th_layout = QHBoxLayout(th_frame)
        th_layout.setContentsMargins(4, 2, 4, 2)
        th_layout.setSpacing(4)
        
        th_kept = QLabel(t("mull_ov.kept"))
        th_kept.setFixedWidth(46)
        th_kept.setStyleSheet("color: #94a3b8; font-size: 8px; font-weight: 700; background: transparent; border: none;")
        th_layout.addWidget(th_kept)
        
        th_card = QLabel(t("mull_ov.card"))
        th_card.setStyleSheet("color: #94a3b8; font-size: 8px; font-weight: 700; background: transparent; border: none;")
        th_layout.addWidget(th_card, 1)
        
        th_imp = QLabel(t("mull_ov.impact"))
        th_imp.setFixedWidth(44)
        th_imp.setAlignment(Qt.AlignRight)
        th_imp.setStyleSheet("color: #94a3b8; font-size: 8px; font-weight: 700; background: transparent; border: none;")
        th_layout.addWidget(th_imp)
        c_layout.addWidget(th_frame)
        
        # 3. Scrollable Tablo Satırları
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("""
            QScrollArea { border: none; background: transparent; }
            QScrollBar:vertical {
                border: none;
                background: rgba(0, 0, 0, 0.1);
                width: 4px;
                margin: 0px;
            }
            QScrollBar::handle:vertical {
                background: rgba(255, 255, 255, 0.2);
                border-radius: 2px;
                min-height: 20px;
            }
        """)
        self.table_box = QWidget()
        self.table_box.setStyleSheet("background: transparent;")
        self.table_layout = QVBoxLayout(self.table_box)
        self.table_layout.setContentsMargins(0, 0, 0, 0)
        self.table_layout.setSpacing(2)
        self.scroll.setWidget(self.table_box)
        c_layout.addWidget(self.scroll)
        
        # Size Grip
        self.grip = QSizeGrip(self)
        self.grip.setFixedSize(16, 16)
        self.grip.setStyleSheet("background: transparent;")
        grip_layout = QHBoxLayout()
        grip_layout.addStretch()
        grip_layout.addWidget(self.grip)
        c_layout.addLayout(grip_layout)
        
        main_layout.addWidget(self.container)
        self.last_overview_hash = None

    def update_overview(self, deck_name: str, opp_class: str, overview_list: List[Dict[str, Any]], mull_meta: Optional[Dict[str, Any]] = None):
        if not overview_list:
            return
            
        s_rect = get_screen_bounds()
        hs_rect = get_hearthstone_window_rect()
        if hs_rect:
            wx, wy, ww, wh = hs_rect
        else:
            wx, wy, ww, wh = s_rect.x(), s_rect.y(), s_rect.width(), s_rect.height()
        w = int(max(265, min(310, 278 * (ww / 1920.0))))
        h = int(min(wh * 0.70, 500))
        if not getattr(self, "_user_moved", False):
            self.setGeometry(wx + int(12 * (ww / 1920.0)), wy + int(wh * 0.08), w, h)

        meta = mull_meta or {}
        meta_sig = (meta.get("is_live"), meta.get("archetype_name"), meta.get("games"), meta.get("winrate"), meta.get("using_matchup"))
        cur_hash = (deck_name, opp_class, meta_sig, tuple((c.get("card_id"), c.get("impact"), c.get("kept_pct")) for c in overview_list))
        if cur_hash == self.last_overview_hash and self.table_layout.count() > 0:
            return
            
        self.last_overview_hash = cur_hash
        self.deck_sub_lbl.setText(deck_name or t("mull_ov.custom_deck"))
        _ck = {"DEATHKNIGHT": "death_knight", "DEMONHUNTER": "demon_hunter"}.get((opp_class or "").upper(), (opp_class or "").lower())
        cls_name = t("stats." + _ck) if opp_class and opp_class != "UNKNOWN" else t("mull_ov.all_classes")
        if cls_name.startswith("stats."):
            cls_name = (opp_class or "").capitalize()
        if meta.get("is_live"):
            arch_lbl = meta.get("archetype_name") or deck_name or "Meta Deck"
            wr_lbl = f"{meta.get('winrate', 50.0):.1f}% WR"
            g_cnt = int(meta.get("games", 0) or 0)
            fmt_lbl = meta.get("format", "Standard")
            scope = t("mull_ov.vs_class", cls=cls_name) if meta.get("using_matchup") else t("mull_ov.all_matchups")
            self.chips_lbl.setText(t("mull_ov.live_chips", scope=scope, arch=arch_lbl, wr=wr_lbl, fmt=fmt_lbl, n=f"{g_cnt:,}"))
            self.chips_lbl.setStyleSheet("color: #7dd3fc; font-size: 7.5px; font-weight: 600; border: none; background: transparent; line-height: 1.2;")
        else:
            self.chips_lbl.setText(t("mull_ov.local_chips", cls=cls_name))
            self.chips_lbl.setStyleSheet("color: #94a3b8; font-size: 7.5px; font-weight: 500; border: none; background: transparent; line-height: 1.2;")
        
        while self.table_layout.count() > 0:
            it = self.table_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
                
        for row in overview_list:
            row_frame = QFrame()
            row_frame.setFixedHeight(21)
            row_frame.setStyleSheet("""
                QFrame {
                    background: rgba(15, 23, 42, 0.45);
                    border: 1px solid rgba(255, 255, 255, 0.04);
                    border-radius: 3px;
                }
                QFrame:hover {
                    background: rgba(30, 41, 59, 0.70);
                    border-color: rgba(56, 189, 248, 0.35);
                }
            """)
            rl = QHBoxLayout(row_frame)
            rl.setContentsMargins(4, 0, 4, 0)
            rl.setSpacing(4)
            
            # 1. Kept%
            kept_lbl = QLabel(row.get("kept_str", "50.0%"))
            kept_lbl.setFixedWidth(46)
            kept_lbl.setStyleSheet(f"color: {row.get('kept_color', '#34d399')}; font-size: 8.5px; font-weight: 700; background: transparent; border: none;")
            rl.addWidget(kept_lbl)
            
            # 2. Cost badge
            cost_lbl = QLabel(str(row.get("cost", 0)))
            cost_lbl.setFixedSize(14, 14)
            cost_lbl.setAlignment(Qt.AlignCenter)
            cost_lbl.setStyleSheet("background: #0284c7; color: #ffffff; font-size: 8px; font-weight: 800; border-radius: 2px; border: none;")
            rl.addWidget(cost_lbl)
            
            # 3. Card Name (never stretches past Impact column)
            full_name = str(row.get("name", "Card") or "Card")
            name_lbl = QLabel(full_name)
            name_lbl.setMinimumWidth(0)
            name_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            name_lbl.setToolTip(full_name)
            name_lbl.setStyleSheet("color: #f8fafc; font-size: 8.5px; font-weight: 600; background: transparent; border: none;")
            rl.addWidget(name_lbl, 1)
            
            # 4. Impact
            imp_lbl = QLabel(row.get("impact_str", "0.00"))
            imp_lbl.setFixedWidth(48)
            imp_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            imp_lbl.setStyleSheet(f"color: {row.get('impact_color', '#34d399')}; font-size: 8.5px; font-weight: 700; background: transparent; border: none;")
            rl.addWidget(imp_lbl)
            
            self.table_layout.addWidget(row_frame)


class DiscoverScreenOverlay(QWidget):
    """
    Topstone Akıllı Discover (Keşfet) Asistanı.
    Oyun içi Discover seçeneklerinin (2, 3 veya 4 kart) hemen üst taç kısmında
    kazanma ve sinerji oranları ile birlikte en iyi kart tavsiyesini görüntüler.
    Tıklamaları engellemez (WindowTransparentForInput).
    """
    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowStaysOnTopHint | 
            Qt.FramelessWindowHint | 
            Qt.Tool | 
            Qt.WindowTransparentForInput
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.advice_items: List[Dict[str, Any]] = []
        self.game_x = 0.0
        self.game_y = 0.0
        self.game_w = 1920.0
        self.game_h = 1080.0
        self.hovered_idx: int = -1

    def apply_config(self, cfg: Dict[str, Any] = None):
        if cfg is None:
            cfg = get_config().get("overlay", {})
        op = max(0.2, min(1.0, cfg.get("opacity", 0.85)))
        self.setWindowOpacity(op)
        if not cfg.get("show_discover_overlay", True):
            self.hide()

    def update_position(self):
        hs_rect = get_hearthstone_window_rect()
        if hs_rect:
            wx, wy, ww, wh = hs_rect
        else:
            s_geo = get_screen_bounds()
            wx, wy, ww, wh = s_geo.x(), s_geo.y(), s_geo.width(), s_geo.height()

        target_ratio = 16.0 / 9.0
        current_ratio = ww / max(1, wh)
        if current_ratio > target_ratio:
            game_w = wh * target_ratio
            game_h = wh
            game_x = wx + (ww - game_w) / 2.0
            game_y = wy
        else:
            game_w = ww
            game_h = ww / target_ratio
            game_x = wx
            game_y = wy + (wh - game_h) / 2.0

        is_assemble = any(a.get("layout_mode") == "assemble" for a in (self.advice_items or []))
        if is_assemble:
            # Cover Left & Right Assemble cards cleanly (top & bottom badges) without touching center or buttons
            oy = int(game_y + game_h * 0.140)
            oh = int(game_h * 0.720)
            self.setGeometry(int(game_x), oy, int(game_w), oh)
        else:
            # Discover / Choose One kartları Hearthstone'da ekranın ortasında dikey olarak 0.20 * game_h ile 0.65 * game_h arasındadır.
            # Tavsiye rozetleri kartların hemen üst taç kısmında (0.150 * game_h) kartları ve butonları engellemeyecek şekilde oturur.
            oy = int(game_y + game_h * 0.150)
            oh = int(max(54, min(80, game_h * 0.080)))
            self.setGeometry(int(game_x), oy, int(game_w), oh)
        self.game_x = game_x
        self.game_y = game_y
        self.game_w = game_w
        self.game_h = game_h

    def get_hovered_discover_card(self, global_pos: QPoint) -> Optional[Dict[str, Any]]:
        """Detects which on-screen Discover choice card the mouse cursor is hovering over without capturing clicks."""
        if not self.advice_items or not self.isVisible():
            return None
        gx, gy = global_pos.x(), global_pos.y()
        if any(a.get("layout_mode") == "assemble" for a in self.advice_items):
            for idx, adv in enumerate(self.advice_items):
                side = adv.get("assemble_side", "LEFT" if idx < 2 else "RIGHT")
                pos = adv.get("assemble_pos", "TOP" if (idx % 2 == 0) else "BOTTOM")
                cx = self.game_x + self.game_w * (0.170 if side == "LEFT" else 0.830)
                hw = self.game_w * 0.130
                y1 = self.game_y + self.game_h * (0.43 if pos == "TOP" else 0.59)
                y2 = self.game_y + self.game_h * (0.58 if pos == "TOP" else 0.76)
                if (cx - hw) <= gx <= (cx + hw) and y1 <= gy <= y2:
                    rect = QRect(int(cx - hw), int(y1), int(hw * 2), int(y2 - y1))
                    return {"idx": idx, "card_id": adv.get("card_id", ""), "advice": adv, "rect": rect}
            return None
        num_cards = len(self.advice_items)
        if num_cards == 2:
            centers_ratio = [0.380, 0.620]
            half_w = self.game_w * 0.095
        elif num_cards <= 3:
            centers_ratio = [0.282, 0.500, 0.718][:num_cards]
            half_w = self.game_w * 0.085
        else:
            centers_ratio = [0.230, 0.410, 0.590, 0.770][:num_cards]
            half_w = self.game_w * 0.072

        top_y = self.game_y + self.game_h * 0.150
        bot_y = self.game_y + self.game_h * 0.690
        gx, gy = global_pos.x(), global_pos.y()
        if not (top_y <= gy <= bot_y):
            return None

        for idx, adv in enumerate(self.advice_items):
            if idx >= len(centers_ratio):
                break
            cx = self.game_x + self.game_w * centers_ratio[idx]
            if (cx - half_w) <= gx <= (cx + half_w):
                rect = QRect(int(cx - half_w), int(self.game_y + self.game_h * 0.240), int(half_w * 2), int(self.game_h * 0.440))
                return {"idx": idx, "card_id": adv.get("card_id", ""), "advice": adv, "rect": rect}
        return None

    def update_advice(self, advice_list: List[Dict[str, Any]]):
        self.advice_items = advice_list
        if not advice_list:
            self.hide()
        else:
            self.update_position()
            self.update()
            self.raise_()

    def paintEvent(self, event):
        if not self.advice_items:
            return
            
        try:
            num_cards = len(self.advice_items)
            w = self.width()
            h = self.height()
            ref_h = getattr(self, "game_h", h)
            scale = min(1.0, max(0.68, ref_h / 900.0))
            is_assemble = any(a.get("layout_mode") == "assemble" for a in self.advice_items)
            
            card_w = int(195 * scale) if (num_cards == 2 or is_assemble) else int(160 * scale)
            card_h = int(46 * scale)
            card_y = max(2, int((h - card_h) / 2))
            
            if not is_assemble:
                if num_cards == 2:
                    centers_ratio = [0.380, 0.620]
                elif num_cards <= 3:
                    # Hearthstone 16:9 Discover kartlarının birebir dikey eksenleri (Sol: 0.282, Orta: 0.500, Sağ: 0.718)
                    centers_ratio = [0.282, 0.500, 0.718][:num_cards]
                else:
                    centers_ratio = [0.230, 0.410, 0.590, 0.770][:num_cards]
                
            painter = QPainter(self)
            try:
                painter.setRenderHint(QPainter.Antialiasing)
                painter.setRenderHint(QPainter.TextAntialiasing)
                
                for idx, adv in enumerate(self.advice_items):
                    if is_assemble:
                        side = adv.get("assemble_side", "LEFT" if idx < 2 else "RIGHT")
                        pos = adv.get("assemble_pos", "TOP" if (idx % 2 == 0) else "BOTTOM")
                        cx = int(w * (0.165 if side == "LEFT" else 0.835))
                        rx = max(6, min(w - card_w - 6, cx - (card_w // 2)))
                        ry = int(h * 0.08) if pos == "TOP" else int(h * 0.88)
                        ry = max(4, min(h - card_h - 4, ry))
                        rect = QRect(rx, ry, card_w, card_h)
                    else:
                        if idx >= len(centers_ratio):
                            break
                        cx = int(w * centers_ratio[idx])
                        rx = cx - (card_w // 2)
                        ry = card_y
                        rect = QRect(rx, ry, card_w, card_h)
                    
                    pct = adv.get("percentage", 50)
                    lbl = adv.get("label", t("discover.recommendation"))
                    col_hex = adv.get("color", "#10b981")
                    border_hex = adv.get("border_color", "#34d399")
                    tags = adv.get("tags", [t("discover.general_synergy")])
                    tags_text = " • ".join(tags[:2])
                    
                    # Arka plan kutusu (Koyu cam efektli)
                    is_hov = (idx == getattr(self, "hovered_idx", -1))
                    painter.setPen(QPen(QColor("#fbbf24" if is_hov else border_hex), 2.2 if is_hov else 1.4))
                    painter.setBrush(QColor(15, 23, 42, 245) if is_hov else QColor(10, 15, 26, 235))
                    painter.drawRoundedRect(rect, 6, 6)
                    
                    # Üst satır: Tavsiye Etiketi ve Yüzde / Etki
                    f_top_sz = int(max(7.0, 8.5 * scale))
                    f_pct_sz = int(max(8.5, 10.5 * scale))
                    f_sub_sz = int(max(6.5, 7.5 * scale))
                    
                    top_rect = QRect(rx + 8, ry + 4, card_w - 16, int(18 * scale))
                    painter.setFont(QFont("Segoe UI", f_top_sz, QFont.Bold))
                    painter.setPen(QColor(col_hex))
                    painter.drawText(top_rect, Qt.AlignLeft | Qt.AlignVCenter, lbl)
                    
                    pct_rect = QRect(rx + 8, ry + 3, card_w - 16, int(20 * scale))
                    painter.setFont(QFont("Segoe UI", f_pct_sz, QFont.Bold))
                    painter.setPen(QColor(col_hex))
                    painter.drawText(pct_rect, Qt.AlignRight | Qt.AlignVCenter, f"{pct}%")
                    
                    # Alt satır: Sinerji Etiketleri
                    sub_rect = QRect(rx + 8, ry + int(23 * scale), card_w - 16, int(16 * scale))
                    painter.setFont(QFont("Segoe UI", f_sub_sz, QFont.DemiBold))
                    painter.setPen(QColor("#93c5fd"))
                    painter.drawText(sub_rect, Qt.AlignLeft | Qt.AlignVCenter, tags_text)
            finally:
                if painter.isActive():
                    painter.end()
        except Exception:
            pass


_COIN_PIXMAP: Optional[QPixmap] = None

def get_coin_pixmap() -> Optional[QPixmap]:
    global _COIN_PIXMAP
    if _COIN_PIXMAP is None or _COIN_PIXMAP.isNull():
        icon_path = get_read_or_writable_data_path("coin_icon.png")
        if os.path.exists(icon_path):
            _COIN_PIXMAP = QPixmap(icon_path)
    return _COIN_PIXMAP

class OpponentCardBadge(QFrame):
    """
    Tek bir rakip el kartı üzerindeki dairesel Firestone rozeti (Coin, Açığa Çıkan Kart veya Tur).
    """
    def __init__(self, card_data: Dict[str, Any], card_db, parent=None, badge_size: int = 28, game_state=None):
        super().__init__(parent)
        self.card_data = card_data
        self.card_db = card_db
        self.game_state = game_state
        self.setFixedSize(badge_size, badge_size)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WA_AlwaysShowToolTips, True)
        
        self.is_coin = card_data.get("is_coin", False)
        self.is_overdrawn = card_data.get("is_overdrawn", False)
        self.is_shattered = bool(card_data.get("is_shattered", False))
        self.is_shatter_combined = bool(card_data.get("is_shatter_combined", False))
        self.card_id = card_data.get("card_id", "")
        self.is_created = card_data.get("is_created", False)
        self.creator_cid = card_data.get("creator_cid", "")
        self.creator_name = card_data.get("creator_name", "")
        self.label = card_data.get("label", "M")
        self.cost = card_data.get("cost", 0)
        self.name = card_data.get("name", "")

        if not self.creator_cid and self.creator_name and self.card_db:
            cr_info = self.card_db.get_by_name(self.creator_name)
            if cr_info and cr_info.get("id"):
                self.creator_cid = cr_info["id"]

        if self.card_id and not self.name and self.card_db:
            cinfo = self.card_db.get_by_id(self.card_id)
            if cinfo:
                self.name = cinfo.get("name", "")
                if "cost" in cinfo and not self.cost:
                    self.cost = cinfo.get("cost", 0)

        art_cid = self.card_id or ("GAME_005" if self.is_coin else "") or (self.creator_cid if self.is_created else "")
        if art_cid:
            from src.cards.image_cache import CardImageManager
            cim = CardImageManager.get_instance()
            if not self.is_coin and not cim.has_tile(art_cid):
                def _safe_repaint(*_args):
                    try:
                        run_on_ui_thread(self.update)
                    except RuntimeError:
                        pass
                cim.get_tile(art_cid, on_ready=_safe_repaint)
            if not cim.has_render(art_cid):
                cim.get_render(art_cid)

        # Avoid double overlapping Qt text tooltips when the rich CardPreviewPopup/ImpactPopup already displays card + banner
        if not art_cid and not self.is_shattered:
            if self.is_overdrawn:
                self.setToolTip(t("opponent.overdrawn_returned_short"))
            elif self.is_created:
                cr_str = f" ({self.creator_name})" if self.creator_name else ""
                self.setToolTip(t("opponent.created_turn", turn=card_data.get("turn", 0), creator=cr_str))
            elif card_data.get("is_mulligan"):
                self.setToolTip(t("opponent.mulligan_kept"))
            else:
                self.setToolTip(t("opponent.drawn_turn", turn=card_data.get("turn", 0)))

    def enterEvent(self, event):
        is_creator_fallback = (not self.card_id) and (not self.is_coin) and bool(self.is_created and self.creator_cid)
        preview_cid = self.card_id or ("GAME_005" if self.is_coin else "") or (self.creator_cid if self.is_created else "")
        popup = get_shared_preview_popup()
        g_pos = self.mapToGlobal(QPoint(0, 0))
        shown_card_preview = False
        if preview_cid:
            header_badge = ""
            header_accent = "#f59e0b"
            if self.is_coin:
                if self.creator_name:
                    header_badge = f"🪙 THE COIN\nCreated by: {self.creator_name}"
                else:
                    header_badge = "🪙 THE COIN • OPPONENT HAND"
                header_accent = "#fbbf24"
            elif is_creator_fallback:
                turn = self.card_data.get("turn", 0)
                turn_tag = "Mulligan" if turn == 0 else f"T{turn}"
                cr_name = self.creator_name or self.creator_cid
                dg_name = self.card_data.get("dark_gift_name", "")
                extra = f" • {dg_name}" if dg_name else ""
                header_badge = f"✦ UNKNOWN CARD IN HAND ({turn_tag})\nCreated by: {cr_name}{extra}"
                header_accent = "#f59e0b"
            elif self.is_shattered and self.card_id:
                header_badge = "💥 SHATTERED CARD (COMBINED)" if self.is_shatter_combined else "💥 SHATTERED HALF (REVEALED)"
                header_accent = "#c084fc"
            elif self.is_overdrawn:
                header_badge = "🟣 OVERDRAWN / REVEALED CARD"
                header_accent = "#a855f7"
            elif self.card_id and self.is_created and self.creator_name:
                header_badge = f"✦ CREATED BY: {self.creator_name}"
                header_accent = "#38bdf8"
            popup.show_preview(
                preview_cid,
                g_pos,
                self.width(),
                self.height(),
                side="left",
                allow_hero_power=True,
                header_badge=header_badge,
                header_accent=header_accent,
            )
            shown_card_preview = popup.isVisible()

        if not shown_card_preview:
            turn = self.card_data.get("turn", 0)
            turn_str = t("replay.mulligan") if turn == 0 else t("replay.turn", turn=turn)
            if self.is_shattered and not self.card_id:
                sh_pool = self.game_state.get_shatter_pool() if (self.game_state and hasattr(self.game_state, "get_shatter_pool")) else []
                info_payload = {
                    "type": "SHATTER_POOL",
                    "title": "💥 SHATTERED HALF",
                    "subtitle": f"{turn_str} • Possible Shatter Cards",
                    "total_count": len(sh_pool),
                    "cards": sh_pool,
                }
            elif self.is_coin:
                info_payload = {
                    "title": "🪙 " + (self.name or "The Coin"),
                    "subtitle": turn_str,
                    "cards": [{"card_id": "GAME_005", "name": "The Coin", "cost": 0, "count": 1, "prob": 0.0}],
                }
            else:
                cr_label = self.creator_name or t("impact.unknown_generated")
                row_name = (
                    f"{self.name} ({self.card_id})" if (self.card_id and self.name)
                    else (t("impact.created_from_name", creator=self.creator_name) if self.creator_name else t("impact.unknown_generated"))
                )
                sub_parts = [turn_str]
                if self.creator_name:
                    sub_parts.append(t("impact.marin_sub", creator=self.creator_name))
                dg_name = self.card_data.get("dark_gift_name", "")
                if dg_name:
                    sub_parts.append(f"Dark Gift: {dg_name}")
                info_payload = {
                    "title": t("impact.created_pred_title") if self.is_created else cr_label,
                    "subtitle": " • ".join(sub_parts),
                    "cards": [{
                        "card_id": self.card_id or self.creator_cid or "",
                        "name": row_name,
                        "cost": self.cost or 0,
                        "count": 1,
                        "prob": 0.0,
                    }],
                }
            get_shared_impact_popup().show_impact(info_payload, g_pos, -2, 0, g_pos.y())
        super().enterEvent(event)

    def leaveEvent(self, event):
        get_shared_preview_popup().hide_preview()
        get_shared_impact_popup().hide_impact()
        super().leaveEvent(event)

    def _draw_circular_tile(self, painter: QPainter, rect: QRect, target_cid: str) -> bool:
        """Draws a card's tile artwork clipped cleanly to the circular badge area."""
        if not target_cid:
            return False
        from src.cards.image_cache import CardImageManager
        tile_path = CardImageManager.get_instance().get_tile_path(target_cid)
        if not os.path.exists(tile_path):
            return False
        tile_pix = QPixmap(tile_path)
        if tile_pix.isNull():
            return False
        painter.save()
        path = QPainterPath()
        path.addEllipse(rect)
        painter.setClipPath(path)
        tw = tile_pix.width()
        th = tile_pix.height()
        src_w = min(tw, int(th * 1.6))
        src_x = max(0, min(tw - src_w, int(tw * 0.52)))
        painter.drawPixmap(rect, tile_pix, QRect(src_x, 0, src_w, th))
        painter.restore()
        return True

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.setRenderHint(QPainter.TextAntialiasing)

            rect = self.rect().adjusted(1, 1, -1, -1)

            # 1. THE COIN Rozeti (Gerçek Hearthstone Mana Coin Görseli)
            if self.is_coin:
                coin_pix = get_coin_pixmap()
                if coin_pix and not coin_pix.isNull():
                    painter.drawPixmap(rect, coin_pix.scaled(rect.width(), rect.height(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
                else:
                    grad = QLinearGradient(0, 0, self.width(), self.height())
                    grad.setColorAt(0.0, QColor("#fbbf24"))
                    grad.setColorAt(1.0, QColor("#d97706"))
                    painter.setBrush(QBrush(grad))
                    painter.setPen(QPen(QColor("#78350f"), 1.5))
                    painter.drawEllipse(rect)
                    painter.setPen(QColor("#451a03"))
                    painter.setFont(QFont("Segoe UI Emoji", 11, QFont.Bold))
                    painter.drawText(rect, Qt.AlignCenter, "🪙")
                return

            # 2. AÇIĞA ÇIKAN / BİLİNEN KART Rozeti (Firestone stili dairesel minyatür kart görseli)
            if self.card_id and not self.is_coin:
                if self._draw_circular_tile(painter, rect, self.card_id):
                    # Çerçeve Çizimi: Overdrawn kartta Mor/Altın, normalde Mavi
                    if self.is_overdrawn:
                        painter.setPen(QPen(QColor("#a855f7"), 2.2))
                        painter.setBrush(Qt.NoBrush)
                        painter.drawEllipse(rect)
                        od_rect = QRect(rect.right() - 13, rect.top(), 13, 11)
                        painter.setBrush(QBrush(QColor("#7c3aed")))
                        painter.setPen(QPen(QColor("#f59e0b"), 1))
                        painter.drawRoundedRect(od_rect, 2, 2)
                        painter.setFont(QFont("Segoe UI", 6, QFont.Bold))
                        painter.setPen(QColor("#ffffff"))
                        painter.drawText(od_rect, Qt.AlignCenter, "OD")
                    else:
                        painter.setPen(QPen(QColor("#38bdf8"), 2.0))
                        painter.setBrush(Qt.NoBrush)
                        painter.drawEllipse(rect)

                    # Mana rozeti (Sol Üst)
                    m_rect = QRect(rect.left(), rect.top(), 12, 12)
                    painter.setBrush(QBrush(QColor("#7c3aed") if self.is_overdrawn else QColor("#0284c7")))
                    painter.setPen(QPen(QColor("#ffffff"), 1))
                    painter.drawEllipse(m_rect)
                    painter.setFont(QFont("Segoe UI", 7, QFont.Bold))
                    painter.drawText(m_rect, Qt.AlignCenter, str(self.cost))
                    return

                grad = QLinearGradient(0, 0, 0, self.height())
                if self.is_overdrawn:
                    grad.setColorAt(0.0, QColor("#7c3aed"))
                    grad.setColorAt(1.0, QColor("#c2410c"))
                else:
                    grad.setColorAt(0.0, QColor("#0284c7"))
                    grad.setColorAt(1.0, QColor("#0369a1"))
                painter.setBrush(QBrush(grad))
                painter.setPen(QPen(QColor("#f59e0b") if self.is_overdrawn else QColor("#38bdf8"), 1.8))
                painter.drawEllipse(rect)

                painter.setPen(QColor("#ffffff"))
                painter.setFont(QFont("Segoe UI", 10, QFont.Bold))
                painter.drawText(rect, Qt.AlignCenter, str(self.cost))
                return

            # 3. UNKNOWN CREATED CARD WITH CREATOR ARTWORK (On corner of opponent's hand card)
            if self.is_created and self.creator_cid:
                if self._draw_circular_tile(painter, rect, self.creator_cid):
                    painter.setPen(QPen(QColor("#f59e0b"), 2.0))
                    painter.setBrush(Qt.NoBrush)
                    painter.drawEllipse(rect)

                    # Tiny corner creator indicator ('✦') so it is distinct from revealed cards
                    badge_rect = QRect(rect.left(), rect.top(), 11, 11)
                    painter.setBrush(QBrush(QColor("#d97706")))
                    painter.setPen(QPen(QColor("#fde68a"), 1))
                    painter.drawEllipse(badge_rect)
                    painter.setFont(QFont("Segoe UI", 6, QFont.Bold))
                    painter.setPen(QColor("#ffffff"))
                    painter.drawText(badge_rect, Qt.AlignCenter, "✦")
                    return

            # 4. FALLBACK CREATED / SHATTERED / TURN BADGE
            if self.is_shattered:
                bg_color = QColor(147, 51, 234, 240)
                border_color = QColor("#e879f9")
                text_color = QColor("#ffffff")
            elif self.is_overdrawn:
                bg_color = QColor(124, 58, 237, 235)
                border_color = QColor("#f59e0b")
                text_color = QColor("#ffffff")
            elif self.is_created:
                bg_color = QColor(217, 119, 6, 230)
                border_color = QColor("#fde68a")
                text_color = QColor("#ffffff")
            elif self.card_data.get("is_mulligan"):
                bg_color = QColor(30, 41, 59, 230)
                border_color = QColor("#94a3b8")
                text_color = QColor("#e2e8f0")
            else:
                bg_color = QColor(14, 116, 144, 230)
                border_color = QColor("#67e8f9")
                text_color = QColor("#ffffff")

            painter.setBrush(QBrush(bg_color))
            painter.setPen(QPen(border_color, 1.4 if self.is_shattered else 1.2))
            painter.drawEllipse(rect)

            painter.setPen(text_color)
            f = QFont("Segoe UI", 8.5, QFont.Bold)
            painter.setFont(f)
            glyph = "✦" if self.is_shattered else ("🎁" if self.is_created else self.label)
            painter.drawText(rect, Qt.AlignCenter, glyph)
        finally:
            painter.end()


class OpponentHandScreenOverlay(QWidget):
    """
    Firestone stili Oyun İçi Rakip Eli Rozetleri (Opponent Hand In-Game Badges).
    Hearthstone tahtasının üst kenarındaki rakip kartlarının üzerine tam hizalı
    yüzen dairesel rozetler yerleştirir:
    - The Coin slotunu altın sikke ile gösterir (🪙)
    - Açığa çıkan kartları mana kristali ile gösterir ve fare üzerine gelince kart önizlemesi açar
    - Kartların çekildiği / oluşturulduğu turları gösterir
    - Windows Region maskesi sayesinde rozet harici alanlar oyuna %100 geçirgendir.
    """
    def __init__(self, game_state, card_db):
        super().__init__()
        self.game_state = game_state
        self.card_db = card_db
        self.setWindowFlags(
            Qt.WindowStaysOnTopHint | 
            Qt.FramelessWindowHint | 
            Qt.Tool
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_AlwaysShowToolTips, True)
        self.setMouseTracking(True)
        self.badge_widgets: List[OpponentCardBadge] = []
        self.last_sync_key = None

    def update_overlay(self):
        hs_rect = get_hearthstone_window_rect()
        if not hs_rect:
            s_geo = get_screen_bounds()
            wx, wy, ww, wh = s_geo.x(), s_geo.y(), s_geo.width(), s_geo.height()
        else:
            wx, wy, ww, wh = hs_rect

        state = self.game_state.to_dict()
        if state.get("status") != "IN_GAME" or state.get("mulligan_active"):
            if self.isVisible():
                self.hide()
            return

        cfg = get_config().get("overlay", {})
        if not cfg.get("show_opponent_hand_badges", True):
            if self.isVisible():
                self.hide()
            return

        target_ratio = 16.0 / 9.0
        current_ratio = ww / max(1, wh)
        if current_ratio > target_ratio:
            game_w = wh * target_ratio
            game_h = wh
            game_x = wx + (ww - game_w) / 2.0
            game_y = wy
        else:
            game_w = ww
            game_h = ww / target_ratio
            game_x = wx
            game_y = wy + (wh - game_h) / 2.0

        overlay_x = int(game_x + game_w * 0.15)
        overlay_y = int(game_y)
        overlay_w = int(game_w * 0.70)
        overlay_h = int(game_h * 0.11)
        
        self.setGeometry(overlay_x, overlay_y, overlay_w, overlay_h)
        
        hand_cards = state.get("opponent", {}).get("hand_cards", [])
        n_cards = len(hand_cards)
        if n_cards == 0:
            if self.isVisible():
                self.hide()
            return

        sync_key = (
            wx, wy, ww, wh, n_cards,
            tuple(
                (
                    c.get("entity_id"),
                    c.get("card_id"),
                    c.get("is_coin"),
                    c.get("is_created"),
                    c.get("is_shattered"),
                c.get("is_shatter_combined"),
                    c.get("creator_cid"),
                    c.get("creator_name"),
                    c.get("label"),
                    c.get("pos"),
                )
                for c in hand_cards
            )
        )
        if sync_key == self.last_sync_key and self.isVisible():
            return
        self.last_sync_key = sync_key

        for bw in self.badge_widgets:
            bw.deleteLater()
        self.badge_widgets.clear()

        # Hearthstone 16:9 opponent ZoneHand geometry (calibrated on 1920x1080, scaled by game_h/1080).
        # Measured on 1920x1080 (2026-12-11): an opponent card is ~106 px wide. Small hands sit side by
        # side (step = card width); larger hands are squeezed into a ~302 px span that widens slightly
        # past 6 cards (5 -> 75.5 px, 6 -> 60.5 px, 8 -> 45 px). The old table under-estimated small hands,
        # and the badge was pinned to each card's left edge, so it landed in the gap between two cards.
        scale = game_h / 1080.0
        cx = (game_x + game_w * 0.483) - overlay_x
        card_w = 106.0
        hand_span = 302.0 + max(0, n_cards - 6) * 6.25
        base_spacing = min(card_w, hand_span / (n_cards - 1)) if n_cards >= 2 else 0.0
        spacing = base_spacing * scale
        total_span = (n_cards - 1) * spacing
        # Left edge of the first card, then centre the badge on the visible part of each card
        # (the whole card when they don't overlap, the uncovered strip when they do).
        first_left = cx - (total_span / 2.0) - 19.0 * scale
        visible_w = (min(base_spacing, card_w) if n_cards >= 2 else card_w) * scale
        start_x = first_left + visible_w / 2.0

        badge_size = max(22, min(28, int(26.0 * scale)))
        mask_region = QRegion()

        for i, card in enumerate(hand_cards):
            is_coin = card.get("is_coin", False)
            cid = card.get("card_id", "")
            is_created = card.get("is_created", False)
            is_shattered = bool(card.get("is_shattered", False))

            # Show badges for The Coin, known/revealed cards, shattered halves, and created cards
            if not is_coin and not cid and not is_created and not is_shattered:
                continue

            bx = int(start_x + (i * spacing) - (badge_size / 2.0))
            norm_i = (i - (n_cards - 1) / 2.0) / max((n_cards - 1) / 2.0, 1.0) if n_cards > 1 else 0.0
            # Follow the upward fan arc of Hearthstone's opponent hand at the left/right edges
            arc_lift = int((norm_i ** 2) * (14.0 * scale))
            by = int(40.0 * scale) - arc_lift
            by = max(4, min(overlay_h - badge_size - 2, by))

            badge = OpponentCardBadge(card, self.card_db, self, badge_size=badge_size, game_state=self.game_state)
            badge.setGeometry(bx, by, badge_size, badge_size)
            badge.show()
            self.badge_widgets.append(badge)

            mask_region = mask_region.united(QRegion(bx, by, badge_size, badge_size, QRegion.Ellipse))

        if not self.badge_widgets:
            if self.isVisible():
                self.hide()
            return

        self.setMask(mask_region)
        if not self.isVisible():
            self.show()


_SECRET_CLASS_ACCENTS = {
    "MAGE": ("#ec4899", "#be185d"),
    "HUNTER": ("#22c55e", "#15803d"),
    "ROGUE": ("#94a3b8", "#475569"),
    "PALADIN": ("#f59e0b", "#b45309"),
}


class SecretCandidateRow(QWidget):
    """Single clickable/hoverable candidate row inside SecretCandidatesPopup."""

    def __init__(self, item: Dict[str, Any], on_toggle, parent=None):
        super().__init__(parent)
        self.item = item
        self.card_id = item.get("card_id", "")
        self.name = item.get("name", self.card_id)
        self.cost = int(item.get("cost", 0) or 0)
        self.hint = item.get("hint", "Secret")
        self.secret_class = str(item.get("class", "MAGE")).upper()
        self.eliminated = bool(item.get("eliminated", False))
        self.on_toggle = on_toggle
        self._hovered = False
        self.setFixedHeight(28)
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)
        if self.card_id:
            try:
                from src.cards.image_cache import CardImageManager
                cim = CardImageManager.get_instance()
                if not cim.has_tile(self.card_id):
                    def _safe_repaint(*_args):
                        try:
                            run_on_ui_thread(self.update)
                        except RuntimeError:
                            pass
                    cim.get_tile(self.card_id, on_ready=_safe_repaint)
            except Exception:
                pass

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        if self.card_id:
            popup = get_shared_preview_popup()
            accent = _SECRET_CLASS_ACCENTS.get(self.secret_class, ("#ec4899", "#be185d"))[0]
            g_pos = self.mapToGlobal(QPoint(0, 0))
            popup.show_preview(
                self.card_id,
                g_pos,
                self.width(),
                self.height(),
                side="right",
                allow_hero_power=True,
                header_badge=f"❓ {self.hint}" + (" • ELIMINATED" if self.eliminated else ""),
                header_accent="#64748b" if self.eliminated else accent,
            )
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        get_shared_preview_popup().hide_preview()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.card_id and callable(self.on_toggle):
            self.on_toggle(self.card_id)
        super().mousePressEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.setRenderHint(QPainter.TextAntialiasing)

            w, h = self.width(), self.height()
            accent, accent_dark = _SECRET_CLASS_ACCENTS.get(self.secret_class, ("#ec4899", "#be185d"))

            # Row background
            if self._hovered:
                bg = QColor(30, 41, 59, 235)
                border = QColor(accent)
            elif self.eliminated:
                bg = QColor(15, 23, 42, 130)
                border = QColor(51, 65, 85, 80)
            else:
                bg = QColor(20, 30, 48, 210)
                border = QColor(71, 85, 105, 110)

            painter.setBrush(QBrush(bg))
            painter.setPen(QPen(border, 1.0))
            painter.drawRoundedRect(1, 1, w - 2, h - 2, 6, 6)

            # Mana pill
            mana_rect = QRect(6, 5, 18, 18)
            painter.setBrush(QBrush(QColor("#334155") if self.eliminated else QColor(accent_dark)))
            painter.setPen(QPen(QColor("#64748b") if self.eliminated else QColor(accent), 1.0))
            painter.drawEllipse(mana_rect)
            painter.setPen(QColor("#94a3b8") if self.eliminated else QColor("#ffffff"))
            painter.setFont(QFont("Segoe UI", 8, QFont.Bold))
            painter.drawText(mana_rect, Qt.AlignCenter, str(self.cost))

            # Card tile art thumbnail
            thumb_rect = QRect(28, 4, 20, 20)
            drawn_thumb = False
            if self.card_id:
                try:
                    from src.cards.image_cache import CardImageManager
                    tile_path = CardImageManager.get_instance().get_tile_path(self.card_id)
                    if os.path.exists(tile_path):
                        pix = QPixmap(tile_path)
                        if not pix.isNull():
                            painter.save()
                            clip = QPainterPath()
                            clip.addRoundedRect(thumb_rect, 4, 4)
                            painter.setClipPath(clip)
                            if self.eliminated:
                                painter.setOpacity(0.35)
                            tw, th = pix.width(), pix.height()
                            src_w = min(tw, int(th * 1.5))
                            src_x = max(0, min(tw - src_w, int(tw * 0.50)))
                            painter.drawPixmap(thumb_rect, pix, QRect(src_x, 0, src_w, th))
                            painter.restore()
                            drawn_thumb = True
                except Exception:
                    pass
            if not drawn_thumb:
                painter.setBrush(QBrush(QColor("#1e293b")))
                painter.setPen(QPen(QColor("#475569"), 1.0))
                painter.drawRoundedRect(thumb_rect, 4, 4)
                painter.setPen(QColor("#94a3b8"))
                painter.setFont(QFont("Segoe UI", 8, QFont.Bold))
                painter.drawText(thumb_rect, Qt.AlignCenter, "?")

            # Trigger hint pill on right
            hint_font = QFont("Segoe UI", 7, QFont.Bold)
            painter.setFont(hint_font)
            hint_w = min(92, painter.fontMetrics().horizontalAdvance(self.hint) + 12)
            hint_rect = QRect(w - hint_w - 6, 6, hint_w, 16)
            painter.setBrush(QBrush(QColor(30, 41, 59, 170) if self.eliminated else QColor(15, 23, 42, 220)))
            painter.setPen(QPen(QColor("#475569") if self.eliminated else QColor(accent), 0.8))
            painter.drawRoundedRect(hint_rect, 4, 4)
            painter.setPen(QColor("#64748b") if self.eliminated else QColor("#cbd5e1"))
            painter.drawText(hint_rect, Qt.AlignCenter, self.hint)

            # Secret name
            name_font = QFont("Segoe UI", 9, QFont.Bold)
            name_font.setStrikeOut(self.eliminated)
            painter.setFont(name_font)
            painter.setPen(QColor("#64748b") if self.eliminated else QColor("#f8fafc"))
            name_rect = QRect(54, 0, max(40, hint_rect.left() - 58), h)
            elided = painter.fontMetrics().elidedText(self.name, Qt.ElideRight, name_rect.width())
            painter.drawText(name_rect, Qt.AlignVCenter | Qt.AlignLeft, elided)
        finally:
            painter.end()


class SecretCandidatesPopup(QWidget):
    """Interactive dark-glass dropdown showing possible opponent Secrets with card art hover previews."""

    def __init__(self, on_toggle_secret):
        super().__init__()
        self.on_toggle_secret = on_toggle_secret
        self.setWindowFlags(
            Qt.WindowStaysOnTopHint |
            Qt.FramelessWindowHint |
            Qt.Tool
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)

        self._accent = "#ec4899"
        self._close_timer = QTimer(self)
        self._close_timer.setSingleShot(True)
        self._close_timer.timeout.connect(self._do_hide)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 8, 10, 10)
        outer.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(2, 0, 2, 0)
        self.title_lbl = QLabel("❓ SECRET HELPER")
        self.title_lbl.setStyleSheet("color: #f8fafc; font-size: 11px; font-weight: 800; letter-spacing: 0.4px;")
        self.count_lbl = QLabel("0/0")
        self.count_lbl.setStyleSheet(
            "color: #f8fafc; background: rgba(236, 72, 153, 180); border-radius: 7px; "
            "padding: 1px 7px; font-size: 10px; font-weight: 800;"
        )
        hdr.addWidget(self.title_lbl)
        hdr.addStretch()
        hdr.addWidget(self.count_lbl)
        outer.addLayout(hdr)

        self.sub_lbl = QLabel(t("secrets.sub_hint"))
        self.sub_lbl.setStyleSheet("color: #94a3b8; font-size: 9px;")
        outer.addWidget(self.sub_lbl)

        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollBar:vertical { width: 5px; background: transparent; }"
            "QScrollBar::handle:vertical { background: rgba(148,163,184,120); border-radius: 2px; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }"
        )
        self.list_container = QWidget()
        self.list_container.setStyleSheet("background: transparent;")
        self.list_layout = QVBoxLayout(self.list_container)
        self.list_layout.setContentsMargins(0, 0, 2, 0)
        self.list_layout.setSpacing(3)
        self.scroll.setWidget(self.list_container)
        outer.addWidget(self.scroll)

        self.setFixedWidth(266)

    def cancel_hide(self):
        if self._close_timer.isActive():
            self._close_timer.stop()

    def schedule_hide(self, delay_ms: int = 240):
        self._close_timer.start(delay_ms)

    def _do_hide(self):
        get_shared_preview_popup().hide_preview()
        if self.isVisible():
            self.hide()

    def enterEvent(self, event):
        self.cancel_hide()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.schedule_hide(220)
        super().leaveEvent(event)

    def update_candidates(self, view: Dict[str, Any]):
        classes = view.get("classes") or []
        main_cls = str(classes[0]).upper() if classes else "MAGE"
        accent, _ = _SECRET_CLASS_ACCENTS.get(main_cls, ("#ec4899", "#be185d"))
        self._accent = accent

        active_cnt = int(view.get("active_count", 0) or 0)
        rem_cnt = int(view.get("remaining_count", 0) or 0)
        cands = view.get("candidates") or []
        cls_label = "/".join(c.title() for c in classes) if classes else "Secret"
        self.title_lbl.setText(f"❓ {cls_label.upper()} SECRET" + ("S" if active_cnt > 1 else ""))
        self.count_lbl.setText(f"{rem_cnt} / {len(cands)}")
        self.count_lbl.setStyleSheet(
            f"color: #ffffff; background: {accent}; border-radius: 7px; "
            "padding: 1px 7px; font-size: 10px; font-weight: 800;"
        )

        while self.list_layout.count():
            child = self.list_layout.takeAt(0)
            w = child.widget()
            if w:
                w.deleteLater()

        for item in cands:
            row = SecretCandidateRow(item, self.on_toggle_secret, self.list_container)
            self.list_layout.addWidget(row)
        self.list_layout.addStretch()

        row_h = min(len(cands), 10) * 31 + 8
        self.scroll.setFixedHeight(max(36, row_h))
        self.setFixedHeight(max(92, row_h + 56))
        self.update()

    def show_near(self, anchor_global: QPoint, anchor_w: int, anchor_h: int):
        self.cancel_hide()
        s_geo = get_screen_bounds()
        px = anchor_global.x() + anchor_w + 8
        py = anchor_global.y() - 6
        if px + self.width() > s_geo.right() - 12:
            px = anchor_global.x() - self.width() - 8
        if py + self.height() > s_geo.bottom() - 12:
            py = max(s_geo.top() + 8, s_geo.bottom() - self.height() - 12)
        self.move(int(px), int(py))
        if not self.isVisible():
            self.show()

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.Antialiasing)
            rect = self.rect().adjusted(1, 1, -1, -1)
            painter.setBrush(QBrush(QColor(11, 17, 32, 244)))
            painter.setPen(QPen(QColor(self._accent), 1.6))
            painter.drawRoundedRect(rect, 10, 10)
        finally:
            painter.end()


class OpponentSecretOverlay(QWidget):
    """
    On-board compact '?' badge positioned right above the opponent's Secret zone.
    Hovering opens SecretCandidatesPopup with live-eliminated possibilities and full card previews.
    """

    def __init__(self, game_state, card_db):
        super().__init__()
        self.game_state = game_state
        self.card_db = card_db
        self.setWindowFlags(
            Qt.WindowStaysOnTopHint |
            Qt.FramelessWindowHint |
            Qt.Tool
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)

        self._view: Dict[str, Any] = {"active_count": 0, "remaining_count": 0, "classes": [], "candidates": []}
        self._last_sync_key = None
        self._hovered = False
        self.popup = SecretCandidatesPopup(self._on_toggle_secret)

    def _on_toggle_secret(self, card_id: str):
        if hasattr(self.game_state, "secret_tracker") and self.game_state.secret_tracker:
            self.game_state.secret_tracker.toggle_manual_elimination(card_id)
            self._last_sync_key = None
            self.update_overlay()
            if self.popup.isVisible():
                self.popup.update_candidates(self._view)

    def hide_all(self):
        was_open = self.isVisible() or self.popup.isVisible()
        self.popup.cancel_hide()
        if self.popup.isVisible():
            self.popup.hide()
        if was_open:
            get_shared_preview_popup().hide_preview()
        if self.isVisible():
            self.hide()

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        if self._view.get("active_count", 0) > 0:
            self.popup.update_candidates(self._view)
            self.popup.show_near(self.mapToGlobal(QPoint(0, 0)), self.width(), self.height())
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        self.popup.schedule_hide(240)
        super().leaveEvent(event)

    def update_overlay(self):
        if not hasattr(self.game_state, "secret_tracker") or not self.game_state.secret_tracker:
            self.hide_all()
            return

        if getattr(self.game_state, "game_status", "") != "IN_GAME" or getattr(self.game_state, "mulligan_active", False):
            self.hide_all()
            return

        view = self.game_state.secret_tracker.get_view()
        if not view or view.get("active_count", 0) <= 0:
            self._view = view or {"active_count": 0, "remaining_count": 0, "classes": [], "candidates": []}
            self._last_sync_key = None
            self.hide_all()
            return

        hs_rect = get_hearthstone_window_rect()
        if not hs_rect:
            s_geo = get_screen_bounds()
            wx, wy, ww, wh = s_geo.x(), s_geo.y(), s_geo.width(), s_geo.height()
        else:
            wx, wy, ww, wh = hs_rect

        target_ratio = 16.0 / 9.0
        current_ratio = ww / max(1, wh)
        if current_ratio > target_ratio:
            game_w = wh * target_ratio
            game_h = wh
            game_x = wx + (ww - game_w) / 2.0
            game_y = wy
        else:
            game_w = ww
            game_h = ww / target_ratio
            game_x = wx
            game_y = wy + (wh - game_h) / 2.0

        scale = game_h / 1080.0
        badge_w = max(50, int(58 * scale))
        badge_h = max(24, int(28 * scale))
        # Sit cleanly right above the opponent's Secret '?' arc (below opponent hand badges)
        bx = int(game_x + game_w * 0.50 - badge_w / 2.0)
        by = int(game_y + game_h * 0.095)

        sync_key = (
            bx, by, badge_w, badge_h,
            view["active_count"],
            view["remaining_count"],
            tuple((c["card_id"], c["eliminated"]) for c in view.get("candidates", [])),
        )
        self._view = view
        if sync_key == self._last_sync_key and self.isVisible():
            return
        self._last_sync_key = sync_key

        self.setGeometry(bx, by, badge_w, badge_h)
        mask_path = QPainterPath()
        mask_path.addRoundedRect(0, 0, badge_w, badge_h, badge_h / 2.0, badge_h / 2.0)
        self.setMask(QRegion(mask_path.toFillPolygon().toPolygon()))
        if not self.isVisible():
            self.show()
        self.update()
        if self.popup.isVisible():
            self.popup.update_candidates(self._view)

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setRenderHint(QPainter.TextAntialiasing)
            classes = self._view.get("classes") or []
            main_cls = str(classes[0]).upper() if classes else "MAGE"
            accent, accent_dark = _SECRET_CLASS_ACCENTS.get(main_cls, ("#ec4899", "#be185d"))

            rect = self.rect().adjusted(1, 1, -1, -1)
            grad = QLinearGradient(0, 0, 0, self.height())
            if self._hovered:
                grad.setColorAt(0.0, QColor(accent))
                grad.setColorAt(1.0, QColor(accent_dark))
            else:
                grad.setColorAt(0.0, QColor(15, 23, 42, 238))
                grad.setColorAt(1.0, QColor(30, 41, 59, 238))

            painter.setBrush(QBrush(grad))
            painter.setPen(QPen(QColor("#ffffff") if self._hovered else QColor(accent), 1.8))
            painter.drawRoundedRect(rect, rect.height() / 2.0, rect.height() / 2.0)

            rem = int(self._view.get("remaining_count", 0) or 0)
            painter.setPen(QColor("#ffffff"))
            painter.setFont(QFont("Segoe UI", 10, QFont.ExtraBold))
            painter.drawText(rect, Qt.AlignCenter, f"?  {rem}")
        finally:
            painter.end()


class PlayerHandOrderOverlay(QWidget):
    """
    Kullanıcının elindeki kartların üzerine oynanma sırasını (①, ②, ③)
    ve hedef oklarını (➔ Archaedas) dinamik olarak yerleştiren oyun içi AI Koç Katmanı.
    Tıklamaları %100 geçirir (WindowTransparentForInput), böylece kartları sürükleyip
    oynamayı asla engellemez.
    """
    def __init__(self, game_state, ai_brain):
        super().__init__()
        self.game_state = game_state
        self.ai_brain = ai_brain
        self.setWindowFlags(
            Qt.WindowStaysOnTopHint | 
            Qt.FramelessWindowHint | 
            Qt.Tool |
            Qt.WindowTransparentForInput
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.ordered_badges: List[Dict[str, Any]] = []
        self.last_sync_key = None

    def update_overlay(self):
        hs_rect = get_hearthstone_window_rect()
        if not hs_rect:
            s_geo = get_screen_bounds()
            wx, wy, ww, wh = s_geo.x(), s_geo.y(), s_geo.width(), s_geo.height()
        else:
            wx, wy, ww, wh = hs_rect

        state = self.game_state.to_dict()
        if state.get("status") != "IN_GAME" or state.get("mulligan_active"):
            if self.isVisible():
                self.hide()
            return

        is_friendly_turn = (self.game_state.active_player_id == self.game_state.friendly_id)
        if not is_friendly_turn:
            if self.isVisible():
                self.hide()
            return

        cfg = get_config().get("overlay", {})
        if not cfg.get("show_inhand_order_badges", True):
            if self.isVisible():
                self.hide()
            return

        plr = state.get("player", {})
        hand_cards = plr.get("hand_cards", [])
        n_cards = len(hand_cards)
        if n_cards == 0:
            if self.isVisible():
                self.hide()
            return

        target_ratio = 16.0 / 9.0
        current_ratio = ww / max(1, wh)
        if current_ratio > target_ratio:
            game_w = wh * target_ratio
            game_h = wh
            game_x = wx + (ww - game_w) / 2.0
            game_y = wy
        else:
            game_w = ww
            game_h = ww / target_ratio
            game_x = wx
            game_y = wy + (wh - game_h) / 2.0

        overlay_x = int(game_x + game_w * 0.15)
        overlay_y = int(game_y + game_h * 0.76)
        overlay_w = int(game_w * 0.70)
        overlay_h = int(game_h * 0.23)
        self.setGeometry(overlay_x, overlay_y, overlay_w, overlay_h)

        # AI önerilerini al
        advice = getattr(self.ai_brain, "last_advice", None) or {}
        moves = advice.get("moves", [])

        # Oynanacak kartlar için eşleme oluştur
        matched_badges = []
        assigned_steps = set()
        assigned_indices = set()
        import difflib

        for m in moves:
            if not isinstance(m, dict):
                continue
            act = str(m.get("action", "")).upper()
            if "PLAY" not in act:
                continue
            step = m.get("step", 1)
            src = str(m.get("card_or_minion", "")).strip().lower()
            tgt = str(m.get("target", "")).strip()
            if not src or step in assigned_steps:
                continue

            for idx, c in enumerate(hand_cards):
                if idx in assigned_indices:
                    continue
                c_name = str(c.get("name", "")).strip().lower()
                c_id = str(c.get("card_id", "")).strip().lower()

                is_match = False
                if src in c_name or c_name in src or (c_id and src == c_id):
                    is_match = True
                elif len(src) >= 4 and difflib.SequenceMatcher(None, src, c_name).ratio() >= 0.65:
                    is_match = True

                if is_match:
                    assigned_steps.add(step)
                    assigned_indices.add(idx)
                    matched_badges.append((idx, step, tgt, c.get("name", "")))
                    break

        sync_key = (
            wx, wy, ww, wh, n_cards,
            tuple((c.get("entity_id"), c.get("name")) for c in hand_cards),
            tuple(matched_badges)
        )
        if sync_key == self.last_sync_key and self.isVisible():
            return
        self.last_sync_key = sync_key

        # Kart konumlarını hesapla
        cx = overlay_w / 2.0
        spacing = min(66.0 * (ww / 1920.0), (overlay_w * 0.44) / max(n_cards - 1, 1)) if n_cards > 1 else 0
        total_span = (n_cards - 1) * spacing
        start_x = cx - (total_span / 2.0)

        self.ordered_badges.clear()
        for (idx, step, tgt, cname) in matched_badges:
            card_x = int(start_x + (idx * spacing))
            norm_i = (idx - (n_cards - 1) / 2.0) / max(n_cards / 2.0, 1.0)
            arc_offset = int((norm_i ** 2) * 12.0 * (wh / 1080.0))
            # Kartın sol üst köşesine (mana kristalinin hemen yanına) hizala
            card_y = int(overlay_h * 0.22) + arc_offset
            self.ordered_badges.append({
                "x": card_x - 14,
                "y": card_y,
                "step": step,
                "target": tgt,
                "card_name": cname
            })

        if not self.ordered_badges:
            if self.isVisible():
                self.hide()
            return

        if not self.isVisible():
            self.show()
        self.update()

    def paintEvent(self, event):
        if not self.ordered_badges:
            return

        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setRenderHint(QPainter.TextAntialiasing)

            for b in self.ordered_badges:
                bx = b["x"]
                by = b["y"]
                step = b["step"]
                tgt = b["target"]
                has_target = tgt and tgt.lower() not in ('none', 'null', '', 'none / face', 'yok')

                size = 28
                rect = QRect(bx, by, size, size)

                if step == 1:
                    bg_col1 = QColor("#059669")
                    bg_col2 = QColor("#10b981")
                    border_col = QColor("#34d399")
                    glow_col = QColor(16, 185, 129, 100)
                elif step == 2:
                    bg_col1 = QColor("#0284c7")
                    bg_col2 = QColor("#38bdf8")
                    border_col = QColor("#7dd3fc")
                    glow_col = QColor(56, 189, 248, 100)
                elif step == 3:
                    bg_col1 = QColor("#7c3aed")
                    bg_col2 = QColor("#a78bfa")
                    border_col = QColor("#c084fc")
                    glow_col = QColor(167, 139, 250, 100)
                else:
                    bg_col1 = QColor("#d97706")
                    bg_col2 = QColor("#fbbf24")
                    border_col = QColor("#fde68a")
                    glow_col = QColor(251, 191, 36, 100)

                # 1. Dış Parlama Halkası (Neon Glow)
                glow_rect = rect.adjusted(-3, -3, 3, 3)
                painter.setPen(Qt.NoPen)
                painter.setBrush(QBrush(glow_col))
                painter.drawEllipse(glow_rect)

                # 2. Ana Dairesel Rozet
                grad = QRadialGradient(rect.center().x(), rect.center().y(), size / 2.0)
                grad.setColorAt(0.0, bg_col2)
                grad.setColorAt(1.0, bg_col1)
                painter.setBrush(QBrush(grad))
                painter.setPen(QPen(border_col, 2.0))
                painter.drawEllipse(rect)

                # 3. Adım Numarası (1, 2, 3 vb.)
                painter.setPen(QColor("#ffffff"))
                painter.setFont(QFont("Segoe UI", 12, QFont.Bold))
                painter.drawText(rect, Qt.AlignCenter, str(step))

                # 4. Eğer hedef varsa (örn ➔ Archaedas), rozetin hemen altında hedef hapı
                if has_target:
                    tgt_text = f"➔ {tgt[:12]}"
                    t_w = max(45, len(tgt_text) * 7)
                    t_rect = QRect(bx - (t_w - size) // 2, by + size + 2, t_w, 16)
                    painter.setBrush(QColor(15, 23, 42, 230))
                    painter.setPen(QPen(QColor("#fca5a5"), 1.0))
                    painter.drawRoundedRect(t_rect, 3, 3)
                    painter.setPen(QColor("#fecaca"))
                    painter.setFont(QFont("Segoe UI", 8, QFont.Bold))
                    painter.drawText(t_rect, Qt.AlignCenter, tgt_text)
        finally:
            painter.end()


class QuestsOverlay(ResizableOverlay):
    """
    Firestone stili Aktif Görevler (Quests) Penceresi.
    Üzerine gelindiğinde veya tıklandığında açılır; ayrılınca otomatik gizlenir.
    """
    def __init__(self, game_state):
        super().__init__()
        self.game_state = game_state
        self.panel_key = "quests_overlay"
        self.setMinimumSize(220, 115)
        self.resize(260, 360)
        self.is_pinned = False
        
        self.hide_timer = QTimer(self)
        self.hide_timer.setSingleShot(True)
        self.hide_timer.timeout.connect(self._check_hide)
        
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(4, 4, 4, 4)
        
        self.container = QFrame(self)
        self.container.setStyleSheet("""
            QFrame#QuestsContainer {
                background-color: rgba(10, 15, 26, 0.95);
                border: 1px solid rgba(255, 255, 255, 0.16);
                border-radius: 8px;
            }
        """)
        self.container.setObjectName("QuestsContainer")
        c_layout = QVBoxLayout(self.container)
        c_layout.setContentsMargins(8, 6, 8, 8)
        c_layout.setSpacing(6)
        
        # Header
        self.header_frame = QFrame()
        self.header_frame.setStyleSheet("background: transparent; border: none;")
        h_layout = QHBoxLayout(self.header_frame)
        h_layout.setContentsMargins(0, 0, 0, 0)
        h_layout.setSpacing(4)
        
        title_lbl = QLabel(t("quests.active_title"))
        title_lbl.setStyleSheet("color: #f8fafc; font-size: 10.5px; font-weight: 700; border: none; background: transparent;")
        title_lbl.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        h_layout.addWidget(title_lbl)
        h_layout.addStretch()
        
        self.add_btn = QPushButton("+")
        self.add_btn.setFixedSize(18, 18)
        self.add_btn.setStyleSheet("""
            QPushButton {
                color: #38bdf8;
                font-size: 12px;
                font-weight: 800;
                background: rgba(30, 41, 59, 0.6);
                border: 1px solid rgba(56, 189, 248, 0.3);
                border-radius: 4px;
                padding-bottom: 2px;
            }
            QPushButton:hover {
                color: #ffffff;
                background: #0284c7;
            }
        """)
        self.add_btn.setToolTip(t("quests.catalog_tooltip"))
        self.add_btn.clicked.connect(self._open_add_quest_menu)
        h_layout.addWidget(self.add_btn)

        self.scan_btn = QPushButton("🔄")
        self.scan_btn.setFixedSize(18, 18)
        self.scan_btn.setStyleSheet("color: #94a3b8; font-size: 10px; background: transparent; border: none;")
        self.scan_btn.setToolTip(t("quests.scan_tooltip"))
        self.scan_btn.clicked.connect(self._scan_from_screen)
        h_layout.addWidget(self.scan_btn)

        self.clear_btn = QPushButton("🗑️")
        self.clear_btn.setFixedSize(18, 18)
        self.clear_btn.setStyleSheet("color: #94a3b8; font-size: 10px; background: transparent; border: none;")
        self.clear_btn.setToolTip(t("quests.clear_tooltip"))
        self.clear_btn.clicked.connect(self._clear_all_quests)
        h_layout.addWidget(self.clear_btn)

        self.pin_btn = QPushButton("📌")
        self.pin_btn.setFixedSize(18, 18)
        self.pin_btn.setStyleSheet("color: #94a3b8; font-size: 10px; background: transparent; border: none;")
        self.pin_btn.setToolTip(t("quests.pin_tooltip"))
        self.pin_btn.clicked.connect(self._toggle_pin)
        h_layout.addWidget(self.pin_btn)
        
        close_btn = QPushButton("✕")
        close_btn.setFixedSize(18, 18)
        close_btn.setStyleSheet("color: #94a3b8; font-size: 10px; font-weight: 700; background: transparent; border: none;")
        close_btn.clicked.connect(self.hide)
        h_layout.addWidget(close_btn)
        c_layout.addWidget(self.header_frame)
        
        self.header_frame.mousePressEvent = lambda e: self.start_window_drag(e.globalPosition().toPoint()) if e.button() == Qt.LeftButton else None
        self.header_frame.mouseMoveEvent = lambda e: self.update_window_drag(e.globalPosition().toPoint())
        self.header_frame.mouseReleaseEvent = lambda e: self.end_window_drag()
        
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll_area.setStyleSheet("""
            QScrollArea { background: transparent; border: none; }
            QScrollBar:vertical {
                border: none;
                background: rgba(15, 23, 42, 0.4);
                width: 4px;
                margin: 0px;
                border-radius: 2px;
            }
            QScrollBar::handle:vertical {
                background: #38bdf8;
                min-height: 20px;
                border-radius: 2px;
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
                height: 0px;
            }
        """)
        self.quests_box = QWidget()
        self.quests_box.setStyleSheet("background: transparent;")
        self.quests_layout = QVBoxLayout(self.quests_box)
        self.quests_layout.setContentsMargins(0, 0, 0, 0)
        self.quests_layout.setSpacing(6)
        self.scroll_area.setWidget(self.quests_box)
        c_layout.addWidget(self.scroll_area, 1)

        self.grip = QSizeGrip(self)
        self.grip.setFixedSize(16, 16)
        self.grip.setStyleSheet("background: transparent;")
        grip_layout = QHBoxLayout()
        grip_layout.addStretch()
        grip_layout.addWidget(self.grip)
        c_layout.addLayout(grip_layout)
        
        main_layout.addWidget(self.container)
        self.update_ui()

    def _open_add_quest_menu(self):
        try:
            menu = QMenu(self)
            menu.setStyleSheet("""
                QMenu {
                    background-color: #0f172a;
                    color: #f8fafc;
                    border: 1px solid #334155;
                    border-radius: 6px;
                    padding: 4px;
                    font-size: 11px;
                }
                QMenu::item {
                    padding: 6px 20px 6px 12px;
                    border-radius: 4px;
                }
                QMenu::item:selected {
                    background-color: #2563eb;
                    color: #ffffff;
                }
                QMenu::separator {
                    height: 1px;
                    background: #334155;
                    margin: 4px 6px;
                }
            """)

            from src.engine.quests import KNOWN_QUEST_CATALOG
            
            # Haftalık Görevler
            w_menu = menu.addMenu(t("quests.weekly_header"))
            w_menu.setStyleSheet(menu.styleSheet())
            for q in KNOWN_QUEST_CATALOG:
                if q.get("category") == "weekly":
                    act = w_menu.addAction(f"{q['text']} ({q.get('reward_amount', 1750)} XP)")
                    act.triggered.connect(lambda checked=False, item=q: self._add_quest_from_catalog(item))

            # Günlük Görevler
            d_menu = menu.addMenu(t("quests.daily_header"))
            d_menu.setStyleSheet(menu.styleSheet())
            for q in KNOWN_QUEST_CATALOG:
                if q.get("category") == "daily":
                    act = d_menu.addAction(f"{q['text']} ({q.get('reward_amount', 1000)} XP)")
                    act.triggered.connect(lambda checked=False, item=q: self._add_quest_from_catalog(item))

            menu.addSeparator()
            reset_act = menu.addAction(t("quests.load_defaults"))
            reset_act.triggered.connect(self._reset_default_quests)

            clear_act = menu.addAction(t("quests.clear_all"))
            clear_act.triggered.connect(self._clear_all_quests)

            menu.exec(self.add_btn.mapToGlobal(QPoint(0, self.add_btn.height())))
        except Exception as e:
            print(f"[Quests] Menü açma hatası: {e}")

    def _add_quest_from_catalog(self, q_item: dict):
        if hasattr(self.game_state, "quests_mgr") and self.game_state.quests_mgr:
            new_q = dict(q_item)
            new_q["progress"] = 0
            self.game_state.quests_mgr.add_quest(new_q)
            self.update_ui()

    def _remove_quest(self, qid: str):
        if hasattr(self.game_state, "quests_mgr") and self.game_state.quests_mgr:
            self.game_state.quests_mgr.remove_quest(qid)
            self.update_ui()

    def _reset_default_quests(self):
        if hasattr(self.game_state, "quests_mgr") and self.game_state.quests_mgr:
            self.game_state.quests_mgr.reset_to_default_quests()
            self.update_ui()

    def _scan_from_screen(self):
        try:
            from src.engine.screen_ocr import ScreenDeckRecognizer
            scanner = ScreenDeckRecognizer()
            found = scanner.scan_quests_from_screen()
            if found and hasattr(self.game_state, "quests_mgr"):
                self.game_state.quests_mgr.sync_from_ocr(found)
                self.update_ui()
            else:
                self._show_notice(t("quests.not_in_journal"))
        except Exception as e:
            print(f"[Quests] OCR tarama hatası: {e}")

    def _clear_all_quests(self):
        if hasattr(self.game_state, "quests_mgr"):
            self.game_state.quests_mgr.clear_all()
            self.update_ui()

    def _show_notice(self, msg: str):
        while self.quests_layout.count() > 0:
            it = self.quests_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        lbl = QLabel(msg)
        lbl.setWordWrap(True)
        lbl.setAlignment(Qt.AlignCenter)
        lbl.setStyleSheet("color: #fbbf24; font-size: 8.5px; font-weight: 600; padding: 8px; background: rgba(30, 41, 59, 0.6); border-radius: 6px;")
        self.quests_layout.addWidget(lbl)
        self.resize(max(260, self.width()), 115)

    def apply_config(self, cfg: Dict[str, Any] = None):
        if cfg is None:
            cfg = get_config().get("overlay", {})
        op = max(0.2, min(1.0, cfg.get("opacity", 0.85)))
        self.setWindowOpacity(op)
        self.update_ui()

    def _toggle_pin(self):
        self.is_pinned = not self.is_pinned
        self.pin_btn.setStyleSheet(f"color: {'#38bdf8' if self.is_pinned else '#94a3b8'}; font-size: 10px; background: transparent; border: none;")

    def enterEvent(self, event):
        self.hide_timer.stop()
        super().enterEvent(event)

    def leaveEvent(self, event):
        if not self.is_pinned:
            self.hide_timer.start(600)
        super().leaveEvent(event)

    def _check_hide(self):
        if not self.is_pinned and not self.underMouse():
            self.hide()

    def update_ui(self):
        state = self.game_state.to_dict()
        all_q = state.get("quests", [])
        quests = [q for q in all_q if not q.get("completed", False) and q.get("progress", 0) < q.get("max_progress", 1)]
        
        while self.quests_layout.count() > 0:
            it = self.quests_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
                
        if not quests:
            empty_frame = QFrame()
            empty_frame.setStyleSheet("""
                QFrame {
                    background: rgba(15, 23, 42, 0.75);
                    border: 1px dashed rgba(56, 189, 248, 0.35);
                    border-radius: 6px;
                    padding: 8px;
                }
            """)
            el = QVBoxLayout(empty_frame)
            el.setAlignment(Qt.AlignCenter)
            el.setContentsMargins(4, 4, 4, 4)
            el.setSpacing(3)
            t1 = QLabel(t("quests.none_active"))
            t1.setStyleSheet("color: #38bdf8; font-size: 9.5px; font-weight: 800; border: none; background: transparent;")
            t1.setAlignment(Qt.AlignCenter)
            el.addWidget(t1)
            t2 = QLabel(t("quests.none_active_desc"))
            t2.setWordWrap(True)
            t2.setStyleSheet("color: #94a3b8; font-size: 8px; font-weight: 600; border: none; background: transparent;")
            t2.setAlignment(Qt.AlignCenter)
            el.addWidget(t2)
            self.quests_layout.addWidget(empty_frame)
            self.resize(max(260, self.width()), 115)
            return

        for q in quests:
            cur = q.get("progress", 0)
            tot = q.get("max_progress", 1)
            is_done = cur >= tot
            
            qw = QFrame()
            border_col = "rgba(16, 185, 129, 0.35)" if is_done else "rgba(255, 255, 255, 0.08)"
            qw.setStyleSheet(f"""
                QFrame {{
                    background: rgba(15, 23, 42, 0.65);
                    border: 1px solid {border_col};
                    border-radius: 6px;
                    padding: 4px;
                }}
            """)
            ql = QVBoxLayout(qw)
            ql.setContentsMargins(4, 4, 4, 4)
            ql.setSpacing(3)
            
            top_row = QHBoxLayout()
            top_row.setContentsMargins(0, 0, 0, 0)
            
            rew_lbl = QLabel(f"{q.get('reward_amount', '')} XP" if q.get("reward_type") == "xp" else f"{q.get('reward_amount', '')} Gem")
            rew_lbl.setAlignment(Qt.AlignCenter)
            rew_lbl.setStyleSheet("color: #f59e0b; font-size: 8px; font-weight: 700; background: transparent; border: none; min-width: 32px;")
            top_row.addWidget(rew_lbl)
            
            txt_str = f"✓ {q.get('text', '')}" if is_done else q.get("text", "")
            txt_lbl = QLabel(txt_str)
            txt_lbl.setWordWrap(True)
            txt_color = "#34d399" if is_done else "#cbd5e1"
            txt_lbl.setStyleSheet(f"color: {txt_color}; font-size: 8.5px; font-weight: 600; background: transparent; border: none; line-height: 1.2;")
            top_row.addWidget(txt_lbl, 1)

            qid = q.get("id", "")
            del_btn = QPushButton("✕")
            del_btn.setFixedSize(14, 14)
            del_btn.setStyleSheet("""
                QPushButton {
                    color: #64748b;
                    font-size: 8px;
                    font-weight: 700;
                    background: transparent;
                    border: none;
                    padding: 0px;
                }
                QPushButton:hover {
                    color: #ef4444;
                }
            """)
            del_btn.setToolTip(t("quests.remove_quest"))
            del_btn.clicked.connect(lambda checked=False, target_id=qid: self._remove_quest(target_id))
            top_row.addWidget(del_btn)
            ql.addLayout(top_row)
            
            pbar = QProgressBar()
            pbar.setFixedHeight(15)
            pbar.setRange(0, tot)
            pbar.setValue(cur)
            pbar_fmt = t("quests.completed", prog=cur, max=tot) if is_done else f"{cur} / {tot}"
            pbar.setFormat(pbar_fmt)
            pbar.setAlignment(Qt.AlignCenter)
            chunk_color = "#10b981" if is_done else "#2563eb"
            pbar.setStyleSheet(f"""
                QProgressBar {{
                    background-color: rgba(30, 41, 59, 0.85);
                    color: #ffffff;
                    border: 1px solid rgba(255, 255, 255, 0.12);
                    border-radius: 3px;
                    font-size: 8.5px;
                    font-weight: 700;
                }}
                QProgressBar::chunk {{
                    background-color: {chunk_color};
                    border-radius: 2px;
                }}
            """)
            ql.addWidget(pbar)
            self.quests_layout.addWidget(qw)
            
        target_h = max(115, min(480, 56 + (len(quests) * 58)))
        self.resize(max(220, self.width()), target_h)


class AIBrainOverlay(ResizableOverlay):
    """
    OpenRouter Destekli AI Grandmaster Hamle Asistanı Penceresi.
    Canlı tahtayı DeepSeek V3 / R1 ve GPT-4o ile analiz edip
    adım adım en karlı hamle sırasını ekranda şık bir arayüzle listeler.
    """
    def __init__(self, game_state, ai_brain, parser=None):
        super().__init__()
        self.game_state = game_state
        self.ai_brain = ai_brain
        self.parser = parser
        self.setFixedWidth(290)
        self.is_pinned = False

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(4, 4, 4, 4)

        self.container = QFrame(self)
        self.container.setStyleSheet("""
            QFrame#AIBrainContainer {
                background-color: rgba(10, 15, 26, 0.95);
                border: 1px solid rgba(56, 189, 248, 0.28);
                border-radius: 8px;
            }
        """)
        self.container.setObjectName("AIBrainContainer")
        c_layout = QVBoxLayout(self.container)
        c_layout.setContentsMargins(8, 6, 8, 8)
        c_layout.setSpacing(6)

        # Header
        self.header_frame = QFrame()
        self.header_frame.setStyleSheet("background: transparent; border: none;")
        h_layout = QHBoxLayout(self.header_frame)
        h_layout.setContentsMargins(0, 0, 0, 0)
        h_layout.setSpacing(4)

        title_lbl = QLabel("🧠 AI GRANDMASTER")
        title_lbl.setStyleSheet("color: #38bdf8; font-size: 10.5px; font-weight: 800; border: none; background: transparent;")
        h_layout.addWidget(title_lbl)
        h_layout.addStretch()

        self.refresh_btn = QPushButton("⚡")
        self.refresh_btn.setFixedSize(18, 18)
        self.refresh_btn.setStyleSheet("color: #38bdf8; font-size: 11px; font-weight: 900; background: transparent; border: none;")
        self.refresh_btn.setToolTip(t("ai.analyze_tooltip"))
        self.refresh_btn.clicked.connect(self.trigger_analysis)
        h_layout.addWidget(self.refresh_btn)

        self.pin_btn = QPushButton("📌")
        self.pin_btn.setFixedSize(18, 18)
        self.pin_btn.setStyleSheet("color: #94a3b8; font-size: 10px; background: transparent; border: none;")
        self.pin_btn.setToolTip(t("ai.pin_tooltip"))
        self.pin_btn.clicked.connect(self._toggle_pin)
        h_layout.addWidget(self.pin_btn)

        close_btn = QPushButton("✕")
        close_btn.setFixedSize(18, 18)
        close_btn.setStyleSheet("color: #94a3b8; font-size: 10px; font-weight: 700; background: transparent; border: none;")
        close_btn.clicked.connect(self.hide)
        h_layout.addWidget(close_btn)
        c_layout.addWidget(self.header_frame)

        self.header_frame.mousePressEvent = lambda e: self.start_window_drag(e.globalPosition().toPoint()) if e.button() == Qt.LeftButton else None
        self.header_frame.mouseMoveEvent = lambda e: self.update_window_drag(e.globalPosition().toPoint())
        self.header_frame.mouseReleaseEvent = lambda e: self.end_window_drag()

        # Status / Evaluation Badge
        self.badge_lbl = QLabel(t("ai.ready_status"))
        self.badge_lbl.setAlignment(Qt.AlignCenter)
        self.badge_lbl.setStyleSheet("background: rgba(30, 41, 59, 0.7); color: #cbd5e1; font-size: 9px; font-weight: 700; border-radius: 4px; padding: 3px;")
        c_layout.addWidget(self.badge_lbl)

        # Content Scroll Area
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("""
            QScrollArea {
                background: transparent;
                border: none;
            }
            QScrollBar:vertical {
                border: none;
                background: rgba(15, 23, 42, 0.4);
                width: 4px;
                border-radius: 2px;
            }
            QScrollBar::handle:vertical {
                background: rgba(56, 189, 248, 0.4);
                border-radius: 2px;
            }
        """)
        self.content_box = QWidget()
        self.content_box.setStyleSheet("background: transparent;")
        self.content_layout = QVBoxLayout(self.content_box)
        self.content_layout.setContentsMargins(0, 0, 0, 0)
        self.content_layout.setSpacing(4)
        self.scroll.setWidget(self.content_box)
        c_layout.addWidget(self.scroll, 1)

        # Summary Note
        self.summary_lbl = QLabel("")
        self.summary_lbl.setWordWrap(True)
        self.summary_lbl.setStyleSheet("color: #fef08a; font-size: 9px; font-weight: 600; padding: 6px; background: rgba(15, 23, 42, 0.75); border: 1px solid rgba(234, 179, 8, 0.35); border-radius: 4px; line-height: 1.3;")
        self.summary_lbl.setVisible(False)
        c_layout.addWidget(self.summary_lbl)

        c_layout.addStretch(1)

        self.grip = QSizeGrip(self)
        self.grip.setFixedSize(16, 16)
        self.grip.setStyleSheet("background: transparent;")
        grip_layout = QHBoxLayout()
        grip_layout.addStretch()
        grip_layout.addWidget(self.grip)
        c_layout.addLayout(grip_layout)

        main_layout.addWidget(self.container)
        self.resize(320, 150)

        # PySide6 Qt Signal ile thread-safe bağlantı kur
        if self.ai_brain and hasattr(self.ai_brain, "signals") and self.ai_brain.signals:
            try:
                self.ai_brain.signals.advice_ready.connect(self._apply_advice)
                self.ai_brain.signals.advice_error.connect(self._show_error)
            except Exception as ex:
                print(f"[AI] Signal bağlantı hatası: {ex}")

    def trigger_analysis(self):
        if not self.ai_brain:
            return
        if getattr(self.ai_brain, "is_requesting", False):
            return
        self.badge_lbl.setText(t("ai.analyzing_status"))
        self.badge_lbl.setStyleSheet("background: rgba(217, 119, 6, 0.8); color: #ffffff; font-size: 10px; font-weight: 700; border-radius: 4px; padding: 4px;")
        self.refresh_btn.setEnabled(False)

        # Signal-slot otomatik çalıştığı için callback'lere gerek kalmaz
        self.ai_brain.request_advice_async(
            self.game_state,
            parser=self.parser
        )

    def _apply_advice(self, advice: Dict[str, Any]):
        self.refresh_btn.setEnabled(True)
        eval_status = advice.get("evaluation", "even")
        lethal = advice.get("lethal_found", False)
        strategy = advice.get("strategy", "tempo")
        model = advice.get("model_used", "").split("/")[-1]

        # Badge rengi ve metni
        if lethal:
            self.badge_lbl.setText(t("ai.lethal_found", model=model))
            self.badge_lbl.setStyleSheet("background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #d97706, stop:1 #fbbf24); color: #451a03; font-size: 10px; font-weight: 900; border-radius: 4px; padding: 4px 6px;")
        elif eval_status == "ahead":
            self.badge_lbl.setText(t("ai.ahead_status", strategy=strategy.upper(), model=model))
            self.badge_lbl.setStyleSheet("background: rgba(16, 185, 129, 0.85); color: #ffffff; font-size: 9.5px; font-weight: 800; border-radius: 4px; padding: 4px 6px;")
        elif eval_status == "behind":
            self.badge_lbl.setText(t("ai.behind_status", strategy=strategy.upper(), model=model))
            self.badge_lbl.setStyleSheet("background: rgba(225, 29, 72, 0.85); color: #ffffff; font-size: 9.5px; font-weight: 800; border-radius: 4px; padding: 4px 6px;")
        else:
            self.badge_lbl.setText(t("ai.even_status", strategy=strategy.upper(), model=model))
            self.badge_lbl.setStyleSheet("background: rgba(2, 132, 199, 0.85); color: #ffffff; font-size: 9.5px; font-weight: 800; border-radius: 4px; padding: 4px 6px;")

        # Hamleler
        while self.content_layout.count() > 0:
            it = self.content_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

        moves = advice.get("moves", [])
        for idx, m in enumerate(moves, 1):
            if isinstance(m, dict):
                step = m.get("step", idx)
                action = str(m.get("action", "PLAY_CARD")).upper().strip()
                source = (m.get("card_or_minion") or m.get("card") or m.get("source") or m.get("name") or m.get("minion") or "").strip()
                target = str(m.get("target") or m.get("target_name") or "").strip()
                detail = str(m.get("detail") or m.get("reason") or m.get("description") or "").strip()
            else:
                step = idx
                action = "PLAY_CARD"
                source = str(m).strip()
                target = ""
                detail = ""

            has_target = target and target.lower() not in ('none', 'null', '', 'none / face', 'yok')

            if "PLAY" in action:
                act_name = t("ai.act_play")
                act_color = "#34d399"
                badge_bg = "rgba(16, 185, 129, 0.20)"
                border_color = "rgba(16, 185, 129, 0.45)"
            elif "ATTACK" in action or "TRADE" in action:
                act_name = t("ai.act_attack")
                act_color = "#f87171"
                badge_bg = "rgba(239, 68, 68, 0.20)"
                border_color = "rgba(239, 68, 68, 0.45)"
            elif "HERO" in action or "POWER" in action:
                act_name = t("ai.act_hero_power")
                act_color = "#fbbf24"
                badge_bg = "rgba(245, 158, 11, 0.20)"
                border_color = "rgba(245, 158, 11, 0.45)"
            elif "END" in action or "TURN" in action:
                act_name = t("ai.act_end_turn")
                act_color = "#94a3b8"
                badge_bg = "rgba(100, 116, 139, 0.20)"
                border_color = "rgba(100, 116, 139, 0.45)"
            else:
                act_name = action.title()
                act_color = "#38bdf8"
                badge_bg = "rgba(56, 189, 248, 0.20)"
                border_color = "rgba(56, 189, 248, 0.45)"

            row = QFrame()
            row.setObjectName(f"AIRow_{idx}")
            row.setMinimumHeight(44)
            row.setStyleSheet(f"""
                QFrame#AIRow_{idx} {{
                    background-color: rgba(15, 23, 42, 0.88);
                    border: 1px solid rgba(255, 255, 255, 0.12);
                    border-left: 4px solid {act_color};
                    border-radius: 5px;
                }}
            """)
            rl = QVBoxLayout(row)
            rl.setContentsMargins(8, 4, 8, 4)
            rl.setSpacing(2)

            t_layout = QHBoxLayout()
            t_layout.setContentsMargins(0, 0, 0, 0)
            t_layout.setSpacing(6)

            step_badge = QLabel(f"<b>{step}</b>")
            step_badge.setStyleSheet("color: #38bdf8; font-size: 11px; font-weight: 800; background: transparent; border: none;")
            t_layout.addWidget(step_badge)

            type_badge = QLabel(f"{act_name}")
            type_badge.setStyleSheet(f"color: {act_color}; font-size: 9.5px; font-weight: 800; background: {badge_bg}; border: 1px solid {border_color}; border-radius: 3px; padding: 1px 5px;")
            t_layout.addWidget(type_badge)

            if source:
                card_lbl = QLabel(f"<b>{source}</b>")
                card_lbl.setStyleSheet("color: #ffffff; font-size: 11px; font-weight: 700; background: transparent; border: none;")
                t_layout.addWidget(card_lbl)

            if has_target:
                arrow_lbl = QLabel("➔")
                arrow_lbl.setStyleSheet("color: #94a3b8; font-size: 10px; font-weight: 800; background: transparent; border: none;")
                t_layout.addWidget(arrow_lbl)

                tgt_lbl = QLabel(f"<b>{target}</b>")
                tgt_lbl.setStyleSheet("color: #fca5a5; font-size: 10.5px; font-weight: 700; background: transparent; border: none;")
                t_layout.addWidget(tgt_lbl)

            t_layout.addStretch()
            rl.addLayout(t_layout)

            if detail:
                det_lbl = QLabel(detail)
                det_lbl.setWordWrap(True)
                det_lbl.setStyleSheet("color: #94a3b8; font-size: 9px; font-weight: 500; background: transparent; border: none; padding-left: 2px;")
                rl.addWidget(det_lbl)

            self.content_layout.addWidget(row)

        summary = advice.get("summary", "")
        if summary:
            self.summary_lbl.setText(f"💡 {summary}")
            self.summary_lbl.setStyleSheet("color: #fef08a; font-size: 10px; font-weight: 600; padding: 6px 8px; background: rgba(30, 41, 59, 0.75); border: 1px solid rgba(234, 179, 8, 0.35); border-radius: 5px; line-height: 1.3;")
            self.summary_lbl.setVisible(True)
        else:
            self.summary_lbl.setVisible(False)

        calc_h = 95 + (len(moves) * 52) + (55 if summary else 0)
        self.resize(345, min(550, max(160, calc_h)))

    def _show_error(self, err: str):
        self.refresh_btn.setEnabled(True)
        self.badge_lbl.setText(t("ai.error_badge"))
        self.badge_lbl.setStyleSheet("background: rgba(225, 29, 72, 0.8); color: #ffffff; font-size: 9px; font-weight: 700; border-radius: 4px; padding: 3px;")
        while self.content_layout.count() > 0:
            it = self.content_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        lbl = QLabel(t("ai.error_msg", err=err))
        lbl.setWordWrap(True)
        lbl.setAlignment(Qt.AlignCenter)
        lbl.setStyleSheet("color: #fbbf24; font-size: 8.5px; padding: 6px;")
        self.content_layout.addWidget(lbl)
        self.summary_lbl.setVisible(False)
        self.resize(290, 130)

    def _toggle_pin(self):
        self.is_pinned = not self.is_pinned
        self.pin_btn.setStyleSheet(f"color: {'#38bdf8' if self.is_pinned else '#94a3b8'}; font-size: 10px; background: transparent; border: none;")


class SettingsDialog(QDialog):
    """
    Topstone Settings & Live System Diagnostics Dialog.
    """
    def __init__(self, parent_overlay):
        super().__init__(parent_overlay if (parent_overlay and parent_overlay.isVisible()) else None)
        self.parent_overlay = parent_overlay
        self.setWindowTitle(t("settings.window_title"))
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(8, 8, 8, 8)
        
        self.frame = QFrame(self)
        self.frame.setStyleSheet("""
            QFrame#SettingsFrame {
                background-color: rgba(10, 15, 26, 0.98);
                border: 1px solid rgba(56, 189, 248, 0.55);
                border-radius: 8px;
            }
        """)
        self.frame.setObjectName("SettingsFrame")
        outer_layout = QVBoxLayout(self.frame)
        outer_layout.setContentsMargins(14, 12, 14, 12)
        outer_layout.setSpacing(6)

        h_layout = QHBoxLayout()
        title = QLabel(t("settings.header"))
        title.setStyleSheet("color: #38bdf8; font-size: 12.5px; font-weight: 900; letter-spacing: 0.5px; border: none; background: transparent;")
        h_layout.addWidget(title)
        h_layout.addStretch()
        
        close_btn = QPushButton("✕")
        close_btn.setFixedSize(20, 20)
        close_btn.setStyleSheet("""
            QPushButton {
                color: #94a3b8;
                font-size: 12px;
                font-weight: 700;
                background: transparent;
                border: none;
            }
            QPushButton:hover { color: #f43f5e; }
        """)
        close_btn.clicked.connect(self.reject)
        h_layout.addWidget(close_btn)
        outer_layout.addLayout(h_layout)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        body_widget = QWidget()
        body_widget.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(body_widget)
        layout.setContentsMargins(0, 2, 4, 2)
        layout.setSpacing(6)
        scroll.setWidget(body_widget)
        outer_layout.addWidget(scroll, 1)
        
        self.cfg = get_config()
        ov_cfg = self.cfg.setdefault("overlay", {})
        self.orig_opacity = ov_cfg.get("opacity", 0.85)
        self.orig_locale = self.cfg.get("locale", "enUS")

        def _section(key):
            lbl = QLabel(t(key))
            lbl.setStyleSheet("color: #64748b; font-size: 8.5px; font-weight: 800; letter-spacing: 0.8px; margin-top: 6px; border: none; background: transparent;")
            layout.addWidget(lbl)

        _section("settings.section_general")
        # Battle.net Text & Spoken Language Selector
        lang_row = QHBoxLayout()
        lang_row.setSpacing(8)
        lbl_lang = QLabel(t("settings.language_label"))
        lbl_lang.setStyleSheet("color: #cbd5e1; font-size: 9.5px; font-weight: 700; border: none; background: transparent;")
        lang_row.addWidget(lbl_lang)

        self.combo_lang = QComboBox()
        self.combo_lang.setStyleSheet("""
            QComboBox {
                background-color: #1e293b;
                color: #f8fafc;
                border: 1px solid #475569;
                border-radius: 4px;
                padding: 3px 6px;
                font-size: 9.5px;
                font-weight: 600;
            }
            QComboBox:hover { border-color: #38bdf8; }
            QComboBox QAbstractItemView {
                background-color: #0f172a;
                color: #f8fafc;
                selection-background-color: #0284c7;
                border: 1px solid #38bdf8;
            }
        """)
        self.combo_lang.addItem(t("settings.language_auto"), "auto")
        for loc_info in BATTLE_NET_LOCALES:
            self.combo_lang.addItem(f"{loc_info['native_name']} ({loc_info['code']})", loc_info["code"])
        sel_idx = self.combo_lang.findData(self.orig_locale)
        if sel_idx >= 0:
            self.combo_lang.setCurrentIndex(sel_idx)
        else:
            en_idx = self.combo_lang.findData("enUS")
            if en_idx >= 0:
                self.combo_lang.setCurrentIndex(en_idx)
        lang_row.addWidget(self.combo_lang, 1)
        layout.addLayout(lang_row)

        theme_row = QHBoxLayout()
        theme_row.setSpacing(8)
        lbl_theme = QLabel(t("settings.theme_label"))
        lbl_theme.setStyleSheet("color: #cbd5e1; font-size: 9.5px; font-weight: 700; border: none; background: transparent;")
        theme_row.addWidget(lbl_theme)

        self.combo_theme = QComboBox()
        self.combo_theme.setStyleSheet(self.combo_lang.styleSheet())
        for th_key in ("midnight", "parchment", "emerald", "crimson", "minimal"):
            self.combo_theme.addItem(t(f"theme.{th_key}"), th_key)
        cur_th = ov_cfg.get("theme", "midnight")
        th_idx = self.combo_theme.findData(cur_th)
        if th_idx >= 0:
            self.combo_theme.setCurrentIndex(th_idx)
        theme_row.addWidget(self.combo_theme, 1)
        layout.addLayout(theme_row)

        brawl_row = QHBoxLayout()
        brawl_row.setSpacing(8)
        lbl_brawl = QLabel(t("settings.brawl_overlay_label"))
        lbl_brawl.setStyleSheet("color: #cbd5e1; font-size: 9.5px; font-weight: 700; border: none; background: transparent;")
        lbl_brawl.setToolTip(t("settings.brawl_overlay_tooltip"))
        brawl_row.addWidget(lbl_brawl)
        self.combo_brawl = QComboBox()
        self.combo_brawl.setStyleSheet(self.combo_lang.styleSheet())
        for b_key in ("auto", "always", "off"):
            self.combo_brawl.addItem(t(f"settings.brawl_overlay_{b_key}"), b_key)
        b_idx = self.combo_brawl.findData(ov_cfg.get("brawl_overlay_mode", "auto"))
        if b_idx >= 0:
            self.combo_brawl.setCurrentIndex(b_idx)
        brawl_row.addWidget(self.combo_brawl, 1)
        layout.addLayout(brawl_row)
        
        cb_style = """
            QCheckBox {
                color: #e2e8f0;
                font-size: 9.5px;
                font-weight: 600;
                spacing: 8px;
            }
            QCheckBox::indicator {
                width: 14px;
                height: 14px;
                border-radius: 3px;
                border: 1px solid #475569;
                background: #1e293b;
            }
            QCheckBox::indicator:checked {
                background: #0284c7;
                border-color: #38bdf8;
            }
        """
        
        def _qt_esc(txt: str) -> str:
            return str(txt or "").replace("&", "&&")

        self.cb_mainmenu = QCheckBox(_qt_esc(t("settings.hide_main_menu")))
        self.cb_mainmenu.setChecked(ov_cfg.get("hide_on_main_menu", True))
        self.cb_mainmenu.setStyleSheet(cb_style)
        layout.addWidget(self.cb_mainmenu)

        self.cb_focus = QCheckBox(_qt_esc(t("settings.only_focused")))
        self.cb_focus.setChecked(ov_cfg.get("only_when_hearthstone_focused", True))
        self.cb_focus.setStyleSheet(cb_style)
        layout.addWidget(self.cb_focus)
        
        _section("settings.section_ingame")
        self.cb_mull = QCheckBox(_qt_esc(t("settings.show_mulligan")))
        self.cb_mull.setChecked(ov_cfg.get("show_mulligan_on_screen", True))
        self.cb_mull.setStyleSheet(cb_style)
        layout.addWidget(self.cb_mull)
        
        self.cb_timer = QCheckBox(_qt_esc(t("settings.show_timer")))
        self.cb_timer.setChecked(ov_cfg.get("show_end_turn_timer", True))
        self.cb_timer.setStyleSheet(cb_style)
        layout.addWidget(self.cb_timer)
        
        self.cb_inhand = QCheckBox(_qt_esc(t("settings.show_in_hand")))
        self.cb_inhand.setChecked(ov_cfg.get("show_in_hand", True))
        self.cb_inhand.setStyleSheet(cb_style)
        layout.addWidget(self.cb_inhand)

        self.cb_probs = QCheckBox(_qt_esc(t("settings.show_probs")))
        self.cb_probs.setChecked(ov_cfg.get("show_probabilities", True))
        self.cb_probs.setStyleSheet(cb_style)
        layout.addWidget(self.cb_probs)
        
        self.cb_synergy = QCheckBox(_qt_esc(t("settings.show_synergy")))
        self.cb_synergy.setChecked(ov_cfg.get("show_synergies", True))
        self.cb_synergy.setStyleSheet(cb_style)
        layout.addWidget(self.cb_synergy)

        self.cb_secret_helper = QCheckBox(_qt_esc(t("settings.show_secret_helper")))
        self.cb_secret_helper.setChecked(ov_cfg.get("show_secret_helper", True))
        self.cb_secret_helper.setStyleSheet(cb_style)
        layout.addWidget(self.cb_secret_helper)

        self.cb_rematch = QCheckBox(_qt_esc(t("settings.show_rematch")))
        self.cb_rematch.setChecked(ov_cfg.get("show_rematch_banner", True))
        self.cb_rematch.setStyleSheet(cb_style)
        layout.addWidget(self.cb_rematch)

        _section("settings.section_other")
        self.cb_pack_odds = QCheckBox(_qt_esc(t("settings.show_pack_odds")))
        self.cb_pack_odds.setChecked(ov_cfg.get("show_pack_probabilities", True))
        self.cb_pack_odds.setStyleSheet(cb_style)
        layout.addWidget(self.cb_pack_odds)

        try:
            from src.utils.autostart import is_auto_launch_with_hs_enabled
            _auto_hs_on = is_auto_launch_with_hs_enabled()
        except Exception:
            _auto_hs_on = False
        self.cb_autostart_hs = QCheckBox(_qt_esc(t("settings.autostart_hs")))
        self.cb_autostart_hs.setChecked(_auto_hs_on)
        self.cb_autostart_hs.setStyleSheet(cb_style)
        layout.addWidget(self.cb_autostart_hs)
        
        init_pct = int(self.orig_opacity * 100)
        self.lbl_op = QLabel(t("settings.opacity_label", pct=init_pct))
        self.lbl_op.setStyleSheet("color: #38bdf8; font-size: 9.5px; font-weight: 700; margin-top: 4px;")
        layout.addWidget(self.lbl_op)
        
        self.slider_op = QSlider(Qt.Horizontal)
        self.slider_op.setRange(30, 100)
        self.slider_op.setValue(init_pct)
        self.slider_op.setStyleSheet("""
            QSlider::groove:horizontal { height: 4px; background: #334155; border-radius: 2px; }
            QSlider::handle:horizontal { background: #38bdf8; width: 14px; margin-top: -5px; margin-bottom: -5px; border-radius: 7px; }
        """)
        self.slider_op.valueChanged.connect(self._on_opacity_slider_changed)
        layout.addWidget(self.slider_op)
        
        # Compact Version & Update Box (no developer/watchdog debug clutter)
        self.upd_frame = QFrame()
        self.upd_frame.setObjectName("UpdateBannerFrame")
        upd_row = QHBoxLayout(self.upd_frame)
        upd_row.setContentsMargins(8, 6, 8, 6)
        upd_row.setSpacing(6)
        self._updater = get_shared_updater()
        self.lbl_update_status = QLabel("")
        upd_row.addWidget(self.lbl_update_status, 1)

        self.btn_check_update = QPushButton("")
        self.btn_check_update.setFixedHeight(22)
        self.btn_check_update.setCursor(Qt.PointingHandCursor)
        self.btn_check_update.clicked.connect(self._on_update_clicked)
        upd_row.addWidget(self.btn_check_update)

        self._refresh_update_ui()
        if not self._updater.update_available:
            self._auto_check_updates_silently()

        layout.addWidget(self.upd_frame)
        layout.addStretch()
        
        save_btn = QPushButton(_qt_esc(t("settings.save_apply")))
        save_btn.setFixedHeight(28)
        save_btn.setCursor(Qt.PointingHandCursor)
        save_btn.setStyleSheet("""
            QPushButton {
                background: #0284c7;
                color: white;
                font-weight: 700;
                font-size: 11px;
                border-radius: 4px;
                border: none;
            }
            QPushButton:hover { background: #0369a1; }
        """)
        save_btn.clicked.connect(self._save_settings)
        outer_layout.addWidget(save_btn)
        
        main_layout.addWidget(self.frame)
        scr = QApplication.primaryScreen()
        avail = scr.availableGeometry() if scr else QRect(0, 0, 1920, 1080)
        dlg_w = max(430, min(465, avail.width() - 40, body_widget.sizeHint().width() + 48))
        ideal_h = body_widget.sizeHint().height() + 98
        dlg_h = min(avail.height() - 40, max(455, ideal_h))
        self.setFixedSize(dlg_w, dlg_h)

    def _copy_obs_url(self):
        cb = QApplication.clipboard()
        if cb and getattr(self, "_obs_url", None):
            cb.setText(self._obs_url)
            self.obs_copy_btn.setText(t("settings.obs_copied"))
            QTimer.singleShot(1600, lambda: self.obs_copy_btn.setText(t("settings.obs_copy")))

    def _open_obs_studio(self):
        import webbrowser
        try:
            from src.server import web_server as _ws
            port = getattr(_ws, "ACTIVE_WEB_PORT", 5878)
        except Exception:
            port = 5878
        webbrowser.open(f"http://127.0.0.1:{port}/obs-studio")

    def _safe_ui(self, fn):
        def _run():
            try:
                fn()
            except RuntimeError:
                pass
        run_on_ui_thread(_run)

    def _refresh_update_ui(self, show_check_result: bool = False):
        upd = self._updater
        has_upd = bool(upd.update_available and upd.latest_version)
        if has_upd:
            self.upd_frame.setStyleSheet("""
                QFrame#UpdateBannerFrame {
                    background: rgba(16, 185, 129, 0.14);
                    border: 1px solid rgba(52, 211, 153, 0.65);
                    border-radius: 4px;
                }
            """)
            self.lbl_update_status.setText(f"● {t('settings.update_ready', version=upd.latest_version)}")
            self.lbl_update_status.setStyleSheet("color: #34d399; font-size: 8.5px; font-weight: 800; border: none; background: transparent;")
            self.btn_check_update.setText(t("tray.install_update", version=upd.latest_version))
            self.btn_check_update.setStyleSheet("""
                QPushButton {
                    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #10b981, stop:1 #059669);
                    color: #ffffff;
                    font-size: 8.5px;
                    font-weight: 800;
                    border: 1.5px solid #6ee7b7;
                    border-radius: 4px;
                    padding: 0 10px;
                }
                QPushButton:hover {
                    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #34d399, stop:1 #10b981);
                }
                QPushButton:disabled {
                    background: rgba(16, 185, 129, 0.35);
                    color: #d1fae5;
                }
            """)
            if self.parent_overlay and hasattr(self.parent_overlay, "set_update_available"):
                self.parent_overlay.set_update_available(upd.latest_version)
        else:
            self.upd_frame.setStyleSheet("""
                QFrame#UpdateBannerFrame {
                    background: transparent;
                    border: none;
                }
            """)
            # Only report "up to date" after the user clicked Check Updates (not on open / silent checks).
            if show_check_result and upd.last_check_ok is False:
                self.lbl_update_status.setText(f"⚠ {t('settings.update_check_failed')}")
                self.lbl_update_status.setStyleSheet("color: #fbbf24; font-size: 8px; font-weight: 700; border: none; background: transparent;")
            elif show_check_result:
                self.lbl_update_status.setText(f"✓ {t('settings.up_to_date', version=upd.current_version)}")
                self.lbl_update_status.setStyleSheet("color: #6ee7b7; font-size: 8px; font-weight: 700; border: none; background: transparent;")
            else:
                self.lbl_update_status.setText(t("settings.version_label", version=upd.current_version))
                self.lbl_update_status.setStyleSheet("color: #64748b; font-size: 8px; font-weight: 700; border: none; background: transparent;")
            self.btn_check_update.setText(t("settings.check_updates"))
            self.btn_check_update.setStyleSheet("""
                QPushButton {
                    background: rgba(51, 65, 85, 0.55);
                    color: #cbd5e1;
                    font-size: 8px;
                    font-weight: 700;
                    border: 1px solid rgba(148, 163, 184, 0.35);
                    border-radius: 4px;
                    padding: 0 8px;
                }
                QPushButton:hover {
                    background: rgba(56, 189, 248, 0.22);
                    color: #e0f2fe;
                    border-color: rgba(56, 189, 248, 0.55);
                }
            """)

    def _auto_check_updates_silently(self):
        upd = self._updater
        def _bg():
            upd._check_sync(on_update_found=lambda info: self._safe_ui(self._refresh_update_ui))
        threading.Thread(target=_bg, daemon=True).start()

    def _on_update_clicked(self):
        upd = self._updater
        if upd.update_available and upd.download_url:
            self.btn_check_update.setEnabled(False)
            self.btn_check_update.setText(t("settings.updating", pct=0))
            def _dl():
                ok = False
                try:
                    ok = upd.download_and_apply(
                        on_progress=lambda pct: self._safe_ui(lambda p=pct: self.btn_check_update.setText(t("settings.updating", pct=p)))
                    )
                except Exception:
                    ok = False
                if ok:
                    self._safe_ui(lambda: QTimer.singleShot(300, QApplication.quit))
                else:
                    _open_release_page_if_unverified(upd)
                    self._safe_ui(lambda: (self.btn_check_update.setEnabled(True), self._refresh_update_ui()))
            threading.Thread(target=_dl, daemon=True).start()
            return

        self.btn_check_update.setEnabled(False)
        self.btn_check_update.setText("...")
        def _chk():
            try:
                upd._check_sync()
            except Exception:
                pass
            self._safe_ui(lambda: (self.btn_check_update.setEnabled(True), self._refresh_update_ui(show_check_result=True)))
        threading.Thread(target=_chk, daemon=True).start()

    def _on_opacity_slider_changed(self, val: int):
        self.lbl_op.setText(t("settings.opacity_label", pct=val))
        if self.parent_overlay and hasattr(self.parent_overlay, "apply_opacity_preview"):
            self.parent_overlay.apply_opacity_preview(val / 100.0)

    def _save_settings(self):
        new_locale = self.combo_lang.currentData() or "enUS"
        self.cfg["locale"] = new_locale

        ov = self.cfg.setdefault("overlay", {})
        ov["hide_on_main_menu"] = self.cb_mainmenu.isChecked()
        ov["only_when_hearthstone_focused"] = self.cb_focus.isChecked()
        ov["show_mulligan_on_screen"] = self.cb_mull.isChecked()
        ov["show_end_turn_timer"] = self.cb_timer.isChecked()
        ov["show_quests"] = False
        ov["show_in_hand"] = self.cb_inhand.isChecked()
        ov["show_probabilities"] = self.cb_probs.isChecked()
        ov["show_synergies"] = self.cb_synergy.isChecked()
        ov["show_secret_helper"] = self.cb_secret_helper.isChecked()
        ov["show_rematch_banner"] = self.cb_rematch.isChecked()
        ov["brawl_overlay_mode"] = self.combo_brawl.currentData() or "auto"
        ov["show_pack_probabilities"] = self.cb_pack_odds.isChecked()
        ov["theme"] = self.combo_theme.currentData() or "midnight"
        ov["opacity"] = self.slider_op.value() / 100.0
        save_config(self.cfg)
        try:
            from src.utils.autostart import set_auto_launch_with_hs
            set_auto_launch_with_hs(self.cb_autostart_hs.isChecked())
        except Exception:
            pass

        resolved_loc = set_locale(new_locale, game_path=self.cfg.get("game_path"))
        try:
            CardImageManager.get_instance().set_locale(resolved_loc)
        except Exception:
            pass

        if self.parent_overlay and hasattr(self.parent_overlay, "apply_locale_change"):
            self.parent_overlay.apply_locale_change(resolved_loc)
        if self.parent_overlay and hasattr(self.parent_overlay, "apply_config"):
            self.parent_overlay.apply_config(ov)
        self.accept()

    def reject(self):
        if self.parent_overlay and hasattr(self.parent_overlay, "apply_opacity_preview"):
            self.parent_overlay.apply_opacity_preview(self.orig_opacity)
        super().reject()


class TopstoneFloatingLogoWidget(QWidget):
    """
    Topstone Yüzen Logo Rozeti (Minimize Durumu).
    Panel küçültüldüğünde ekranda yalnızca şık, neon parıltılı 46x46px boyutunda
    obsidiyen cam rozet ve yapay zeka ile üretilmiş Hearthstone Topstone logosu görünür.
    Tıklandığında paneli tam boyutuna geri açar; sürüklendiğinde ekranda serbestçe taşınabilir.
    """
    def __init__(self, parent_overlay):
        super().__init__(None) # Bağımsız üst pencere olarak konumlanır
        self.parent_overlay = parent_overlay
        self.setFixedSize(46, 46)
        self.setWindowFlags(Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        
        self.drag_start_pos = None
        self.drag_window_pos = None
        self.has_dragged = False
        self.is_hovered = False
        self.health_ok = True
        self.logo_pixmap = None
        
        # Logo görselini önbelleğe al
        logo_path = get_asset_path("topstone_logo.png")
        if os.path.exists(logo_path):
            pix = QPixmap(logo_path)
            if not pix.isNull():
                self.logo_pixmap = pix
        
        self.setToolTip(t("app.floating_logo_tooltip"))

    def enterEvent(self, event):
        self.is_hovered = True
        self.setCursor(Qt.PointingHandCursor)
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.is_hovered = False
        self.setCursor(Qt.ArrowCursor)
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.drag_start_pos = event.globalPosition().toPoint()
            self.drag_window_pos = self.pos()
            self.has_dragged = False

    def mouseMoveEvent(self, event):
        if self.drag_start_pos and self.drag_window_pos:
            delta = event.globalPosition().toPoint() - self.drag_start_pos
            if delta.manhattanLength() > 4:
                self.has_dragged = True
                self.move(self.drag_window_pos + delta)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            if not self.has_dragged:
                # Kullanıcı tıklayarak açmak istedi
                self.parent_overlay.restore_from_mini()
            self.drag_start_pos = None
            self.drag_window_pos = None

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.setRenderHint(QPainter.TextAntialiasing)

            # 1. Rozet Gövdesi (Obsidiyen Cam Dairesel Gradyan)
            center_x, center_y = 23, 23
            grad = QRadialGradient(center_x, center_y, 22)
            if self.is_hovered:
                grad.setColorAt(0.0, QColor(30, 41, 59, 245))
                grad.setColorAt(0.7, QColor(15, 23, 42, 252))
                grad.setColorAt(1.0, QColor(2, 6, 23, 255))
                border_pen = QPen(QColor(56, 189, 248, 255), 2.0)
            else:
                grad.setColorAt(0.0, QColor(15, 23, 42, 235))
                grad.setColorAt(0.7, QColor(10, 15, 26, 245))
                grad.setColorAt(1.0, QColor(2, 6, 23, 255))
                border_pen = QPen(QColor(56, 189, 248, 175), 1.6)

            painter.setBrush(QBrush(grad))
            painter.setPen(border_pen)
            painter.drawEllipse(2, 2, 42, 42)

            # 2. Yapay Zeka ile Üretilen Topstone Hearthstone Logosu
            if not hasattr(self, "logo_pixmap") or self.logo_pixmap is None:
                logo_path = get_asset_path("topstone_logo.png")
                if os.path.exists(logo_path):
                    pix = QPixmap(logo_path)
                    if not pix.isNull():
                        self.logo_pixmap = pix

            if self.logo_pixmap and not self.logo_pixmap.isNull():
                clip_path = QPainterPath()
                clip_path.addEllipse(4, 4, 38, 38)
                painter.save()
                painter.setClipPath(clip_path)
                painter.drawPixmap(4, 4, 38, 38, self.logo_pixmap)
                painter.restore()
                
                # İnce parıltı çemberi
                glow_pen = QPen(QColor(56, 189, 248, 140), 1.0)
                painter.setPen(glow_pen)
                painter.setBrush(Qt.NoBrush)
                painter.drawEllipse(4, 4, 38, 38)
            else:
                # Yedek vektörel rünik amblem
                inner_pen = QPen(QColor(245, 158, 11, 95), 1.0, Qt.DotLine)
                painter.setPen(inner_pen)
                painter.setBrush(Qt.NoBrush)
                painter.drawEllipse(6, 6, 34, 34)

                font = QFont("Segoe UI", 16, QFont.Bold)
                painter.setFont(font)
                painter.setPen(QPen(QColor(56, 189, 248, 160)))
                painter.drawText(QRect(1, 1, 46, 46), Qt.AlignCenter, "T")
                painter.setPen(QPen(QColor(255, 255, 255, 245)))
                painter.drawText(QRect(0, 0, 46, 46), Qt.AlignCenter, "T")

            # 3. Canlı Sağlık Durumu / Watchdog Işıltısı (Sağ Altta Küçük Durum Ledi)
            dot_color = QColor(16, 185, 129, 255) if self.health_ok else QColor(245, 158, 11, 255)
            painter.setBrush(QBrush(dot_color))
            painter.setPen(QPen(QColor(15, 23, 42, 255), 1.2))
            painter.drawEllipse(32, 32, 7, 7)
        finally:
            painter.end()


class TurnAdviceWidget(QFrame):
    """
    Topstone Akıllı Tur & Kombinasyon Paneli (Smart Play Advisor).
    Kullanıcının kalan manasına ve elindeki kartlara göre o tur yapılabilecek
    en mantıklı hamle sırasını (kombinasyonunu) gösterir.
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet("""
            QFrame {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, 
                    stop:0 rgba(16, 185, 129, 0.18), 
                    stop:1 rgba(6, 78, 59, 0.25));
                border: 1px solid rgba(52, 211, 153, 0.45);
                border-radius: 4px;
                padding: 3px;
            }
        """)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(2)
        
        top_row = QHBoxLayout()
        self.icon_lbl = QLabel(t("ai.best_move_header"))
        self.icon_lbl.setStyleSheet("color: #6ee7b7; font-size: 8.5px; font-weight: 800; border: none; background: transparent;")
        self.mana_tag_lbl = QLabel("")
        self.mana_tag_lbl.setStyleSheet("color: #a7f3d0; font-size: 8px; font-weight: 700; border: none; background: transparent;")
        top_row.addWidget(self.icon_lbl)
        top_row.addStretch()
        top_row.addWidget(self.mana_tag_lbl)
        lay.addLayout(top_row)
        
        self.seq_lbl = QLabel("")
        self.seq_lbl.setWordWrap(True)
        self.seq_lbl.setStyleSheet("color: #ffffff; font-size: 9px; font-weight: 700; border: none; background: transparent;")
        lay.addWidget(self.seq_lbl)
        
        self.alt_lbl = QLabel("")
        self.alt_lbl.setWordWrap(True)
        self.alt_lbl.setStyleSheet("color: #94a3b8; font-size: 8px; font-weight: 600; border: none; background: transparent;")
        self.alt_lbl.hide()
        lay.addWidget(self.alt_lbl)
        self.hide()
        
    def update_advice(self, advice_data: Dict[str, Any]):
        if not advice_data or not advice_data.get("active"):
            self.hide()
            return
        prim = advice_data.get("primary")
        if not prim:
            self.hide()
            return
        self.seq_lbl.setText(prim.get("line", ""))
        self.mana_tag_lbl.setText(prim.get("tag", ""))
        sec = advice_data.get("secondary")
        if sec and sec.get("line"):
            self.alt_lbl.setText(t("turn.alternative", line=sec['line']))
            self.alt_lbl.show()
        else:
            self.alt_lbl.hide()
        self.show()


class FlowLayout(QLayout):
    """Lightweight wrapping layout for compact badge pills inside narrow overlays."""
    def __init__(self, parent=None, margin: int = 0, h_spacing: int = 4, v_spacing: int = 3):
        super().__init__(parent)
        self._items: List[Any] = []
        self._h_spacing = h_spacing
        self._v_spacing = v_spacing
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item):
        self._items.append(item)

    def insertWidget(self, index: int, widget: QWidget):
        self.addWidget(widget)
        if 0 <= index < len(self._items) - 1:
            item = self._items.pop()
            self._items.insert(index, item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect: QRect):
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            w = item.widget()
            if w is not None and w.isHidden():
                continue
            size = size.expandedTo(item.minimumSize())
        left, top, right, bottom = self.getContentsMargins()
        size += QSize(left + right, top + bottom)
        return size

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        left, top, right, bottom = self.getContentsMargins()
        effective = rect.adjusted(left, top, -right, -bottom)
        x = effective.x()
        y = effective.y()
        line_height = 0
        for item in self._items:
            w = item.widget()
            if w is not None and w.isHidden():
                continue
            hint = item.sizeHint()
            next_x = x + hint.width() + self._h_spacing
            if next_x - self._h_spacing > effective.right() and line_height > 0:
                x = effective.x()
                y = y + line_height + self._v_spacing
                next_x = x + hint.width() + self._h_spacing
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y() + bottom


class CounterBadgeWidget(QWidget):
    """Küçük, şık Firestone stili sayaç rozeti (Rafaam, C'Thun, Excavate, Starship, Overdrawn)."""
    MAX_VISIBLE_PACK_BADGES = 6

    _PILL_BASE = (
        'border-radius: 3px; font-family: "Segoe UI", "Segoe UI Emoji"; '
        'font-size: 9px; font-weight: 700; padding: 1px 4px;'
    )
    _CAT_STYLES = {
        "amber": f"background: rgba(245, 158, 11, 0.18); border: 1px solid rgba(245, 158, 11, 0.65); color: #fde68a; {_PILL_BASE}",
        "purple": f"background: rgba(168, 85, 247, 0.18); border: 1px solid rgba(168, 85, 247, 0.65); color: #e9d5ff; {_PILL_BASE}",
        "red": f"background: rgba(239, 68, 68, 0.18); border: 1px solid rgba(239, 68, 68, 0.65); color: #fecaca; {_PILL_BASE}",
        "green": f"background: rgba(16, 185, 129, 0.18); border: 1px solid rgba(16, 185, 129, 0.65); color: #a7f3d0; {_PILL_BASE}",
        "sky": f"background: rgba(56, 189, 248, 0.16); border: 1px solid rgba(56, 189, 248, 0.60); color: #e0f2fe; {_PILL_BASE}",
        "overflow": f"background: rgba(148, 163, 184, 0.18); border: 1px solid rgba(148, 163, 184, 0.55); color: #cbd5e1; {_PILL_BASE}",
    }
    PACK_BADGE_STYLES: Dict[str, str] = {
        # Amber/Gold: resources & discounts
        "corpses": _CAT_STYLES["amber"],
        "armor_gained": _CAT_STYLES["amber"],
        "protoss_discount": _CAT_STYLES["amber"],
        "libram_discount": _CAT_STYLES["amber"],
        "spell_mana": _CAT_STYLES["amber"],
        "excavates": _CAT_STYLES["amber"],
        # Purple: spells & magic
        "spells_cast": _CAT_STYLES["purple"],
        "spell_schools": _CAT_STYLES["purple"],
        "holy_spells": _CAT_STYLES["purple"],
        "fel_spells": _CAT_STYLES["purple"],
        "protoss_spells": _CAT_STYLES["purple"],
        "secrets_played": _CAT_STYLES["purple"],
        "secrets_triggered": _CAT_STYLES["purple"],
        # Red/Crimson: damage, death & plagues
        "minions_died": _CAT_STYLES["red"],
        "self_damage": _CAT_STYLES["red"],
        "hp_damage": _CAT_STYLES["red"],
        "discarded": _CAT_STYLES["red"],
        "plagues_shuffled": _CAT_STYLES["red"],
        "treants_died": _CAT_STYLES["red"],
        "elwynn_boars": _CAT_STYLES["red"],
        "ysondre_deaths": _CAT_STYLES["red"],
        # Green/Emerald: combat, summons & healing
        "healed": _CAT_STYLES["green"],
        "attacks": _CAT_STYLES["green"],
        "hero_attacks": _CAT_STYLES["green"],
        "totems_summoned": _CAT_STYLES["green"],
        "dragons_played": _CAT_STYLES["green"],
        "dragons_summoned": _CAT_STYLES["green"],
        "treants_summoned": _CAT_STYLES["green"],
        "automatons": _CAT_STYLES["green"],
        "paladin_played": _CAT_STYLES["green"],
        # Sky/Cyan: cards/discover/misc
        "herald": _CAT_STYLES["sky"],
        "played_created": _CAT_STYLES["sky"],
        "other_class_added": _CAT_STYLES["sky"],
        "cards_drawn": _CAT_STYLES["sky"],
        "one_cost_played": _CAT_STYLES["sky"],
        "outcast_played": _CAT_STYLES["sky"],
        "discovered": _CAT_STYLES["sky"],
    }

    @classmethod
    def _pill_style(cls, bg: str, border: str, color: str) -> str:
        return f"background: {bg}; border: 1px solid {border}; color: {color}; {cls._PILL_BASE}"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.layout = FlowLayout(self, margin=2, h_spacing=4, v_spacing=3)
        self.labels: Dict[str, QLabel] = {}
        self._layout_dirty = False
        self.card_db = None
        try:
            from src.cards.fetcher import CardDatabase
            self.card_db = CardDatabase()
            self.card_db.load()
        except Exception:
            pass
        self.hide()

    def _apply_badge(self, key: str, text: str, style: str, tooltip: str):
        lbl = self._get_label(key)
        prev = getattr(lbl, "_cached_state", None)
        state = (text, style, tooltip)
        if prev != state:
            if prev is None or prev[1] != style:
                lbl.setStyleSheet(style)
            if prev is None or prev[0] != text:
                lbl.setText(text)
                self._layout_dirty = True
            if prev is None or prev[2] != tooltip:
                lbl.setToolTip(tooltip)
            lbl._cached_state = state
        if lbl.isHidden():
            lbl.show()
            self._layout_dirty = True

    def _hide_badge(self, key: str):
        lbl = self.labels.get(key)
        if lbl is not None and not lbl.isHidden():
            lbl.hide()
            self._layout_dirty = True

    def update_counters(self, counters: Dict[str, Any], is_friendly: bool = True):
        if not counters:
            if not self.isHidden():
                self.hide()
            return

        has_any = False
        self._layout_dirty = False
        pfx = "" if is_friendly else t("counters.opp_prefix")
        opp_tag = pfx.strip()

        # 1. Rafaam Counter
        r_data = counters.get("rafaam")
        if r_data:
            has_any = True
            is_ready = r_data.get("ready", False)
            style = self._pill_style(
                "rgba(234, 179, 8, 0.25)" if is_ready else "rgba(168, 85, 247, 0.2)",
                "#eab308" if is_ready else "#a855f7",
                "#fde047" if is_ready else "#e9d5ff",
            )
            played_ids = r_data.get("played_ids", [])
            played_names = []
            if self.card_db:
                for pid in played_ids:
                    c = self.card_db.get_by_id(pid)
                    played_names.append(c.get("name", pid) if c else pid)
            elif played_ids:
                played_names = [str(x) for x in played_ids]
            p_str = "\n• " + "\n• ".join(played_names) if played_names else t("counters.not_played_yet")
            self._apply_badge(
                "rafaam",
                t("counters.rafaam_badge", pfx=pfx, played=r_data["played"], total=r_data["total"]),
                style,
                t("counters.rafaam_tooltip", pfx=pfx, played=r_data["played"], remaining=r_data["remaining"], played_list=p_str),
            )
        else:
            self._hide_badge("rafaam")

        # 2. C'Thun Empire (BE_013)
        c_data = counters.get("cthun_empire")
        if c_data:
            has_any = True
            is_quad = c_data.get("quadrupled", False)
            style = self._pill_style(
                "rgba(168, 85, 247, 0.35)" if is_quad else "rgba(59, 130, 246, 0.2)",
                "#c084fc" if is_quad else "#3b82f6",
                "#f3e8ff" if is_quad else "#93c5fd",
            )
            abilities_list = c_data.get("abilities", [])
            ab_str = "\n• " + "\n• ".join(abilities_list) if abilities_list else t("counters.no_ability_yet")
            self._apply_badge(
                "cthun_empire",
                t("counters.cthun_empire_badge", pfx=pfx, count=c_data["count"], total=c_data["total"]),
                style,
                t("counters.cthun_empire_tooltip", pfx=pfx, count=c_data["count"], abilities=ab_str),
            )
        else:
            self._hide_badge("cthun_empire")

        # 3. C'Thun Classic Stats
        cs_data = counters.get("cthun_stats")
        if cs_data and not c_data:
            has_any = True
            atk_v = cs_data.get("attack", 6)
            hp_v = cs_data.get("health", 6)
            self._apply_badge(
                "cthun_stats",
                t("counters.cthun_stats_badge", pfx=pfx, atk=atk_v, hp=hp_v),
                self._pill_style("rgba(147, 51, 234, 0.2)", "#a855f7", "#e9d5ff"),
                t("counters.cthun_stats_tooltip", pfx=pfx, atk=atk_v, hp=hp_v),
            )
        else:
            self._hide_badge("cthun_stats")

        # 4. C'Thun Shattered (DMF_254)
        csh_data = counters.get("cthun_shattered")
        if csh_data and not c_data:
            has_any = True
            self._apply_badge(
                "cthun_shattered",
                t("counters.cthun_shattered_badge", pfx=pfx, count=csh_data["count"]),
                self._pill_style("rgba(168, 85, 247, 0.2)", "#c084fc", "#f3e8ff"),
                t("counters.cthun_shattered_tooltip", pfx=pfx, count=csh_data["count"]),
            )
        else:
            self._hide_badge("cthun_shattered")

        # 5. Excavate
        ex_data = counters.get("excavate")
        if ex_data:
            has_any = True
            self._apply_badge(
                "excavate",
                t("counters.excavate_badge", pfx=pfx, tier=ex_data["tier"]),
                self._pill_style("rgba(245, 158, 11, 0.2)", "#f59e0b", "#fde68a"),
                t("counters.excavate_tooltip", pfx=pfx, tier=ex_data["tier"]),
            )
        else:
            self._hide_badge("excavate")

        # 5b. Animal Companion (Hunter)
        comp_data = counters.get("companions")
        if comp_data:
            has_any = True
            bonus = int(comp_data.get("cost_bonus", 0) or 0)
            names = [str(n) for n in (comp_data.get("pool_names") or [])]
            if comp_data.get("known") and names:
                pool_txt = " / ".join(n.split(" ")[0] for n in names)
                comp_text = t("counters.companions_badge", pfx=pfx, pool=pool_txt)
                pool_lines = "\n• " + "\n• ".join(names)
            else:
                comp_text = t("counters.companions_badge_unknown", pfx=pfx, bonus=bonus)
                pool_lines = "\n• " + t("counters.companions_unknown_pool", bonus=bonus)
            seen = [str(n) for n in (comp_data.get("summoned_names") or [])]
            seen_txt = "\n• " + "\n• ".join(seen) if seen else "\n• -"
            self._apply_badge(
                "companions",
                comp_text,
                self._pill_style("rgba(34, 197, 94, 0.18)", "#22c55e", "#bbf7d0"),
                t("counters.companions_tooltip", pfx=pfx, pool=pool_lines, bonus=bonus, replaced=int(comp_data.get("replaced", 0) or 0), seen=seen_txt),
            )
        else:
            self._hide_badge("companions")

        # 6. Starship
        st_data = counters.get("starship")
        if st_data and st_data.get("count", 0) > 0:
            has_any = True
            arm = f" (+{st_data['armor']})" if st_data.get("armor", 0) > 0 else ""
            self._apply_badge(
                "starship",
                t("counters.starship_badge", pfx=pfx, atk=st_data["attack"], hp=st_data["health"], armor=arm),
                self._pill_style("rgba(14, 165, 233, 0.2)", "#0ea5e9", "#bae6fd"),
                t("counters.starship_tooltip", pfx=pfx, count=st_data["count"], atk=st_data["attack"], hp=st_data["health"], armor=arm),
            )
        else:
            self._hide_badge("starship")

        # 7. Overdrawn
        od_data = counters.get("overdrawn")
        if od_data and od_data.get("count", 0) > 0:
            has_any = True
            if od_data.get("godfrey"):
                # Godfrey the Betrayer: overdrawn cards come back, they are not burned
                waiting = max(0, od_data["count"] - od_data.get("returned", 0))
                self._apply_badge(
                    "overdrawn",
                    t("counters.godfrey_badge", count=od_data["count"], waiting=waiting),
                    self._pill_style("rgba(168, 85, 247, 0.2)", "#a855f7", "#e9d5ff"),
                    t("counters.godfrey_tooltip", count=od_data["count"], returned=od_data.get("returned", 0), waiting=waiting),
                )
            else:
                self._apply_badge(
                    "overdrawn",
                    t("counters.overdrawn_badge", count=od_data["count"]),
                    self._pill_style("rgba(239, 68, 68, 0.2)", "#ef4444", "#fecaca"),
                    t("counters.overdrawn_tooltip", count=od_data["count"]),
                )
        else:
            self._hide_badge("overdrawn")

        # 8. Counter pack (Corpses, spells cast, minions died, Herald, armor, healing, attacks...)
        pack = counters.get("pack") or {}
        visible_pack_count = 0
        overflow_lines: List[str] = []
        default_pack_style = self._CAT_STYLES["sky"]
        for key in GameState.PLAYER_COUNTER_TAGS:
            lkey = f"pack_{key}"
            val = pack.get(key)
            if val:
                has_any = True
                ival = int(val)
                badge_text = t(f"counters.{key}_badge", count=ival)
                raw_tip = t(f"counters.{key}_tooltip", count=ival)
                tip_text = f"[{opp_tag}] {raw_tip}" if opp_tag else raw_tip
                if visible_pack_count < self.MAX_VISIBLE_PACK_BADGES:
                    visible_pack_count += 1
                    style = self.PACK_BADGE_STYLES.get(key, default_pack_style)
                    self._apply_badge(lkey, badge_text, style, tip_text)
                else:
                    self._hide_badge(lkey)
                    overflow_lines.append(f"{badge_text} — {tip_text}")
            else:
                self._hide_badge(lkey)

        if overflow_lines:
            self._apply_badge(
                "_overflow",
                f"+{len(overflow_lines)}",
                self._CAT_STYLES["overflow"],
                "\n".join(overflow_lines),
            )
        else:
            self._hide_badge("_overflow")

        if self._layout_dirty:
            self.layout.invalidate()
            self.updateGeometry()

        if has_any:
            if self.isHidden():
                self.show()
        elif not self.isHidden():
            self.hide()

    def _get_label(self, key: str) -> QLabel:
        if key not in self.labels:
            lbl = QLabel()
            lbl.setAlignment(Qt.AlignCenter)
            if key == "_overflow":
                self.layout.addWidget(lbl)
            elif key.startswith("pack_"):
                # Keep pack badges before the overflow pill
                ov = self.labels.get("_overflow")
                if ov is not None:
                    self.layout.insertWidget(max(0, self.layout.count() - 1), lbl)
                else:
                    self.layout.addWidget(lbl)
            else:
                # Keep special high-priority badges before pack badges & overflow pill
                insert_idx = 0
                for i in range(self.layout.count()):
                    it = self.layout.itemAt(i)
                    w = it.widget() if it is not None else None
                    w_key = getattr(w, "_badge_key", "") if w is not None else ""
                    if w_key.startswith("pack_") or w_key == "_overflow":
                        break
                    insert_idx = i + 1
                self.layout.insertWidget(insert_idx, lbl)
            lbl._badge_key = key
            self.labels[key] = lbl
        return self.labels[key]


OVERLAY_THEMES = {
    "midnight": {"bg": "rgba(10, 15, 26, 0.78)", "border": "rgba(56, 189, 248, 0.24)"},
    "parchment": {"bg": "rgba(38, 27, 18, 0.84)", "border": "rgba(245, 158, 11, 0.45)"},
    "emerald": {"bg": "rgba(6, 28, 24, 0.82)", "border": "rgba(16, 185, 129, 0.42)"},
    "crimson": {"bg": "rgba(31, 12, 18, 0.82)", "border": "rgba(244, 63, 94, 0.40)"},
    "minimal": {"bg": "rgba(8, 10, 15, 0.68)", "border": "rgba(148, 163, 184, 0.16)"},
}


def apply_overlay_container_theme(widget, theme_name: str = "midnight") -> None:
    """Applies a themed QFrame#MainContainer stylesheet if container exists."""
    container = getattr(widget, "container", None)
    if container is None:
        return
    pal = OVERLAY_THEMES.get(theme_name, OVERLAY_THEMES["midnight"])
    container.setStyleSheet(f"""
        QFrame#MainContainer {{
            background-color: {pal["bg"]};
            border: 1px solid {pal["border"]};
            border-radius: 8px;
        }}
    """)


class PlayerDeckOverlay(ResizableOverlay):
    """
    Sağ panel: Oyuncunun Destesi (HDT + Firestone + HSGuru Sentezi).
    Kompakt satırlar, profesyonel minimalist sade butonlar, zengin bilgi notları (Tooltips).
    """
    def __init__(self, game_state):
        super().__init__()
        self.game_state = game_state
        self.panel_key = "player_overlay"
        self.all_decks = []
        self.card_items: List[MinimalCardItem] = []
        self.synergy_detector = CardSynergyDetector(self.game_state.card_db)
        self.impact_detector = CardImpactDetector(self.game_state.card_db)
        
        # Responsive başlangıç konumu (Ekran boyutuna ve DPI ölçeğine duyarlı)
        s_rect = get_screen_bounds()
        scale_w = s_rect.width() / 1920.0
        w = int(max(215, min(270, 240 * scale_w)))
        h = int(min(s_rect.height() - 55, s_rect.height() * 0.88))
        y = s_rect.y() + int(s_rect.height() * 0.05)
        x = s_rect.x() + s_rect.width() - w - int(12 * scale_w)
        def_rect = QRect(x, y, w, h)
        if not self.restore_panel_geometry(def_rect):
            self.setGeometry(def_rect)
        
        # Yüzen Logo Rozeti (Minimize olunca devrede)
        self.floating_logo = TopstoneFloatingLogoWidget(self)
        
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(6, 6, 6, 6)
        
        self.container = QFrame(self)
        self.container.setObjectName("MainContainer")
        self.apply_theme(get_config().get("overlay", {}).get("theme", "midnight"))
        c_layout = QVBoxLayout(self.container)
        c_layout.setContentsMargins(7, 5, 7, 7)
        c_layout.setSpacing(3)
        
        # 1. Başlık Çubuğu (TOPSTONE Markası, Yapay Zeka Logosu, Canlı Sağlık Noktası, Sade Minimal Butonlar)
        self.header_frame = QFrame()
        self.header_frame.setStyleSheet("background: transparent; border: none;")
        h_layout = QHBoxLayout(self.header_frame)
        h_layout.setContentsMargins(0, 0, 0, 0)
        h_layout.setSpacing(3)
        
        # Topstone AI Logo İkonu (Header içinde 18x18px)
        logo_path = get_asset_path("topstone_logo.png")
        if os.path.exists(logo_path):
            self.logo_icon_lbl = QLabel()
            pix = QPixmap(logo_path).scaled(18, 18, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self.logo_icon_lbl.setPixmap(pix)
            self.logo_icon_lbl.setStyleSheet("background: transparent; border: none;")
            self.logo_icon_lbl.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            self.logo_icon_lbl.setToolTip("Topstone Hearthstone Tracker")
            h_layout.addWidget(self.logo_icon_lbl)
        
        # Topstone Marka Rozeti & Canlı Durum Noktası
        self.logo_lbl = QLabel("◆")
        self.logo_lbl.setStyleSheet("color: #38bdf8; font-size: 11px; font-weight: 900; border: none; background: transparent;")
        self.logo_lbl.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.logo_lbl.setToolTip(t("app.tracker_tooltip"))
        if os.path.exists(logo_path):
            self.logo_lbl.hide()
        h_layout.addWidget(self.logo_lbl)
        
        self.health_dot = QLabel("●")
        self.health_dot.setStyleSheet("color: #10b981; font-size: 8px; font-weight: 900; background: transparent; border: none;")
        self.health_dot.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.health_dot.setToolTip(t("app.watchdog_healthy"))
        h_layout.addWidget(self.health_dot)
        
        self.deck_name_lbl = QLabel(t("app.detecting_deck"))
        self.deck_name_lbl.setStyleSheet("color: #f8fafc; font-size: 11px; font-weight: 700; border: none; background: transparent;")
        self.deck_name_lbl.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        h_layout.addWidget(self.deck_name_lbl, 1)
        
        # Sade ve Profesyonel Monokrom HUD Butonları (Renksiz / Minimalist)
        btn_style = """
            QPushButton {
                background: rgba(30, 41, 59, 0.65);
                color: #cbd5e1;
                border: 1px solid rgba(255, 255, 255, 0.12);
                border-radius: 3px;
                font-size: 11px;
                font-weight: 700;
                padding: 0px;
            }
            QPushButton:hover {
                background: rgba(56, 189, 248, 0.20);
                color: #38bdf8;
                border-color: #38bdf8;
            }
        """
        
        # Sade Kopyala Butonu (❐)
        self.copy_btn = QPushButton("❐")
        self.copy_btn.setFixedSize(22, 20)
        self.copy_btn.setToolTip(t("player.copy_deck_tooltip"))
        self.copy_btn.setStyleSheet(btn_style)
        self.copy_btn.clicked.connect(self._copy_deck_code)
        h_layout.addWidget(self.copy_btn)

        # Canlı Güncelleme Rozeti (Yeni sürüm bulunduğunda otomatik yeşil parlar)
        self.update_btn = QPushButton("⬆")
        self.update_btn.setFixedSize(22, 20)
        self.update_btn.setCursor(Qt.PointingHandCursor)
        self.update_btn.setStyleSheet("""
            QPushButton {
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #10b981, stop:1 #059669);
                color: #ffffff;
                border: 1.5px solid #6ee7b7;
                border-radius: 3px;
                font-size: 11px;
                font-weight: 900;
                padding: 0px;
            }
            QPushButton:hover {
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #34d399, stop:1 #10b981);
            }
        """)
        self.update_btn.clicked.connect(self._open_settings)
        self.update_btn.hide()
        h_layout.addWidget(self.update_btn)

        # Sade Ayarlar Butonu (⚙)
        self.settings_btn = QPushButton("⚙")
        self.settings_btn.setFixedSize(22, 20)
        self.settings_btn.setToolTip(t("player.settings_tooltip"))
        self.settings_btn.setStyleSheet(btn_style)
        self.settings_btn.clicked.connect(self._open_settings)
        h_layout.addWidget(self.settings_btn)
        
        # Sade Küçültme Butonu (—) -> Sadece logoya küçülür
        self.min_btn = QPushButton("—")
        self.min_btn.setFixedSize(22, 20)
        self.min_btn.setToolTip(t("player.minimize_tooltip"))
        self.min_btn.setStyleSheet(btn_style)
        self.min_btn.clicked.connect(self.toggle_minimize)
        h_layout.addWidget(self.min_btn)
        
        c_layout.addWidget(self.header_frame)
        
        self.header_frame.mousePressEvent = lambda e: self.start_window_drag(e.globalPosition().toPoint()) if e.button() == Qt.LeftButton else None
        self.header_frame.mouseMoveEvent = lambda e: self.update_window_drag(e.globalPosition().toPoint())
        self.header_frame.mouseReleaseEvent = lambda e: self.end_window_drag()
        self.header_frame.mouseDoubleClickEvent = lambda e: self.toggle_minimize() if e.button() == Qt.LeftButton else None
        
        # Gövde Paneli (Minimize olunca gizlenen içerik)
        self.body_widget = QWidget()
        self.body_widget.setStyleSheet("background: transparent;")
        b_layout = QVBoxLayout(self.body_widget)
        b_layout.setContentsMargins(0, 0, 0, 0)
        b_layout.setSpacing(3)
        
        # 2. Winrate İstatistikleri Satırı
        self.stats_frame = QFrame()
        self.stats_frame.setStyleSheet("""
            QFrame {
                background: rgba(15, 23, 42, 0.55);
                border: 1px solid rgba(255, 255, 255, 0.06);
                border-radius: 4px;
                padding: 1px 4px;
            }
        """)
        s_layout = QVBoxLayout(self.stats_frame)
        s_layout.setContentsMargins(4, 2, 4, 2)
        s_layout.setSpacing(1)
        
        self.wr_deck_lbl = QLabel("Deck's winrate: 56.3%   9 / 7")
        self.wr_deck_lbl.setStyleSheet("color: #34d399; font-size: 8.5px; font-weight: 700; border: none; background: transparent;")
        s_layout.addWidget(self.wr_deck_lbl)
        
        self.wr_vs_lbl = QLabel("vs Opponent: 100.0%   1 / 0")
        self.wr_vs_lbl.setStyleSheet("color: #38bdf8; font-size: 8.5px; font-weight: 700; border: none; background: transparent;")
        s_layout.addWidget(self.wr_vs_lbl)
        b_layout.addWidget(self.stats_frame)
        
        # 3. Deste Seçici Dropdown & Kontroller
        self.deck_row = QWidget()
        self.deck_row.setStyleSheet("background: transparent;")
        dr_layout = QHBoxLayout(self.deck_row)
        dr_layout.setContentsMargins(0, 0, 0, 0)
        dr_layout.setSpacing(4)

        self.deck_selector = QComboBox()
        self.deck_selector.setStyleSheet("""
            QComboBox {
                background-color: rgba(15, 23, 42, 0.85);
                color: #f8fafc;
                border: 1px solid rgba(56, 189, 248, 0.35);
                border-radius: 3px;
                padding: 2px 5px;
                font-size: 9.5px;
                font-weight: 700;
            }
            QComboBox:hover {
                background-color: rgba(30, 41, 59, 0.95);
                border: 1px solid rgba(56, 189, 248, 0.65);
            }
            QComboBox::drop-down {
                subcontrol-origin: padding;
                subcontrol-position: top right;
                width: 18px;
                border-left: 1px solid rgba(255, 255, 255, 0.15);
            }
            QComboBox::down-arrow {
                width: 0px;
                height: 0px;
                border-left: 3px solid transparent;
                border-right: 3px solid transparent;
                border-top: 4px solid #38bdf8;
            }
            QComboBox QAbstractItemView {
                background-color: #0f172a;
                color: #f8fafc;
                selection-background-color: #1e293b;
                selection-color: #38bdf8;
                border: 1px solid rgba(56, 189, 248, 0.4);
                border-radius: 4px;
                outline: none;
                padding: 3px;
            }
        """)
        self.deck_selector.currentIndexChanged.connect(self._on_deck_dropdown_changed)
        dr_layout.addWidget(self.deck_selector, 1)

        self.refresh_btn = QPushButton("↻")
        self.refresh_btn.setFixedSize(22, 22)
        self.refresh_btn.setToolTip(t("player.refresh_tooltip"))
        self.refresh_btn.setStyleSheet("""
            QPushButton {
                background: rgba(15, 23, 42, 0.85);
                color: #94a3b8;
                border: 1px solid rgba(56, 189, 248, 0.35);
                border-radius: 3px;
                font-size: 11px;
                font-weight: bold;
            }
            QPushButton:hover {
                background: rgba(30, 41, 59, 0.95);
                color: #38bdf8;
                border-color: #38bdf8;
            }
        """)
        self.refresh_btn.clicked.connect(self._refresh_decks)
        dr_layout.addWidget(self.refresh_btn)

        self.del_btn = QPushButton("🗑")
        self.del_btn.setFixedSize(22, 22)
        self.del_btn.setToolTip(t("player.delete_deck_tooltip"))
        self.del_btn.setStyleSheet("""
            QPushButton {
                background: rgba(15, 23, 42, 0.85);
                color: #ef4444;
                border: 1px solid rgba(239, 68, 68, 0.40);
                border-radius: 3px;
                font-size: 10px;
            }
            QPushButton:hover {
                background: rgba(239, 68, 68, 0.20);
                color: #f87171;
                border-color: #ef4444;
            }
        """)
        self.del_btn.clicked.connect(self._delete_current_deck)
        dr_layout.addWidget(self.del_btn)

        b_layout.addWidget(self.deck_row)

        # Özel Mekanik Sayaçları (Rafaam, C'Thun, Excavate, Starship, Overdrawn)
        self.counters_bar = CounterBadgeWidget()
        b_layout.addWidget(self.counters_bar)

        self._load_saved_decks()
        
        # 4. Scroll Alanı (Firestone In Deck / In Hand / Other Kategorileri)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("""
            QScrollArea { border: none; background: transparent; }
            QScrollBar:vertical {
                border: none;
                background: rgba(0, 0, 0, 0.1);
                width: 4px;
                margin: 0px;
            }
            QScrollBar::handle:vertical {
                background: rgba(255, 255, 255, 0.2);
                border-radius: 2px;
                min-height: 20px;
            }
        """)
        
        self.sections_box = QWidget()
        self.sections_box.setStyleSheet("background: transparent;")
        self.sections_layout = QVBoxLayout(self.sections_box)
        self.sections_layout.setContentsMargins(0, 2, 0, 0)
        self.sections_layout.setSpacing(3)
        
        self.sec_in_deck = CollapsibleSection(t("player.in_deck_section", count=30), default_expanded=True)
        self.sec_in_hand = CollapsibleSection(t("player.in_hand_section", count=0), default_expanded=True)
        self.sec_other = CollapsibleSection(t("player.other_section", count=0), default_expanded=True)
        
        self.sections_layout.addWidget(self.sec_in_deck)
        self.sections_layout.addWidget(self.sec_in_hand)
        self.sections_layout.addWidget(self.sec_other)
        self.sections_layout.addStretch()
        
        self.scroll.setWidget(self.sections_box)
        b_layout.addWidget(self.scroll)
        
        # 5. Alt Bar: El & Deste Pill'leri + Yuvarlak Parşömen [!] Görev Butonu + Size Grip
        self.bottom_bar = QFrame()
        self.bottom_bar.setStyleSheet("background: transparent; border: none;")
        bb_layout = QHBoxLayout(self.bottom_bar)
        bb_layout.setContentsMargins(2, 4, 2, 2)
        bb_layout.setSpacing(4)
        
        self.hand_pill = QLabel(t("player.hand_pill", count=0))
        self.hand_pill.setStyleSheet("background: rgba(15, 23, 42, 0.85); color: #93c5fd; font-size: 8.5px; font-weight: 800; border: 1px solid rgba(56, 189, 248, 0.3); border-radius: 3px; padding: 2px 5px;")
        self.hand_pill.setToolTip(t("player.hand_size_tooltip"))
        bb_layout.addWidget(self.hand_pill)
        
        self.deck_pill = QLabel(t("player.deck_pill", count=30))
        self.deck_pill.setStyleSheet("background: rgba(15, 23, 42, 0.85); color: #34d399; font-size: 8.5px; font-weight: 800; border: 1px solid rgba(16, 185, 129, 0.3); border-radius: 3px; padding: 2px 5px;")
        self.deck_pill.setToolTip(t("player.deck_size_tooltip"))
        bb_layout.addWidget(self.deck_pill)
        
        bb_layout.addStretch()

        self.grip = QSizeGrip(self)
        self.grip.setFixedSize(16, 16)
        self.grip.setStyleSheet("background: transparent;")
        bb_layout.addWidget(self.grip)
        
        b_layout.addWidget(self.bottom_bar)
        c_layout.addWidget(self.body_widget)
        
        main_layout.addWidget(self.container)
        self.is_minimized = False
        self.saved_height = 860
        self.last_cards_hash = None
        self.current_deckstring = ""
        self.update_ui()

    def minimize_to_logo(self):
        """Paneli tamamen gizler ve yerine yalnızca Topstone yüzen logo rozetini gösterir."""
        self.is_minimized = True
        self.hide()
        if hasattr(self, "floating_logo"):
            s_rect = get_screen_bounds()
            pos_x = max(s_rect.x() + 10, min(self.x() + self.width() - 52, s_rect.x() + s_rect.width() - 56))
            pos_y = max(s_rect.y() + 10, self.y())
            self.floating_logo.move(pos_x, pos_y)
            self.floating_logo.show()

    def restore_from_mini(self):
        """Yüzen logoyu gizler ve Topstone deste panelini tam boyutunda geri getirir."""
        self.is_minimized = False
        if hasattr(self, "floating_logo"):
            self.floating_logo.hide()
            s_rect = get_screen_bounds()
            pos_x = max(s_rect.x() + 10, min(self.floating_logo.x() + 52 - self.width(), s_rect.x() + s_rect.width() - self.width() - 10))
            pos_y = max(s_rect.y() + 10, min(self.floating_logo.y(), s_rect.y() + s_rect.height() - self.height() - 40))
            self.move(pos_x, pos_y)
        self.show()
        self.update_ui()

    def toggle_minimize(self):
        if self.is_minimized:
            self.restore_from_mini()
        else:
            self.minimize_to_logo()

    def _format_deck_for_clipboard(self, deck_name: str, deckstring: str) -> str:
        h_class = "Neutral"
        fmt = "Standard"
        cards_list = []
        card_db = getattr(self.game_state, "card_db", None)
        
        # 1. all_decks listesinden deste verilerini çek
        for d in getattr(self, "all_decks", []):
            if d.get("name") == deck_name or d.get("deckstring") == deckstring:
                h_class = d.get("hero_class", h_class)
                fmt = "Standard" if d.get("is_standard", True) else "Wild"
                cards_list = d.get("cards", [])
                break
                
        # 2. Eğer all_decks'te bulunamazsa game_state'ten çek
        if not cards_list and hasattr(self, "game_state"):
            state = self.game_state.to_dict()
            p = state.get("player", {})
            h_class = p.get("hero", {}).get("class", h_class).capitalize()
            fmt = getattr(self.game_state, "game_format", fmt).capitalize()
            cards_list = p.get("cards", [])
            
        # 3. Kartları maliyet ve isme göre sırala
        card_lines = []
        if not cards_list and deckstring:
            try:
                from src.cards.deckstrings import parse_deckstring
                p_deck = parse_deckstring(deckstring)
                if p_deck and p_deck.get("cards"):
                    cards_list = p_deck.get("cards")
            except Exception:
                pass

        if cards_list:
            formatted_cards = []
            if isinstance(cards_list, dict):
                raw_items = list(cards_list.items())
            else:
                raw_items = []
                for item in cards_list:
                    if isinstance(item, dict):
                        raw_items.append((item.get("card_id") or item.get("id") or item.get("dbf_id"), item.get("count", 1)))
                    elif isinstance(item, (tuple, list)) and len(item) >= 2:
                        raw_items.append((item[0], item[1]))
                    else:
                        raw_items.append((item, 1))

            for c_ref, cnt in raw_items:
                cinfo = None
                cid = ""
                if isinstance(c_ref, int):
                    cinfo = card_db.get_by_dbfid(c_ref) if card_db else None
                    cid = cinfo.get("id", str(c_ref)) if cinfo else str(c_ref)
                elif isinstance(c_ref, str):
                    cid = c_ref
                    cinfo = card_db.get_by_id(cid) if card_db else None
                elif isinstance(c_ref, dict):
                    cid = c_ref.get("card_id") or c_ref.get("id") or ""
                    cnt = c_ref.get("count", cnt)
                    cinfo = card_db.get_by_id(cid) if card_db else None

                name = cinfo.get("name") if cinfo else (cid or "Unknown Card")
                cost = cinfo.get("cost", 0) if cinfo else 0
                if name:
                    formatted_cards.append((cost, name, cnt))

            formatted_cards.sort(key=lambda x: (x[0], x[1]))
            for cost, name, cnt in formatted_cards:
                card_lines.append(f"# {cnt}x ({cost}) {name}")
                
        lines = [
            f"### {deck_name}",
            f"# Class: {h_class}",
            f"# Format: {fmt}",
            "# Year of the Pegasus",
            "#"
        ]
        if card_lines:
            lines.extend(card_lines)
            lines.append("#")
            
        lines.append(deckstring)
        lines.append("#")
        lines.append("# To use this deck, copy it to your clipboard and create a new deck in Hearthstone")
        return "\n".join(lines)

    def _copy_deck_code(self):
        deck_name = self.deck_selector.currentText().strip()
        state = self.game_state.to_dict() if hasattr(self, "game_state") else {}
        p = state.get("player", {})
        if not deck_name or deck_name in ("Seçili Deste", "Bilinmeyen Deste", t("app.selected_deck"), t("app.unknown_deck")):
            deck_name = p.get("deck_name", "Topstone Deck")
            
        dstring = self.current_deckstring
        if not dstring:
            curr_idx = self.deck_selector.currentIndex()
            if 0 <= curr_idx < len(getattr(self, "all_decks", [])):
                dstring = self.all_decks[curr_idx].get("deckstring", "")
            if not dstring:
                dstring = p.get("deckstring", "")
                
        if dstring:
            formatted_deck = self._format_deck_for_clipboard(deck_name, dstring)
            QApplication.clipboard().setText(formatted_deck)
            self.copy_btn.setText("✓")
            QToolTip.showText(
                QCursor.pos(), 
                t("player.copied_toast", name=deck_name)
            )
            QTimer.singleShot(1800, lambda: self.copy_btn.setText("❐"))
        else:
            QToolTip.showText(QCursor.pos(), t("player.copy_missing"))

    def set_overlays(self, opponent=None, quests=None, timer=None, mulligan=None, ai=None):
        self.opponent_overlay = opponent
        self.quests_overlay = quests
        self.end_turn_timer = timer
        self.mulligan_overlay = mulligan
        self.ai_overlay = ai
        if quests:
            self.set_quests_overlay(quests)

    def _toggle_ai_overlay(self):
        if getattr(self, "ai_overlay", None):
            if self.ai_overlay.isVisible():
                self.ai_overlay.hide()
            else:
                self.ai_overlay.is_pinned = True
                s_rect = get_screen_bounds()
                qw = self.ai_overlay.width()
                qh = self.ai_overlay.height()
                x = max(s_rect.x() + 10, self.x() - qw - 10)
                y = max(s_rect.y() + 10, min(self.y() + 40, s_rect.y() + s_rect.height() - qh - 40))
                self.ai_overlay.move(x, y)
                self.ai_overlay.show()
                self.ai_overlay.trigger_analysis()

    def apply_opacity_preview(self, op: float):
        op = max(0.2, min(1.0, op))
        self.setWindowOpacity(op)
        if hasattr(self, "floating_logo") and self.floating_logo:
            self.floating_logo.setWindowOpacity(op)
        if getattr(self, "opponent_overlay", None) and hasattr(self.opponent_overlay, "setWindowOpacity"):
            self.opponent_overlay.setWindowOpacity(op)

    def apply_theme(self, theme_name: str = "midnight"):
        apply_overlay_container_theme(self, theme_name)

    def apply_config(self, cfg: Dict[str, Any] = None):
        if cfg is None:
            cfg = get_config().get("overlay", {})
        self.apply_theme(cfg.get("theme", "midnight"))
        op = max(0.2, min(1.0, cfg.get("opacity", 0.85)))
        self.setWindowOpacity(op)
        if hasattr(self, "floating_logo") and self.floating_logo:
            self.floating_logo.setWindowOpacity(op)
        if hasattr(self, "sec_in_hand"):
            self.sec_in_hand.setVisible(cfg.get("show_in_hand", True))
            
        if getattr(self, "opponent_overlay", None) and hasattr(self.opponent_overlay, "apply_config"):
            self.opponent_overlay.apply_config(cfg)
        if getattr(self, "end_turn_timer", None) and hasattr(self.end_turn_timer, "apply_config"):
            self.end_turn_timer.apply_config(cfg)
            
        if hasattr(self.game_state, "enable_archetype_prediction"):
            self.game_state.enable_archetype_prediction = cfg.get("enable_archetype_prediction", False)
            
        self.update_ui()

    def set_quests_overlay(self, quests_overlay):
        pass

    def _open_settings(self):
        if getattr(self, "_settings_open", False):
            return
        self._settings_open = True
        try:
            dlg = SettingsDialog(self)
            # Ayarlar, deste panelinin hemen soluna açılır (sığmazsa sağına).
            # Panel gizliyse (yüzen logo modu) veya iki yana da sığmıyorsa
            # Hearthstone'un bulunduğu ekranın ortasına alınır.
            try:
                dlg.adjustSize()
                scr = get_screen_bounds()
                w, h = dlg.width(), dlg.height()
                gap = 8
                pos = None
                if self.isVisible() and not self.isMinimized():
                    pg = self.frameGeometry()
                    y = max(scr.top(), min(pg.top(), scr.bottom() + 1 - h))
                    left_x = pg.left() - gap - w
                    right_x = pg.right() + 1 + gap
                    if h <= scr.height() and left_x >= scr.left():
                        pos = (left_x, y)
                    elif h <= scr.height() and right_x + w <= scr.right() + 1:
                        pos = (right_x, y)
                if pos is None:
                    pos = (scr.center().x() - w // 2, scr.center().y() - h // 2)
                dlg.move(*pos)
            except Exception as e:
                log_exception("settings_dialog_position", e)
            dlg.show()
            dlg.raise_()
            dlg.activateWindow()
            dlg.exec()
        finally:
            self._settings_open = False

    def set_update_available(self, version: str):
        if version and hasattr(self, "update_btn"):
            self.update_btn.setToolTip(f"{t('settings.update_ready', version=version)} — {t('player.settings_tooltip')}")
            self.update_btn.show()

    def _load_saved_decks(self):
        try:
            from main import get_all_decks
            cfg = get_config()
            logs_dir = cfg.get("logs_path") or detect_hearthstone_logs_path(cfg.get("game_path"))
            self.all_decks = get_all_decks(logs_dir)
            if not self.all_decks:
                from main import reset_deleted_decks
                reset_deleted_decks()
                self.all_decks = get_all_decks(logs_dir)
            self.deck_selector.blockSignals(True)
            self.deck_selector.clear()
            for d in self.all_decks:
                self.deck_selector.addItem(d["name"])
            self.deck_selector.blockSignals(False)
        except Exception:
            pass

    def _on_deck_dropdown_changed(self, idx: int):
        if 0 <= idx < len(self.all_decks):
            selected = self.all_decks[idx]
            self.current_deckstring = selected.get("deckstring", "")
            self.game_state.set_deck(selected["name"], selected["cards"], self.current_deckstring, deck_id=selected.get("id", ""))

    def _delete_current_deck(self):
        curr_idx = self.deck_selector.currentIndex()
        if 0 <= curr_idx < len(self.all_decks):
            deck = self.all_decks[curr_idx]
            from PySide6.QtWidgets import QMessageBox
            reply = QMessageBox.question(
                self,
                t("player.delete_deck_title"),
                t("player.delete_deck_confirm", name=deck["name"]),
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No
            )
            if reply == QMessageBox.Yes:
                from main import mark_deck_as_deleted
                mark_deck_as_deleted(deck.get("id"), deck.get("name"))
                QToolTip.showText(QCursor.pos(), t("player.deck_hidden_toast", name=deck["name"]))
                self._load_saved_decks()
                if self.all_decks:
                    self.game_state.set_deck(self.all_decks[0]["name"], self.all_decks[0]["cards"], self.all_decks[0].get("deckstring", ""), deck_id=self.all_decks[0].get("id", ""))

    def _refresh_decks(self):
        self._load_saved_decks()
        if not self.all_decks:
            from main import reset_deleted_decks
            reset_deleted_decks()
            self._load_saved_decks()
            QToolTip.showText(QCursor.pos(), t("player.decks_reset_refreshed"))
        else:
            QToolTip.showText(QCursor.pos(), t("player.decks_refreshed"))

    def retranslate_ui(self):
        """Updates static labels & tooltips when Battle.net language changes."""
        self.logo_lbl.setToolTip(t("app.tracker_tooltip"))
        self.health_dot.setToolTip(t("app.watchdog_healthy"))
        self.copy_btn.setToolTip(t("player.copy_deck_tooltip"))
        self.settings_btn.setToolTip(t("player.settings_tooltip"))
        self.min_btn.setToolTip(t("player.minimize_tooltip"))
        self.refresh_btn.setToolTip(t("player.refresh_tooltip"))
        self.del_btn.setToolTip(t("player.delete_deck_tooltip"))
        self.hand_pill.setToolTip(t("player.hand_size_tooltip"))
        self.deck_pill.setToolTip(t("player.deck_size_tooltip"))
        if hasattr(self, "floating_logo") and self.floating_logo:
            self.floating_logo.setToolTip(t("app.floating_logo_tooltip"))
        self.last_cards_hash = None
        self.update_ui()
        if getattr(self, "opponent_overlay", None) and hasattr(self.opponent_overlay, "retranslate_ui"):
            self.opponent_overlay.retranslate_ui()
        if getattr(self, "ai_overlay", None):
            self.ai_overlay.badge_lbl.setText(t("ai.ready_status"))

    def apply_locale_change(self, new_locale: str):
        """Reloads card database for the selected Battle.net locale in background and updates UI."""
        self.retranslate_ui()
        cdb = getattr(self.game_state, "card_db", None)
        if not cdb or not hasattr(cdb, "switch_locale"):
            return

        def _bg_switch():
            try:
                cdb.switch_locale(new_locale)
                if hasattr(self.game_state, "notify"):
                    self.game_state.notify()
                run_on_ui_thread(self.retranslate_ui)
            except Exception as ex:
                print(f"[CardDB] Locale switch error ({new_locale}): {ex}")

        import threading
        threading.Thread(target=_bg_switch, daemon=True).start()

    def on_card_hovered(self, source_cid: str):
        self._hand_hover_cid = ""
        cfg = get_config().get("overlay", {})
        if not source_cid or not self.card_items:
            return
            
        candidate_cids = [item.card_id for item in self.card_items if item.card_id]
        if cfg.get("show_synergies", True):
            synergy_cids = self.synergy_detector.find_synergies(source_cid, candidate_cids)
            has_synergy = bool(synergy_cids)
            for item in self.card_items:
                if item.card_id in synergy_cids:
                    item.set_synergy(True)
                    item.set_dimmed(False)
                else:
                    item.set_synergy(False)
                    item.set_dimmed(has_synergy)

        # Firestone Stili Kart Etki (Reborn, Resurrect, Mezarlık ve Büyü Havuzu + Desteden Çekme/Discover Havuzu)
        state_dict = self.game_state.to_dict()
        impact_data = self.impact_detector.detect_impact(source_cid, state_dict)
        if not impact_data:
            in_deck_cards = state_dict.get("player", {}).get("in_deck", [])
            impact_data = self.synergy_detector.build_discover_deck_impact(source_cid, in_deck_cards)
        if impact_data:
            preview = get_shared_preview_popup()
            get_shared_impact_popup().show_impact(impact_data, QCursor.pos(), preview.x(), preview.width(), preview.y())
        else:
            get_shared_impact_popup().hide_impact()

    def on_card_unhovered(self):
        self._hand_hover_cid = ""
        for item in self.card_items:
            item.set_synergy(False)
            item.set_dimmed(False)
        get_shared_impact_popup().hide_impact()

    def highlight_discover_hover(self, source_cid: str, anchor_rect: Optional[QRect] = None):
        """Highlights matching deck targets & opens deck-target pool popup when hovering an on-screen Discover card."""
        if not source_cid:
            self.clear_discover_hover()
            return
        self._discover_hover_cid = source_cid
        cfg = get_config().get("overlay", {})
        deck_items = [it for it in self.card_items if getattr(it, "_section_kind", "") == "in_deck" and it.card_id and not it.is_drawn]
        candidate_cids = [it.card_id for it in deck_items]
        # Only glow IN DECK when the choice really pulls from the deck. A generic Discover
        # ("Discover a spell / an Arcane spell / a Demon") picks from the whole card pool, so glowing
        # deck cards made it look like it draws them; the popup still lists them as related cards.
        is_tutor = self.synergy_detector.is_explicit_deck_tutor(source_cid)
        synergy_cids = (
            self.synergy_detector.find_synergies(source_cid, candidate_cids, include_self_copy=False)
            if (is_tutor and cfg.get("show_synergies", True)) else set()
        )
        has_synergy = bool(synergy_cids)
        for item in self.card_items:
            if getattr(item, "_section_kind", "") == "in_deck" and not item.is_drawn and item.card_id in synergy_cids:
                item.set_synergy(True)
                item.set_dimmed(False)
            else:
                item.set_synergy(False)
                item.set_dimmed(has_synergy and getattr(item, "_section_kind", "") == "in_deck")

        state_dict = self.game_state.to_dict()
        in_deck_cards = state_dict.get("player", {}).get("in_deck", [])
        impact_payload = self.synergy_detector.build_discover_deck_impact(source_cid, in_deck_cards)
        if not impact_payload:
            impact_payload = self.impact_detector.detect_impact(source_cid, state_dict, is_friendly=True)
        if impact_payload:
            if anchor_rect is not None:
                get_shared_impact_popup().show_impact(
                    impact_payload,
                    anchor_rect.center(),
                    anchor_rect.left(),
                    anchor_rect.width(),
                    anchor_rect.top(),
                )
            else:
                get_shared_impact_popup().show_impact(impact_payload, QCursor.pos(), -2, 0, QCursor.pos().y())
        else:
            get_shared_impact_popup().hide_impact()

    def clear_discover_hover(self):
        if not getattr(self, "_discover_hover_cid", ""):
            return
        self._discover_hover_cid = ""
        for item in self.card_items:
            item.set_synergy(False)
            item.set_dimmed(False)
        get_shared_impact_popup().hide_impact()

    def highlight_hand_hover(self, source_cid: str):
        """
        Hovering a card in Hearthstone's bottom hand:
        - Explicit deck tutors (draw/discover from your deck): glow matching cards directly in IN DECK (no side popup).
        - Non-deck pools (Deathrattle graveyard, Resurrect, Cast Spells, etc. like Undeath Sentence): show ImpactPopup with exact %.
        """
        if not source_cid:
            self.clear_hand_hover()
            return
        if getattr(self, "_hand_hover_cid", "") == source_cid:
            return
        cfg = get_config().get("overlay", {})
        if not cfg.get("show_synergies", True):
            self.clear_hand_hover()
            return

        deck_items = [
            it for it in self.card_items
            if getattr(it, "_section_kind", "") == "in_deck" and it.card_id and not it.is_drawn
        ]
        candidate_cids = [it.card_id for it in deck_items]
        is_tutor = self.synergy_detector.is_explicit_deck_tutor(source_cid)
        synergy_cids = (
            self.synergy_detector.find_synergies(source_cid, candidate_cids, include_self_copy=False)
            if is_tutor else set()
        )

        # For non-deck pools (e.g. Undeath Sentence Deathrattle pool, Resurrect, Cast Spells), compute graveyard/pool probabilities
        pool_impact = None
        if not is_tutor:
            state_dict = self.game_state.to_dict()
            cand_impact = self.impact_detector.detect_impact(source_cid, state_dict, is_friendly=True)
            if cand_impact and cand_impact.get("type") not in ("DECK_DRAW", "DECK_SYNERGY"):
                pool_impact = cand_impact

        if not (is_tutor and synergy_cids) and not pool_impact:
            self.clear_hand_hover()
            return

        self._hand_hover_cid = source_cid
        has_synergy = bool(is_tutor and synergy_cids)
        for item in self.card_items:
            if has_synergy and getattr(item, "_section_kind", "") == "in_deck" and not item.is_drawn and item.card_id in synergy_cids:
                item.set_synergy(True)
                item.set_dimmed(False)
            else:
                item.set_synergy(False)
                item.set_dimmed(has_synergy and getattr(item, "_section_kind", "") == "in_deck")

        if pool_impact and self.isVisible():
            self._hand_hover_showed_impact = True
            ov_geo = self.geometry()
            anchor_pt = QPoint(ov_geo.left(), ov_geo.top() + 80)
            get_shared_impact_popup().show_impact(
                pool_impact,
                anchor_pt,
                ov_geo.left(),
                ov_geo.width(),
                ov_geo.top() + 70,
            )
        elif getattr(self, "_hand_hover_showed_impact", False):
            self._hand_hover_showed_impact = False
            get_shared_impact_popup().hide_impact()

    def clear_hand_hover(self):
        if not getattr(self, "_hand_hover_cid", ""):
            return
        self._hand_hover_cid = ""
        for item in self.card_items:
            item.set_synergy(False)
            item.set_dimmed(False)
        if getattr(self, "_hand_hover_showed_impact", False):
            self._hand_hover_showed_impact = False
            get_shared_impact_popup().hide_impact()

    def update_ui(self):
        state = self.game_state.to_dict()
        p = state.get("player", {})
        cfg = get_config().get("overlay", {})
        
        # 1. Deste Adı ve Dropdown
        raw_deck_name = p.get("deck_name", "Detecting Deck...")
        is_brawl = p.get("is_brawl", False) or p.get("game_mode") == "TAVERN_BRAWL" or "Tavern Brawl" in raw_deck_name
        is_bg = p.get("game_mode") == "BATTLEGROUNDS" or "Battlegrounds" in raw_deck_name

        brawl_sup = self.game_state.get_brawl_support(cfg.get("brawl_overlay_mode", "auto")) if (is_brawl and hasattr(self.game_state, "get_brawl_support")) else None
        brawl_level = (brawl_sup or {}).get("level")
        if is_brawl:
            deck_name = t("app.tavern_brawl")
            if brawl_level in ("PARTIAL", "OFF"):
                _short = t("brawl.short_duos") if getattr(self.game_state, "is_duos", False) else t("brawl.short_name")
                deck_name = t("brawl.name_with_level", name=_short, level=t(f"brawl.level_{brawl_level.lower()}"))
        elif is_bg:
            deck_name = t("app.battlegrounds")
        else:
            deck_name = raw_deck_name

        if p.get("deckstring") and not is_brawl and not is_bg:
            self.current_deckstring = p["deckstring"]
        if self.deck_name_lbl.text() != deck_name:
            self.deck_name_lbl.setText(deck_name)
            self.deck_name_lbl.setToolTip(t("app.deck_tooltip", name=deck_name))
            
        if not self.deck_selector.view().isVisible():
            if self.deck_selector.currentText() != deck_name:
                self.deck_selector.blockSignals(True)
                idx = self.deck_selector.findText(deck_name)
                if idx >= 0:
                    self.deck_selector.setCurrentIndex(idx)
                    if idx < len(self.all_decks) and not is_brawl and not is_bg:
                        self.current_deckstring = self.all_decks[idx].get("deckstring", "")
                else:
                    self.deck_selector.addItem(deck_name)
                    self.deck_selector.setCurrentText(deck_name)
                self.deck_selector.blockSignals(False)
            
        # 2. Pill'ler (El ve Deste Sayıları)
        deck_size = p.get("deck_size", p.get("total_remaining", 30))
        hand_size = p.get("hand_size", 0)
        self.deck_pill.setText(t("player.deck_pill", count=deck_size))
        self.hand_pill.setText(t("player.hand_pill", count=hand_size))
        
        # 3. Winrate İstatistikleri
        stats = p.get("winrate_stats", {})
        if is_brawl:
            self.wr_deck_lbl.setText(t("app.special_mode"))
            self.wr_vs_lbl.setText(t("app.tavern_brawl"))
        elif is_bg:
            self.wr_deck_lbl.setText(t("app.battlegrounds_sub"))
            self.wr_vs_lbl.setText(t("app.battlegrounds"))
        else:
            d_wr = stats.get("deck_winrate", "56.3%")
            d_rec = stats.get("deck_record", "9 / 7")
            vs_cls = stats.get("vs_class", "vs Priest")
            vs_wr = stats.get("vs_winrate", "100.0%")
            vs_rec = stats.get("vs_record", "1 / 0")
            self.wr_deck_lbl.setText(t("player.deck_winrate", wr=d_wr, rec=d_rec))
            self.wr_vs_lbl.setText(t("player.vs_opponent", vs_class=vs_cls, wr=vs_wr, rec=vs_rec))
        
        # 3.5 Özel Mekanik Sayaçları (Rafaam, C'Thun, Excavate, Starship, Overdrawn)
        self.counters_bar.update_counters(p.get("counters", {}), is_friendly=True)
        
        # 4. Kart Listeleri
        in_deck_cards = p.get("in_deck", p.get("cards", []))
        in_hand_cards = p.get("in_hand", [])
        other_cards = p.get("other", [])
        
        if brawl_level == "OFF":
            # Desteklenmeyen Brawl: yanlış bilgi göstermek yerine listeleri boşalt
            in_deck_cards, in_hand_cards, other_cards = [], [], []
        cards_hash = (
            brawl_level,
            cfg.get("show_in_hand", True),
            cfg.get("show_probabilities", True),
            tuple((c.get("card_id"), c.get("count"), c.get("is_drawn"), c.get("is_created")) for c in in_deck_cards),
            tuple((c.get("card_id"), c.get("count"), c.get("is_created")) for c in in_hand_cards),
            tuple((c.get("card_id"), c.get("count"), c.get("is_created")) for c in other_cards)
        )
        if cards_hash == self.last_cards_hash:
            return
            
        self.last_cards_hash = cards_hash
        self.card_items.clear()
            
        # In Deck Section
        if brawl_level == "OFF":
            self.sec_in_deck.set_title(t("brawl.unsupported_title", reason=t(f"brawl.reason_{(brawl_sup or {}).get('reason', 'ok')}")))
        elif is_brawl and p.get("is_dynamic_deck", False):
            self.sec_in_deck.set_title(t("player.in_deck_section", count=len(in_deck_cards)))
        elif is_bg:
            self.sec_in_deck.set_title(t("app.battlegrounds"))
        else:
            total_remaining = p.get("total_remaining", deck_size)
            if deck_size <= 0:
                self.sec_in_deck.set_title(t("player.in_deck_section", count="0 • FATIGUE"))
            elif deck_size > total_remaining and total_remaining > 0:
                self.sec_in_deck.set_title(t("player.in_deck_section", count=f"{total_remaining} / {deck_size}"))
            else:
                self.sec_in_deck.set_title(t("player.in_deck_section", count=deck_size))
        self.sec_in_deck.clear_content()
        for c in in_deck_cards:
            w = MinimalCardItem(
                card_id=c.get("card_id"),
                name=c["name"],
                cost=c["cost"],
                count=c["count"],
                prob=c.get("probability"),
                rarity=c.get("rarity", "COMMON"),
                is_drawn=c.get("is_drawn", False),
                is_created=c.get("is_created", False),
                is_hint=False,
                side="left",
                parent_overlay=self
            )
            w.bottom_count = int(c.get("bottom", 0) or 0)
            if w.bottom_count:
                w.setToolTip(t("deck.bottom_tooltip", count=w.bottom_count))
            w._section_kind = "in_deck"
            self.sec_in_deck.add_widget(w)
            self.card_items.append(w)
            
        # In Hand Bölümü
        show_in_hand = cfg.get("show_in_hand", True)
        self.sec_in_hand.setVisible(show_in_hand)
        if show_in_hand:
            self.sec_in_hand.set_title(t("player.in_hand_section", count=hand_size))
            self.sec_in_hand.clear_content()
            for c in in_hand_cards:
                w = MinimalCardItem(
                    card_id=c.get("card_id"),
                    name=c["name"],
                    cost=c["cost"],
                    count=c["count"],
                    prob=None,
                    rarity=c.get("rarity", "COMMON"),
                    is_drawn=False,
                    is_created=c.get("is_created", False),
                    is_hint=False,
                    side="left",
                    parent_overlay=self
                )
                w._section_kind = "in_hand"
                self.sec_in_hand.add_widget(w)
                self.card_items.append(w)
            
        # Other / Graveyard Bölümü
        self.sec_other.set_title(t("player.other_section", count=len(other_cards)))
        self.sec_other.clear_content()
        for c in other_cards:
            w = MinimalCardItem(
                card_id=c.get("card_id"),
                name=c["name"],
                cost=c["cost"],
                count=c["count"],
                prob=None,
                rarity=c.get("rarity", "COMMON"),
                is_drawn=True,
                is_created=c.get("is_created", False),
                is_hint=False,
                side="left",
                parent_overlay=self
            )
            w._section_kind = "other"
            self.sec_other.add_widget(w)
            self.card_items.append(w)


class OpponentDeckOverlay(ResizableOverlay):
    """
    Sol panel: Rakip Takibi (Firestone Hand Tracker + HSGuru Arketip Tahmini + HDT Şeritleri).
    Yalnızca oyun içi (IN_GAME) aktifken gösterilir; menüdeyken gizlenir.
    """
    def __init__(self, game_state):
        super().__init__()
        self.game_state = game_state
        self.panel_key = "opponent_overlay"
        self.card_items: List[MinimalCardItem] = []
        self.impact_detector = CardImpactDetector(self.game_state.card_db)
        
        # Responsive başlangıç konumu (Ekran boyutuna ve DPI ölçeğine duyarlı)
        s_rect = get_screen_bounds()
        scale_w = s_rect.width() / 1920.0
        w = int(max(215, min(270, 240 * scale_w)))
        h = int(min(s_rect.height() - 55, s_rect.height() * 0.88))
        y = s_rect.y() + int(s_rect.height() * 0.05)
        x = s_rect.x() + int(12 * scale_w)
        def_rect = QRect(x, y, w, h)
        if not self.restore_panel_geometry(def_rect):
            self.setGeometry(def_rect)
        
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(6, 6, 6, 6)
        
        self.container = QFrame(self)
        self.container.setObjectName("MainContainer")
        self.apply_theme(get_config().get("overlay", {}).get("theme", "midnight"))
        c_layout = QVBoxLayout(self.container)
        c_layout.setContentsMargins(7, 5, 7, 7)
        c_layout.setSpacing(3)
        
        # Header (OPPONENT & Eldeki Kart Sayısı)
        self.header_frame = QFrame()
        self.header_frame.setStyleSheet("background: transparent; border: none;")
        h_layout = QHBoxLayout(self.header_frame)
        h_layout.setContentsMargins(0, 0, 0, 0)
        
        self.title_lbl = QLabel(t("opponent.title"))
        self.title_lbl.setStyleSheet("color: #64748b; font-size: 9px; font-weight: 700; letter-spacing: 1px; border: none; background: transparent;")
        self.title_lbl.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        h_layout.addWidget(self.title_lbl)
        
        self.hand_lbl = QLabel(t("opponent.in_hand_count", count=0))
        self.hand_lbl.setStyleSheet("color: #94a3b8; font-size: 9.5px; font-weight: 600; border: none; background: transparent;")
        self.hand_lbl.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        h_layout.addWidget(self.hand_lbl, 0, Qt.AlignRight)
        c_layout.addWidget(self.header_frame)
        
        self.header_frame.mousePressEvent = lambda e: self.start_window_drag(e.globalPosition().toPoint()) if e.button() == Qt.LeftButton else None
        self.header_frame.mouseMoveEvent = lambda e: self.update_window_drag(e.globalPosition().toPoint())
        self.header_frame.mouseReleaseEvent = lambda e: self.end_window_drag()
        
        # Rakip İsim ve Sınıf Bilgisi
        self.hero_lbl = QLabel(t("opponent.waiting_game"))
        self.hero_lbl.setStyleSheet("color: #f1f5f9; font-size: 12px; font-weight: 700; border: none; background: transparent; padding: 1px 0;")
        self.hero_lbl.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        c_layout.addWidget(self.hero_lbl)

        # Yerel Rematch / Nemesis & Kişisel Not Şeridi (Sadece daha önce karşılaşılan veya notlu rakiplerde görünür)
        self.rematch_box = QFrame()
        self.rematch_box.setVisible(False)
        rm_lay = QVBoxLayout(self.rematch_box)
        rm_lay.setContentsMargins(6, 4, 6, 4)
        rm_lay.setSpacing(2)
        self.rematch_title = QLabel("")
        self.rematch_title.setStyleSheet("color: #f8fafc; font-size: 9.5px; font-weight: 800; border: none; background: transparent;")
        self.rematch_title.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.rematch_sub = QLabel("")
        self.rematch_sub.setWordWrap(True)
        self.rematch_sub.setStyleSheet("color: #cbd5e1; font-size: 8.5px; font-weight: 600; border: none; background: transparent;")
        self.rematch_sub.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.rematch_note = QLabel("")
        self.rematch_note.setWordWrap(True)
        self.rematch_note.setStyleSheet("color: #fde68a; font-size: 8.5px; font-weight: 600; font-style: italic; border: none; background: transparent;")
        self.rematch_note.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.rematch_note.setVisible(False)
        rm_lay.addWidget(self.rematch_title)
        rm_lay.addWidget(self.rematch_sub)
        rm_lay.addWidget(self.rematch_note)
        c_layout.addWidget(self.rematch_box)
        self._last_rematch_key = None
        
        # Firestone Stili Rakip El Göstergesi (Tur rozetleri varsayılan olarak kapalı)
        self.hand_pills_container = QWidget()
        self.hand_pills_container.setStyleSheet("background: transparent;")
        self.hand_pills_layout = QHBoxLayout(self.hand_pills_container)
        self.hand_pills_layout.setContentsMargins(0, 2, 0, 2)
        self.hand_pills_layout.setSpacing(3)
        self.hand_pills_layout.addStretch()
        self.hand_pills_container.setVisible(False)
        c_layout.addWidget(self.hand_pills_container)
        
        # Arketip Tahmin Rozeti (Kullanıcı isteğine göre devre dışı bırakılabilir)
        cfg = get_config().get("overlay", {})
        show_prediction = cfg.get("enable_archetype_prediction", False)

        self.pred_pill = QFrame()
        self.pred_pill.setStyleSheet("""
            QFrame {
                background: rgba(24, 32, 48, 0.55);
                border: 1px solid rgba(59, 130, 246, 0.30);
                border-radius: 4px;
                padding: 2px 5px;
            }
        """)
        pill_layout = QVBoxLayout(self.pred_pill)
        pill_layout.setContentsMargins(2, 2, 2, 2)
        
        self.pred_text = QLabel(t("opponent.archetype_analyzing"))
        self.pred_text.setStyleSheet("color: #93c5fd; font-size: 9.5px; font-weight: 600; border: none; background: transparent;")
        pill_layout.addWidget(self.pred_text)
        self.pred_pill.setVisible(show_prediction)
        c_layout.addWidget(self.pred_pill)

        # Canlı Rakip Tehdit / Alan Temizliği Uyarısı (Faz 3 Threat Advisor)
        self.threat_lbl = QLabel("")
        self.threat_lbl.setWordWrap(True)
        self.threat_lbl.setStyleSheet("""
            background: rgba(239, 68, 68, 0.14);
            color: #fca5a5;
            border: 1px solid rgba(248, 113, 113, 0.35);
            border-radius: 4px;
            font-size: 8.5px;
            font-weight: 700;
            padding: 2px 5px;
        """)
        self.threat_lbl.setVisible(False)
        c_layout.addWidget(self.threat_lbl)
        
        # Özel Mekanik Sayaç Rozetleri (Rafaam, C'Thun, Excavate, Starship, Overdrawn)
        self.counters_bar = CounterBadgeWidget()
        c_layout.addWidget(self.counters_bar)
        
        # Scroll Alanı
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("""
            QScrollArea { border: none; background: transparent; }
            QScrollBar:vertical {
                border: none;
                background: rgba(0, 0, 0, 0.1);
                width: 4px;
                margin: 0px;
            }
            QScrollBar::handle:vertical {
                background: rgba(255, 255, 255, 0.2);
                border-radius: 2px;
                min-height: 20px;
            }
        """)
        
        self.sections_box = QWidget()
        self.sections_box.setStyleSheet("background: transparent;")
        self.sections_layout = QVBoxLayout(self.sections_box)
        self.sections_layout.setContentsMargins(0, 2, 0, 0)
        self.sections_layout.setSpacing(3)
        
        self.sec_played = CollapsibleSection(t("opponent.played_section", count=0), default_expanded=True)
        self.sec_other = CollapsibleSection(t("opponent.other_section", count=0), default_expanded=True)
        self.sec_likely = CollapsibleSection(t("opponent.likely_section", count=0), default_expanded=True)
        self.sec_likely.setVisible(show_prediction)
        
        self.sections_layout.addWidget(self.sec_played)
        self.sections_layout.addWidget(self.sec_other)
        self.sections_layout.addWidget(self.sec_likely)
        self.sections_layout.addStretch()
        
        self.scroll.setWidget(self.sections_box)
        c_layout.addWidget(self.scroll)
        
        self.grip = QSizeGrip(self)
        self.grip.setFixedSize(16, 16)
        self.grip.setStyleSheet("background: transparent;")
        grip_layout = QHBoxLayout()
        grip_layout.addStretch()
        grip_layout.addWidget(self.grip)
        c_layout.addLayout(grip_layout)
        
        main_layout.addWidget(self.container)
        self.last_hand_hash = None
        self.last_cards_hash = None
        self.update_ui()

    def on_card_hovered(self, source_cid: str):
        if not source_cid or not hasattr(self, "impact_detector") or not self.impact_detector:
            return
        impact_data = self.impact_detector.detect_impact(source_cid, self.game_state.to_dict(), is_friendly=False)
        if impact_data and impact_data.get("total_count", 0) > 0:
            preview = get_shared_preview_popup()
            get_shared_impact_popup().show_impact(impact_data, QCursor.pos(), preview.x(), preview.width(), preview.y())
        else:
            get_shared_impact_popup().hide_impact()

    def on_card_unhovered(self):
        get_shared_impact_popup().hide_impact()

    def update_ui(self):
        state = self.game_state.to_dict()
        opp = state.get("opponent", {})
        pred = opp.get("prediction", {})
        
        o_name = opp.get("name", "Opponent")
        h_name = opp.get("hero", {}).get("name", "")
        h_class = opp.get("hero", {}).get("class", "UNKNOWN")
        if h_class != "UNKNOWN":
            display = f"{o_name} ({h_class.capitalize()})" if o_name != "Opponent" else f"{h_class.capitalize()} ({h_name})"
        else:
            display = o_name if o_name != "Opponent" else t("opponent.waiting_game")
            
        if self.hero_lbl.text() != display:
            self.hero_lbl.setText(display)
            
        hand_count = opp.get("hand_size", 0)
        hand_cards = opp.get("hand_cards", [])
        coin_card = next((hc for hc in hand_cards if hc.get("is_coin")), None)
        if coin_card:
            coin_pos = coin_card.get("pos", 0)
            if not coin_pos:
                try:
                    coin_pos = hand_cards.index(coin_card) + 1
                except Exception:
                    coin_pos = 0
            pos_str = t("opponent.coin_pos_suffix", pos=coin_pos) if coin_pos > 0 else ""
            hand_str = t("opponent.in_hand_with_coin", count=hand_count, pos_str=pos_str)
        else:
            hand_str = t("opponent.in_hand_count", count=hand_count)

        if self.hand_lbl.text() != hand_str:
            self.hand_lbl.setText(hand_str)
            self.hand_lbl.setToolTip(t("opponent.coin_hand_tooltip") if coin_card else "")
        
        # Kullanıcı isteğiyle T1, T2 gibi kafa karıştıran kutucuklar tamamen gizlenir (varsayılan False)
        cfg = get_config().get("overlay", {})

        # Yerel Rematch / Nemesis Şeridi Güncellemesi
        rivalry = opp.get("rivalry")
        show_rematch = cfg.get("show_rematch_banner", True) and bool(rivalry) and (state.get("status") == "IN_GAME" or state.get("mulligan_active"))
        if show_rematch:
            r_games = int(rivalry.get("games", 0) or 0)
            r_wins = int(rivalry.get("wins", 0) or 0)
            r_losses = int(rivalry.get("losses", 0) or 0)
            r_wr = rivalry.get("winrate", 0.0)
            r_last_ts = int(rivalry.get("last_seen_ts", 0) or 0)
            r_last_cls = str(rivalry.get("last_class") or "").title()
            r_last_arch = str(rivalry.get("last_archetype") or "").strip()
            r_cards = tuple(rivalry.get("last_key_cards") or [])
            r_note = str(rivalry.get("note") or "").strip()
            rm_key = (rivalry.get("opponent_name"), r_games, r_wins, r_losses, r_last_ts, r_last_cls, r_last_arch, r_cards, r_note)
            if rm_key != self._last_rematch_key or not self.rematch_box.isVisible():
                self._last_rematch_key = rm_key
                if r_games == 0 and r_note:
                    bg_rgba, bd_rgba, title_col = "rgba(245, 158, 11, 0.14)", "rgba(251, 191, 36, 0.55)", "#fde68a"
                    title_txt = "📝 SCOUT NOTE"
                elif r_losses > r_wins:
                    bg_rgba, bd_rgba, title_col = "rgba(239, 68, 68, 0.16)", "rgba(248, 113, 113, 0.62)", "#fca5a5"
                    tag_lbl = "🔥 NEMESIS" if r_losses >= 2 else "⚔️ REMATCH"
                    title_txt = f"{tag_lbl} • {r_wins}W - {r_losses}L ({int(round(r_wr))}%)"
                elif r_wins > r_losses:
                    bg_rgba, bd_rgba, title_col = "rgba(16, 185, 129, 0.15)", "rgba(52, 211, 153, 0.58)", "#6ee7b7"
                    title_txt = f"⚔️ REMATCH • {r_wins}W - {r_losses}L ({int(round(r_wr))}%)"
                else:
                    bg_rgba, bd_rgba, title_col = "rgba(56, 189, 248, 0.14)", "rgba(56, 189, 248, 0.55)", "#7dd3fc"
                    title_txt = f"⚔️ REMATCH • {r_wins}W - {r_losses}L ({int(round(r_wr))}%)"

                self.rematch_box.setStyleSheet(
                    f"QFrame {{ background: {bg_rgba}; border: 1px solid {bd_rgba}; border-radius: 5px; }}"
                )
                self.rematch_title.setStyleSheet(
                    f"color: {title_col}; font-size: 9.5px; font-weight: 800; border: none; background: transparent;"
                )
                self.rematch_title.setText(title_txt)

                sub_parts = []
                if r_games > 0:
                    deck_hint = r_last_arch or r_last_cls or "Unknown"
                    ago_str = ""
                    if r_last_ts > 0:
                        delta = max(0, int(time.time() - r_last_ts))
                        if delta < 90:
                            ago_str = "just now"
                        elif delta < 3600:
                            ago_str = f"{delta // 60}m ago"
                        elif delta < 86400:
                            ago_str = f"{delta // 3600}h ago"
                        else:
                            ago_str = f"{delta // 86400}d ago"
                    sub_parts.append(f"Last: {deck_hint}" + (f" • {ago_str}" if ago_str else ""))
                if r_cards:
                    sub_parts.append("Seen: " + ", ".join(r_cards[:3]))
                if sub_parts:
                    self.rematch_sub.setText("\n".join(sub_parts))
                    self.rematch_sub.setVisible(True)
                else:
                    self.rematch_sub.setVisible(False)

                if r_note:
                    self.rematch_note.setText(f"📝 {r_note}")
                    self.rematch_note.setVisible(True)
                else:
                    self.rematch_note.setVisible(False)
                self.rematch_box.setVisible(True)
        else:
            if self.rematch_box.isVisible():
                self.rematch_box.setVisible(False)
                self._last_rematch_key = None

        show_turn_pills = cfg.get("show_opponent_hand_turns", False)
        self.hand_pills_container.setVisible(show_turn_pills)
        if show_turn_pills:
            hand_cards = opp.get("hand_cards", [])
            hand_hash = tuple((hc.get("entity_id"), hc.get("label"), hc.get("is_mulligan"), hc.get("is_created"), hc.get("is_coin"), hc.get("card_id")) for hc in hand_cards)
            if hand_hash != self.last_hand_hash:
                self.last_hand_hash = hand_hash
                while self.hand_pills_layout.count() > 1:
                    it = self.hand_pills_layout.takeAt(0)
                    if it.widget():
                        it.widget().deleteLater()
                        
                for hc in hand_cards:
                    cid = hc.get("card_id", "")
                    name = hc.get("name", "")
                    cost = hc.get("cost", 0)
                    is_c = hc.get("is_coin", False)

                    lbl = QLabel(hc.get("label", "T"))
                    lbl.setFixedSize(22, 17)
                    lbl.setAlignment(Qt.AlignCenter)
                    lbl.setMouseTracking(True)

                    if is_c:
                        lbl.setStyleSheet("background: #eab308; color: #451a03; font-size: 8px; font-weight: 900; border-radius: 3px; border: 1px solid #ca8a04;")
                        lbl.setText("🪙")
                        lbl.setToolTip(t("opponent.coin_tooltip"))
                    elif cid and name:
                        lbl.setStyleSheet("background: #0284c7; color: #ffffff; font-size: 8px; font-weight: 800; border-radius: 3px; border: 1px solid #38bdf8;")
                        lbl.setText(str(cost))
                        lbl.setToolTip(t("opponent.card_hover_tooltip", cost=cost, name=name))
                        def _make_hover(card_id):
                            def _enter(e):
                                get_shared_preview_popup().show_preview(card_id, lbl.mapToGlobal(QPoint(0,0)), lbl.width(), lbl.height(), side="right")
                                self.on_card_hovered(card_id)
                            return _enter
                        lbl.enterEvent = _make_hover(cid)
                        lbl.leaveEvent = lambda e: (get_shared_preview_popup().hide_preview(), self.on_card_unhovered())
                    elif hc.get("is_mulligan"):
                        lbl.setStyleSheet("background: rgba(30, 41, 59, 0.85); color: #cbd5e1; font-size: 8px; font-weight: 700; border-radius: 3px;")
                        lbl.setToolTip(t("opponent.mulligan_kept"))
                    elif hc.get("is_created"):
                        lbl.setStyleSheet("background: rgba(217, 119, 6, 0.75); color: #fef3c7; font-size: 8px; font-weight: 700; border-radius: 3px;")
                        lbl.setToolTip(t("opponent.created_turn", turn=hc.get("turn", 0), creator=""))
                    else:
                        lbl.setStyleSheet("background: rgba(2, 132, 199, 0.70); color: #e0f2fe; font-size: 8px; font-weight: 700; border-radius: 3px;")
                        lbl.setToolTip(t("opponent.drawn_turn", turn=hc.get("turn", 0)))
                    self.hand_pills_layout.insertWidget(self.hand_pills_layout.count() - 1, lbl)
        
        cfg = get_config().get("overlay", {})
        show_prediction = cfg.get("enable_archetype_prediction", False)
        self.pred_pill.setVisible(show_prediction)
        self.sec_likely.setVisible(show_prediction)

        if show_prediction:
            pname = pred.get("predicted_name", "Analyzing...")
            rate = pred.get("match_rate", 0)
            wr = pred.get("winrate", "")
            wr_str = f" • {wr} WR" if wr else ""
            pred_display = f"{pname} ({rate}%){wr_str}" if rate > 0 else f"{pname}"
            if self.pred_text.text() != pred_display:
                self.pred_text.setText(pred_display)

        threats_data = opp.get("threats", {}) or {}
        t_items = threats_data.get("items", []) or []
        if show_prediction and t_items and state.get("status") == "IN_GAME":
            next_m = threats_data.get("next_mana", 1)
            names = ", ".join(it.get("name", "") for it in t_items[:3])
            txt = t("opponent.threat_prefix", mana=next_m, names=names)
            if self.threat_lbl.text() != txt:
                self.threat_lbl.setText(txt)
                self.threat_lbl.setToolTip("\n".join(f"[{it.get('cost')}M • {it.get('kind')}] {it.get('name')}" for it in t_items))
            self.threat_lbl.setVisible(True)
        else:
            self.threat_lbl.setVisible(False)
            
        # Özel Mekanik Sayaçları (Rafaam, C'Thun, Excavate, Starship, Overdrawn)
        self.counters_bar.update_counters(opp.get("counters", {}), is_friendly=False)
            
        played = opp.get("played_cards", [])
        other = opp.get("other", [])
        unplayed = pred.get("likely_unplayed", []) if show_prediction else []
        cards_hash = (
            tuple((c.get("card_id"), c.get("count")) for c in played),
            tuple((c.get("card_id"), c.get("name"), c.get("count"), c.get("is_created")) for c in other),
            tuple((c.get("card_id"), c.get("count")) for c in unplayed)
        )
        if cards_hash == self.last_cards_hash:
            return
            
        self.last_cards_hash = cards_hash
        self.card_items.clear()
        
        # 1. PLAYED CARDS
        self.sec_played.set_title(t("opponent.played_section", count=len(played)))
        self.sec_played.clear_content()
        for c in played:
            w = MinimalCardItem(
                card_id=c.get("card_id"),
                name=c["name"],
                cost=c["cost"],
                count=c["count"],
                rarity=c.get("rarity", "COMMON"),
                is_drawn=False,
                is_created=False,
                is_hint=False,
                side="right",
                parent_overlay=self
            )
            self.sec_played.add_widget(w)
            self.card_items.append(w)
            
        # 2. OTHER (Start of Game, Known Hand & Value Cards)
        self.sec_other.set_title(t("opponent.other_section", count=len(other)))
        self.sec_other.clear_content()
        for c in other:
            w = MinimalCardItem(
                card_id=c.get("card_id"),
                name=c["name"],
                cost=c["cost"],
                count=c.get("count", 1),
                rarity=c.get("rarity", "COMMON"),
                is_drawn=False,
                is_created=c.get("is_created", False),
                is_hint=c.get("is_hint", False),
                side="right",
                parent_overlay=self
            )
            tag_text = c.get("tag", "")
            if tag_text:
                w.setToolTip(f"{c['name']} • {tag_text}")
            w._section_kind = "other"
            self.sec_other.add_widget(w)
            self.card_items.append(w)

        # 3. LIKELY IN DECK (HSGURU)
        if show_prediction:
            self.sec_likely.set_title(t("opponent.likely_section", count=len(unplayed)))
            self.sec_likely.clear_content()
            for c in unplayed:
                w = MinimalCardItem(
                    card_id=c.get("card_id"),
                    name=c["name"],
                    cost=c["cost"],
                    count=c["count"],
                    rarity=c.get("rarity", "COMMON"),
                    is_drawn=False,
                    is_created=False,
                    is_hint=True,
                    side="right",
                    parent_overlay=self
                )
                self.sec_likely.add_widget(w)
                self.card_items.append(w)
        else:
            self.sec_likely.clear_content()

    def apply_theme(self, theme_name: str = "midnight"):
        apply_overlay_container_theme(self, theme_name)

    def apply_config(self, cfg: Dict[str, Any] = None):
        if cfg is None:
            cfg = get_config().get("overlay", {})
        self.apply_theme(cfg.get("theme", "midnight"))
        op = max(0.2, min(1.0, cfg.get("opacity", 0.85)))
        self.setWindowOpacity(op)
        show_prediction = cfg.get("enable_archetype_prediction", False)
        if hasattr(self, "pred_pill"):
            self.pred_pill.setVisible(show_prediction)
        if hasattr(self, "sec_likely"):
            self.sec_likely.setVisible(show_prediction)
        if hasattr(self, "hand_pills_container"):
            self.hand_pills_container.setVisible(cfg.get("show_opponent_hand_turns", False))
        self.update_ui()

    def retranslate_ui(self):
        self.title_lbl.setText(t("opponent.title"))
        self.last_hand_hash = None
        self.last_cards_hash = None
        self.update_ui()


class PackOpeningOverlay(ResizableOverlay):
    """
    Hearthstone 'Open Packs' (PACKOPENING) ekranı için sıfır-girdi (read-only) resmi paket çıkma
    olasılıkları HUD paneli (Normal, Golden, Signature Golden).
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.panel_key = "pack_overlay"
        self._current_type = "normal"
        self._collapsed = False
        self._expanded_height = 445
        self._positioned_once = False
        self.setMinimumSize(262, 120)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 4, 4, 4)
        outer.setSpacing(0)

        self.card_frame = QFrame()
        self.card_frame.setObjectName("packCardFrame")
        self.card_frame.setStyleSheet("""
            QFrame#packCardFrame {
                background-color: rgba(11, 17, 32, 238);
                border: 1px solid #334155;
                border-radius: 10px;
            }
        """)
        outer.addWidget(self.card_frame)

        main_lay = QVBoxLayout(self.card_frame)
        main_lay.setContentsMargins(10, 8, 10, 8)
        main_lay.setSpacing(7)

        # 1. Header Bar (draggable)
        self.header_bar = QFrame()
        self.header_bar.setStyleSheet("background: transparent; border: none;")
        self.header_bar.setCursor(Qt.OpenHandCursor)
        hdr_lay = QHBoxLayout(self.header_bar)
        hdr_lay.setContentsMargins(0, 0, 0, 2)
        hdr_lay.setSpacing(6)

        self.title_lbl = QLabel(t("pack.title"))
        self.title_lbl.setStyleSheet("color: #f8fafc; font-size: 11px; font-weight: 800; letter-spacing: 0.6px; background: transparent; border: none;")
        hdr_lay.addWidget(self.title_lbl, 1)

        self.btn_collapse = QPushButton("−")
        self.btn_collapse.setFixedSize(20, 20)
        self.btn_collapse.setCursor(Qt.PointingHandCursor)
        self.btn_collapse.setToolTip(t("pack.collapse_tooltip"))
        self.btn_collapse.setStyleSheet("""
            QPushButton {
                background-color: rgba(30, 41, 59, 200);
                color: #cbd5e1;
                border: 1px solid #475569;
                border-radius: 4px;
                font-size: 12px;
                font-weight: 800;
            }
            QPushButton:hover {
                background-color: #334155;
                color: #ffffff;
            }
        """)
        self.btn_collapse.clicked.connect(self._toggle_collapse)
        hdr_lay.addWidget(self.btn_collapse)
        main_lay.addWidget(self.header_bar)

        # Collapsible Body Container
        self.body_widget = QWidget()
        self.body_widget.setStyleSheet("background: transparent; border: none;")
        body_lay = QVBoxLayout(self.body_widget)
        body_lay.setContentsMargins(0, 0, 0, 0)
        body_lay.setSpacing(7)
        main_lay.addWidget(self.body_widget, 1)

        # 2. Pack Type Tabs (Normal / Golden / Sig. Golden)
        tabs_row = QHBoxLayout()
        tabs_row.setSpacing(4)
        self._type_buttons: Dict[str, QPushButton] = {}
        for ptype, tkey in (("normal", "pack.tab_normal"), ("golden", "pack.tab_golden"), ("signature_golden", "pack.tab_sig_golden")):
            btn = QPushButton(t(tkey))
            btn.setCursor(Qt.PointingHandCursor)
            btn.setFixedHeight(24)
            btn.clicked.connect(lambda _checked=False, pt=ptype: self._on_type_selected(pt))
            tabs_row.addWidget(btn, 1)
            self._type_buttons[ptype] = btn
        body_lay.addLayout(tabs_row)

        # 3. Dual Highlight Summary Cards (Legendary & Epic)
        hi_row = QHBoxLayout()
        hi_row.setSpacing(6)
        self.primary_card, self._prim_widgets = self._build_highlight_card("#f97316")
        self.secondary_card, self._sec_widgets = self._build_highlight_card("#a855f7")
        hi_row.addWidget(self.primary_card, 1)
        hi_row.addWidget(self.secondary_card, 1)
        body_lay.addLayout(hi_row)

        # 4. Drop Rates Table Header
        tbl_hdr = QFrame()
        tbl_hdr.setStyleSheet("background-color: rgba(15, 23, 42, 180); border-radius: 5px; border: 1px solid rgba(51, 65, 85, 140);")
        th_lay = QHBoxLayout(tbl_hdr)
        th_lay.setContentsMargins(7, 3, 7, 3)
        th_lay.setSpacing(4)
        self._col_labels: List[tuple] = []
        for tkey, align, stretch in (("pack.col_rarity", Qt.AlignLeft, 4), ("pack.col_per_pack", Qt.AlignRight, 4), ("pack.col_guarantee", Qt.AlignRight, 3)):
            lbl = QLabel(t(tkey))
            lbl.setAlignment(align | Qt.AlignVCenter)
            lbl.setStyleSheet("color: #64748b; font-size: 8.5px; font-weight: 800; letter-spacing: 0.5px; background: transparent; border: none;")
            th_lay.addWidget(lbl, stretch)
            self._col_labels.append((tkey, lbl))
        body_lay.addWidget(tbl_hdr)

        # 5. Drop Rates Rows Container
        self.rows_scroll = QScrollArea()
        self.rows_scroll.setWidgetResizable(True)
        self.rows_scroll.setFrameShape(QFrame.NoFrame)
        self.rows_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.rows_scroll.setStyleSheet("""
            QScrollArea { background: transparent; border: none; }
            QScrollBar:vertical { width: 4px; background: transparent; }
            QScrollBar::handle:vertical { background: #334155; border-radius: 2px; }
        """)
        self.rows_container = QWidget()
        self.rows_container.setStyleSheet("background: transparent;")
        self.rows_layout = QVBoxLayout(self.rows_container)
        self.rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rows_layout.setSpacing(3)
        self.rows_scroll.setWidget(self.rows_container)
        body_lay.addWidget(self.rows_scroll, 1)

        # 6. Footer Line
        self.footer_lbl = QLabel("")
        self.footer_lbl.setAlignment(Qt.AlignCenter)
        self.footer_lbl.setStyleSheet("color: #64748b; font-size: 9px; font-weight: 600; background: transparent; border: none;")
        body_lay.addWidget(self.footer_lbl)

        self._render_pack_type("normal")

    def _rgba(self, hex_color: str, alpha: float) -> str:
        c = QColor(hex_color)
        return f"rgba({c.red()}, {c.green()}, {c.blue()}, {int(max(0.0, min(1.0, alpha)) * 255)})"

    def _build_highlight_card(self, accent: str):
        card = QFrame()
        card.setStyleSheet(f"""
            QFrame {{
                background-color: rgba(15, 23, 42, 220);
                border: 1px solid {self._rgba(accent, 0.45)};
                border-radius: 7px;
            }}
        """)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.setSpacing(2)

        lbl_title = QLabel("LEGENDARY")
        lbl_title.setStyleSheet(f"color: {accent}; font-size: 8.5px; font-weight: 800; letter-spacing: 0.5px; background: transparent; border: none;")
        lay.addWidget(lbl_title)

        lbl_pct = QLabel("5.0%")
        lbl_pct.setStyleSheet("color: #f8fafc; font-size: 16px; font-weight: 900; background: transparent; border: none;")
        lay.addWidget(lbl_pct)

        lbl_avg = QLabel("Avg 1 in 20 packs")
        lbl_avg.setStyleSheet("color: #cbd5e1; font-size: 8.5px; font-weight: 600; background: transparent; border: none;")
        lay.addWidget(lbl_avg)

        lbl_guar = QLabel("Max 40 (1st in 10)")
        lbl_guar.setStyleSheet(f"color: {accent}; font-size: 8.5px; font-weight: 700; background: transparent; border: none;")
        lay.addWidget(lbl_guar)

        return card, {
            "title": lbl_title,
            "pct": lbl_pct,
            "avg": lbl_avg,
            "guar": lbl_guar,
        }

    def _update_highlight_card(self, card: QFrame, widgets: Dict[str, Any], data: Dict[str, Any]):
        accent = data["color"]
        card.setStyleSheet(f"""
            QFrame {{
                background-color: rgba(15, 23, 42, 220);
                border: 1px solid {self._rgba(accent, 0.48)};
                border-radius: 7px;
            }}
        """)
        widgets["title"].setText(data["title"])
        widgets["title"].setStyleSheet(f"color: {accent}; font-size: 8.5px; font-weight: 800; letter-spacing: 0.5px; background: transparent; border: none;")
        widgets["pct"].setText(data["pct"])
        widgets["avg"].setText(data["avg"])
        widgets["guar"].setText(data["guarantee"])
        widgets["guar"].setStyleSheet(f"color: {accent}; font-size: 8.5px; font-weight: 700; background: transparent; border: none;")

    def _on_type_selected(self, ptype: str):
        self._current_type = ptype
        self._render_pack_type(ptype)

    def _toggle_collapse(self):
        self._collapsed = not self._collapsed
        if self._collapsed:
            self._expanded_height = max(320, self.height())
            self.body_widget.hide()
            self.btn_collapse.setText("+")
            self.setMinimumHeight(44)
            self.resize(self.width(), 44)
        else:
            self.body_widget.show()
            self.btn_collapse.setText("−")
            self.setMinimumHeight(220)
            self.resize(self.width(), self._expanded_height)

    def _render_pack_type(self, ptype: str):
        from src.engine.pack_tracker import get_pack_odds

        data = get_pack_odds(ptype)
        active_type = data["pack_type"]

        for pt, btn in self._type_buttons.items():
            active = (pt == active_type)
            if active:
                bg = "#d97706" if pt == "golden" else ("#0284c7" if pt == "signature_golden" else "#2563eb")
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background-color: {bg};
                        color: #ffffff;
                        border: 1px solid rgba(255,255,255,0.22);
                        border-radius: 5px;
                        font-size: 10px;
                        font-weight: 800;
                    }}
                """)
            else:
                btn.setStyleSheet("""
                    QPushButton {
                        background-color: #0f172a;
                        color: #94a3b8;
                        border: 1px solid #334155;
                        border-radius: 5px;
                        font-size: 10px;
                        font-weight: 700;
                    }
                    QPushButton:hover { color: #f8fafc; border-color: #475569; }
                """)

        highlights = data["highlights"]
        if len(highlights) >= 2:
            self._update_highlight_card(self.primary_card, self._prim_widgets, highlights[0])
            self._update_highlight_card(self.secondary_card, self._sec_widgets, highlights[1])

        while self.rows_layout.count():
            item = self.rows_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        for row in data["rows"]:
            r_frame = QFrame()
            col = row["color"]
            hi = bool(row.get("highlight"))
            r_frame.setToolTip(row.get("tooltip", ""))
            r_frame.setStyleSheet(f"""
                QFrame {{
                    background-color: {'rgba(30, 41, 59, 200)' if hi else 'rgba(15, 23, 42, 165)'};
                    border: 1px solid {self._rgba(col, 0.36) if hi else 'rgba(30, 41, 59, 180)'};
                    border-radius: 5px;
                }}
            """)
            r_lay = QHBoxLayout(r_frame)
            r_lay.setContentsMargins(7, 3, 7, 3)
            r_lay.setSpacing(5)

            dot = QLabel("◆")
            dot.setFixedWidth(10)
            dot.setStyleSheet(f"color: {col}; font-size: 9px; background: transparent; border: none;")
            r_lay.addWidget(dot)

            name_lbl = QLabel(row["name"])
            name_lbl.setStyleSheet(f"color: {col if hi else '#e2e8f0'}; font-size: 10px; font-weight: 700; background: transparent; border: none;")
            r_lay.addWidget(name_lbl, 4)

            rate_lbl = QLabel(f"<b>{row['rate']}</b> <span style='color:#64748b;font-size:8.5px;'>({row['avg']})</span>")
            rate_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            rate_lbl.setStyleSheet(f"color: {col if hi else '#f8fafc'}; font-size: 9.5px; background: transparent; border: none;")
            r_lay.addWidget(rate_lbl, 4)

            guar_lbl = QLabel(row["guarantee"])
            guar_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            guar_lbl.setMinimumWidth(64)
            guar_lbl.setStyleSheet("color: #94a3b8; font-size: 8.5px; font-weight: 700; background: transparent; border: none;")
            r_lay.addWidget(guar_lbl, 3)

            self.rows_layout.addWidget(r_frame)

        self.rows_layout.addStretch()

        self.footer_lbl.setText(t("pack.footer", dust=data["avg_dust"]))

    def retranslate_ui(self):
        self.title_lbl.setText(t("pack.title"))
        self.btn_collapse.setToolTip(t("pack.collapse_tooltip"))
        for ptype, tkey in (("normal", "pack.tab_normal"), ("golden", "pack.tab_golden"), ("signature_golden", "pack.tab_sig_golden")):
            if ptype in self._type_buttons:
                self._type_buttons[ptype].setText(t(tkey))
        for tkey, lbl in getattr(self, "_col_labels", []):
            lbl.setText(t(tkey))
        self._render_pack_type(self._current_type)

    def position_for_pack_screen(self):
        """Docks cleanly onto the right wooden margin of Hearthstone's Open Packs screen."""
        if self._positioned_once:
            return
        self._positioned_once = True
        s_rect = get_screen_bounds()
        hs_rect = get_hearthstone_window_rect()
        if hs_rect:
            wx, wy, ww, wh = hs_rect
        else:
            wx, wy, ww, wh = s_rect.x(), s_rect.y(), s_rect.width(), s_rect.height()

        panel_w = int(max(286, min(334, ww * 0.178)))
        panel_h = int(max(430, min(465, wh * 0.56)))
        px = wx + ww - panel_w - 10
        py = wy + int(wh * 0.05)
        px = max(s_rect.x() + 6, min(s_rect.x() + s_rect.width() - panel_w - 6, px))
        py = max(s_rect.y() + 6, min(s_rect.y() + s_rect.height() - panel_h - 6, py))
        default_rect = QRect(px, py, panel_w, panel_h)
        if not self.restore_panel_geometry(default_rect):
            self.setGeometry(default_rect)

    def update_ui(self):
        cfg = get_config().get("overlay", {})
        target_op = max(0.55, min(1.0, float(cfg.get("opacity", 0.92))))
        if abs(self.windowOpacity() - target_op) > 0.01:
            self.setWindowOpacity(target_op)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and event.position().y() <= 38:
            self.start_window_drag(event.globalPosition().toPoint())
            self.header_bar.setCursor(Qt.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if getattr(self, "is_moving", False):
            self.update_window_drag(event.globalPosition().toPoint())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if getattr(self, "is_moving", False):
            self.end_window_drag()
            self.header_bar.setCursor(Qt.OpenHandCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)


def start_overlay_app(game_state, inspector=None, parser=None):
    """Starts the PySide6 Topstone hybrid overlay application."""
    load_locale_from_config()
    app = QApplication.instance()
    if not app:
        app = QApplication(sys.argv)
    init_ui_invoker()
    
    # Dialog veya açılır pencere kapandığında ana overlay'in kapanmasını engelle
    app.setQuitOnLastWindowClosed(False)
        
    # Global profesyonel ToolTip stili
    app.setStyleSheet("""
        QToolTip {
            background-color: #0f172a;
            color: #f8fafc;
            border: 1px solid #38bdf8;
            border-radius: 4px;
            padding: 5px 8px;
            font-size: 11px;
            font-weight: 600;
        }
    """)
    
    player_overlay = PlayerDeckOverlay(game_state)
    opponent_overlay = OpponentDeckOverlay(game_state)
    auto_position_overlays(player_overlay, opponent_overlay)
    preview_popup = get_shared_preview_popup()
    
    mulligan_overlay = MulliganScreenOverlay()
    deck_mull_overview = DeckMulliganOverviewOverlay(game_state)
    end_turn_timer = EndTurnTimerOverlay()
    quests_overlay = None
    discover_overlay = DiscoverScreenOverlay()
    opponent_hand_overlay = OpponentHandScreenOverlay(game_state, game_state.card_db)
    opponent_secret_overlay = OpponentSecretOverlay(game_state, game_state.card_db)
    pack_overlay = PackOpeningOverlay()

    ai_overlay = None
    ai_brain = None
    player_hand_order_overlay = None
    if parser:
        parser.ai_brain = None
    
    player_overlay.set_overlays(
        opponent=opponent_overlay,
        quests=quests_overlay,
        timer=end_turn_timer,
        mulligan=mulligan_overlay,
        ai=ai_overlay
    )
    init_cfg = get_config().get("overlay", {})
    player_overlay.apply_config(init_cfg)
    
    def on_tick():
        if getattr(game_state, "bulk_syncing", False):
            return
        cfg = get_config().get("overlay", {})
        curr_op = cfg.get("opacity", 0.85)
        if abs(player_overlay.windowOpacity() - curr_op) > 0.01:
            player_overlay.apply_config(cfg)
        only_focused = cfg.get("only_when_hearthstone_focused", True)
        active = is_hearthstone_active(only_when_focused=only_focused)
        
        mode = getattr(game_state, "screen_mode", "TOURNAMENT")
        hide_on_main_menu = cfg.get("hide_on_main_menu", True)

        # Pack Opening Probabilities HUD (Yalnızca PACKOPENING ekranındayken görünür; Settings açıkken Z-order çakışması yapmaz)
        settings_open = bool(getattr(player_overlay, "_settings_open", False))
        show_pack_ui = (
            active
            and mode == "PACKOPENING"
            and getattr(game_state, "game_status", "") != "IN_GAME"
            and cfg.get("show_pack_probabilities", True)
            and not settings_open
        )
        if show_pack_ui:
            if not pack_overlay.isVisible():
                pack_overlay.position_for_pack_screen()
                pack_overlay.show()
                pack_overlay.raise_()
            pack_overlay.update_ui()
        else:
            if pack_overlay.isVisible():
                pack_overlay.hide()

        # Ayarlar açıkken hiçbir paneli gösterme/öne getirme (Z-order çakışması:
        # tray > Ayarlar sonrası panel ayarların önüne geçiyordu). Görünenler olduğu gibi kalır.
        if settings_open:
            return

        # Ana menü / mağaza / Darkmoon Faire Treasures (LUCKY_DRAW) vb. oyun dışı ekranlarda gizle
        non_gameplay_modes = (
            "HUB", "LOGIN", "STARTUP", "JOURNAL", "PACKOPENING",
            "LUCKY_DRAW", "SHOP", "STORE", "BACON_COLLECTION",
            "LETTUCE_VILLAGE", "LETTUCE_COLLECTION", "CREDITS", "RESET",
        )
        if hide_on_main_menu and not (getattr(game_state, "game_status", "") == "IN_GAME" or getattr(game_state, "mulligan_active", False)) and mode in non_gameplay_modes:
            if player_overlay.isVisible():
                player_overlay.hide()
            if hasattr(player_overlay, "floating_logo") and player_overlay.floating_logo.isVisible():
                player_overlay.floating_logo.hide()
            if opponent_overlay.isVisible():
                opponent_overlay.hide()
            if preview_popup.isVisible():
                preview_popup.hide()
            if mulligan_overlay.isVisible():
                mulligan_overlay.hide()
            if deck_mull_overview.isVisible():
                deck_mull_overview.hide()
            if end_turn_timer.isVisible():
                end_turn_timer.hide()
            if quests_overlay and quests_overlay.isVisible():
                quests_overlay.hide()
            if discover_overlay.isVisible():
                discover_overlay.hide()
            if opponent_hand_overlay.isVisible():
                opponent_hand_overlay.hide()
            if opponent_secret_overlay.isVisible() or opponent_secret_overlay.popup.isVisible():
                opponent_secret_overlay.hide_all()
            if player_hand_order_overlay and player_hand_order_overlay.isVisible():
                player_hand_order_overlay.hide()
            if ai_overlay and ai_overlay.isVisible():
                ai_overlay.hide()
            if _shared_impact_popup and _shared_impact_popup.isVisible():
                _shared_impact_popup.hide_impact()
            return
            
        brawl_sup = game_state.get_brawl_support(cfg.get("brawl_overlay_mode", "auto")) if hasattr(game_state, "get_brawl_support") else None
        brawl_level = (brawl_sup or {}).get("level")

        if active and brawl_level == "OFF":
            # Desteklenmeyen Brawl: sadece sağ panel (uyarı başlığıyla) kalır, diğer her şey gizlenir
            for w in (opponent_overlay, preview_popup, mulligan_overlay, deck_mull_overview, end_turn_timer,
                      discover_overlay, opponent_hand_overlay):
                if w.isVisible():
                    w.hide()
            if quests_overlay and quests_overlay.isVisible():
                quests_overlay.hide()
            if player_hand_order_overlay and player_hand_order_overlay.isVisible():
                player_hand_order_overlay.hide()
            if ai_overlay and ai_overlay.isVisible():
                ai_overlay.hide()
            if opponent_secret_overlay.isVisible() or opponent_secret_overlay.popup.isVisible():
                opponent_secret_overlay.hide_all()
            if _shared_impact_popup and _shared_impact_popup.isVisible():
                _shared_impact_popup.hide_impact()
            if player_overlay.is_minimized:
                if player_overlay.isVisible():
                    player_overlay.hide()
            else:
                if not player_overlay.isVisible():
                    player_overlay.show()
                player_overlay.update_ui()
            return

        if active:
            is_in_game = (game_state.game_status == "IN_GAME")
            
            # Canlı Sağlık Denetimi Senkronizasyonu
            try:
                diag_file = get_writable_data_path("diagnostics_summary.json", seed_from_bundle=False)
                if os.path.exists(diag_file):
                    with open(diag_file, "r", encoding="utf-8") as f:
                        d_info = json.load(f)
                        st_ok = (d_info.get("health_status") == "EXCELLENT")
                        if hasattr(player_overlay, "health_dot"):
                            col = "#10b981" if st_ok else "#f59e0b"
                            player_overlay.health_dot.setStyleSheet(f"color: {col}; font-size: 8px; font-weight: 900; background: transparent; border: none;")
                        if hasattr(player_overlay, "floating_logo"):
                            player_overlay.floating_logo.health_ok = st_ok
            except Exception:
                pass
            
            # Ekran sınırlarının dışına taşmayı önle (Laptop / Monitör ve DPI değişimi emniyeti)
            ensure_within_screen(player_overlay, is_right_aligned=True)
            ensure_within_screen(opponent_overlay, is_right_aligned=False)

            # 1. Sağ panel (Oyuncu destesi): Deste seçimi ve maçta görünür (veya yüzen logo)
            if player_overlay.is_minimized:
                if player_overlay.isVisible():
                    player_overlay.hide()
                if hasattr(player_overlay, "floating_logo") and not player_overlay.floating_logo.isVisible():
                    player_overlay.floating_logo.show()
            else:
                if hasattr(player_overlay, "floating_logo") and player_overlay.floating_logo.isVisible():
                    player_overlay.floating_logo.hide()
                if not player_overlay.isVisible():
                    player_overlay.show()
                player_overlay.update_ui()
            
            # 2. Sol panel (Rakip takibi): Yalnızca maçtayken (IN_GAME ve mulligan bittikten sonra)
            if is_in_game and not game_state.mulligan_active:
                if not opponent_overlay.isVisible():
                    opponent_overlay.show()
                opponent_overlay.update_ui()
            else:
                if opponent_overlay.isVisible():
                    opponent_overlay.hide()
                    
            # 3. End Turn Canlı Süre Sayacı (Yalnızca tur aşamasında, mulligan değilken)
            disc_active = getattr(game_state, "discover_active", False)
            if is_in_game and not game_state.mulligan_active and game_state.turn > 0 and cfg.get("show_end_turn_timer", True):
                turn_start = game_state.turn_start_time
                is_friendly = (game_state.active_player_id == game_state.friendly_id)
                turn_timeout = getattr(game_state, "turn_timeout", 75)
                end_turn_timer.update_position(is_discover_active=disc_active)
                end_turn_timer.update_time(turn_start, is_friendly, turn_timeout)
            else:
                if end_turn_timer.isVisible():
                    end_turn_timer.hide()
                    
            # 4. Ekran Üstü Mulligan Rehberi (Kartların Üstünde Kept% | Impact ve Sol Tablo)
            mull_on_screen = cfg.get("show_mulligan_on_screen", True)
            if game_state.mulligan_active and mull_on_screen:
                state_dict = game_state.to_dict()
                mull_advice = state_dict.get("mulligan_advice", [])
                if mull_advice:
                    if not mulligan_overlay.isVisible():
                        mulligan_overlay.show()
                        mulligan_overlay.raise_()
                    mulligan_overlay.update_advice(mull_advice, has_coin=state_dict.get("has_coin", False))
                else:
                    if mulligan_overlay.isVisible():
                        mulligan_overlay.hide()
                        
                mull_overview = state_dict.get("mulligan_overview", [])
                if mull_overview:
                    deck_name = state_dict.get("player", {}).get("deck_name", "Custom Deck")
                    opp_cls = state_dict.get("opponent", {}).get("hero", {}).get("class", "")
                    mull_meta = state_dict.get("mulligan_meta", {})
                    deck_mull_overview.update_overview(deck_name, opp_cls, mull_overview, mull_meta=mull_meta)
                    if not deck_mull_overview.isVisible():
                        deck_mull_overview.show()
                        deck_mull_overview.raise_()
                else:
                    if deck_mull_overview.isVisible():
                        deck_mull_overview.hide()
            else:
                if mulligan_overlay.isVisible():
                    mulligan_overlay.hide()
                if deck_mull_overview.isVisible():
                    deck_mull_overview.hide()

            # 4.5 In-Game Discover (Keşfet) Asistanı (Kartların Altında Rozetler)
            disc_active = getattr(game_state, "discover_active", False)
            disc_start = getattr(game_state, "discover_start_time", 0.0)
            
            # Failsafe: Yalnızca aşırı zaman aşımında (80 saniye - tam bir tur süresi) Discover rozetlerini temizle
            if disc_active and disc_start > 0 and (time.time() - disc_start > 80.0):
                game_state.clear_discover_choices()
                disc_active = False

            if disc_active and is_in_game:
                state_dict = game_state.to_dict()
                disc_advice = state_dict.get("discover_advice", [])
                if disc_advice:
                    discover_overlay.update_position()
                    if not discover_overlay.isVisible():
                        discover_overlay.show()
                    discover_overlay.raise_()
                    discover_overlay.update_advice(disc_advice)
                    if not discover_hover_timer.isActive():
                        discover_hover_timer.start(80)
                else:
                    if discover_hover_timer.isActive():
                        discover_hover_timer.stop()
                    discover_overlay.hovered_idx = -1
                    player_overlay.clear_discover_hover()
                    if discover_overlay.isVisible():
                        discover_overlay.hide()
            else:
                if discover_hover_timer.isActive():
                    discover_hover_timer.stop()
                discover_overlay.hovered_idx = -1
                player_overlay.clear_discover_hover()
                if discover_overlay.isVisible():
                    discover_overlay.hide()
                    
            # 5. Görev Paneli
            if quests_overlay and quests_overlay.isVisible():
                quests_overlay.update_ui()

            # 6. Firestone Stili Oyun İçi Rakip Eli Rozetleri (Hearthstone Tahtası Üstünde)
            if is_in_game and not game_state.mulligan_active and cfg.get("show_opponent_hand_badges", True):
                opponent_hand_overlay.update_overlay()
            else:
                if opponent_hand_overlay.isVisible():
                    opponent_hand_overlay.hide()

            # 7. Rakip Secret Tahmin Rozeti ('?' Badge + Hover Aday Listesi)
            if is_in_game and not game_state.mulligan_active and cfg.get("show_secret_helper", True):
                opponent_secret_overlay.update_overlay()
            else:
                if opponent_secret_overlay.isVisible() or opponent_secret_overlay.popup.isVisible():
                    opponent_secret_overlay.hide_all()


        else:
            if player_overlay.isVisible():
                player_overlay.hide()
            if hasattr(player_overlay, "floating_logo") and player_overlay.floating_logo.isVisible():
                player_overlay.floating_logo.hide()
            if opponent_overlay.isVisible():
                opponent_overlay.hide()
            if preview_popup.isVisible():
                preview_popup.hide()
            if _shared_impact_popup and _shared_impact_popup.isVisible():
                _shared_impact_popup.hide_impact()
            if mulligan_overlay.isVisible():
                mulligan_overlay.hide()
            if deck_mull_overview.isVisible():
                deck_mull_overview.hide()
            if end_turn_timer.isVisible():
                end_turn_timer.hide()
            if quests_overlay and quests_overlay.isVisible():
                quests_overlay.hide()
            if discover_overlay.isVisible():
                discover_overlay.hide()
            if opponent_hand_overlay.isVisible():
                opponent_hand_overlay.hide()
            if opponent_secret_overlay.isVisible() or opponent_secret_overlay.popup.isVisible():
                opponent_secret_overlay.hide_all()
            if player_hand_order_overlay and player_hand_order_overlay.isVisible():
                player_hand_order_overlay.hide()

    def on_discover_hover_tick():
        if not discover_overlay.isVisible():
            if discover_overlay.hovered_idx != -1:
                discover_overlay.hovered_idx = -1
                player_overlay.clear_discover_hover()
            return
        hov = discover_overlay.get_hovered_discover_card(QCursor.pos())
        if hov and hov.get("card_id"):
            new_idx = hov["idx"]
            new_cid = hov["card_id"]
            if new_idx != discover_overlay.hovered_idx or getattr(player_overlay, "_discover_hover_cid", "") != new_cid:
                discover_overlay.hovered_idx = new_idx
                discover_overlay.update()
                player_overlay.highlight_discover_hover(new_cid, hov.get("rect"))
        else:
            if discover_overlay.hovered_idx != -1 or getattr(player_overlay, "_discover_hover_cid", ""):
                discover_overlay.hovered_idx = -1
                discover_overlay.update()
                player_overlay.clear_discover_hover()

    discover_hover_timer = QTimer(player_overlay)
    discover_hover_timer.timeout.connect(on_discover_hover_tick)
    player_overlay.discover_hover_timer = discover_hover_timer

    _hand_hover_state = {"idx": -1, "cid": ""}

    def _detect_hovered_player_hand_card(cursor_pos: QPoint, hs_rect, hand_cards: List[Dict[str, Any]], last_idx: int = -1):
        if not hand_cards or not hs_rect:
            return None
        wx, wy, ww, wh = hs_rect
        target_ratio = 16.0 / 9.0
        current_ratio = ww / max(1, wh)
        if current_ratio > target_ratio:
            game_w = wh * target_ratio
            game_h = wh
            game_x = wx + (ww - game_w) / 2.0
            game_y = wy
        else:
            game_w = ww
            game_h = ww / target_ratio
            game_x = wx
            game_y = wy + (wh - game_h) / 2.0

        cx_pos = cursor_pos.x()
        cy_pos = cursor_pos.y()
        # Bottom hand zone (plus enlarged hovered-card hysteresis zone when already locked onto a card)
        min_y = game_y + game_h * (0.54 if last_idx >= 0 else 0.79)
        if cy_pos < min_y or cy_pos > game_y + game_h * 1.01:
            return None

        ordered = sorted(hand_cards, key=lambda c: (int(c.get("pos", 99) or 99), int(c.get("entity_id", 0) or 0)))
        n = len(ordered)
        scale = game_h / 1080.0
        hand_cx = game_x + game_w * 0.468
        spacing_table = {
            1: 0.0, 2: 118.0, 3: 112.0, 4: 105.0, 5: 96.0,
            6: 86.0, 7: 76.0, 8: 67.0, 9: 60.0, 10: 54.0,
        }
        spacing = spacing_table.get(n, max(46.0, 540.0 / max(n, 1))) * scale
        start_x = hand_cx - ((n - 1) * spacing) / 2.0

        # If cursor moved up into the enlarged card preview (0.54..0.79), keep locked only within its column
        if cy_pos < game_y + game_h * 0.79:
            if 0 <= last_idx < n:
                slot_x = start_x + last_idx * spacing
                if abs(cx_pos - slot_x) <= 95.0 * scale:
                    return {"idx": last_idx, "card_id": ordered[last_idx].get("card_id", "")}
            return None

        best_idx = -1
        best_dist = 1e9
        half_hit = max(spacing * 0.56, 56.0 * scale)
        for i in range(n):
            slot_x = start_x + i * spacing
            d = abs(cx_pos - slot_x)
            if d <= half_hit and d < best_dist:
                best_dist = d
                best_idx = i
        if best_idx >= 0:
            return {"idx": best_idx, "card_id": ordered[best_idx].get("card_id", "")}
        return None

    def on_hand_hover_tick():
        if discover_overlay.isVisible() or not player_overlay.isVisible():
            if _hand_hover_state["cid"]:
                _hand_hover_state["idx"] = -1
                _hand_hover_state["cid"] = ""
                player_overlay.clear_hand_hover()
            return
        if not is_hearthstone_active(only_when_focused=True):
            if _hand_hover_state["cid"]:
                _hand_hover_state["idx"] = -1
                _hand_hover_state["cid"] = ""
                player_overlay.clear_hand_hover()
            return
        cur = QCursor.pos()
        # Never override hover when the user is mousing over the deck or opponent overlay itself
        if player_overlay.geometry().contains(cur) or (opponent_overlay.isVisible() and opponent_overlay.geometry().contains(cur)):
            return
        state = game_state.to_dict()
        if state.get("status") != "IN_GAME" or state.get("mulligan_active"):
            if _hand_hover_state["cid"]:
                _hand_hover_state["idx"] = -1
                _hand_hover_state["cid"] = ""
                player_overlay.clear_hand_hover()
            return
        hs_rect = get_hearthstone_window_rect()
        hand_cards = state.get("player", {}).get("hand_cards", [])
        hov = _detect_hovered_player_hand_card(cur, hs_rect, hand_cards, last_idx=_hand_hover_state["idx"])
        if hov and hov.get("card_id"):
            _hand_hover_state["idx"] = hov["idx"]
            if hov["card_id"] != _hand_hover_state["cid"]:
                _hand_hover_state["cid"] = hov["card_id"]
                player_overlay.highlight_hand_hover(hov["card_id"])
        else:
            if _hand_hover_state["cid"] or _hand_hover_state["idx"] != -1:
                _hand_hover_state["idx"] = -1
                _hand_hover_state["cid"] = ""
                player_overlay.clear_hand_hover()

    hand_hover_timer = QTimer(player_overlay)
    hand_hover_timer.timeout.connect(on_hand_hover_tick)
    hand_hover_timer.start(85)
    player_overlay.hand_hover_timer = hand_hover_timer

    on_tick()

    timer = QTimer(player_overlay)
    timer.timeout.connect(on_tick)
    timer.start(250)
    
    player_overlay.timer = timer

    # Windows System Tray ("Gizli Simgeler") ikonu ve sağ tık menüsü
    _tray_icon = _setup_system_tray(app, player_overlay)
    app._topstone_tray = _tray_icon

    app.exec()


_SHARED_UPDATER = None


def get_shared_updater():
    global _SHARED_UPDATER
    if _SHARED_UPDATER is None:
        from src.utils.updater import AutoUpdater
        _SHARED_UPDATER = AutoUpdater()
    return _SHARED_UPDATER


def _setup_system_tray(app: QApplication, player_overlay: PlayerDeckOverlay) -> Optional[QSystemTrayIcon]:
    """Creates a Windows System Tray icon so users can see Topstone running and exit cleanly."""
    try:
        from src.utils.updater import APP_VERSION
    except Exception:
        APP_VERSION = "1.3.3"

    ico_path = get_asset_path("topstone.ico")
    if not os.path.exists(ico_path):
        ico_path = get_asset_path("topstone_logo.png")
    app_icon = QIcon(ico_path) if os.path.exists(ico_path) else QIcon()
    if not app_icon.isNull():
        app.setWindowIcon(app_icon)

    if not QSystemTrayIcon.isSystemTrayAvailable() or app_icon.isNull():
        return None

    tray = QSystemTrayIcon(app_icon, app)
    menu = QMenu()
    menu.setWindowFlags(menu.windowFlags() | Qt.WindowStaysOnTopHint)
    menu.setAttribute(Qt.WA_TranslucentBackground, False)
    tray_menu_qss = """
        QMenu {
            background-color: #0b1120;
            color: #f8fafc;
            border: 1px solid #38bdf8;
            border-radius: 8px;
            padding: 6px;
            font-family: 'Segoe UI';
            font-size: 11px;
            font-weight: 600;
        }
        QMenu::item {
            padding: 7px 18px 7px 12px;
            border-radius: 5px;
            margin: 1px 0px;
        }
        QMenu::item:selected {
            background-color: #0284c7;
            color: #ffffff;
        }
        QMenu::item:disabled {
            color: #38bdf8;
            font-weight: 800;
            padding-top: 4px;
            padding-bottom: 5px;
        }
        QMenu::separator {
            height: 1px;
            background: #1e293b;
            margin: 5px 8px;
        }
    """
    menu.setStyleSheet(tray_menu_qss)

    def _tray_esc(txt: str) -> str:
        return str(txt or "").replace("&", "&&")

    act_header = QAction(_tray_esc(f"💎  {t('tray.header', version=APP_VERSION)}"), menu)
    act_header.setEnabled(False)
    act_settings = QAction(_tray_esc(f"⚙  {t('tray.settings')}"), menu)
    act_stats = QAction(_tray_esc(f"📊  {t('tray.stats')}"), menu)
    act_replays = QAction(_tray_esc(f"🎬  {t('tray.replays')}"), menu)

    streamer_menu = QMenu("🎥  Streamer Mode", menu)
    streamer_menu.setWindowFlags(streamer_menu.windowFlags() | Qt.WindowStaysOnTopHint)
    streamer_menu.setAttribute(Qt.WA_TranslucentBackground, False)
    streamer_menu.setStyleSheet(tray_menu_qss)
    act_obs_studio = QAction(_tray_esc("🎥  Open OBS Studio..."), streamer_menu)
    act_obs = QAction(_tray_esc(f"📋  {t('tray.copy_obs')}"), streamer_menu)
    streamer_menu.addAction(act_obs_studio)
    streamer_menu.addAction(act_obs)

    act_update = QAction("", menu)
    act_update.setVisible(False)
    act_exit = QAction(_tray_esc(f"⏻  {t('tray.exit')}"), menu)

    menu.addAction(act_header)
    menu.addSeparator()
    menu.addAction(act_settings)
    menu.addAction(act_stats)
    menu.addAction(act_replays)
    menu.addMenu(streamer_menu)
    menu.addAction(act_update)
    menu.addSeparator()
    menu.addAction(act_exit)

    updater = get_shared_updater()

    def _refresh_tray_texts():
        tray.setToolTip(t("tray.tooltip", version=APP_VERSION))
        act_header.setText(_tray_esc(f"💎  {t('tray.header', version=APP_VERSION)}"))
        act_settings.setText(_tray_esc(f"⚙  {t('tray.settings')}"))
        act_stats.setText(_tray_esc(f"📊  {t('tray.stats')}"))
        act_replays.setText(_tray_esc(f"🎬  {t('tray.replays')}"))
        streamer_menu.setTitle("🎥  Streamer Mode")
        act_obs_studio.setText(_tray_esc("🎥  Open OBS Studio..."))
        act_obs.setText(_tray_esc(f"📋  {t('tray.copy_obs')}"))
        if updater.update_available and updater.latest_version:
            act_update.setText(_tray_esc(f"⬆  {t('tray.install_update', version=updater.latest_version)}"))
            act_update.setVisible(True)
        else:
            act_update.setVisible(False)
        act_exit.setText(_tray_esc(f"⏻  {t('tray.exit')}"))

    def _toggle_overlay():
        if player_overlay.is_minimized:
            player_overlay.is_minimized = False
            player_overlay.show()
            player_overlay.raise_()
        else:
            player_overlay.is_minimized = True
            player_overlay.hide()

    def _copy_obs():
        try:
            from src.server import web_server as _ws
            port = getattr(_ws, "ACTIVE_WEB_PORT", 5878)
        except Exception:
            port = 5878
        cb = QApplication.clipboard()
        if cb:
            cb.setText(f"http://127.0.0.1:{port}/obs")

    def _open_stats():
        import webbrowser
        try:
            from src.server import web_server as _ws
            port = getattr(_ws, "ACTIVE_WEB_PORT", 5878)
        except Exception:
            port = 5878
        webbrowser.open(f"http://127.0.0.1:{port}/stats")

    def _open_replays():
        import webbrowser
        try:
            from src.server import web_server as _ws
            port = getattr(_ws, "ACTIVE_WEB_PORT", 5878)
        except Exception:
            port = 5878
        webbrowser.open(f"http://127.0.0.1:{port}/replays")

    def _open_obs_studio():
        import webbrowser
        try:
            from src.server import web_server as _ws
            port = getattr(_ws, "ACTIVE_WEB_PORT", 5878)
        except Exception:
            port = 5878
        webbrowser.open(f"http://127.0.0.1:{port}/obs-studio")

    def _handle_tray_update():
        if updater.update_available and updater.download_url:
            def _dl():
                if updater.download_and_apply():
                    run_on_ui_thread(lambda: QTimer.singleShot(300, app.quit))
                else:
                    _open_release_page_if_unverified(updater)
            threading.Thread(target=_dl, daemon=True).start()
        else:
            def _chk():
                updater._check_sync(on_update_found=lambda info: run_on_ui_thread(lambda: (
                    act_update.setText(t("tray.install_update", version=info["version"])),
                    tray.showMessage("Topstone", t("settings.update_ready", version=info["version"])),
                )))
                if updater.last_check_ok is False:
                    run_on_ui_thread(lambda: tray.showMessage("Topstone", t("settings.update_check_failed")))
                elif not updater.update_available:
                    run_on_ui_thread(lambda: tray.showMessage("Topstone", t("settings.up_to_date", version=APP_VERSION)))
            threading.Thread(target=_chk, daemon=True).start()

    def _exit_app():
        tray.hide()
        app.quit()

    act_settings.triggered.connect(player_overlay._open_settings)
    act_stats.triggered.connect(_open_stats)
    act_replays.triggered.connect(_open_replays)
    act_obs_studio.triggered.connect(_open_obs_studio)
    act_obs.triggered.connect(_copy_obs)
    act_update.triggered.connect(_handle_tray_update)
    act_exit.triggered.connect(_exit_app)

    def _on_bg_update_found(info):
        ver = info.get("version", "")
        if not ver:
            return
        run_on_ui_thread(lambda: (
            act_update.setText(_tray_esc(f"⬆  {t('tray.install_update', version=ver)}")),
            act_update.setVisible(True),
            player_overlay.set_update_available(ver),
            tray.showMessage("Topstone", t("settings.update_ready", version=ver)),
        ))

    def _on_tray_menu_show():
        global _tray_menu_open
        _tray_menu_open = True
        menu.raise_()

    def _on_tray_menu_hide():
        global _tray_menu_open
        _tray_menu_open = False

    menu.aboutToShow.connect(_on_tray_menu_show)
    menu.aboutToHide.connect(_on_tray_menu_hide)

    updater.check_in_background(on_update_found=_on_bg_update_found)
    periodic_upd_timer = QTimer(player_overlay)
    periodic_upd_timer.timeout.connect(lambda: updater.check_in_background(on_update_found=_on_bg_update_found) if not updater.update_available else None)
    periodic_upd_timer.start(15 * 60 * 1000)
    player_overlay._periodic_upd_timer = periodic_upd_timer
    tray.activated.connect(lambda reason: _open_on_tray(reason))

    def _open_on_tray(reason):
        if reason in (QSystemTrayIcon.DoubleClick, QSystemTrayIcon.Trigger):
            player_overlay._open_settings()

    # Keep language live-synced if user switches language in SettingsDialog
    orig_retranslate = player_overlay.retranslate_ui
    def _retranslate_with_tray():
        orig_retranslate()
        try:
            pack_overlay.retranslate_ui()
        except Exception:
            pass
        _refresh_tray_texts()
    player_overlay.retranslate_ui = _retranslate_with_tray

    _refresh_tray_texts()
    tray.setContextMenu(menu)
    app.aboutToQuit.connect(tray.hide)
    tray.show()
    return tray
