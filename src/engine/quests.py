import os
import json
import re
import difflib
from typing import List, Dict, Any, Optional

DEFAULT_ACTIVE_QUESTS: List[Dict[str, Any]] = [
    {
        "id": "weekly_win_5_ranked",
        "category": "weekly",
        "reward_type": "xp",
        "reward_amount": 2500,
        "text": "Win 5 games in Ranked Traditional Hearthstone",
        "progress": 0,
        "max_progress": 5,
        "target_classes": []
    },
    {
        "id": "weekly_deal_400_damage",
        "category": "weekly",
        "reward_type": "xp",
        "reward_amount": 1750,
        "text": "Deal 400 damage",
        "progress": 0,
        "max_progress": 400,
        "target_classes": []
    },
    {
        "id": "weekly_spend_500_mana",
        "category": "weekly",
        "reward_type": "xp",
        "reward_amount": 1750,
        "text": "Spend 500 Mana",
        "progress": 0,
        "max_progress": 500,
        "target_classes": []
    },
    {
        "id": "daily_play_3_games_dh_druid_mage",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Play 3 games as Demon Hunter, Druid or Mage",
        "progress": 0,
        "max_progress": 3,
        "target_classes": ["DEMONHUNTER", "DRUID", "MAGE"]
    },
    {
        "id": "daily_draw_30_cards",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Draw 30 cards",
        "progress": 0,
        "max_progress": 30,
        "target_classes": []
    },
    {
        "id": "daily_play_30_minions",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Play 30 minions",
        "progress": 0,
        "max_progress": 30,
        "target_classes": []
    }
]

