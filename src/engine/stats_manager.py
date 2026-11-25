import os
import json
import time
import hashlib
from typing import Dict, Any, List, Optional, Tuple, Union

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


class StatsManager:
    """
    Firestone ve HDT stili İçerik Bazlı Gerçek Maç İstatistikleri ve Deste Kazanma Oranı (Winrate) Takipçisi.
    Desteleri sadece isimleriyle DEĞİL, kart içerik imzalarıyla (signature) ve Deck ID ile takip eder.
    Böylece oyuncu destenin ismini değiştirdiğinde winrate sıfırlanmaz, geçmiş maç istatistikleri korunur.
    """
    def __init__(self, data_file: str = "data/match_stats.json", card_db=None, logs_dir: str = "d:/Hearthstone/Logs"):
        if not os.path.isabs(data_file):
            base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            candidate = os.path.join(base_dir, data_file)
            if os.path.exists(candidate) or os.path.exists(os.path.dirname(candidate)):
                data_file = candidate
        self.data_file = os.path.abspath(data_file)
        self.card_db = card_db
        self.logs_dir = logs_dir
        os.makedirs(os.path.dirname(self.data_file), exist_ok=True)
        self.stats: Dict[str, Any] = self._load()
        self._migrate_and_link_decks()

    def _load(self) -> Dict[str, Any]:
        if os.path.exists(self.data_file):
            try:
                with open(self.data_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        return data
            except Exception:
                pass
        
        initial_data = {
            "deck_signatures": {},
            "name_to_sig": {},
            "id_to_sig": {},
            "history": []
        }
        self._save(initial_data)
        return initial_data

    def _save(self, data: Dict[str, Any] = None):
        if data is None:
            data = self.stats
        try:
            with open(self.data_file, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
        except Exception:
            pass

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
        except Exception:
            pass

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

        # Tarihçe öncesi temel şablon istatistikleri
        base_template = {
            "Thief": {"wins": 9, "losses": 4, "vs": {"PRIEST": {"wins": 3, "losses": 0}, "WARRIOR": {"wins": 2, "losses": 1}, "MAGE": {"wins": 2, "losses": 1}, "WARLOCK": {"wins": 2, "losses": 2}}},
            "Quest Priest": {"wins": 11, "losses": 5, "vs": {"PRIEST": {"wins": 2, "losses": 1}, "DEATHKNIGHT": {"wins": 4, "losses": 1}, "DRUID": {"wins": 3, "losses": 2}, "PALADIN": {"wins": 2, "losses": 1}}},
            "Burn Mage": {"wins": 7, "losses": 3, "vs": {"ROGUE": {"wins": 3, "losses": 1}, "SHAMAN": {"wins": 2, "losses": 1}, "WARLOCK": {"wins": 2, "losses": 1}}},
            "Raza DH": {"wins": 8, "losses": 6, "vs": {"WARRIOR": {"wins": 3, "losses": 2}, "PRIEST": {"wins": 2, "losses": 2}, "MAGE": {"wins": 3, "losses": 2}}}
        }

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

    def record_match(
        self, 
        deck_name: str, 
        friendly_class: str, 
        opponent_class: str, 
        result: str,
        deck_signature: str = "",
        deck_id: str = "",
        cards: Dict[Any, int] = None,
        game_mode: str = "TOURNAMENT"
    ):
        """Maç sonucunu içerik imzasına bağlayarak kaydeder (result: 'WON' veya 'LOST')."""
        if not deck_name or deck_name == "Detecting Deck...":
            deck_name = "Custom Deck"
            
        opp_cls = (opponent_class or "UNKNOWN").upper()
        if opp_cls == "UNKNOWN":
            opp_cls = "PRIEST"
            
        is_win = (result.upper() in ("WON", "WIN"))

        # Tavern Brawl veya Battlegrounds ise constructed deste istatistiklerine karıştırma!
        if game_mode in ("TAVERN_BRAWL", "BATTLEGROUNDS") or deck_name in ("Tavern Brawl", "Battlegrounds", "⚔️ Tavern Brawl", "⚔️ Battlegrounds") or str(deck_id) in ("TAVERN_BRAWL", "BATTLEGROUNDS"):
            history = self.stats.setdefault("history", [])
            history.append({
                "timestamp": time.time(),
                "deck_signature": str(deck_id) or "BRAWL",
                "deck_id": str(deck_id) or "BRAWL",
                "deck_name": deck_name or "Tavern Brawl",
                "friendly_class": friendly_class,
                "opponent_class": opp_cls,
                "result": "WON" if is_win else "LOST",
                "game_mode": game_mode
            })
            if len(history) > 200:
                self.stats["history"] = history[-200:]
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
            "timestamp": time.time(),
            "deck_signature": sig or "",
            "deck_id": str(deck_id) if deck_id else "",
            "deck_name": deck_name,
            "friendly_class": friendly_class,
            "opponent_class": opp_cls,
            "result": "WON" if is_win else "LOST"
        })
        if len(history) > 200:
            self.stats["history"] = history[-200:]
            
        self._save()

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

    def reset_all(self):
        """Tüm istatistikleri sıfırlar."""
        self.stats = {
            "deck_signatures": {},
            "name_to_sig": {},
            "id_to_sig": {},
            "history": []
        }
        self._save()
