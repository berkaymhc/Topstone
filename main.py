import os
import sys
import json
import threading
import time

sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))
try:
    sys.stdout.reconfigure(line_buffering=True)
except Exception:
    pass

# Lightweight --wait-for-hearthstone & single-instance guard:
# MUST run only when executed as entry point (__main__), never when imported by StatsManager!
if __name__ == "__main__":
    if "--wait-for-hearthstone" in sys.argv[1:]:
        from src.utils.autostart import wait_until_hearthstone_runs
        wait_next = "--wait-next" in sys.argv[1:]
        if not wait_until_hearthstone_runs(wait_next=wait_next):
            sys.exit(0)

    from src.utils.autostart import acquire_main_instance_mutex
    if not acquire_main_instance_mutex():
        sys.exit(0)

from src.cards.fetcher import CardDatabase
from src.cards.deckstrings import parse_deckstring
from src.parsers.tailer import LogTailer
from src.parsers.power_parser import PowerParser
from src.engine.game_state import GameState
from src.overlay.native_overlay import start_overlay_app
from src.utils.i18n import get_card_db_locale, load_locale_from_config, t
from src.utils.paths import (
    detect_hearthstone_logs_path,
    ensure_user_config,
    get_config_path,
    get_web_dir,
    get_writable_data_path,
)
from src.utils.atomic_io import atomic_write_json
from src.utils.errlog import log_exception

