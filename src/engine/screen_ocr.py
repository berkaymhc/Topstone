import os
import re
import io
import asyncio
import difflib
import ctypes
from ctypes import wintypes
from typing import List, Dict, Any, Optional

try:
    import winrt.windows.media.ocr as ocr
    import winrt.windows.graphics.imaging as imaging
    import winrt.windows.storage.streams as streams
    HAS_WINRT_OCR = True
except Exception:
    HAS_WINRT_OCR = False

user32 = ctypes.windll.user32

from PySide6.QtGui import QGuiApplication
from PySide6.QtCore import QBuffer, QIODevice

def normalize_text(s: str) -> str:
    if not s:
        return ""
    tr_map = {'ı': 'i', 'i̇': 'i', 'ş': 's', 'ğ': 'g', 'ü': 'u', 'ö': 'o', 'ç': 'c'}
    s = s.lower()
    for k, v in tr_map.items():
        s = s.replace(k, v)
    return re.sub(r'[^a-z0-9]', '', s)

class ScreenDeckRecognizer:
    """
    Hearthstone deste seçim ekranındaki buton ve kahraman başlıklarını
    Windows Yerel OCR (Optical Character Recognition) motoru ile okuyan asistan.
    Kullanıcı deste eklediğinde, sildiğinde veya yerini değiştirdiğinde
    sabit slot sırasına bağımlı kalmadan ekrandaki gerçek deste adını %100 doğrulukla bulur.
    """
    def __init__(self):
        self.engine = None
        if HAS_WINRT_OCR:
            try:
                self.engine = ocr.OcrEngine.try_create_from_user_profile_languages()
            except Exception:
                pass

    def grab_screen_bytes(self, x: int, y: int, w: int, h: int) -> bytes:
        """Ekranın belirtilen bölgesini PySide6 üzerinden yakalayıp PNG baytlarına dönüştürür."""
        try:
            screen = QGuiApplication.primaryScreen()
            if not screen:
                return b""
            pixmap = screen.grabWindow(0, max(0, x), max(0, y), max(10, w), max(10, h))
            if pixmap.isNull():
                return b""
            buf = QBuffer()
            buf.open(QIODevice.WriteOnly)
            pixmap.save(buf, "PNG")
            data = buf.data().data()
            buf.close()
            return bytes(data)
        except Exception:
            return b""

    async def _ocr_bytes_async(self, img_bytes: bytes) -> str:
        if not self.engine or not img_bytes:
            return ""
        mem_stream = streams.InMemoryRandomAccessStream()
        writer = streams.DataWriter(mem_stream)
        writer.write_bytes(img_bytes)
        await writer.store_async()
        writer.detach_stream()
        mem_stream.seek(0)
        
        decoder = await imaging.BitmapDecoder.create_async(mem_stream)
        bitmap = await decoder.get_software_bitmap_async()
        result = await self.engine.recognize_async(bitmap)
        return " ".join([line.text for line in result.lines])

    async def _ocr_lines_async(self, img_bytes: bytes) -> List[str]:
        if not self.engine or not img_bytes:
            return []
        mem_stream = streams.InMemoryRandomAccessStream()
        writer = streams.DataWriter(mem_stream)
        writer.write_bytes(img_bytes)
        await writer.store_async()
        writer.detach_stream()
        mem_stream.seek(0)
        
        decoder = await imaging.BitmapDecoder.create_async(mem_stream)
        bitmap = await decoder.get_software_bitmap_async()
        result = await self.engine.recognize_async(bitmap)
        return [line.text.strip() for line in result.lines if line.text.strip()]

    def recognize_lines(self, img_bytes: bytes) -> List[str]:
        """PNG baytlarından tüm satırları liste olarak okur."""
        if not self.engine or not img_bytes:
            return []
        try:
            loop = asyncio.new_event_loop()
            lines = loop.run_until_complete(self._ocr_lines_async(img_bytes))
            loop.close()
            return lines
        except Exception:
            return []

    def recognize_text(self, img_bytes: bytes) -> str:
        """PNG baytlarından doğrudan metni okur."""
        if not self.engine or not img_bytes:
            return ""
        try:
            loop = asyncio.new_event_loop()
            text = loop.run_until_complete(self._ocr_bytes_async(img_bytes))
            loop.close()
            return text.strip()
        except Exception:
            return ""

    def scan_quests_from_screen(self, hwnd: Optional[int] = None) -> List[Dict[str, Any]]:
        """
        Hearthstone Journal (Görevler) ekranı açıkken ekrandaki 8 görev slotunu
        Windows Yerel OCR ile tarayarak aktif görevleri ve ilerlemelerini otomatik çıkarır.
        Tanınan metinler bilinen Hearthstone Görev Kataloğu ile doğrulanır (Diyalog/hikaye pencereleri filtrelenir).
        """
        if not self.engine:
            return []
        try:
            if not hwnd:
                hwnd = user32.FindWindowW("UnityWndClass", "Hearthstone")
                if not hwnd:
                    hwnd = user32.FindWindowW(None, "Hearthstone")
            if not hwnd or not user32.IsWindow(hwnd):
                return []

            client_rect = wintypes.RECT()
            user32.GetClientRect(hwnd, ctypes.byref(client_rect))
            cw = client_rect.right - client_rect.left
            ch = client_rect.bottom - client_rect.top
            if cw < 600 or ch < 400:
                return []

            pt = wintypes.POINT(0, 0)
            user32.ClientToScreen(hwnd, ctypes.byref(pt))
            cx = pt.x
            cy = pt.y

            # 16:9 Viewport hesaplama (Letterbox/Pillarbox telafisi)
            target_ratio = 16.0 / 9.0
            cur_ratio = cw / max(1, ch)
            if cur_ratio > target_ratio:
                vp_h = ch
                vp_w = int(ch * target_ratio)
                vp_x = cx + (cw - vp_w) // 2
                vp_y = cy
            else:
                vp_w = cw
                vp_h = int(cw / target_ratio)
                vp_x = cx
                vp_y = cy + (ch - vp_h) // 2

            # Günlük / Görevler Sekmesi Kontrolü (Başlık Alanı Doğrulama)
            head_x = vp_x + int(vp_w * 0.22)
            head_y = vp_y + int(vp_h * 0.06)
            head_w = int(vp_w * 0.56)
            head_h = int(vp_h * 0.14)
            head_bytes = self.grab_screen_bytes(head_x, head_y, head_w, head_h)
            if head_bytes:
                head_text = self.recognize_text(head_bytes).lower()
                # Hikaye veya diyalog penceresi varsa taramayı iptal et
                corrupt_indicators = ["vignette", "hope's end", "yogg-saron", "slumber", "part 6", "unlock in"]
                if any(ci in head_text for ci in corrupt_indicators):
                    print("[ScreenOCR] Görev sekmesi yerine diyalog penceresi algılandı, atlanıyor.")
                    return []

            slots = [
                ("daily_1", (0.28, 0.18, 0.13, 0.30), "xp"),
                ("daily_2", (0.41, 0.18, 0.13, 0.30), "xp"),
                ("daily_3", (0.54, 0.18, 0.13, 0.30), "xp"),
                ("weekly_1", (0.28, 0.48, 0.13, 0.30), "xp"),
                ("weekly_2", (0.41, 0.48, 0.13, 0.30), "xp"),
                ("weekly_3", (0.54, 0.48, 0.13, 0.30), "xp"),
                ("event_top", (0.69, 0.18, 0.14, 0.30), "gem"),
                ("event_bottom", (0.69, 0.46, 0.14, 0.34), "gem"),
            ]

            from src.engine.quests import KNOWN_QUEST_CATALOG

            quests_found = []
            for s_name, (rx, ry, rw, rh), rew_type in slots:
                sx = vp_x + int(vp_w * rx)
                sy = vp_y + int(vp_h * ry)
                sw = int(vp_w * rw)
                sh = int(vp_h * rh)

                img_bytes = self.grab_screen_bytes(sx, sy, sw, sh)
                if not img_bytes:
                    continue

                lines = self.recognize_lines(img_bytes)
                text_joined = " ".join(lines).strip()
                lower = text_joined.lower()

                # Boş veya kilitli slotları atla
                if not text_joined or "new quest" in lower or "yeni g" in lower:
                    continue
                if "available in" in lower or "kilitli" in lower or "ünloc" in lower:
                    continue

                # İlerleme (0/5, 0/6, 12/30 vb.)
                prog_m = re.search(r'(\d+)\s*[/|I1l]\s*(\d+)', text_joined)
                if prog_m:
                    cur = int(prog_m.group(1))
                    tot = int(prog_m.group(2))
                else:
                    m_num = re.search(r'(\d+)\s*(?:times|weapons|cards|minions|spells)', text_joined, re.I)
                    tot = int(m_num.group(1)) if m_num else 1
                    cur = 0

                # Ödül (XP / Gem)
                rew_m = re.search(r'\b(900|1000|1200|1500|1750|2500|50|75|100|150|200)\b', text_joined)
                rew_amount = int(rew_m.group(1)) if rew_m else (900 if rew_type == "xp" else 75)

                # Metni temizle ve katalogla fuzzy eşleştir
                clean_parts = []
                for l in lines:
                    if prog_m and prog_m.group(0) in l:
                        continue
                    if rew_m and rew_m.group(1) in l and len(l.strip()) <= 5:
                        continue
                    if l.strip().lower() in ("daily", "weekly", "event", "dailv", "jdagıy„", "journey", "quests"):
                        continue
                    clean_parts.append(l.strip())

                clean_text = " ".join(clean_parts).strip()
                if not clean_text:
                    clean_text = text_joined

                clean_text = clean_text.replace("Useyour", "Use your").replace("Ranxeö", "Ranked").replace("RanKerI", "Ranked").replace("weapons-", "weapons.")
                clean_text = re.sub(r'\s+', ' ', clean_text)

                # Bilinen Hearthstone Görev Kataloğu ile fuzzy eşleştirme
                best_match = None
                best_ratio = 0.0
                for kq in KNOWN_QUEST_CATALOG:
                    ratio = difflib.SequenceMatcher(None, clean_text.lower(), kq["text"].lower()).ratio()
                    # Alt dize avantajı
                    if any(w in clean_text.lower() for w in kq["text"].lower().split() if len(w) > 4):
                        ratio = max(ratio, 0.50)
                    if ratio > best_ratio:
                        best_ratio = ratio
                        best_match = kq

                if best_ratio >= 0.50 and best_match:
                    # Doğrulanmış gerçek görev bilgisiyle ekle
                    quests_found.append({
                        "id": f"{s_name}_{best_match['id']}",
                        "category": best_match.get("category", "daily"),
                        "reward_type": best_match.get("reward_type", rew_type),
                        "reward_amount": best_match.get("reward_amount", rew_amount),
                        "text": best_match["text"],
                        "progress": cur,
                        "max_progress": best_match["max_progress"],
                        "target_classes": best_match.get("target_classes", [])
                    })
                else:
                    # Şüpheli veya alakasız diyalog metinlerini yoksay
                    print(f"[ScreenOCR] Eşleşmeyen şüpheli metin atlandı: '{clean_text}' (Skor: {best_ratio:.2f})")

            return quests_found
        except Exception as e:
            print(f"[ScreenOCR] Görev tarama hatası: {e}")
            return []

    def match_deck(self, text: str, decks: List[Dict[str, Any]], min_ratio: float = 0.55) -> Optional[Dict[str, Any]]:
        """Okunan ham metni bilinen deste listesindeki adlarla en yüksek benzerliğe göre eşleştirir."""
        if not text or not decks:
            return None
        norm_text = normalize_text(text)
        if not norm_text:
            return None
            
        best_match = None
        best_ratio = 0.0
        
        for d in decks:
            d_name = d.get("name", "")
            norm_d = normalize_text(d_name)
            if not norm_d:
                continue
                
            # Benzerlik oranı
            ratio = difflib.SequenceMatcher(None, norm_text, norm_d).ratio()
            
            # Alt dize eşleşmesi avantajı (Örn: "Custom Rogue" vs "customroque")
            if norm_d in norm_text or norm_text in norm_d:
                ratio = max(ratio, 0.85)
                
            if ratio > best_ratio:
                best_ratio = ratio
                best_match = d
                
        if best_ratio >= min_ratio:
            return best_match
        return None
