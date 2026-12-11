import os
import time
import json
import threading
import ctypes
from ctypes import wintypes
from typing import Dict, Any, Optional
from src.utils.atomic_io import atomic_write_json

user32 = ctypes.windll.user32

class TopstoneInspector(threading.Thread):
    """
    Topstone Canlı İzleme, Telemetri, Hata Tespit ve Doktor (Flight Recorder) Motoru.
    Kullanıcı canlı Hearthstone oynarken sistemi 360 derece kesintisiz denetler:
    - Log akış gecikmesi ve oturum sağlığı,
    - Deste senkronizasyonu (30 kartın tamlığı, fiziksel zone=DECK ile hafıza uyumu),
    - Kalan mana kristali ile Discover/Kart tavsiyesi tutarlılığı (0 manada 'bu tur oynanabilir' denmez),
    - El ve mezarlıktaki 'Bilinmeyen Kart' kalıntılarını anında tespit ve onarım,
    - Bitmiş görevlerin (Quests) HUD'dan gizlenmesi kontrolü,
    - Ekran çözünürlüğü ve panel taşmaları,
    - Tüm anomalileri 'data/topstone_doctor.log' dosyasına ayrıntılı raporlar.
    """
    def __init__(self, game_state, logs_dir: Optional[str] = None):
        super().__init__(daemon=True)
        from src.utils.paths import detect_hearthstone_logs_path, get_writable_data_path

        self.game_state = game_state
        self.logs_dir = logs_dir or detect_hearthstone_logs_path()
        self.running = True
        
        self.diagnostics_file = get_writable_data_path("diagnostics_summary.json", seed_from_bundle=False)
        os.makedirs(os.path.dirname(self.diagnostics_file), exist_ok=True)
        
        self.log_file = get_writable_data_path("diagnostics.log", seed_from_bundle=False)
        self.doctor_log_file = get_writable_data_path("topstone_doctor.log", seed_from_bundle=False)
        self.last_check_time = 0.0
        # Same tag+message is written at most once per DOCTOR_LOG_REPEAT_SEC (the loop runs every 2 s
        # and used to write hundreds of identical lines per minute).
        self._last_doctor_lines: Dict[str, tuple] = {}
        self._st_cache: Optional[Dict[str, Any]] = None
        
        self.health_status = "EXCELLENT"
        self.stats = {
            "checks_run": 0,
            "anomalies_detected": 0,
            "auto_healed": 0,
            "deck_sync_pct": 100.0,
            "last_latency_ms": 12,
            "hs_window_info": "1920x1080",
            "available_mana": 1,
            "unknown_cards_found": 0,
            "active_quests": 0
        }

    DOCTOR_LOG_REPEAT_SEC = 300.0
    DOCTOR_LOG_MAX_BYTES = 1024 * 1024

    def doctor_log(self, tag: str, message: str, context: Optional[Dict[str, Any]] = None):
        """Uçuş kara kutusu stili detaylı zaman damgalı doktor günlüğü kaydeder."""
        now = time.time()
        prev = self._last_doctor_lines.get(tag)
        repeats = 0
        if prev and prev[0] == message:
            if now - prev[1] < self.DOCTOR_LOG_REPEAT_SEC:
                self._last_doctor_lines[tag] = (message, prev[1], prev[2] + 1)
                return
            repeats = prev[2]
        self._last_doctor_lines[tag] = (message, now, 0)
        now_str = time.strftime("%Y-%m-%d %H:%M:%S")
        ctx_str = f" | CTX: {json.dumps(context, ensure_ascii=False)}" if context else ""
        rep_str = f" (x{repeats} tekrar bastırıldı)" if repeats else ""
        line = f"[{now_str}] [{tag}] {message}{ctx_str}{rep_str}\n"
        try:
            if os.path.exists(self.doctor_log_file) and os.path.getsize(self.doctor_log_file) > self.DOCTOR_LOG_MAX_BYTES:
                os.replace(self.doctor_log_file, self.doctor_log_file + ".1")
            with open(self.doctor_log_file, "a", encoding="utf-8") as f:
                f.write(line)
        except Exception:
            pass

    def _state_dict(self) -> Dict[str, Any]:
        """to_dict() builds the full card views; compute it once per diagnostics cycle."""
        if self._st_cache is None:
            self._st_cache = self.game_state.to_dict()
        return self._st_cache

    def log_event(self, level: str, category: str, message: str):
        entry = {
            "time": time.strftime("%H:%M:%S"),
            "level": level,
            "category": category,
            "message": message
        }
        try:
            with open(self.log_file, "a", encoding="utf-8") as f:
                f.write(f"[{entry['time']}] [{level}] [{category}] {message}\n")
        except Exception:
            pass

    def inspect_logs_health(self) -> Dict[str, Any]:
        """Log dosyalarının canlı güncellenme sıklığını ve aktif oturumu kontrol eder."""
        now = time.time()
        res = {"status": "OK", "latency_ms": 15, "active_file": "Power.log"}
        
        try:
            session_dirs = [d for d in os.listdir(self.logs_dir) if d.startswith("Hearthstone_")]
            if not session_dirs:
                return {"status": "WARNING", "message": "Hearthstone oturum klasörü bulunamadı."}
            session_dirs.sort(reverse=True)
            active_session = os.path.join(self.logs_dir, session_dirs[0])
            
            p_log = os.path.join(active_session, "Power.log")
            if os.path.exists(p_log):
                mtime = os.path.getmtime(p_log)
                diff = now - mtime
                latency = int(diff * 1000)
                res["latency_ms"] = max(5, latency)
                if diff > 15.0 and getattr(self.game_state, "game_status", "") == "IN_GAME":
                    res["status"] = "STALLED"
                    res["message"] = f"Power.log akışı {int(diff)} saniyedir duraksadı."
            else:
                res["status"] = "MISSING"
                res["message"] = "Power.log dosyası henüz oluşmadı."
        except Exception as e:
            res["status"] = "ERROR"
            res["message"] = str(e)
            
        return res

    def inspect_deck_sync(self) -> Dict[str, Any]:
        """Destedeki kalan, eldeki ve oynanan kartların toplamının 30 kartla uyuşmasını denetler."""
        st = self._state_dict()
        p = st.get("player", {})
        gs = self.game_state
        in_hand = p.get("in_hand", [])
        other = p.get("other", [])

        with gs.lock:
            initial = dict(getattr(gs, "initial_deck", {}) or {})
            rem_total = sum((getattr(gs, "remaining_deck", {}) or {}).values())
            status = getattr(gs, "game_status", st.get("status"))
            mulligan = bool(getattr(gs, "mulligan_active", False))
            phys_deck = getattr(gs, "friendly_deck_count", None)

        # Brawl / Battlegrounds / hero mode / no deck selected: nothing to compare against.
        # (Previously an empty deck counted as "30" here, so the heal fired every 2 s forever.)
        if not initial:
            return {"status": "OK", "message": "Sabit deste yok (dinamik mod)."}
        init_total = sum(initial.values())

        # Oyun içi değilken tam başlangıç destesi olmalı
        if status in ("WAITING", "MATCH_OVER"):
            if rem_total != init_total:
                # Only restore the deck counts. The old full reset_deck_on_match_end() also flipped
                # WAITING -> MATCH_OVER and wiped the opponent's played cards on the post-game screen.
                with gs.lock:
                    if gs.game_status in ("WAITING", "MATCH_OVER") and gs.initial_deck:
                        gs.remaining_deck = dict(gs.initial_deck)
                        gs.deck_created_cards.clear()
                gs.notify()
                self.stats["auto_healed"] += 1
                self.doctor_log("DOCTOR_HEAL", f"Deste maç dışında eksik kalmıştı ({rem_total}/{init_total}), tam haline getirildi.")
                return {"status": "HEALED", "message": f"Deste {init_total}/{init_total}'a otomatik eşitlendi."}
            return {"status": "OK", "message": f"Deste hazır ({init_total}/{init_total} kart)."}

        # Mulligan sırasında deste/el sayıları geçici olarak tutarsızdır (kartlar destede-elde yer değiştirir).
        if mulligan:
            return {"status": "OK", "message": "Mulligan sürüyor."}

        # Maç içindeyken (IN_GAME): fiziksel yetkili deste sayısı ile karşılaştır
        if phys_deck is not None and phys_deck > 0 and abs(rem_total - phys_deck) > 2:
            self.doctor_log("ANOMALY_DECK", f"Deste takip farkı: Hesaplanan={rem_total}, Fiziksel={phys_deck}")
            if hasattr(gs, "note_brawl_deck_sync"):
                gs.note_brawl_deck_sync(False)
            return {
                "status": "DESYNC", 
                "message": f"Deste kart farkı: Tracker={rem_total}, Oyun Motoru={phys_deck}"
            }
            
        if hasattr(gs, "note_brawl_deck_sync") and phys_deck is not None:
            gs.note_brawl_deck_sync(True)
        sync_pct = 100.0 if init_total == 0 else round((min(rem_total + len(in_hand) + len(other), init_total) / init_total) * 100, 1)
        self.stats["deck_sync_pct"] = sync_pct
        return {"status": "OK", "message": f"Deste senkronize (%{sync_pct} tamlık)."}

    def inspect_mana_and_discover(self) -> Dict[str, Any]:
        """Kullanıcının güncel manası ile Discover tavsiyelerinin tutarlılığını denetler."""
        st = self._state_dict()
        avail_mana = st.get("available_mana", 1)
        self.stats["available_mana"] = avail_mana
        
        disc_active = st.get("discover_active", False)
        disc_advice = st.get("discover_advice", [])
        
        if disc_active and disc_advice:
            for da in disc_advice:
                cost = da.get("cost", 0)
                tags = da.get("tags", [])
                # Mana 0 iken veya cost > avail_mana iken 'Bu Tur Oynanabilir' olamaz!
                if "Bu Tur Oynanabilir" in tags:
                    if avail_mana < cost or (avail_mana == 0 and cost > 0):
                        self.stats["anomalies_detected"] += 1
                        self.doctor_log("ANOMALY_MANA", f"Hatalı Discover Etiketi tespit edildi: Kart={da.get('name')} (Cost: {cost}) ama Kalan Mana: {avail_mana}")
                        # Kendini onar
                        tags.remove("Bu Tur Oynanabilir")
                        tags.append("Mana Yetersiz (Sonraki Turlar)")
                        self.stats["auto_healed"] += 1
                        return {"status": "HEALED", "message": "Discover tavsiyesi güncel manaya göre düzeltildi."}
                        
        return {"status": "OK", "available_mana": avail_mana}

    def inspect_cards_integrity(self) -> Dict[str, Any]:
        """El ve Other listesinde adı çözülememiş 'Bilinmeyen Kart' var mı denetler."""
        st = self._state_dict()
        p = st.get("player", {})
        in_hand = p.get("in_hand", [])
        other = p.get("other", [])
        
        unknown_hand = [c for c in in_hand if c.get("name") in ("Bilinmeyen Kart", "", None) or "UNKNOWN" in str(c.get("name"))]
        unknown_other = [c for c in other if c.get("name") in ("Bilinmeyen Kart", "", None) or "UNKNOWN" in str(c.get("name"))]
        
        total_unknown = len(unknown_hand) + len(unknown_other)
        self.stats["unknown_cards_found"] = total_unknown
        
        if total_unknown > 0:
            self.doctor_log("ANOMALY_CARD", f"İsmi çözülememiş kart tespit edildi: Elde={len(unknown_hand)}, Mezarda={len(unknown_other)}")
            # Çözüm: GameState içindeki update_entity_card ile kimlikleri tetikle
            for uh in unknown_hand:
                cid = uh.get("card_id")
                if cid:
                    cinfo = self.game_state.card_db.get_by_id(cid)
                    if cinfo and cinfo.get("name"):
                        self.game_state.update_entity_card(uh.get("entity_id", 0), cid, cinfo["name"])
                        self.stats["auto_healed"] += 1
            return {"status": "WARNING", "message": f"{total_unknown} kart ismi bekleniyor."}
            
        return {"status": "OK", "unknown_count": 0}

    def inspect_quests_integrity(self) -> Dict[str, Any]:
        """Bitmiş görevlerin HUD listesinde gizlenip gizlenmediğini denetler."""
        quests = getattr(self.game_state, "quests_mgr", None)
        if quests:
            active_q = quests.get_active_quests()
            completed_cnt = quests.get_completed_count()
            self.stats["active_quests"] = len(active_q)
            return {"status": "OK", "active": len(active_q), "completed_hidden": completed_cnt}
        return {"status": "OK"}

    def inspect_screen_geometry(self) -> Dict[str, Any]:
        """Hearthstone pencere boyutu, çözünürlük ve ekrandan taşma durumunu denetler."""
        screen_w = user32.GetSystemMetrics(0)
        screen_h = user32.GetSystemMetrics(1)
        
        hwnd = user32.FindWindowW("UnityWndClass", "Hearthstone")
        if not hwnd:
            return {"status": "NO_WINDOW", "message": "Hearthstone penceresi bulunamadı."}
            
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        
        self.stats["hs_window_info"] = f"{w}x{h} (Ekran: {screen_w}x{screen_h})"
        if w < 800 or h < 600:
            return {"status": "WARNING", "message": f"Pencere çok küçük ({w}x{h})."}
            
        return {"status": "OK", "resolution": f"{w}x{h}", "fullscreen": (w >= screen_w and h >= screen_h)}

    def run_full_diagnostics(self) -> Dict[str, Any]:
        """Tüm denetimleri çalıştırıp canlı teşhis özeti üretir."""
        self.stats["checks_run"] += 1
        self._st_cache = None

        log_res = self.inspect_logs_health()
        deck_res = self.inspect_deck_sync()
        mana_res = self.inspect_mana_and_discover()
        card_res = self.inspect_cards_integrity()
        quest_res = self.inspect_quests_integrity()
        geom_res = self.inspect_screen_geometry()
        
        anomalies = []
        if log_res.get("status") in ("STALLED", "MISSING", "ERROR"):
            anomalies.append(f"Log: {log_res.get('message')}")
        if deck_res.get("status") == "DESYNC":
            anomalies.append(f"Deste: {deck_res.get('message')}")
        if mana_res.get("status") == "HEALED":
            anomalies.append("Mana: Discover tavsiyesi onarıldı.")
        if card_res.get("status") == "WARNING":
            anomalies.append(f"Kart: {card_res.get('message')}")
        if geom_res.get("status") in ("WARNING", "NO_WINDOW"):
            anomalies.append(f"Ekran: {geom_res.get('message')}")
            
        if anomalies:
            self.stats["anomalies_detected"] += len(anomalies)
            self.health_status = "WARNING" if len(anomalies) == 1 else "ATTENTION"
        else:
            self.health_status = "EXCELLENT"
            
        report = {
            "timestamp": time.time(),
            "time_str": time.strftime("%H:%M:%S"),
            "health_status": self.health_status,
            "log_health": log_res,
            "deck_health": deck_res,
            "mana_health": mana_res,
            "card_health": card_res,
            "quest_health": quest_res,
            "screen_health": geom_res,
            "stats": self.stats,
            "anomalies": anomalies
        }
        
        try:
            atomic_write_json(self.diagnostics_file, report, indent=2, ensure_ascii=False)
        except Exception:
            pass
            
        return report

    def run(self):
        self.doctor_log("DOCTOR_INIT", "Topstone Canlı Doktor & Uçuş Telemetrisi Devreye Alındı.")
        while self.running:
            try:
                self.run_full_diagnostics()
            except Exception as e:
                self.doctor_log("DOCTOR_ERROR", f"Teşhis döngüsü hatası: {e}")
            finally:
                self._st_cache = None
            time.sleep(2.0)