def load_deleted_decks() -> set:
    deleted_path = get_writable_data_path("deleted_decks.json", seed_from_bundle=False)
    if os.path.exists(deleted_path):
        try:
            with open(deleted_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                return set(str(x) for x in data)
        except Exception:
            pass
    return set()

def mark_deck_as_deleted(deck_id: str, deck_name: str):
    deleted_path = get_writable_data_path("deleted_decks.json", seed_from_bundle=False)
    os.makedirs(os.path.dirname(deleted_path), exist_ok=True)
    deleted = load_deleted_decks()
    if deck_id:
        deleted.add(str(deck_id))
    if deck_name:
        deleted.add(str(deck_name))
    try:
        atomic_write_json(deleted_path, sorted(list(deleted)), indent=2, ensure_ascii=False)
    except Exception as _e:
        log_exception("main.mark_deck_as_deleted", _e)

def reset_deleted_decks():
    """Clears hidden deck records."""
    deleted_path = get_writable_data_path("deleted_decks.json", seed_from_bundle=False)
    try:
        atomic_write_json(deleted_path, [], indent=2, ensure_ascii=False)
    except Exception as _e:
        log_exception("main.reset_deleted_decks", _e)

_global_card_db = None

def get_shared_card_db():
    global _global_card_db
    if _global_card_db is None:
        try:
            from src.cards.fetcher import CardDatabase
            cfg_path = get_config_path()
            cache_path = "data/cards_all.json"
            if os.path.exists(cfg_path):
                from src.utils.config_store import read_config
                cache_path = read_config(cfg_path).get("card_cache_path", cache_path) or cache_path
            resolved_cache = cache_path if os.path.isabs(cache_path) else get_writable_data_path(os.path.basename(cache_path))
            _global_card_db = CardDatabase(resolved_cache)
            _global_card_db.load()
        except Exception as _e:
            log_exception("main.get_shared_card_db", _e)
    return _global_card_db

def get_deck_class_from_parsed(parsed: dict) -> str:
    try:
        cdb = get_shared_card_db()
        if cdb:
            heroes = parsed.get("heroes", [])
            if heroes:
                h = cdb.get_by_dbfid(heroes[0])
                if h and h.get("cardClass"):
                    return h.get("cardClass").upper()
            for dbfid in parsed.get("cards", {}).keys():
                c = cdb.get_by_dbfid(dbfid)
                if c:
                    ccls = (c.get("cardClass") or "NEUTRAL").upper()
                    if ccls != "NEUTRAL":
                        return ccls
    except Exception:
        pass
    return ""

def get_all_decks(logs_dir: str):
    """
    Decks.log dosyasından tüm kayıtlı desteleri Hearthstone arayüzündeki
    birebir sıra (Sol-Üst -> Sağ-Alt) ile toplar.
    'Deck Contents Received:' bloğunu ters çevirip ardından yapılan düzenlemeleri ekler.
    """
    session_dirs = [d for d in os.listdir(logs_dir) if d.startswith("Hearthstone_")]
    session_dirs.sort(reverse=True)
    
    for s in session_dirs:
        candidate = os.path.join(logs_dir, s, "Decks.log")
        if os.path.exists(candidate) and os.path.getsize(candidate) > 0:
            with open(candidate, "r", encoding="utf-8", errors="ignore") as f:
                lines = f.readlines()
            
            start_idx = 0
            for i in range(len(lines) - 1, -1, -1):
                if "Deck Contents Received:" in lines[i]:
                    start_idx = i
                    break
            
            initial_batch = []
            cur_name = None
            cur_deck_id = None
            after_lines = []
            in_initial = True
            
            for line in lines[start_idx:]:
                line = line.strip()
                parts = line.split(" ", 2)
                content = parts[2] if len(parts) >= 3 and parts[0] in ("D", "I", "W", "E") else line
                
                if "Finding Game" in content or "Finished Editing" in content:
                    in_initial = False
                    
                if in_initial:
                    if content.startswith("### "):
                        cur_name = content.replace("### ", "").strip()
                    elif content.startswith("# Deck ID:"):
                        cur_deck_id = content.replace("# Deck ID:", "").strip()
                    elif content.startswith("AAE") and cur_name:
                        try:
                            parsed = parse_deckstring(content.strip())
                            initial_batch.append({
                                "id": cur_deck_id or cur_name,
                                "name": cur_name,
                                "hero_class": get_deck_class_from_parsed(parsed),
                                "deckstring": content.strip(),
                                "is_standard": parsed["is_standard"],
                                "cards": parsed["cards"]
                            })
                        except Exception:
                            pass
                        cur_name = None
                        cur_deck_id = None
                else:
                    after_lines.append(content)
            
            # Hearthstone deste listesini tersten döker; ters çevirerek UI sırası (Slot 0..N) elde edilir
            ui_decks = list(reversed(initial_batch))
            
            # Ardından gelen deste düzenleme ve yeni deste ekleme işlemlerini uygula
            cur_name = None
            cur_deck_id = None
            for content in after_lines:
                if content.startswith("### "):
                    cur_name = content.replace("### ", "").strip()
                elif content.startswith("# Deck ID:"):
                    cur_deck_id = content.replace("# Deck ID:", "").strip()
                elif content.startswith("AAE") and cur_name:
                    try:
                        parsed = parse_deckstring(content.strip())
                        d_id = cur_deck_id or cur_name
                        d_obj = {
                            "id": d_id,
                            "name": cur_name,
                            "hero_class": get_deck_class_from_parsed(parsed),
                            "deckstring": content.strip(),
                            "is_standard": parsed["is_standard"],
                            "cards": parsed["cards"]
                        }
                        found = False
                        for idx, d in enumerate(ui_decks):
                            if d.get("id") == d_id or d["name"] == cur_name:
                                ui_decks[idx] = d_obj
                                found = True
                                break
                        if not found:
                            ui_decks.append(d_obj)
                    except Exception:
                        pass
                    cur_name = None
                    cur_deck_id = None
                    
            if ui_decks:
                deleted_set = load_deleted_decks()
                if deleted_set:
                    ui_decks = [
                        d for d in ui_decks 
                        if str(d.get("id")) not in deleted_set and d.get("name") not in deleted_set
                    ]
                return ui_decks
    return []

def get_latest_queued_deck(logs_dir: str):
    """Decks.log'daki en son 'Finding Game With Deck:' satırını bulur. Kahraman kuyruğu varsa (Tavern Brawl / BG) deste döndürmez."""
    try:
        session_dirs = [d for d in os.listdir(logs_dir) if d.startswith("Hearthstone_")]
        session_dirs.sort(reverse=True)
        if not session_dirs:
            return None
        latest_session = session_dirs[0]
        candidate = os.path.join(logs_dir, latest_session, "Decks.log")
        if not (os.path.exists(candidate) and os.path.getsize(candidate) > 0):
            return None
            
        with open(candidate, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()
            
        last_hero_queue_idx = -1
        last_deck_queue_idx = -1
        for idx, line in enumerate(lines):
            if "Finding Game With Hero:" in line:
                last_hero_queue_idx = idx
            elif "Finding Game With Deck:" in line:
                last_deck_queue_idx = idx
                
        # Eğer oyuncu en son Hero ile sıraya girdiyse (Tavern Brawl / BG) eski oturumların desteleri asla yüklenemez!
        if last_hero_queue_idx > last_deck_queue_idx and last_hero_queue_idx >= 0:
            return None
            
        if last_deck_queue_idx >= 0:
            cur_name = None
            cur_deck_id = None
            for j in range(last_deck_queue_idx + 1, min(last_deck_queue_idx + 8, len(lines))):
                line = lines[j].strip()
                parts = line.split(" ", 2)
                content = parts[2] if len(parts) >= 3 and parts[0] in ("D", "I", "W", "E") else line
                if content.startswith("### "):
                    cur_name = content.replace("### ", "").strip()
                elif content.startswith("# Deck ID:"):
                    cur_deck_id = content.replace("# Deck ID:", "").strip()
                elif content.startswith("AAE") and cur_name:
                    try:
                        parsed = parse_deckstring(content.strip())
                        return {
                            "id": cur_deck_id or cur_name,
                            "name": cur_name,
                            "hero_class": get_deck_class_from_parsed(parsed),
                            "deckstring": content.strip(),
                            "cards": parsed["cards"]
                        }
                    except Exception:
                        pass
    except Exception:
        pass
    return None

def get_latest_screen_mode(logs_dir: str) -> str:
    """LoadingScreen.log dosyasındaki en son currMode değerini bulur."""
    try:
        tailer = LogTailer(logs_dir)
        latest_session = tailer.get_latest_session_dir()
        if latest_session:
            target = os.path.join(latest_session, "LoadingScreen.log")
            if os.path.exists(target) and os.path.getsize(target) > 0:
                with open(target, "r", encoding="utf-8", errors="ignore") as f:
                    lines = f.readlines()
                for line in reversed(lines):
                    if "currMode=" in line:
                        parts = line.split("currMode=")
                        if len(parts) > 1:
                            return parts[1].strip().split()[0]
    except Exception:
        pass
    return "TOURNAMENT"

def decks_log_watcher(logs_dir: str, game_state: GameState):
    """Decks.log dosyasında yeni 'Finding Game With Deck:' satırını canlı yakalar."""
    while True:
        try:
            tailer = LogTailer(logs_dir)
            cur_name = None
            finding_game = False
            
            for line in tailer.tail("Decks.log", poll_interval=0.20, from_end=True):
                parts = line.split(" ", 2)
                content = parts[2] if len(parts) >= 3 and parts[0] in ("D", "I", "W", "E") else line
                
                if "Finding Game With Deck:" in content:
                    finding_game = True
                    cur_name = None
                    cur_deck_id = None
                elif "Finding Game With Hero:" in content:
                    finding_game = False
                    cur_name = None
                    cur_deck_id = None
                    print(t("console.deck_brawl_hero", name=content.strip()))
                    game_state.set_hero_queued_mode()
                elif finding_game and content.startswith("### "):
                    cur_name = content.replace("### ", "").strip()
                elif finding_game and content.startswith("# Deck ID:"):
                    cur_deck_id = content.replace("# Deck ID:", "").strip()
                elif finding_game and content.startswith("AAE") and cur_name:
                    try:
                        parsed = parse_deckstring(content.strip())
                        game_state.set_deck(cur_name, parsed["cards"], content.strip(), deck_id=cur_deck_id or "")
                        print(t("console.deck_detected", name=cur_name, deck_id=cur_deck_id))
                    except Exception as e:
                        print(t("console.deck_parse_error", err=e))
                    finding_game = False
                    cur_name = None
                    cur_deck_id = None
        except Exception as e:
            log_exception("decks_log_watcher", e)
            time.sleep(1)

def _safe_parse(power_parser: PowerParser, line: str) -> None:
    # One bad line must not abort the batch: the watcher used to restart the tailer, which
    # re-read the current game from its CREATE_GAME offset and processed its events twice.
    try:
        power_parser.parse_line(line)
    except Exception as e:
        log_exception("PowerParser.parse_line", e)


def power_log_watcher(logs_dir: str, power_parser: PowerParser):
    """Power.log dosyasını dinler; mid-game açılış/yığınlarda arayüzü tek tek güncellemeyip toplu eşitler."""
    while True:
        try:
            tailer = LogTailer(logs_dir)
            print("[Watcher] Power.log izleniyor...")
            gs = power_parser.state
            for batch in tailer.tail_batches("Power.log", poll_interval=0.03, from_end=True):
                if len(batch) >= 25:
                    gs.bulk_syncing = True
                    try:
                        for line in batch:
                            _safe_parse(power_parser, line)
                    finally:
                        gs.bulk_syncing = False
                    try:
                        from src.cards.image_cache import CardImageManager
                        preload_ids = list(gs.opponent_played_cards.keys()) + [
                            c.get("card_id", "") for c in gs.opponent_hand_cards if c.get("card_id")
                        ]
                        if preload_ids:
                            CardImageManager.get_instance().preload_cards(preload_ids)
                    except Exception as _e:
                        log_exception("main.power_log_watcher", _e)
                    gs.notify()
                else:
                    for line in batch:
                        _safe_parse(power_parser, line)
        except Exception as e:
            log_exception("power_log_watcher", e)
            time.sleep(1)

def loading_screen_watcher(logs_dir: str, game_state: GameState):
    """LoadingScreen.log üzerinden oyunun güncel ekranını (HUB, TOURNAMENT, GAMEPLAY, JOURNAL) canlı izler."""
    # Başlangıçta en son modu tek seferde uygula (Eski sahneleri tekrar tekrar işletip maçı sıfırlamasın)
    init_mode = get_latest_screen_mode(logs_dir)
    game_state.set_screen_mode(init_mode)

    recognizer = None
    last_journal_scan = 0.0

    def trigger_journal_quest_sync():
        nonlocal recognizer, last_journal_scan
        try:
            cfg = get_config().get("overlay", {})
            if not cfg.get("show_quests", False):
                return
        except Exception:
            return
        time.sleep(0.8) # Journal açılış ve sayfa animasyonunu bekle
        try:
            if recognizer is None:
                from src.engine.screen_ocr import ScreenDeckRecognizer
                recognizer = ScreenDeckRecognizer()
            qs = recognizer.scan_quests_from_screen()
            if qs and hasattr(game_state, "quests_mgr"):
                game_state.quests_mgr.quests = qs
                game_state.quests_mgr._save(qs)
                game_state.notify()
                print(f"[Quests] {len(qs)} adet güncel görev ekrandan otomatik çekildi ve kaydedildi!")
        except Exception as e:
            print(f"[Quests] Otomatik görev tarama hatası: {e}")

    while True:
        try:
            tailer = LogTailer(logs_dir)
            for line in tailer.tail("LoadingScreen.log", poll_interval=0.20, from_end=True):
                prev_mode = None
                curr_mode = None
                if "prevMode=" in line:
                    try:
                        prev_mode = line.split("prevMode=")[1].split()[0]
                    except Exception:
                        pass
                if "currMode=" in line:
                    try:
                        curr_mode = line.split("currMode=")
                        if len(curr_mode) > 1:
                            curr_mode = curr_mode[1].strip().split()[0]
                    except Exception:
                        pass

                if curr_mode:
                    game_state.set_screen_mode(curr_mode, prev_mode=prev_mode)
                    if curr_mode == "JOURNAL":
                        now = time.time()
                        if now - last_journal_scan > 3.0:
                            last_journal_scan = now
                            threading.Thread(target=trigger_journal_quest_sync, daemon=True).start()
                elif "nextMode=" in line:
                    try:
                        next_mode = line.split("nextMode=")[1].split()[0]
                        if next_mode in ("GAMEPLAY", "HUB", "LUCKY_DRAW", "SHOP", "STORE", "JOURNAL", "PACKOPENING", "TOURNAMENT"):
                            game_state.set_screen_mode(next_mode, prev_mode=prev_mode)
                    except Exception as _e:
                        log_exception("main.trigger_journal_quest_sync", _e)

                if "BoardStandardGame" in line:
                    if not getattr(game_state, "is_brawl", False):
                        game_state.game_format = "STANDARD"
                elif "BoardWildGame" in line:
                    if not getattr(game_state, "is_brawl", False):
                        game_state.game_format = "WILD"
        except Exception:
            time.sleep(1)

def main():
    print("=" * 60)
    print(f"      TOPSTONE - {t('console.banner_subtitle')}      ")
    print("=" * 60)

    config = ensure_user_config()
    config_path = get_config_path()
    active_locale = load_locale_from_config(config_path)
    logs_dir = config.get("logs_path") or detect_hearthstone_logs_path(config.get("game_path"))

    # 1. Kart Veritabanı
    rel_cache = config.get("card_cache_path", "data/cards_all.json")
    cache_path = rel_cache if os.path.isabs(rel_cache) else get_writable_data_path(os.path.basename(rel_cache))
    card_db = CardDatabase(cache_file=cache_path, locale=get_card_db_locale(active_locale))
    card_db.load()
    # Card data may have changed since last run (new build or patch): drop renders of changed cards.
    threading.Thread(target=card_db.sync_renders, daemon=True, name="render-sync").start()

    # 2. Oyun Durumu
    game_state = GameState(card_db)

    def _on_card_db_updated(_count: int) -> None:
        try:
            with game_state.lock:
                # Re-resolve deck card IDs in case a new patch card was previously only a numeric dbfId
                if game_state.deck_cards_dict and game_state.game_status != "IN_GAME":
                    if any(str(cid).isdigit() for cid in game_state.initial_deck):
                        game_state.initial_deck.clear()
                        game_state.remaining_deck.clear()
                        for dbf_id, cnt in game_state.deck_cards_dict.items():
                            card = card_db.get_by_dbfid(dbf_id)
                            cid = card.get("id") if card else str(dbf_id)
                            game_state.initial_deck[cid] = cnt
                            game_state.remaining_deck[cid] = cnt
            game_state.notify()
        except Exception as _e:
            log_exception("main.on_card_db_updated", _e)

    card_db.add_update_listener(_on_card_db_updated)
    # Lightweight conditional check (If-None-Match / If-Modified-Since): 0 bytes when unchanged,
    # instant live update when a Hearthstone balance patch lands.
    card_db.check_for_update_in_background(min_interval_sec=0.0)

    def _periodic_carddb_sync():
        while True:
            time.sleep(1800)
            try:
                card_db.check_for_update_in_background(min_interval_sec=1500.0)
            except Exception:
                pass

    threading.Thread(target=_periodic_carddb_sync, daemon=True, name="carddb-periodic").start()
    try:
        # Presence heartbeat for the public "online now" counter (no-op while telemetry is off).
        game_state.telemetry_mgr.start_heartbeat()
    except Exception as e:
        from src.utils.errlog import log_exception
        log_exception("main.heartbeat", e)
    if hasattr(game_state, "archetype_predictor") and game_state.archetype_predictor:
        game_state.archetype_predictor.sync_remote_meta_async(max_age_hours=6.0)
    power_parser = PowerParser(game_state, card_db, logs_dir=logs_dir)

    # 3. En Son Oynanan / Seçilen Desteyi Yükle
    all_decks = get_all_decks(logs_dir)
    active_deck = get_latest_queued_deck(logs_dir)
    if not active_deck and all_decks:
        active_deck = all_decks[0]
        
    if active_deck:
        game_state.set_deck(active_deck["name"], active_deck["cards"], active_deck.get("deckstring", ""), deck_id=active_deck.get("id", ""))
        print(t("console.active_deck", name=active_deck["name"]))

    # 4. Decks.log Canlı İzleyici (Deste Değişimi Tespiti)
    decks_thread = threading.Thread(
        target=decks_log_watcher,
        args=(logs_dir, game_state),
        daemon=True
    )
    decks_thread.start()

    # 5. Power.log Canlı İzleyici (Maç Olayları Tespiti)
    power_thread = threading.Thread(
        target=power_log_watcher,
        args=(logs_dir, power_parser),
        daemon=True
    )
    power_thread.start()

    # 5.1 Geçmiş Maç Tarayıcısı (Program kapalıyken oynanan maçları otomatik içe aktar)
    def _offline_backfill_worker():
        time.sleep(2.5)
        try:
            from src.engine.match_backfill import backfill_offline_matches
            backfill_offline_matches(logs_dir, card_db, game_state)
        except Exception as e:
            print(f"[Backfill] Worker error: {e}")

    threading.Thread(target=_offline_backfill_worker, daemon=True).start()

    # 5.2 LoadingScreen.log Canlı İzleyici (Ana Menü vs Deste Seçimi/Maç Tespiti)
    loading_thread = threading.Thread(
        target=loading_screen_watcher,
        args=(logs_dir, game_state),
        daemon=True
    )
    loading_thread.start()

    # 5.5 Ekrandaki Menü Tıklamaları Dinleyicisi (Kullanıcı isteğiyle kapatıldı - Decks.log ile %100 kesin tespit devrede)
    # screen_watcher = ScreenDeckWatcher(game_state, logs_dir)
    # screen_watcher.start()

    # 5.6 Canlı Sistem ve Hata Denetim Motoru (Topstone Inspector & Self-Healing Watchdog)
    inspector = None
    try:
        from src.engine.inspector import TopstoneInspector
        inspector = TopstoneInspector(game_state, logs_dir)
        inspector.start()
        print(t("console.inspector_started"))
    except Exception as e:
        print(t("console.inspector_failed", err=e))

    # 5.7 OBS Browser Source & Web HUD HTTP/SSE Sunucusu (Hafif Daemon)
    try:
        from src.server.web_server import SSEManager, run_web_server
        sse_manager = SSEManager()
        _sse_timer_lock = threading.Lock()
        _sse_pending = {"active": False}

        def _broadcast_debounced():
            if not sse_manager.has_clients():
                return
            with _sse_timer_lock:
                if _sse_pending["active"]:
                    return
                _sse_pending["active"] = True

            def _emit():
                try:
                    if sse_manager.has_clients():
                        sse_manager.broadcast(game_state.to_dict())
                finally:
                    with _sse_timer_lock:
                        _sse_pending["active"] = False

            t_b = threading.Timer(0.08, _emit)
            t_b.daemon = True
            t_b.start()

        game_state.add_listener(_broadcast_debounced)

        def _web_select_deck(dname: str, dstring: str) -> bool:
            try:
                parsed = parse_deckstring(dstring)
                if parsed and parsed.get("cards"):
                    game_state.set_deck(dname, parsed["cards"], dstring)
                    return True
            except Exception as _e:
                log_exception("main._web_select_deck", _e)
            return False

        web_port = int(config.get("web_port", 5878) or 5878)
        web_thread = threading.Thread(
            target=run_web_server,
            args=("127.0.0.1", web_port, game_state, sse_manager, get_web_dir(), lambda: get_all_decks(logs_dir), _web_select_deck),
            daemon=True,
        )
        web_thread.start()
    except Exception as e:
        print(f"[WebServer] Startup skipped: {e}")

    # 6. Minimalist, Şeffaf ve Büyütülebilir Overlay'i Başlat
    print(t("console.overlay_starting"))
    print(t("console.overlay_tip_focus"))
    print(t("console.overlay_tip_deck"))
    print(t("console.overlay_tip_resize"))
    start_overlay_app(game_state, inspector=inspector, parser=power_parser)

    # The Qt loop has ended (tray -> Exit). Do not wait for background workers: the card image
    # preloader's ThreadPoolExecutor kept the process alive (still holding the single-instance
    # mutex) until thousands of downloads finished, so relaunching Topstone silently did nothing.
    # All saves are atomic, so terminating here cannot leave a half-written file.
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    os._exit(0)

if __name__ == "__main__":
    main()
