import os
import time
import ctypes
from ctypes import wintypes
import threading
from typing import Optional, List, Dict, Any
from src.engine.screen_ocr import ScreenDeckRecognizer

user32 = ctypes.windll.user32

class ScreenDeckWatcher(threading.Thread):
    """
    Hearthstone deste seçim ekranında (menüdeyken) kullanıcının ekrandaki
    deste kutularına tıklamasını algılayarak desteyi maça girmeden önce
    anında seçili deste olarak güncelleyen arka plan dinleyicisi.
    Windows Yerel OCR motoru ile desteklenen hibrit optik tanıma sistemi sayesinde,
    kullanıcı deste silse veya eklese dahi ekrandaki gerçek deste adını bularak
    asla deste sırasını karıştırmaz.
    """
    def __init__(self, game_state, logs_dir: str):
        super().__init__(daemon=True)
        self.game_state = game_state
        self.logs_dir = logs_dir
        self.running = True
        self.last_lbutton = False
        self.current_page = 0 # 0: Page 1 (9 decks), 1: Page 2
        self.decks_cache = []
        self.last_cache_time = 0.0
        self.recognizer = ScreenDeckRecognizer()

    def _get_ordered_decks(self) -> List[Dict[str, Any]]:
        now = time.time()
        if not self.decks_cache or (now - self.last_cache_time) > 5.0:
            try:
                from main import get_all_decks
                self.decks_cache = list(get_all_decks(self.logs_dir))
                self.last_cache_time = now
            except Exception:
                pass
        return self.decks_cache

    def run(self):
        point = wintypes.POINT()
        while self.running:
            try:
                # SADECE 'Choose Your Deck' (TOURNAMENT) ekranındayken dinle
                # Ana menü (HUB), Koleksiyon (COLLECTIONMANAGER) veya maç içi (GAMEPLAY) sırasında tıklamaları yok say
                mode = getattr(self.game_state, "screen_mode", "HUB")
                if mode != "TOURNAMENT" or getattr(self.game_state, "game_status", "WAITING") == "IN_GAME":
                    self.current_page = 0
                    time.sleep(0.15)
                    continue

                # Sol fare tuşu durumu (VK_LBUTTON = 0x01)
                state = user32.GetAsyncKeyState(0x01)
                is_pressed = (state & 0x8000) != 0

                if is_pressed and not self.last_lbutton:
                    # Tuşa yeni basıldı (Click olayı)
                    user32.GetCursorPos(ctypes.byref(point))
                    x, y = point.x, point.y

                    screen_w = user32.GetSystemMetrics(0)
                    screen_h = user32.GetSystemMetrics(1)

                    if screen_w > 0 and screen_h > 0:
                        # Sayfa değiştirme butonları kontrolü (Sağ Ok Burn Mage ile ASLA çakışmaz)
                        if (0.575 * screen_w <= x <= 0.615 * screen_w) and (0.430 * screen_h <= y <= 0.510 * screen_h):
                            self.current_page = 1
                            time.sleep(0.20)
                        elif (0.135 * screen_w <= x <= 0.175 * screen_w) and (0.430 * screen_h <= y <= 0.510 * screen_h):
                            self.current_page = 0
                            time.sleep(0.20)
                        # 3x3 Deste tablosu kontrolü
                        elif (0.190 * screen_w <= x <= 0.565 * screen_w) and (0.200 * screen_h <= y <= 0.720 * screen_h):
                            # Sütun belirleme
                            if x < 0.315 * screen_w:
                                col = 0
                                col_x1, col_x2 = 0.190, 0.315
                            elif x < 0.440 * screen_w:
                                col = 1
                                col_x1, col_x2 = 0.315, 0.440
                            else:
                                col = 2
                                col_x1, col_x2 = 0.440, 0.565

                            # Satır belirleme
                            if y < 0.365 * screen_h:
                                row = 0
                                row_y1, row_y2 = 0.200, 0.365
                            elif y < 0.540 * screen_h:
                                row = 1
                                row_y1, row_y2 = 0.365, 0.540
                            else:
                                row = 2
                                row_y1, row_y2 = 0.540, 0.720

                            slot_idx = (row * 3) + col
                            decks = self._get_ordered_decks()
                            matched_deck = None

                            # 1. Tıklanan slot kutucuğundan görsel OCR oku
                            try:
                                slot_bytes = self.recognizer.grab_screen_bytes(
                                    int(col_x1 * screen_w), int(row_y1 * screen_h),
                                    int((col_x2 - col_x1) * screen_w), int((row_y2 - row_y1) * screen_h)
                                )
                                if slot_bytes:
                                    slot_text = self.recognizer.recognize_text(slot_bytes)
                                    matched_deck = self.recognizer.match_deck(slot_text, decks, min_ratio=0.60)
                            except Exception:
                                pass

                            # 2. Eğer slot OCR yetersiz kaldıysa, sağdaki kahraman başlığı alanını oku
                            if not matched_deck:
                                time.sleep(0.12)
                                try:
                                    hero_bytes = self.recognizer.grab_screen_bytes(
                                        int(0.60 * screen_w), int(0.58 * screen_h),
                                        int(0.24 * screen_w), int(0.12 * screen_h)
                                    )
                                    if hero_bytes:
                                        hero_text = self.recognizer.recognize_text(hero_bytes)
                                        matched_deck = self.recognizer.match_deck(hero_text, decks, min_ratio=0.60)
                                except Exception:
                                    pass

                            if matched_deck:
                                self.game_state.set_deck(matched_deck["name"], matched_deck["cards"], matched_deck.get("deckstring", ""))
                                print(f"[MenuClick] Ekrandaki deste OCR ile kesinleşti: {matched_deck['name']} (Slot {row},{col})")
                                time.sleep(0.20)

                self.last_lbutton = is_pressed
                time.sleep(0.04) # 40ms akıcı dinleme
            except Exception:
                time.sleep(0.1)

                self.last_lbutton = is_pressed
                time.sleep(0.04) # 40ms akıcı dinleme
            except Exception:
                time.sleep(0.1)
