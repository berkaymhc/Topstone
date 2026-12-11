import os
import time
import functools
import hashlib
import threading
from typing import Dict, Any, List, Optional, Tuple, Union
from src.utils.atomic_io import atomic_write_json, load_json_safe
from src.utils.errlog import log_exception

def compute_deck_signature(cards: Union[Dict[Any, int], List[Any]], card_db=None) -> str:
    """
    Deste içeriğine (kartların dbfId veya kimlik listesine ve adetlerine) göre
    benzersiz, deterministik ve kalıcı bir deste içerik imzası (signature) üretir.
    Deste adı ne kadar değişirse değişsin, içerik aynı olduğu sürece bu imza ASLA değişmez.
    """
    if not cards:
        return ""
    
    pairs = []
    if isinstance(cards, dict):
        for k, count in cards.items():
            dbfid = None
            if str(k).isdigit():
                dbfid = int(k)
            elif card_db:
                c = card_db.get_by_id(str(k))
                if c and c.get("dbfId"):
                    dbfid = int(c.get("dbfId"))
            
            if dbfid is not None:
                pairs.append((dbfid, int(count)))
            else:
                clean_id = str(k).upper().replace("CORE_", "")
                pairs.append((clean_id, int(count)))
    elif isinstance(cards, list):
        from collections import Counter
        counts = Counter(cards)
        return compute_deck_signature(counts, card_db)

    # Integer ID'leri ve string ID'leri tutarlı ve deterministik sırala
    pairs.sort(key=lambda x: (0, x[0]) if isinstance(x[0], int) else (1, str(x[0])))
    canonical_repr = ",".join(f"{id_}:{cnt}" for id_, cnt in pairs)
    sig_hash = hashlib.sha256(canonical_repr.encode("utf-8")).hexdigest()[:16]
    return f"dck_{sig_hash}"