# Bilinen Tüm Hearthstone Görevleri Kataloğu (OCR Doğrulama ve Kullanıcı Seçim Menüsü için)
KNOWN_QUEST_CATALOG: List[Dict[str, Any]] = [
    # --- HAFTALIK (WEEKLY) ---
    {
        "id": "weekly_win_5_ranked",
        "category": "weekly",
        "reward_type": "xp",
        "reward_amount": 2500,
        "text": "Win 5 games in Ranked Traditional Hearthstone",
        "max_progress": 5,
        "target_classes": []
    },
    {
        "id": "weekly_deal_400_damage",
        "category": "weekly",
        "reward_type": "xp",
        "reward_amount": 1750,
        "text": "Deal 400 damage",
        "max_progress": 400,
        "target_classes": []
    },
    {
        "id": "weekly_spend_500_mana",
        "category": "weekly",
        "reward_type": "xp",
        "reward_amount": 1750,
        "text": "Spend 500 Mana",
        "max_progress": 500,
        "target_classes": []
    },
    {
        "id": "weekly_play_50_battlecry",
        "category": "weekly",
        "reward_type": "xp",
        "reward_amount": 1750,
        "text": "Play 50 Battlecry cards",
        "max_progress": 50,
        "target_classes": []
    },
    {
        "id": "weekly_play_30_deathrattle",
        "category": "weekly",
        "reward_type": "xp",
        "reward_amount": 1750,
        "text": "Play 30 Deathrattle cards",
        "max_progress": 30,
        "target_classes": []
    },
    {
        "id": "weekly_use_hero_power_30",
        "category": "weekly",
        "reward_type": "xp",
        "reward_amount": 1750,
        "text": "Use your Hero Power 30 times",
        "max_progress": 30,
        "target_classes": []
    },
    {
        "id": "weekly_win_5_brawl_bg_arena",
        "category": "weekly",
        "reward_type": "xp",
        "reward_amount": 1750,
        "text": "Win 5 games in Tavern Brawl, Battlegrounds, or Arena",
        "max_progress": 5,
        "target_classes": []
    },
    {
        "id": "weekly_finish_top_4_bg",
        "category": "weekly",
        "reward_type": "xp",
        "reward_amount": 1750,
        "text": "Finish in the Top 4 in Battlegrounds",
        "max_progress": 4,
        "target_classes": []
    },
    # --- GÜNLÜK (DAILY) ---
    {
        "id": "daily_play_3_dh_druid_mage",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Play 3 games as Demon Hunter, Druid or Mage",
        "max_progress": 3,
        "target_classes": ["DEMONHUNTER", "DRUID", "MAGE"]
    },
    {
        "id": "daily_play_3_dk_paladin_priest",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Play 3 games as Death Knight, Paladin or Priest",
        "max_progress": 3,
        "target_classes": ["DEATHKNIGHT", "PALADIN", "PRIEST"]
    },
    {
        "id": "daily_play_3_rogue_shaman_warlock",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Play 3 games as Rogue, Shaman or Warlock",
        "max_progress": 3,
        "target_classes": ["ROGUE", "SHAMAN", "WARLOCK"]
    },
    {
        "id": "daily_play_3_hunter_mage_paladin",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Play 3 games as Hunter, Mage or Paladin",
        "max_progress": 3,
        "target_classes": ["HUNTER", "MAGE", "PALADIN"]
    },
    {
        "id": "daily_play_3_warrior_priest_druid",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Play 3 games as Warrior, Priest or Druid",
        "max_progress": 3,
        "target_classes": ["WARRIOR", "PRIEST", "DRUID"]
    },
    {
        "id": "daily_draw_30_cards",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Draw 30 cards",
        "max_progress": 30,
        "target_classes": []
    },
    {
        "id": "daily_play_30_minions",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Play 30 minions",
        "max_progress": 30,
        "target_classes": []
    },
    {
        "id": "daily_play_25_spells",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Play 25 spells",
        "max_progress": 25,
        "target_classes": []
    },
    {
        "id": "daily_play_6_weapons",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Play 6 weapons",
        "max_progress": 6,
        "target_classes": []
    },
    {
        "id": "daily_deal_100_damage",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Deal 100 damage",
        "max_progress": 100,
        "target_classes": []
    },
    {
        "id": "daily_spend_50_mana",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Spend 50 Mana",
        "max_progress": 50,
        "target_classes": []
    },
    {
        "id": "daily_use_hero_power_20",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Use your Hero Power 20 times",
        "max_progress": 20,
        "target_classes": []
    },
    {
        "id": "daily_destroy_25_minions",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Destroy 25 minions",
        "max_progress": 25,
        "target_classes": []
    },
    {
        "id": "daily_gain_20_armor",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Gain 20 Armor",
        "max_progress": 20,
        "target_classes": []
    },
    {
        "id": "daily_take_20_turns",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Take 20 turns",
        "max_progress": 20,
        "target_classes": []
    },
    {
        "id": "daily_play_10_divine_shield",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Play 10 cards with Divine Shield",
        "max_progress": 10,
        "target_classes": []
    },
    {
        "id": "daily_play_10_taunt",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Play 10 cards with Taunt",
        "max_progress": 10,
        "target_classes": []
    },
    {
        "id": "daily_play_10_rush",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Play 10 cards with Rush",
        "max_progress": 10,
        "target_classes": []
    },
    {
        "id": "daily_play_12_beasts",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Play 12 Beasts",
        "max_progress": 12,
        "target_classes": []
    },
    {
        "id": "daily_play_12_demons",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Play 12 Demons",
        "max_progress": 12,
        "target_classes": []
    },
    {
        "id": "daily_play_12_elementals",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Play 12 Elementals",
        "max_progress": 12,
        "target_classes": []
    },
    {
        "id": "daily_play_12_mechs",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Play 12 Mechs",
        "max_progress": 12,
        "target_classes": []
    },
    {
        "id": "daily_play_12_undead",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Play 12 Undead",
        "max_progress": 12,
        "target_classes": []
    },
    {
        "id": "daily_play_12_dragons",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Play 12 Dragons",
        "max_progress": 12,
        "target_classes": []
    },
    {
        "id": "daily_play_10_tradeable",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Play 10 Tradeable cards",
        "max_progress": 10,
        "target_classes": []
    },
    {
        "id": "daily_play_10_locations",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1000,
        "text": "Play 10 Locations",
        "max_progress": 10,
        "target_classes": []
    },
    {
        "id": "daily_challenge_friend",
        "category": "daily",
        "reward_type": "xp",
        "reward_amount": 1500,
        "text": "Challenge a Friend",
        "max_progress": 1,
        "target_classes": []
    }
]


