import os
import json
import threading
import time
import urllib.request
from typing import Dict, List, Any, Optional
from src.utils.i18n import t
from src.utils.atomic_io import atomic_write_json

HSGURU_API_URL = "https://www.hsguru.com/api/deck-info/{deckcode}"
DEFAULT_REMOTE_META_URL = "https://raw.githubusercontent.com/berkaymhc/Topstone-Releases/main/data/meta_archetypes.json"

class ArchetypePredictor:
    """
    Rakibin oynadığı kartlara ve sınıfına göre HSGuru meta verileriyle
    eşleştirme yapıp desteyi (Archetype) tahmin eden ve kalan muhtemel
    kartları çıkaran motor (Firestone stili).
    """
    def __init__(self, card_db, data_path: Optional[str] = None):
        from src.utils.paths import get_writable_data_path

        self.card_db = card_db
        if not data_path:
            self.data_path = get_writable_data_path("meta_archetypes.json")
        else:
            self.data_path = data_path
        self.archetypes_by_class: Dict[str, List[Dict[str, Any]]] = {}
        self.load()

    def load(self):
        if os.path.exists(self.data_path):
            try:
                with open(self.data_path, "r", encoding="utf-8") as f:
                    self.archetypes_by_class = json.load(f)
                return
            except Exception:
                pass
        # Varsayılan temel Standard meta veritabanını oluştur
        self._init_default_meta()
        self.save()

    def save(self):
        os.makedirs(os.path.dirname(self.data_path), exist_ok=True)
        atomic_write_json(self.data_path, self.archetypes_by_class, ensure_ascii=False, indent=2)

    def query_hsguru_archetype(self, deckcode: str) -> Optional[Dict[str, Any]]:
        """HSGuru API'sine bağlanıp deste kodundan Archetype adını çeker."""
        url = HSGURU_API_URL.format(deckcode=deckcode)
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) HearthstoneTracker/1.0"}
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                if resp.status == 200:
                    data = json.loads(resp.read().decode("utf-8"))
                    return data
        except Exception as e:
            print(f"[HSGuru] API Hatası: {e}")
        return None

    def predict(self, opponent_class: str, played_card_ids: List[str], game_format: str = "STANDARD") -> Dict[str, Any]:
        """
        Rakibin sınıfı, şimdiye kadar oynadığı kart ID'leri ve oyun formatına (Standard/Wild/Twist) göre
        en uyumlu desteyi ve henüz oynamadığı muhtemel kartları hesaplar.
        """
        cname = opponent_class.upper()
        candidates = self.archetypes_by_class.get(cname, [])
        if game_format:
            fmt_upper = game_format.upper()
            filtered_candidates = [a for a in candidates if a.get("format", "STANDARD").upper() == fmt_upper]
            if filtered_candidates:
                candidates = filtered_candidates

        if not candidates or not played_card_ids:
            return {
                "predicted_name": t("meta.analyzing_unknown"),
                "match_rate": 0,
                "likely_unplayed": [],
                "all_matches": []
            }

        # Oynanan kartlar arasında The Coin gibi nötr jenerik kartları ele
        relevant_played = [cid for cid in played_card_ids if "COIN" not in cid.upper()]
        if not relevant_played:
            relevant_played = played_card_ids

        # Oynanan kartların sayımı
        played_counts: Dict[str, int] = {}
        for cid in relevant_played:
            played_counts[cid] = played_counts.get(cid, 0) + 1

        def _match_cid(c_source: str, c_dict: Dict[str, Any]) -> Optional[str]:
            if c_source in c_dict:
                return c_source
            if c_source.startswith("CORE_") and c_source[5:] in c_dict:
                return c_source[5:]
            if ("CORE_" + c_source) in c_dict:
                return "CORE_" + c_source
            return None

        matches = []
        for arch in candidates:
            arch_cards: Dict[str, int] = arch.get("cards", {})
            sig_cards: List[str] = arch.get("signature_cards", [])
            
            matched_score = 0.0
            max_score = 0.0
            
            for cid, count in played_counts.items():
                mcid = _match_cid(cid, arch_cards)
                
                # Jenerik tokenlar, türetilen paralar (örn. Jade Coin CATA_158t) arketip oranını düşürmemeli
                cinfo = self.card_db.get_by_id(cid) if self.card_db else None
                is_noncollectible = cinfo and not cinfo.get("collectible", False)
                if is_noncollectible and not mcid and (cid not in sig_cards):
                    continue

                # İmza kartlar (Signature cards) 4 kat puan ağırlığına sahiptir
                is_sig = (cid in sig_cards or mcid in sig_cards)
                weight = 4.0 if is_sig else 1.0
                max_score += count * weight
                if mcid:
                    matched_cnt = min(count, arch_cards[mcid])
                    matched_score += matched_cnt * weight

            rate = round((matched_score / max_score * 100), 1) if max_score > 0 else 0.0
            
            # Eğer bu arketipin imza kartlarından biri bizzat oynandıysa güven oranını doğrudan yükselt (Aya, Archaedas vb.)
            has_sig = any(_match_cid(scid, played_counts) for scid in sig_cards)
            if has_sig:
                rate = max(rate, 92.0)

            matches.append({
                "name": arch.get("name", "Bilinmeyen"),
                "rate": rate,
                "has_sig": has_sig,
                "winrate": arch.get("winrate", "54.2%"),
                "deckstring": arch.get("deckcode", ""),
                "cards": arch_cards
            })

        matches.sort(key=lambda m: (m["has_sig"], m["rate"]), reverse=True)
        best = matches[0] if matches else None

        likely_unplayed = []
        if best and best["rate"] > 0:
            # En uyumlu destede olup henüz oynanmamış kartlar
            best_cards = best["cards"]
            for cid, total_cnt in best_cards.items():
                already_played = 0
                for pcid, pcnt in played_counts.items():
                    if _match_cid(pcid, {cid: total_cnt}) == cid:
                        already_played += pcnt
                remaining = max(0, total_cnt - already_played)
                if remaining > 0:
                    cinfo = self.card_db.get_by_id(cid)
                    if not cinfo:
                        continue
                        
                    # 1. Format Kontrolü (Standard ise asla Wild kart listelenemez)
                    if game_format and game_format.upper() == "STANDARD":
                        if hasattr(self.card_db, "is_standard_card") and not self.card_db.is_standard_card(cid):
                            continue
                            
                    # 2. Sınıf Kontrolü (Rakip kahramanın sınıfına veya nötre ait olmalı)
                    ccls = (cinfo.get("cardClass") or "NEUTRAL").upper()
                    classes = [cl.upper() for cl in (cinfo.get("classes") or [])]
                    if ccls != "NEUTRAL" and ccls != cname and cname not in classes:
                        continue

                    likely_unplayed.append({
                        "card_id": cid,
                        "name": cinfo.get("name", cid),
                        "cost": cinfo.get("cost", 0),
                        "count": remaining,
                        "rarity": cinfo.get("rarity", "COMMON")
                    })
            likely_unplayed.sort(key=lambda c: (c["cost"], c["name"]))

        # İmza kart oynandıysa veya eşleşme oranı >= 20.0 ise adı kesin göster
        is_identified = best and (best.get("has_sig") or best["rate"] >= 20.0)

        return {
            "predicted_name": best["name"] if is_identified else "Tespit Ediliyor...",
            "match_rate": best["rate"] if best else 0,
            "winrate": best.get("winrate", "") if best else "",
            "likely_unplayed": likely_unplayed[:15], # En muhtemel 15 kart
            "all_matches": [{"name": m["name"], "rate": m["rate"], "winrate": m.get("winrate", "")} for m in matches[:3]]
        }

    def _init_default_meta(self):
        """En yaygın Standard meta arketiplerinin güncel tanımları (HSGuru / Ladder)."""
        self.archetypes_by_class = {
            "WARRIOR": [
                {
                    "name": "Archaedas Control Warrior",
                    "winrate": "54.8%",
                    "format": "STANDARD",
                    "signature_cards": ["BE_055", "BE_055t", "BE_561", "BE_572", "CAP_105", "CAP_407", "TIME_054"],
                    "cards": {
                        "BE_055": 1, "BE_055t": 1, "BE_561": 2, "BE_572": 2, "CAP_105": 2, "CAP_407": 1,
                        "TIME_054": 2, "CORE_EX1_407": 2, "CORE_CS2_108": 2, "CORE_EX1_606": 2
                    }
                },
                {
                    "name": "Pirate Warrior",
                    "winrate": "56.4%",
                    "format": "STANDARD",
                    "cards": {
                        "JAIL_421": 1, "JAIL_384": 1, "CAP_106": 1, "CORE_REV_990": 2,
                        "EDR_492": 2, "FIR_929": 2, "FIR_939": 2, "CATA_582": 2, "CATA_584": 2,
                        "CATA_585": 2, "CAP_102": 2, "CAP_103": 2, "CAP_104": 2, "CAP_105": 2,
                        "CAP_107": 2, "BE_572": 2, "BE_561": 2, "CORE_EX1_606": 2
                    }
                },
                {
                    "name": "Odyn Control Warrior",
                    "winrate": "52.8%",
                    "format": "STANDARD",
                    "cards": {
                        "CORE_CS2_108": 2, "CORE_EX1_407": 2, "CORE_EX1_410": 2, "CORE_EX1_606": 2,
                        "WW_331": 1
                    }
                },
                {
                    "name": "Reno Highlander Warrior",
                    "winrate": "51.5%",
                    "format": "STANDARD",
                    "cards": {
                        "WW_0700": 1, "WW_331": 1, "CORE_EX1_407": 1, "CORE_CS2_108": 1
                    }
                }
            ],
            "DEMONHUNTER": [
                {
                    "name": "Raza Demon Hunter",
                    "winrate": "55.8%",
                    "cards": {
                        "CORE_YOP_001": 1, "CORE_SCH_713": 1, "TLC_901": 1, "TIME_020": 1,
                        "CORE_EX1_005": 2, "CORE_SW_072": 2, "CORE_SW_066": 2, "CORE_UNG_205": 2,
                        "TLC_902": 2, "END_004": 2, "END_008": 2, "CATA_526": 2, "CORE_TTN_843": 2,
                        "JAIL_206": 2, "JAIL_EVENT_101": 2, "BE_877": 2
                    }
                }
            ],
            "PALADIN": [
                {
                    "name": "Infinity Paladin",
                    "winrate": "57.2%",
                    "cards": {
                        "DINO_410": 1, "DINO_411": 1, "CORE_EX1_619": 2, "CORE_NEW1_018": 2,
                        "CORE_ICC_038": 2, "CORE_NEW1_020": 2, "CORE_UNG_205": 2, "EDR_251": 2,
                        "TIME_015": 2, "CORE_DMF_067": 2, "END_012": 2, "END_013": 2,
                        "JAIL_326": 2, "JAIL_377": 2, "BE_153": 2, "BE_154": 2
                    }
                },
                {
                    "name": "Showdown Aggro Paladin",
                    "winrate": "53.6%",
                    "cards": {
                        "WW_344": 2, "WW_345": 2, "CORE_EX1_362": 2, "CORE_CS2_092": 2
                    }
                }
            ],
            "PRIEST": [
                {
                    "name": "Quest Priest",
                    "winrate": "54.7%",
                    "cards": {
                        "TLC_817": 1, "CAP_806": 1, "BE_017": 1, "BE_861": 1, "TLC_816": 2,
                        "DINO_426": 2, "CORE_CS2_004": 2, "CATA_302": 2, "CATA_308": 2,
                        "JAIL_912": 2, "JAIL_941": 2, "CAP_801": 2, "CAP_804": 2, "CAP_805": 2,
                        "BE_220": 2, "BE_221": 2, "BE_223": 2
                    }
                },
                {
                    "name": "Thief Priest",
                    "winrate": "52.3%",
                    "cards": {
                        "TIME_890": 1, "JAIL_430": 1, "CORE_EX1_197": 2, "EDR_449": 2,
                        "EDR_476": 2, "EDR_970": 2, "JAIL_912": 2, "JAIL_432": 2, "JAIL_433": 2, "BE_221": 2
                    }
                }
            ],
            "DRUID": [
                {
                    "name": "Merithra Druid",
                    "winrate": "55.1%",
                    "cards": {
                        "EDR_000": 1, "EDR_844": 1, "EDR_846": 1, "EDR_856": 1, "FIR_907": 1,
                        "FIR_959": 1, "TLC_100": 1, "CATA_139": 1, "CATA_140": 1, "MEND_046": 1,
                        "BE_854": 1, "BE_009": 1, "CORE_EX1_169": 2, "EDR_270": 2, "TIME_701": 2,
                        "TIME_702": 2, "END_007": 2, "END_011": 2, "CATA_111": 2, "CATA_131": 2, "CATA_132": 2
                    }
                }
            ],
            "MAGE": [
                {
                    "name": "Burn Mage",
                    "winrate": "56.0%",
                    "cards": {
                        "CORE_CS2_024": 1, "FIR_910": 1, "FIR_911": 1, "TLC_364": 1, "END_022": 1,
                        "CATA_458": 1, "CATA_484": 1, "BE_270": 1, "TIME_855": 2, "CORE_DRG_107": 2,
                        "CATA_452": 2, "CATA_485": 2, "CATA_489": 2, "CATA_EVENT_401": 2,
                        "JAIL_312": 2, "CORE_SW_108": 2, "JAIL_321": 2, "BE_251": 2, "BE_EVENT_101": 2
                    }
                },
                {
                    "name": "Quest Mage",
                    "winrate": "54.1%",
                    "format": "STANDARD",
                    "cards": {
                        "EDR_517": 1, "TLC_460": 1, "END_036": 1, "JAIL_319": 1, "CAP_407": 1,
                        "JAIL_EVENT_100": 1, "EDR_872": 2, "TLC_461": 2,
                        "TLC_365": 2, "TIME_857": 2, "TIME_EVENT_999": 2, "CATA_614": 2,
                        "CATA_484": 2, "CATA_485": 2, "CORE_BAR_541": 2, "BE_150": 2
                    }
                }
            ],
            "SHAMAN": [
                {
                    "name": "Zee Shaman",
                    "winrate": "55.3%",
                    "format": "STANDARD",
                    "cards": {
                        "CORE_UNG_205": 1, "EDR_856": 1, "CORE_KAR_061": 1, "CATA_497": 1,
                        "CATA_153": 1, "CATA_190h": 1, "JAIL_800": 1, "JAIL_850": 1,
                        "CORE_UNG_809": 2, "TLC_603": 2, "DINO_411": 2, "CORE_DMF_067": 2,
                        "CORE_WC_042": 2, "CATA_722": 2, "CATA_565": 2, "JAIL_457": 2,
                        "CORE_GIL_531": 2, "BE_349": 2, "BE_870": 2
                    }
                }
            ],
            "ROGUE": [
                {
                    "name": "Jade / Aya Rogue",
                    "winrate": "55.4%",
                    "format": "STANDARD",
                    "signature_cards": ["JAIL_504", "JAIL_503", "JAIL_720", "CATA_158t", "EDR_856", "TIME_875"],
                    "cards": {
                        "JAIL_504": 1, "EDR_856": 1, "TIME_875": 1, "TIME_713": 1, "CORE_RLK_567": 1,
                        "JAIL_503": 2, "JAIL_720": 2, "CATA_200": 2, "CATA_203": 2,
                        "CORE_CS2_072": 2, "CORE_EX1_145": 2, "CORE_EX1_129": 2, "TLC_515": 2
                    }
                },
                {
                    "name": "Custom Rogue",
                    "winrate": "53.9%",
                    "format": "STANDARD",
                    "cards": {
                        "EDR_856": 1, "TIME_875": 1, "TIME_713": 1, "JAIL_504": 1, "CORE_RLK_567": 1,
                        "BE_009": 1, "CORE_CS2_072": 2, "CORE_EX1_145": 2, "CORE_EX1_129": 2,
                        "TLC_515": 2, "TIME_039": 2, "CATA_200": 2, "CATA_203": 2, "CATA_785": 2,
                        "JAIL_503": 2, "CATA_EVENT_402": 2, "JAIL_720": 2
                    }
                }
            ],
            "HUNTER": [
                {
                    "name": "Token / Saddle Hunter",
                    "cards": {
                        "TOY_351": 2, "TOY_357": 2, "CORE_DS1_184": 2
                    }
                }
            ]
        }

    def get_meta_explorer_data(self, game_format: str = "ALL") -> Dict[str, Any]:
        """Returns archetypes grouped by class with enriched card metadata and sorted by winrate."""
        fmt_filter = str(game_format or "ALL").upper()
        result_classes: Dict[str, List[Dict[str, Any]]] = {}
        all_tiers: List[Dict[str, Any]] = []

        for cls_name, arch_list in (self.archetypes_by_class or {}).items():
            cls_upper = str(cls_name).upper()
            cls_items: List[Dict[str, Any]] = []
            for arch in arch_list:
                arch_fmt = str(arch.get("format", "STANDARD")).upper()
                if fmt_filter != "ALL" and arch_fmt != fmt_filter:
                    continue
                raw_wr = str(arch.get("winrate", "50.0%")).replace("%", "").strip()
                try:
                    wr_num = float(raw_wr)
                except ValueError:
                    wr_num = 50.0

                cards_dict = arch.get("cards", {}) or {}
                enriched_cards: List[Dict[str, Any]] = []
                total_cards = 0
                for cid, cnt in cards_dict.items():
                    cinfo = self.card_db.get_by_id(cid) if self.card_db else None
                    c_cnt = int(cnt or 1)
                    total_cards += c_cnt
                    enriched_cards.append({
                        "card_id": cid,
                        "name": cinfo.get("name", cid) if cinfo else cid,
                        "cost": int(cinfo.get("cost", 0) or 0) if cinfo else 0,
                        "rarity": cinfo.get("rarity", "COMMON") if cinfo else "COMMON",
                        "count": c_cnt,
                    })
                enriched_cards.sort(key=lambda x: (x["cost"], x["name"]))

                sig_cids = list(arch.get("signature_cards", []) or [])
                if not sig_cids:
                    sig_cids = [c["card_id"] for c in sorted(enriched_cards, key=lambda x: (x["rarity"] != "LEGENDARY", -x["cost"]))[:4]]
                sig_enriched = []
                for scid in sig_cids[:6]:
                    sinfo = self.card_db.get_by_id(scid) if self.card_db else None
                    sig_enriched.append({
                        "card_id": scid,
                        "name": sinfo.get("name", scid) if sinfo else scid,
                        "cost": int(sinfo.get("cost", 0) or 0) if sinfo else 0,
                    })

                entry = {
                    "name": arch.get("name", "Meta Deck"),
                    "hero_class": cls_upper,
                    "format": arch_fmt,
                    "winrate": f"{wr_num:.1f}%",
                    "winrate_num": wr_num,
                    "total_cards": total_cards,
                    "signature_cards": sig_enriched,
                    "cards": enriched_cards,
                }
                cls_items.append(entry)
                all_tiers.append(entry)

            cls_items.sort(key=lambda x: x["winrate_num"], reverse=True)
            if cls_items:
                result_classes[cls_upper] = cls_items

        all_tiers.sort(key=lambda x: x["winrate_num"], reverse=True)
        return {
            "format": fmt_filter,
            "total_archetypes": len(all_tiers),
            "tier_list": all_tiers,
            "by_class": result_classes,
        }

    def sync_remote_meta(self, remote_url: str = DEFAULT_REMOTE_META_URL, max_age_hours: float = 6.0, force: bool = False) -> bool:
        """Downloads latest meta_archetypes.json from GitHub/CDN when local cache is stale."""
        if not remote_url or not remote_url.startswith("https://"):
            return False
        if not force and os.path.exists(self.data_path):
            try:
                if (time.time() - os.path.getmtime(self.data_path)) <= (float(max_age_hours) * 3600.0):
                    return False
            except Exception:
                pass
        try:
            req = urllib.request.Request(
                remote_url,
                headers={"User-Agent": "TopstoneTracker/1.3"},
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                if resp.status == 200:
                    payload = json.loads(resp.read().decode("utf-8"))
                    if isinstance(payload, dict) and any(isinstance(v, list) for v in payload.values()):
                        self.archetypes_by_class = payload
                        self.save()
                        return True
        except Exception:
            pass
        return False

    def sync_remote_meta_async(self, remote_url: str = DEFAULT_REMOTE_META_URL, max_age_hours: float = 6.0, force: bool = False) -> None:
        threading.Thread(
            target=self.sync_remote_meta,
            args=(remote_url, max_age_hours, force),
            daemon=True,
        ).start()