def _locked(method):
    """Serializes access to self.stats: the log watcher thread records matches while the web
    server thread builds analytics from the same dicts (RuntimeError: dict changed size...)."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return wrapper


class StatsManager:
    """
    Firestone ve HDT stili İçerik Bazlı Gerçek Maç İstatistikleri ve Deste Kazanma Oranı (Winrate) Takipçisi.
    Desteleri sadece isimleriyle DEĞİL, kart içerik imzalarıyla (signature) ve Deck ID ile takip eder.
    Böylece oyuncu destenin ismini değiştirdiğinde winrate sıfırlanmaz, geçmiş maç istatistikleri korunur.
    """
    def __init__(self, data_file: str = "data/match_stats.json", card_db=None, logs_dir: Optional[str] = None):
        from src.utils.paths import detect_hearthstone_logs_path, get_writable_data_path

        if os.path.isabs(data_file):
            self.data_file = data_file
        else:
            self.data_file = get_writable_data_path(os.path.basename(data_file), seed_from_bundle=False)
        self.card_db = card_db
        self.logs_dir = logs_dir or detect_hearthstone_logs_path()
        os.makedirs(os.path.dirname(self.data_file), exist_ok=True)
        self._lock = threading.RLock()
        self.stats: Dict[str, Any] = self._load()
        self._rivalry_cache: Dict[str, Optional[Dict[str, Any]]] = {}
        self._migrate_and_link_decks()

    def _load(self) -> Dict[str, Any]:
        # Corrupt files are quarantined (and .bak restored) instead of being silently replaced.
        data = load_json_safe(self.data_file, lambda: None, expected_type=dict)
        if isinstance(data, dict):
            return data
        
        initial_data = {
            "deck_signatures": {},
            "name_to_sig": {},
            "id_to_sig": {},
            "opponent_notes": {},
            "history": []
        }
        self._save(initial_data)
        return initial_data

    @_locked
    def _save(self, data: Dict[str, Any] = None):
        if data is None:
            data = self.stats
        try:
            atomic_write_json(self.data_file, data, keep_backup=True, indent=2, ensure_ascii=False)
        except Exception as _e:
            log_exception("stats_manager._save", _e)

    def _migrate_and_link_decks(self):
        """
        Decks.log ve mevcut match_stats.json arasındaki desteleri tarayarak
        isim bazlı eski istatistikleri kalıcı içerik imzalarıyla (signature ve deck_id) bağlar.
        Örn: 'Custom Warlock' -> 'Harold' gibi isim değişikliklerinde kazanma oranı kaybolmaz.
        """
        deck_signatures = self.stats.setdefault("deck_signatures", {})
        name_to_sig = self.stats.setdefault("name_to_sig", {})
        id_to_sig = self.stats.setdefault("id_to_sig", {})
        history = self.stats.setdefault("history", [])

        # 1. Decks.log'daki tüm seansları tara ve deste id -> isimler / kartlar haritasını çıkar
        decks_info = []
        try:
            from main import get_all_decks
            decks_info = get_all_decks(self.logs_dir)
        except Exception as _e:
            log_exception("stats_manager._migrate_and_link_decks", _e)

        # Tüm Decks.log seanslarındaki Deck ID -> İsim geçmişini topla
        id_names_map: Dict[str, set] = {}
        if os.path.exists(self.logs_dir):
            try:
                session_dirs = [d for d in os.listdir(self.logs_dir) if d.startswith("Hearthstone_")]
                session_dirs.sort(reverse=True)
                for s in session_dirs[:8]:
                    candidate = os.path.join(self.logs_dir, s, "Decks.log")
                    if os.path.exists(candidate) and os.path.getsize(candidate) > 0:
                        with open(candidate, "r", encoding="utf-8", errors="ignore") as f:
                            c_name = None
                            for line in f:
                                if "### " in line:
                                    c_name = line.split("### ")[1].strip()
                                elif "# Deck ID:" in line and c_name:
                                    did = line.split("# Deck ID:")[1].strip()
                                    id_names_map.setdefault(did, set()).add(c_name)
            except Exception:
                pass

        # Yeni kurulumlar için temiz başlangıç (sahte/örnek istatistik eklenmez)
        base_template: Dict[str, Any] = {}

        # 2. Her bir kayıtlı desteyi imza havuzuna bağla ve temel istatistiklerini kur
        for d in decks_info:
            name = d.get("name", "")
            d_id = str(d.get("id", ""))
            cards = d.get("cards", {})
            sig = compute_deck_signature(cards, self.card_db)
            if not sig:
                continue

            all_historical_names = id_names_map.get(d_id, set()) | {name}
            for h_name in all_historical_names:
                name_to_sig[h_name] = sig
            if d_id:
                id_to_sig[d_id] = sig

            init_w = 0
            init_l = 0
            init_vs: Dict[str, Dict[str, int]] = {}
            for h_name in all_historical_names:
                if h_name in base_template:
                    init_w = base_template[h_name]["wins"]
                    init_l = base_template[h_name]["losses"]
                    init_vs = {k: dict(v) for k, v in base_template[h_name]["vs"].items()}
                    break

            deck_signatures[sig] = {
                "signature": sig,
                "deck_id": d_id,
                "latest_name": name,
                "known_names": list(all_historical_names),
                "wins": init_w,
                "losses": init_l,
                "vs": init_vs
            }

        # 3. Gerçek maç tarihçesini (history) baştan sona yeniden hesaplayarak içerik imzalarına yaz
        for h in history:
            h_dname = h.get("deck_name", "")
            h_did = str(h.get("deck_id", ""))
            sig = h.get("deck_signature")
            if not sig and h_did and h_did in id_to_sig:
                sig = id_to_sig[h_did]
            if not sig and h_dname in name_to_sig:
                sig = name_to_sig[h_dname]

            if sig and sig in deck_signatures:
                h["deck_signature"] = sig
                entry = deck_signatures[sig]
                is_win = (h.get("result", "").upper() == "WON")
                if is_win:
                    entry["wins"] += 1
                else:
                    entry["losses"] += 1
                opp = (h.get("opponent_class") or "UNKNOWN").upper()
                vs_e = entry["vs"].setdefault(opp, {"wins": 0, "losses": 0})
                if is_win:
                    vs_e["wins"] += 1
                else:
                    vs_e["losses"] += 1

        # 4. Üst-düzey isimleri en güncel imza nesneleriyle senkronize et
        for name, sig in name_to_sig.items():
            if sig in deck_signatures:
                self.stats[name] = deck_signatures[sig]

        self._save()

    @_locked
    def register_deck_alias(self, sig: str, deck_name: str, deck_id: str = ""):
        """Yeni bir deste ismi veya Deck ID geldiğinde mevcut imzaya bağlar."""
        if not sig:
            return
            
        deck_signatures = self.stats.setdefault("deck_signatures", {})
        name_to_sig = self.stats.setdefault("name_to_sig", {})
        id_to_sig = self.stats.setdefault("id_to_sig", {})
        
        name_to_sig[deck_name] = sig
        if deck_id:
            id_to_sig[str(deck_id)] = sig
            
        if sig in deck_signatures:
            entry = deck_signatures[sig]
            entry["latest_name"] = deck_name
            if deck_name not in entry["known_names"]:
                entry["known_names"].append(deck_name)
            if deck_id and not entry.get("deck_id"):
                entry["deck_id"] = str(deck_id)
            self.stats[deck_name] = entry
            self._save()

    def _resolve_deck_entry(
        self, 
        deck_name: str, 
        deck_signature: str = "", 
        deck_id: str = "", 
        cards: Dict[Any, int] = None
    ) -> Tuple[Optional[str], Dict[str, Any]]:
        """Verilen parametrelerden en güvenilir deste istatistik nesnesini çözer."""
        deck_signatures = self.stats.setdefault("deck_signatures", {})
        name_to_sig = self.stats.setdefault("name_to_sig", {})
        id_to_sig = self.stats.setdefault("id_to_sig", {})
        
        # 1. Doğrudan imza
        sig = deck_signature
        if not sig and cards:
            sig = compute_deck_signature(cards, self.card_db)
            
        # 2. Deck ID ile arama
        if not sig and deck_id and str(deck_id) in id_to_sig:
            sig = id_to_sig[str(deck_id)]
            
        # 3. İsim ile imza arama
        if not sig and deck_name and deck_name in name_to_sig:
            sig = name_to_sig[deck_name]
            
        if sig and sig in deck_signatures:
            entry = deck_signatures[sig]
            if deck_name and deck_name not in entry["known_names"]:
                entry["known_names"].append(deck_name)
                entry["latest_name"] = deck_name
                name_to_sig[deck_name] = sig
                self.stats[deck_name] = entry
            return sig, entry
            
        # 4. İmza henüz yok ama kartlar veya ID varsa yeni imza oluştur
        if sig:
            entry = {
                "signature": sig,
                "deck_id": str(deck_id) if deck_id else "",
                "latest_name": deck_name or "Custom Deck",
                "known_names": [deck_name] if deck_name else [],
                "wins": 0,
                "losses": 0,
                "vs": {}
            }
            if deck_name and deck_name in self.stats and isinstance(self.stats[deck_name], dict) and "wins" in self.stats[deck_name]:
                old_d = self.stats[deck_name]
                entry["wins"] = old_d.get("wins", 0)
                entry["losses"] = old_d.get("losses", 0)
                entry["vs"] = dict(old_d.get("vs", {}))
                
            deck_signatures[sig] = entry
            if deck_name:
                name_to_sig[deck_name] = sig
                self.stats[deck_name] = entry
            if deck_id:
                id_to_sig[str(deck_id)] = sig
            return sig, entry
            
        # 5. Son çare: İsim bazlı eski kayıt
        if deck_name and deck_name in self.stats and isinstance(self.stats[deck_name], dict):
            return None, self.stats[deck_name]
            
        return None, {"wins": 0, "losses": 0, "vs": {}}

    @staticmethod
    def _normalize_opponent_name(raw_name: str) -> Tuple[str, str]:
        """Returns (key_lower, display_name) stripped of BattleTag suffix, or ('', '') for placeholders."""
        s = str(raw_name or "").strip()
        if "#" in s:
            s = s.split("#", 1)[0].strip()
        low = s.lower()
        if not low or low in ("opponent", "unknown", "unknown human player", "the innkeeper", "waiting for game..."):
            return "", ""
        return low, s

    @_locked
    def get_opponent_note(self, opponent_name: str) -> str:
        key, _ = self._normalize_opponent_name(opponent_name)
        if not key:
            return ""
        notes = self.stats.get("opponent_notes") or {}
        return str(notes.get(key, "") or "")

    @_locked
    def set_opponent_note(self, opponent_name: str, note: str) -> Dict[str, Any]:
        key, disp = self._normalize_opponent_name(opponent_name)
        if not key:
            return {"opponent_name": "", "note": ""}
        notes = self.stats.setdefault("opponent_notes", {})
        clean = str(note or "").strip()[:240]
        if clean:
            notes[key] = clean
        else:
            notes.pop(key, None)
        self._rivalry_cache.clear()
        self._save()
        return {"opponent_name": disp, "note": clean}

    @_locked
    def get_opponent_rivalry(self, opponent_name: str, replay_recorder=None) -> Optional[Dict[str, Any]]:
        """
        100% local rivalry lookup combining match_stats history + local replays + personal notes.
        Cached per opponent until next match result or note update.
        """
        key, disp = self._normalize_opponent_name(opponent_name)
        if not key:
            return None
        if key in self._rivalry_cache:
            return self._rivalry_cache[key]

        matches: List[Dict[str, Any]] = []
        for h in self.stats.get("history", []) or []:
            hk, _ = self._normalize_opponent_name(h.get("opponent_name", ""))
            if hk != key:
                continue
            matches.append({
                "ts": float(h.get("timestamp", 0) or 0),
                "won": str(h.get("result", "")).upper() in ("WON", "WIN"),
                "cls": str(h.get("opponent_class") or "UNKNOWN").upper(),
                "arch": str(h.get("opponent_archetype") or "").strip(),
                "cards": list(h.get("opponent_key_cards") or [])[:4],
            })

        if replay_recorder is not None:
            try:
                for r in replay_recorder.list_replays() or []:
                    opp = r.get("opponent") or {}
                    rk, _ = self._normalize_opponent_name(opp.get("name", ""))
                    if rk != key:
                        continue
                    rts = float(r.get("created_at", 0) or 0)
                    # Deduplicate against history entries within 90 seconds
                    if any(abs(m["ts"] - rts) <= 90.0 for m in matches):
                        continue
                    matches.append({
                        "ts": rts,
                        "won": str(r.get("result", "")).upper() in ("WON", "WIN"),
                        "cls": str(opp.get("hero_class") or "UNKNOWN").upper(),
                        "arch": str(opp.get("archetype") or "").strip(),
                        "cards": [],
                    })
            except Exception:
                pass

        note = self.get_opponent_note(disp)
        if not matches and not note:
            self._rivalry_cache[key] = None
            return None

        matches.sort(key=lambda x: x["ts"], reverse=True)
        wins = sum(1 for m in matches if m["won"])
        losses = len(matches) - wins
        games = len(matches)
        last = matches[0] if matches else {}
        res = {
            "opponent_name": disp,
            "games": games,
            "wins": wins,
            "losses": losses,
            "winrate": round((wins / games) * 100.0, 1) if games > 0 else 0.0,
            "is_rematch": games > 0,
            "is_nemesis": losses >= 2 and losses > wins,
            "last_seen_ts": int(last.get("ts", 0) or 0),
            "last_class": last.get("cls", ""),
            "last_archetype": last.get("arch", ""),
            "last_key_cards": list(last.get("cards") or [])[:4],
            "note": note,
        }
        self._rivalry_cache[key] = res
        return res

    @_locked
    def get_rivals_summary(self, enriched_history: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Aggregates local Nemesis, Favorite Prey, Most Frequent Rival, and Top Rivals for /stats."""
        agg: Dict[str, Dict[str, Any]] = {}
        for h in enriched_history:
            key, disp = self._normalize_opponent_name(h.get("opponent_name", ""))
            if not key:
                continue
            entry = agg.get(key)
            if entry is None:
                entry = {
                    "opponent_name": disp,
                    "games": 0,
                    "wins": 0,
                    "losses": 0,
                    "last_seen_ts": 0,
                    "last_class": "",
                    "last_archetype": "",
                    "last_key_cards": [],
                    "note": self.get_opponent_note(disp),
                }
                agg[key] = entry
            entry["games"] += 1
            if str(h.get("result", "")).upper() in ("WON", "WIN"):
                entry["wins"] += 1
            else:
                entry["losses"] += 1
            ts = int(h.get("timestamp", 0) or 0)
            if ts >= entry["last_seen_ts"]:
                entry["last_seen_ts"] = ts
                entry["opponent_name"] = disp
                entry["last_class"] = str(h.get("opponent_class") or "").upper()
                if h.get("opponent_archetype"):
                    entry["last_archetype"] = h["opponent_archetype"]
                if h.get("opponent_key_cards"):
                    entry["last_key_cards"] = list(h["opponent_key_cards"])[:4]

        rivals_list: List[Dict[str, Any]] = []
        for e in agg.values():
            g = e["games"]
            e["winrate"] = round((e["wins"] / g) * 100.0, 1) if g > 0 else 0.0
            rivals_list.append(e)

        nemesis_cands = [r for r in rivals_list if r["losses"] >= 2 and r["losses"] > r["wins"]]
        nemesis = max(nemesis_cands, key=lambda r: (r["losses"] - r["wins"], r["losses"], -r["winrate"])) if nemesis_cands else None

        prey_cands = [r for r in rivals_list if r["wins"] >= 2 and r["wins"] > r["losses"]]
        favorite_prey = max(prey_cands, key=lambda r: (r["wins"] - r["losses"], r["wins"], r["winrate"])) if prey_cands else None

        freq_cands = [r for r in rivals_list if r["games"] >= 2]
        most_frequent = max(freq_cands, key=lambda r: (r["games"], r["last_seen_ts"])) if freq_cands else None

        rivals_list.sort(key=lambda r: (r["games"], 1 if r["note"] else 0, r["last_seen_ts"]), reverse=True)
        return {
            "total_unique_opponents": len(rivals_list),
            "rematch_opponents": len(freq_cands),
            "nemesis": nemesis,
            "favorite_prey": favorite_prey,
            "most_frequent": most_frequent,
            "top_rivals": rivals_list,
        }

    @_locked
    def record_match(
        self, 
        deck_name: str, 
        friendly_class: str, 
        opponent_class: str, 
        result: str,
        deck_signature: str = "",
        deck_id: str = "",
        cards: Dict[Any, int] = None,
        game_mode: str = "TOURNAMENT",
        opponent_name: str = "",
        opponent_archetype: str = "",
        opponent_key_cards: Optional[List[str]] = None,
        game_seed: str = "",
        play_order: str = "",
        brawl_scenario: int = 0,
        timestamp: Optional[float] = None,
    ):
        """Maç sonucunu içerik imzasına bağlayarak kaydeder (result: 'WON' veya 'LOST')."""
        if not deck_name or deck_name == "Detecting Deck...":
            deck_name = "Custom Deck"
            
        opp_cls = (opponent_class or "UNKNOWN").upper()
        if opp_cls == "UNKNOWN":
            opp_cls = "PRIEST"
            
        is_win = (result.upper() in ("WON", "WIN"))
        clean_seed = str(game_seed or "").strip()

        _, clean_opp_name = self._normalize_opponent_name(opponent_name)
        clean_arch = str(opponent_archetype or "").strip()
        if clean_arch.lower() in ("unknown", "unknown deck", "detecting...", ""):
            clean_arch = ""
        clean_key_cards = [str(c).strip() for c in (opponent_key_cards or []) if str(c).strip()][:4]

        # Duplicate guard: never record the same GAME_SEED (or identical back-to-back match within 20s) twice
        existing_hist = self.stats.setdefault("history", [])
        if clean_seed:
            if any(str(h.get("game_seed") or "").strip() == clean_seed for h in existing_hist):
                return
        eff_ts = float(timestamp) if timestamp else time.time()
        for prev_h in existing_hist[-15:]:
            if (
                abs(eff_ts - float(prev_h.get("timestamp", 0) or 0)) <= 25.0
                and str(prev_h.get("result", "")).upper() == ("WON" if is_win else "LOST")
                and str(prev_h.get("opponent_class") or "").upper() == opp_cls
                and str(prev_h.get("opponent_name") or "").lower() == clean_opp_name.lower()
            ):
                return

        # Tavern Brawl veya Battlegrounds ise constructed deste istatistiklerine karıştırma!
        if game_mode in ("TAVERN_BRAWL", "BATTLEGROUNDS") or deck_name in ("Tavern Brawl", "Battlegrounds", "⚔️ Tavern Brawl", "⚔️ Battlegrounds") or str(deck_id) in ("TAVERN_BRAWL", "BATTLEGROUNDS"):
            history = self.stats.setdefault("history", [])
            history.append({
                "timestamp": eff_ts,
                "deck_signature": str(deck_id) or "BRAWL",
                "deck_id": str(deck_id) or "BRAWL",
                "deck_name": deck_name or "Tavern Brawl",
                "friendly_class": friendly_class,
                "opponent_class": opp_cls,
                "opponent_name": clean_opp_name,
                "opponent_archetype": clean_arch,
                "opponent_key_cards": clean_key_cards,
                "result": "WON" if is_win else "LOST",
                "game_mode": game_mode,
                "game_seed": clean_seed,
                "play_order": str(play_order or "").upper(),
                **({"brawl_scenario": int(brawl_scenario)} if brawl_scenario else {}),
            })
            if timestamp:
                history.sort(key=lambda x: float(x.get("timestamp", 0) or 0))
            if len(history) > 2000:
                self.stats["history"] = history[-2000:]
            self._rivalry_cache.clear()
            self._save()
            return
        
        sig, deck_data = self._resolve_deck_entry(deck_name, deck_signature, deck_id, cards)
        if deck_data is None:
            deck_data = {"wins": 0, "losses": 0, "vs": {}}
            if sig:
                self.stats.setdefault("deck_signatures", {})[sig] = deck_data
            else:
                self.stats[deck_name] = deck_data
                
        if is_win:
            deck_data["wins"] = deck_data.get("wins", 0) + 1
        else:
            deck_data["losses"] = deck_data.get("losses", 0) + 1
            
        vs_data = deck_data.setdefault("vs", {})
        cls_stat = vs_data.setdefault(opp_cls, {"wins": 0, "losses": 0})
        if is_win:
            cls_stat["wins"] += 1
        else:
            cls_stat["losses"] += 1
            
        if sig:
            deck_data["latest_name"] = deck_name
            if deck_name not in deck_data.setdefault("known_names", []):
                deck_data["known_names"].append(deck_name)
            self.stats[deck_name] = deck_data
            
        history = self.stats.setdefault("history", [])
        history.append({
            "timestamp": eff_ts,
            "deck_signature": sig or "",
            "deck_id": str(deck_id) if deck_id else "",
            "deck_name": deck_name,
            "friendly_class": friendly_class,
            "opponent_class": opp_cls,
            "opponent_name": clean_opp_name,
            "opponent_archetype": clean_arch,
            "opponent_key_cards": clean_key_cards,
            "result": "WON" if is_win else "LOST",
            "game_seed": clean_seed,
            "play_order": str(play_order or "").upper(),
        })
        if timestamp:
            history.sort(key=lambda x: float(x.get("timestamp", 0) or 0))
        if len(history) > 2000:
            self.stats["history"] = history[-2000:]
        self._rivalry_cache.clear()
            
        self._save()

    @_locked
    def get_stats(
        self, 
        deck_name: str, 
        opponent_class: str = "Priest",
        deck_signature: str = "",
        deck_id: str = "",
        cards: Dict[Any, int] = None
    ) -> Dict[str, str]:
        """Deck overlay'in başlığında gösterilmek üzere winrate formatı döner."""
        if deck_name in ("Tavern Brawl", "⚔️ Tavern Brawl") or str(deck_id) == "TAVERN_BRAWL":
            return {
                "deck_winrate": "BRAWL",
                "deck_record": "",
                "vs_class": "Tavern Brawl",
                "vs_winrate": "Özel Mod",
                "vs_record": "",
                "deck_signature": "TAVERN_BRAWL",
                "deck_name": "Tavern Brawl"
            }
        if deck_name in ("Battlegrounds", "⚔️ Battlegrounds") or str(deck_id) == "BATTLEGROUNDS":
            return {
                "deck_winrate": "BG",
                "deck_record": "",
                "vs_class": "Battlegrounds",
                "vs_winrate": "Savaş Meydanı",
                "vs_record": "",
                "deck_signature": "BATTLEGROUNDS",
                "deck_name": "Battlegrounds"
            }
        sig, deck_data = self._resolve_deck_entry(deck_name, deck_signature, deck_id, cards)
        w = deck_data.get("wins", 0)
        l = deck_data.get("losses", 0)
        total = w + l
        wr = f"{(w / total * 100):.1f}%" if total > 0 else "0.0%"
        
        opp_cls = (opponent_class or "Priest").upper()
        vs_data = deck_data.get("vs", {}).get(opp_cls, {"wins": 0, "losses": 0})
        vw = vs_data.get("wins", 0)
        vl = vs_data.get("losses", 0)
        v_total = vw + vl
        v_wr = f"{(vw / v_total * 100):.1f}%" if v_total > 0 else "0.0%"
        
        cls_title = opp_cls.capitalize() if opp_cls != "UNKNOWN" else "Opponent"
        
        return {
            "deck_winrate": wr,
            "deck_record": f"{w} / {l}",
            "vs_class": f"vs {cls_title}",
            "vs_winrate": v_wr,
            "vs_record": f"{vw} / {vl}",
            "deck_signature": sig or "",
            "deck_name": deck_data.get("latest_name", deck_name)
        }

    ALL_CLASSES = (
        "DEATHKNIGHT", "DEMONHUNTER", "DRUID", "HUNTER", "MAGE",
        "PALADIN", "PRIEST", "ROGUE", "SHAMAN", "WARLOCK", "WARRIOR",
    )

    def _compute_streaks(self, history: List[Dict[str, Any]]) -> Tuple[int, str, int]:
        """Returns (current_streak_len, 'WON'|'LOST'|'', best_win_streak) ordered chronologically."""
        if not history:
            return 0, "", 0
        ordered = sorted(history, key=lambda h: float(h.get("timestamp", 0) or 0))
        best_win = 0
        running_win = 0
        for item in ordered:
            res = str(item.get("result", "")).upper()
            if res in ("WON", "WIN"):
                running_win += 1
                if running_win > best_win:
                    best_win = running_win
            else:
                running_win = 0
        last_res = "WON" if str(ordered[-1].get("result", "")).upper() in ("WON", "WIN") else "LOST"
        cur_streak = 0
        for item in reversed(ordered):
            r = "WON" if str(item.get("result", "")).upper() in ("WON", "WIN") else "LOST"
            if r == last_res:
                cur_streak += 1
            else:
                break
        return cur_streak, last_res, best_win

    @_locked
    def get_analytics_summary(self, replay_recorder=None, deck_filter: str = "") -> Dict[str, Any]:
        """Builds structured personal winrate, matchup matrix, match history, and replay analytics."""
        deck_sigs = self.stats.get("deck_signatures", {}) or {}
        history = list(self.stats.get("history", []) or [])

        # Index replays newest-first and inspect first/coin info for recent replays
        replays_list = replay_recorder.list_replays(limit=100) if replay_recorder else []
        turns_sum = 0
        dur_sum = 0
        replay_turn_cnt = 0
        first_wins = 0
        first_games = 0
        coin_wins = 0
        coin_games = 0
        replay_order_map: Dict[str, str] = {}

        for idx, r in enumerate(replays_list):
            tr = int(r.get("turns", 0) or 0)
            du = int(r.get("duration_sec", 0) or 0)
            if tr > 0:
                turns_sum += tr
                replay_turn_cnt += 1
            if du > 0:
                dur_sum += du
            if idx < 80 and replay_recorder:
                try:
                    full_r = replay_recorder.load_replay(r["id"])
                    order_val = str((full_r or {}).get("play_order") or r.get("play_order") or "").upper()
                    frames = (full_r or {}).get("frames", [])
                    if order_val not in ("FIRST", "COIN") and frames:
                        # Inspect first several frames (Mulligan/Turn 1) for The Coin or first turn_start actor
                        found_order = ""
                        for fr in frames[:8]:
                            b = fr.get("board") or {}
                            f_hand = b.get("friendly_hand") or []
                            o_hand = b.get("opponent_hand") or []
                            if any("COIN" in str(c.get("card_id", "")).upper() or c.get("name") == "The Coin" for c in f_hand):
                                found_order = "COIN"
                                break
                            if any("COIN" in str(c.get("card_id", "")).upper() or c.get("name") == "The Coin" for c in o_hand):
                                found_order = "FIRST"
                                break
                        if not found_order:
                            for fr in frames[:12]:
                                if fr.get("event_type") == "turn_start" and int(fr.get("turn", 0) or 0) <= 2:
                                    act = str(fr.get("actor") or "").lower()
                                    if act == "opponent":
                                        found_order = "COIN"
                                        break
                                    elif act == "friendly":
                                        found_order = "FIRST"
                                        break
                        order_val = found_order or "FIRST"
                    if order_val in ("FIRST", "COIN"):
                        replay_order_map[r["id"]] = order_val
                        is_win = str(r.get("result", "")).upper() == "WON"
                        if order_val == "COIN":
                            coin_games += 1
                            if is_win:
                                coin_wins += 1
                        else:
                            first_games += 1
                            if is_win:
                                first_wins += 1
                except Exception:
                    pass

        # Cross-link history rows with saved replays by closest timestamp + result + opponent class
        used_replays = set()
        enriched_history: List[Dict[str, Any]] = []
        for h in sorted(history, key=lambda x: float(x.get("timestamp", 0) or 0), reverse=True):
            ts = float(h.get("timestamp", 0) or 0)
            res_u = "WON" if str(h.get("result", "")).upper() in ("WON", "WIN") else "LOST"
            opp_u = str(h.get("opponent_class") or "UNKNOWN").upper()
            matched_r = None
            best_dt = 90.0
            for r in replays_list:
                rid = r.get("id")
                if not rid or rid in used_replays:
                    continue
                # Same moment (both are written at match end) -> same match, even if one was corrected later
                if abs(float(r.get("created_at", 0) or 0) - ts) < 15.0:
                    matched_r = r
                    break
                if str(r.get("result", "")).upper() != res_u:
                    continue
                r_opp = str((r.get("opponent") or {}).get("hero_class") or "").upper()
                if r_opp and r_opp != "UNKNOWN" and opp_u != "UNKNOWN" and r_opp != opp_u:
                    continue
                dt = abs(float(r.get("created_at", 0) or 0) - ts)
                if dt < best_dt:
                    best_dt = dt
                    matched_r = r
            if matched_r:
                used_replays.add(matched_r["id"])
            opp_nm = h.get("opponent_name") or ((matched_r or {}).get("opponent") or {}).get("name", "")
            opp_arch = h.get("opponent_archetype") or ((matched_r or {}).get("opponent") or {}).get("archetype", "")
            enriched_history.append({
                "timestamp": int(ts),
                "deck_signature": h.get("deck_signature", ""),
                "deck_name": h.get("deck_name", "Custom Deck"),
                "friendly_class": str(h.get("friendly_class") or "UNKNOWN").upper(),
                "opponent_class": opp_u,
                "opponent_name": opp_nm,
                "opponent_archetype": opp_arch,
                "opponent_key_cards": list(h.get("opponent_key_cards") or [])[:4],
                "opponent_note": self.get_opponent_note(opp_nm),
                "result": res_u,
                "game_mode": h.get("game_mode", (matched_r or {}).get("game_mode", "TOURNAMENT")),
                "game_format": (matched_r or {}).get("game_format", "STANDARD"),
                "turns": (matched_r or {}).get("turns", 0),
                "duration_sec": (matched_r or {}).get("duration_sec", 0),
                "play_order": h.get("play_order") or (replay_order_map.get(matched_r["id"], "") if matched_r else ""),
                "replay_id": matched_r["id"] if matched_r else "",
            })

        # Also surface any unlinked standalone replays in recent history
        for r in replays_list:
            if r["id"] in used_replays:
                continue
            p = r.get("player") or {}
            o = r.get("opponent") or {}
            o_nm = o.get("name", "")
            enriched_history.append({
                "timestamp": int(r.get("created_at", 0) or 0),
                "deck_signature": p.get("deck_signature", ""),
                "deck_name": p.get("deck_name", "Custom Deck"),
                "friendly_class": str(p.get("hero_class") or "UNKNOWN").upper(),
                "opponent_class": str(o.get("hero_class") or "UNKNOWN").upper(),
                "opponent_name": o_nm,
                "opponent_archetype": o.get("archetype", ""),
                "opponent_key_cards": [],
                "opponent_note": self.get_opponent_note(o_nm),
                "result": str(r.get("result", "WON")).upper(),
                "game_mode": r.get("game_mode", "TOURNAMENT"),
                "game_format": r.get("game_format", "STANDARD"),
                "turns": int(r.get("turns", 0) or 0),
                "duration_sec": int(r.get("duration_sec", 0) or 0),
                "play_order": replay_order_map.get(r["id"], ""),
                "replay_id": r["id"],
            })

        enriched_history.sort(key=lambda x: x["timestamp"], reverse=True)

        # Unified aggregation directly from deduplicated enriched_history so TOTAL MATCHES,
        # Class Matchup Matrix, My Decks Performance, Match History, and Rivals ALWAYS match 100%.
        decks_agg: Dict[str, Dict[str, Any]] = {}
        total_wins = 0
        total_losses = 0
        matrix: Dict[str, Dict[str, Any]] = {
            cls: {"wins": 0, "losses": 0, "games": 0, "winrate": 0.0}
            for cls in self.ALL_CLASSES
        }

        filter_norm = str(deck_filter or "").strip()
        for item in enriched_history:
            d_sig = str(item.get("deck_signature") or "").strip()
            d_name = str(item.get("deck_name") or "Custom Deck").strip() or "Custom Deck"
            # Prefer canonical signature if known, else deck name
            if d_sig and d_sig in deck_sigs:
                d_name = deck_sigs[d_sig].get("latest_name") or d_name
            d_key = d_sig or d_name

            d_ent = decks_agg.get(d_key)
            if d_ent is None:
                d_ent = {
                    "signature": d_sig or d_name,
                    "deck_name": d_name,
                    "wins": 0,
                    "losses": 0,
                    "games": 0,
                    "replay_count": 0,
                    "vs": {},
                }
                decks_agg[d_key] = d_ent

            is_w = (item.get("result") == "WON")
            d_ent["games"] += 1
            if is_w:
                d_ent["wins"] += 1
            else:
                d_ent["losses"] += 1
            if item.get("replay_id"):
                d_ent["replay_count"] += 1

            opp_c = str(item.get("opponent_class") or "UNKNOWN").upper()
            vs_cell = d_ent["vs"].setdefault(opp_c, {"wins": 0, "losses": 0, "games": 0, "winrate": 0.0})
            vs_cell["games"] += 1
            if is_w:
                vs_cell["wins"] += 1
            else:
                vs_cell["losses"] += 1

            if not filter_norm or filter_norm in (d_sig, d_name, d_key):
                if is_w:
                    total_wins += 1
                else:
                    total_losses += 1
                if opp_c in matrix:
                    matrix[opp_c]["wins"] += 1 if is_w else 0
                    matrix[opp_c]["losses"] += 0 if is_w else 1
                    matrix[opp_c]["games"] += 1

        decks_list: List[Dict[str, Any]] = []
        for d_ent in decks_agg.values():
            g = d_ent["games"]
            d_ent["winrate"] = round((d_ent["wins"] / g) * 100.0, 1) if g > 0 else 0.0
            for cv in d_ent["vs"].values():
                cg = cv["games"]
                cv["winrate"] = round((cv["wins"] / cg) * 100.0, 1) if cg > 0 else 0.0
            decks_list.append(d_ent)

        for cell in matrix.values():
            cg = cell["games"]
            cell["winrate"] = round((cell["wins"] / cg) * 100.0, 1) if cg > 0 else 0.0

        decks_list.sort(key=lambda d: (d["games"], d["winrate"]), reverse=True)
        # Enrich decks_list with last_played, avg_turns, and 1st/Coin splits from history
        deck_meta_agg: Dict[str, Dict[str, Any]] = {}
        for h in enriched_history:
            for dk in (h.get("deck_signature"), h.get("deck_name")):
                if not dk:
                    continue
                m = deck_meta_agg.setdefault(dk, {"last_played": 0, "turns_sum": 0, "turns_cnt": 0, "first_w": 0, "first_g": 0, "coin_w": 0, "coin_g": 0})
                ts_v = int(h.get("timestamp", 0) or 0)
                if ts_v > m["last_played"]:
                    m["last_played"] = ts_v
                tr_v = int(h.get("turns", 0) or 0)
                if tr_v > 0:
                    m["turns_sum"] += tr_v
                    m["turns_cnt"] += 1
                po = h.get("play_order", "")
                if po == "FIRST":
                    m["first_g"] += 1
                    if h.get("result") == "WON":
                        m["first_w"] += 1
                elif po == "COIN":
                    m["coin_g"] += 1
                    if h.get("result") == "WON":
                        m["coin_w"] += 1

        for d in decks_list:
            m = deck_meta_agg.get(d["signature"]) or deck_meta_agg.get(d["deck_name"]) or {}
            d["last_played"] = m.get("last_played", 0)
            d["avg_turns"] = round(m["turns_sum"] / m["turns_cnt"], 1) if m.get("turns_cnt") else 0.0
            d["first_games"] = m.get("first_g", 0)
            d["first_winrate"] = round((m["first_w"] / m["first_g"]) * 100.0, 1) if m.get("first_g") else 0.0
            d["coin_games"] = m.get("coin_g", 0)
            d["coin_winrate"] = round((m["coin_w"] / m["coin_g"]) * 100.0, 1) if m.get("coin_g") else 0.0

        total_games = total_wins + total_losses
        overall_wr = round((total_wins / total_games) * 100.0, 1) if total_games > 0 else 0.0
        filtered_hist = [
            h for h in enriched_history
            if not filter_norm or filter_norm in (h.get("deck_signature"), h.get("deck_name"))
        ]
        cur_streak, streak_type, best_streak = self._compute_streaks(filtered_hist)
        recent_form = ["W" if h.get("result") == "WON" else "L" for h in filtered_hist[:12]]
        played_mu = [(cls, c) for cls, c in matrix.items() if c.get("games", 0) > 0]
        best_mu = None
        worst_mu = None
        if played_mu:
            best_c, best_d = max(played_mu, key=lambda x: (x[1]["winrate"], x[1]["games"]))
            worst_c, worst_d = min(played_mu, key=lambda x: (x[1]["winrate"], -x[1]["games"]))
            best_mu = {"class": best_c, "winrate": best_d["winrate"], "games": best_d["games"]}
            worst_mu = {"class": worst_c, "winrate": worst_d["winrate"], "games": worst_d["games"]}

        return {
            "summary": {
                "total_games": total_games,
                "wins": total_wins,
                "losses": total_losses,
                "winrate": overall_wr,
                "current_streak": cur_streak,
                "streak_type": streak_type,
                "best_win_streak": best_streak,
                "avg_turns": round(turns_sum / replay_turn_cnt, 1) if replay_turn_cnt > 0 else 0.0,
                "avg_duration_sec": int(round(dur_sum / len(replays_list))) if replays_list else 0,
                "first_games": first_games,
                "first_winrate": round((first_wins / first_games) * 100.0, 1) if first_games > 0 else 0.0,
                "coin_games": coin_games,
                "coin_winrate": round((coin_wins / coin_games) * 100.0, 1) if coin_games > 0 else 0.0,
                "replay_count": len(replays_list),
                "recent_form": recent_form,
                "best_matchup": best_mu,
                "worst_matchup": worst_mu,
            },
            "decks": decks_list,
            "matchup_matrix": matrix,
            "recent_matches": filtered_hist[:2000],
            "rivals": self.get_rivals_summary(filtered_hist),
        }

    @_locked
    def reset_all(self):
        """Tüm istatistikleri sıfırlar."""
        self.stats = {
            "deck_signatures": {},
            "name_to_sig": {},
            "id_to_sig": {},
            "opponent_notes": {},
            "history": []
        }
        self._rivalry_cache.clear()
        self._save()