class QuestsManager:
    """
    Firestone stili Günlük/Haftalık/Etkinlik Görevleri (Quests) Yöneticisi.
    Kullanıcının görev menüsüne tekrar tekrar dönmesini engelleyerek,
    ekranda görev ilerlemelerini, ödülleri ve kalan sayıları canlı gösterir.
    """
    def __init__(self, data_file: str = "data/quests.json"):
        from src.utils.paths import get_writable_data_path

        self.data_file = os.path.abspath(data_file) if os.path.isabs(data_file) else get_writable_data_path(os.path.basename(data_file))
        os.makedirs(os.path.dirname(self.data_file), exist_ok=True)
        self.quests: List[Dict[str, Any]] = self._load()
        if self._is_corrupted(self.quests):
            self.reset_to_default_quests()

    def _is_single_quest_corrupted(self, q: Dict[str, Any]) -> bool:
        """Tek bir görevin bozuk veya diyalog metni olup olmadığını doğrular."""
        if not isinstance(q, dict):
            return True
        txt = q.get("text", "").lower()
        if len(txt) < 4 or q.get("max_progress", 0) <= 0:
            return True
        corrupt_words = [
            "hope's end", "vignette", "yogg-saron", "ünloc", "season ks in",
            "black goat", "signet ring", "3455", "part6", "part 6", "journey", "ivaves"
        ]
        return any(cw in txt for cw in corrupt_words)

    def _is_corrupted(self, quests: List[Dict[str, Any]]) -> bool:
        """Hatalı veya diyalog metinlerinden oluşan bozuk görevleri algılar."""
        if not quests:
            return True
        return any(self._is_single_quest_corrupted(q) for q in quests)

    def _load(self) -> List[Dict[str, Any]]:
        if os.path.exists(self.data_file):
            try:
                with open(self.data_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, list) and len(data) > 0:
                        clean_data = [q for q in data if not self._is_single_quest_corrupted(q)]
                        if clean_data:
                            return clean_data
            except Exception:
                pass
        return [dict(q) for q in DEFAULT_ACTIVE_QUESTS]

    def _save(self, quests: List[Dict[str, Any]] = None):
        if quests is None:
            quests = self.quests
        try:
            with open(self.data_file, "w", encoding="utf-8") as f:
                json.dump(quests, f, indent=2, ensure_ascii=False)
        except Exception:
            pass

    def reset_to_default_quests(self):
        """Görev listesini temiz ve gerçek Hearthstone aktif görevleri ile sıfırlar."""
        self.quests = [dict(q) for q in DEFAULT_ACTIVE_QUESTS]
        self._save()

    def sync_from_ocr(self, quests: List[Dict[str, Any]]):
        """Ekran OCR taramasından gelen doğrulanmış görevleri kaydeder."""
        if quests:
            valid_quests = [q for q in quests if not self._is_single_quest_corrupted(q)]
            if valid_quests:
                self.quests = valid_quests
                self._save()

    def clear_all(self):
        """Tüm görevleri temizler."""
        self.quests = []
        self._save()

    def add_quest(self, quest_dict: Dict[str, Any]):
        """Yeni bir görev ekler veya var olanı günceller."""
        qid = quest_dict.get("id", "")
        # Aynı ID varsa güncelle
        for i, q in enumerate(self.quests):
            if q.get("id") == qid:
                self.quests[i] = dict(quest_dict)
                self._save()
                return
        self.quests.append(dict(quest_dict))
        self._save()

    def remove_quest(self, quest_id: str):
        """Belirtilen görevi listeden çıkarır."""
        self.quests = [q for q in self.quests if q.get("id") != quest_id]
        self._save()

    # --- CANLI OYUN İÇİ GÖREV İLERLEME METOTLARI ---

    def on_mana_spent(self, amount: int):
        """Mana harcandığında (Spend 500 Mana / Spend 50 Mana) sayacı artırır."""
        if amount <= 0:
            return
        changed = False
        for q in self.quests:
            if q["progress"] < q["max_progress"]:
                txt = q.get("text", "").lower()
                if "spend" in txt and "mana" in txt:
                    q["progress"] = min(q["max_progress"], q["progress"] + amount)
                    changed = True
        if changed:
            self._save()

    def on_damage_dealt(self, amount: int):
        """Hasar verildiğinde (Deal 400 damage / Deal 100 damage) sayacı artırır."""
        if amount <= 0:
            return
        changed = False
        for q in self.quests:
            if q["progress"] < q["max_progress"]:
                txt = q.get("text", "").lower()
                if "deal" in txt and "damage" in txt:
                    q["progress"] = min(q["max_progress"], q["progress"] + amount)
                    changed = True
        if changed:
            self._save()

    def on_hero_power_used(self, count: int = 1):
        """Kahraman gücü kullanıldığında sayacı artırır."""
        if count <= 0:
            return
        changed = False
        for q in self.quests:
            if q["progress"] < q["max_progress"]:
                txt = q.get("text", "").lower()
                if "hero power" in txt:
                    q["progress"] = min(q["max_progress"], q["progress"] + count)
                    changed = True
        if changed:
            self._save()

    def on_card_played(
        self,
        card_name: str,
        card_type: str,
        mechanics: List[str] = None,
        race: str = None,
        is_friendly: bool = True,
        is_ranked: bool = True
    ):
        """Kart oynandığında (Silah, Büyü, Minyon, Battlecry vb.) sayacı artırır."""
        if not is_friendly:
            return
        changed = False
        c_type = (card_type or "").upper()
        mechs = [m.upper() for m in (mechanics or [])]
        rc = (race or "").upper()

        for q in self.quests:
            if q["progress"] < q["max_progress"]:
                txt = q.get("text", "").lower()
                inc = 2 if (is_ranked and "ranked +1" in txt) else 1

                # Silah (Play 6 weapons)
                if "weapon" in txt and c_type == "WEAPON":
                    q["progress"] = min(q["max_progress"], q["progress"] + inc)
                    changed = True
                # Büyü (Play 25 spells)
                elif "spell" in txt and c_type == "SPELL":
                    q["progress"] = min(q["max_progress"], q["progress"] + inc)
                    changed = True
                # Minyon (Play 30 minions)
                elif "minion" in txt and c_type == "MINION":
                    q["progress"] = min(q["max_progress"], q["progress"] + inc)
                    changed = True
                # Battlecry (Play 50 Battlecry cards)
                elif "battlecry" in txt and ("BATTLECRY" in mechs or "battlecry" in card_name.lower()):
                    q["progress"] = min(q["max_progress"], q["progress"] + inc)
                    changed = True
                # Deathrattle (Play 30 Deathrattle cards)
                elif "deathrattle" in txt and ("DEATHRATTLE" in mechs or "deathrattle" in card_name.lower()):
                    q["progress"] = min(q["max_progress"], q["progress"] + inc)
                    changed = True
                # Taunt
                elif "taunt" in txt and "TAUNT" in mechs:
                    q["progress"] = min(q["max_progress"], q["progress"] + inc)
                    changed = True
                # Divine Shield
                elif "divine shield" in txt and "DIVINE_SHIELD" in mechs:
                    q["progress"] = min(q["max_progress"], q["progress"] + inc)
                    changed = True
                # Rush
                elif "rush" in txt and "RUSH" in mechs:
                    q["progress"] = min(q["max_progress"], q["progress"] + inc)
                    changed = True
                # Irk bazlı (Beast, Demon, Dragon, Elemental, Mech, Undead)
                elif "beast" in txt and rc == "BEAST":
                    q["progress"] = min(q["max_progress"], q["progress"] + inc)
                    changed = True
                elif "demon" in txt and rc == "DEMON":
                    q["progress"] = min(q["max_progress"], q["progress"] + inc)
                    changed = True
                elif "dragon" in txt and rc == "DRAGON":
                    q["progress"] = min(q["max_progress"], q["progress"] + inc)
                    changed = True
                elif "elemental" in txt and rc == "ELEMENTAL":
                    q["progress"] = min(q["max_progress"], q["progress"] + inc)
                    changed = True
                elif "mech" in txt and rc == "MECHANICAL":
                    q["progress"] = min(q["max_progress"], q["progress"] + inc)
                    changed = True
                elif "undead" in txt and rc == "UNDEAD":
                    q["progress"] = min(q["max_progress"], q["progress"] + inc)
                    changed = True
                # Location
                elif "location" in txt and c_type == "LOCATION":
                    q["progress"] = min(q["max_progress"], q["progress"] + inc)
                    changed = True

        if changed:
            self._save()

    def on_card_drawn(self, count: int = 1, is_friendly: bool = True):
        """Kart çekildiğinde (Draw 30 cards) sayacı artırır."""
        if not is_friendly or count <= 0:
            return
        changed = False
        for q in self.quests:
            if q["progress"] < q["max_progress"]:
                txt = q.get("text", "").lower()
                if "draw" in txt and "card" in txt:
                    q["progress"] = min(q["max_progress"], q["progress"] + count)
                    changed = True
        if changed:
            self._save()

    def on_turn_taken(self):
        """Oyuncu turuna geçtiğinde (Take 20 turns) sayacı artırır."""
        changed = False
        for q in self.quests:
            if q["progress"] < q["max_progress"]:
                txt = q.get("text", "").lower()
                if "take" in txt and "turn" in txt:
                    q["progress"] = min(q["max_progress"], q["progress"] + 1)
                    changed = True
        if changed:
            self._save()

    def on_game_completed(self, friendly_class: str, is_win: bool = False, is_ranked: bool = True):
        """Maç bittiğinde ilgili görevlerin sayacını otomatik artırır."""
        f_cls = (friendly_class or "").upper()
        changed = False

        for q in self.quests:
            if q["progress"] < q["max_progress"]:
                txt = q.get("text", "").lower()
                # Dereceli galibiyet görevi: "Win 5 games in Ranked Traditional Hearthstone"
                if "win" in txt and "ranked" in txt:
                    if is_win and is_ranked:
                        q["progress"] = min(q["max_progress"], q["progress"] + 1)
                        changed = True
                # Sınıf bazlı görevler: "Play 3 games as Demon Hunter, Druid or Mage"
                elif q.get("target_classes"):
                    targets = [c.upper() for c in q["target_classes"]]
                    if f_cls in targets or any(t in f_cls for t in targets):
                        q["progress"] = min(q["max_progress"], q["progress"] + 1)
                        changed = True
                # Genel geleneksel mod oyunları
                elif "traditional" in txt or "traditional mode" in txt:
                    inc = 2 if is_win else 1
                    q["progress"] = min(q["max_progress"], q["progress"] + inc)
                    changed = True

        if changed:
            self._save()

    def get_quests(self, include_completed: bool = False) -> List[Dict[str, Any]]:
        res = []
        for q in self.quests:
            cur = q.get("progress", 0)
            tot = q.get("max_progress", 1)
            is_done = cur >= tot
            if not include_completed and is_done:
                continue
            item = dict(q)
            item["completed"] = is_done
            res.append(item)
        res.sort(key=lambda x: 1 if x.get("completed") else 0)
        return res

    def get_active_quests(self) -> List[Dict[str, Any]]:
        return [q for q in self.quests if q.get("progress", 0) < q.get("max_progress", 1)]

    def get_all_quests(self) -> List[Dict[str, Any]]:
        return self.quests

    def get_completed_count(self) -> int:
        return sum(1 for q in self.quests if q.get("progress", 0) >= q.get("max_progress", 1))

    def set_progress(self, quest_id: str, new_val: int):
        for q in self.quests:
            if q["id"] == quest_id:
                q["progress"] = max(0, min(q["max_progress"], new_val))
                self._save()
                break
