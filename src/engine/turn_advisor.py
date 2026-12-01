import re
from typing import List, Dict, Any, Optional
from src.utils.i18n import t

class TurnPlayAdvisor:
    """
    Topstone Akıllı Tur ve Kombinasyon Asistanı (Smart Play & Combo Engine).
    Kullanıcının elindeki kartları, kalan manasını, Hero Power durumunu ve
    kartların efekt/çekme önceliklerini analiz ederek o tur yapılabilecek
    en mantıklı hamle sırasını (kombinasyonunu) önerir.
    """
    def __init__(self, card_db):
        self.card_db = card_db

    def recommend_turn(
        self,
        hand_cards: List[Dict[str, Any]],
        available_mana: int,
        turn: int,
        hero_class: str = "",
        hero_power_cost: int = 2,
        hero_power_used: bool = False
    ) -> Dict[str, Any]:
        if available_mana <= 0 or not hand_cards:
            return {"active": False, "primary": None, "secondary": None}

        # 1. Eldeki oynanabilir kartları tespit et
        playable = []
        for c in hand_cards:
            cid = c.get("card_id", "")
            cinfo = self.card_db.get_by_id(cid) if cid else {}
            cost = cinfo.get("cost", c.get("cost", 0)) if cinfo else c.get("cost", 0)
            
            if cost <= available_mana:
                name = cinfo.get("name", c.get("name", cid)) if cinfo else c.get("name", cid)
                ctype = cinfo.get("type", "SPELL") if cinfo else "SPELL"
                text = (cinfo.get("text", "") or "").lower()
                clean_text = re.sub(r'<[^>]+>', '', text).strip()
                
                # Öncelik analizleri
                is_draw = any(kw in clean_text for kw in ("draw", "discover", "add a", "kart çek", "keşfet"))
                is_combo = "combo:" in clean_text or "kombo:" in clean_text
                is_buff_or_prep = any(kw in clean_text for kw in ("costs (2) less", "costs (1) less", "give a", "gain")) or "preparation" in name.lower() or "coin" in name.lower()
                
                playable.append({
                    "entity_id": c.get("entity_id", 0),
                    "card_id": cid,
                    "name": name,
                    "cost": cost,
                    "type": ctype,
                    "is_draw": is_draw,
                    "is_combo": is_combo,
                    "is_buff_or_prep": is_buff_or_prep
                })

        hp_available = (not hero_power_used) and (available_mana >= hero_power_cost)
        candidates = []

        # 2. A: Tek Kart Hamleleri
        for c in playable:
            spent = c["cost"]
            seq = [c]
            score = (spent / available_mana) * 35.0
            if c["is_draw"]: score += 18.0
            if spent == available_mana: score += 20.0
            candidates.append({"seq": seq, "spent": spent, "score": score, "hp": False})

            # Tek Kart + Hero Power
            if hp_available and (spent + hero_power_cost <= available_mana):
                hp_spent = spent + hero_power_cost
                hp_score = (hp_spent / available_mana) * 35.0 + 15.0
                if c["is_draw"]: hp_score += 18.0
                if hp_spent == available_mana: hp_score += 25.0 # 0 mana israfı
                hp_item = {"name": "Hero Power", "cost": hero_power_cost, "is_draw": False, "is_combo": False, "is_buff_or_prep": False}
                candidates.append({"seq": [c, hp_item], "spent": hp_spent, "score": hp_score, "hp": True})

        # 2. B: İki Kart Kombinasyonları
        for i in range(len(playable)):
            for j in range(i + 1, len(playable)):
                c1, c2 = playable[i], playable[j]
                spent = c1["cost"] + c2["cost"]
                if spent <= available_mana:
                    # Oynama sırası: Hazırlık / Kart Çekme / Kombo önceliği
                    if (c2["is_buff_or_prep"] or c2["is_draw"]) and not c1["is_buff_or_prep"]:
                        ordered = [c2, c1]
                    elif c1["is_combo"] and not c2["is_combo"]:
                        ordered = [c2, c1] # Kombo tetiklemek için c2 önce oynanır
                    else:
                        ordered = [c1, c2]
                        
                    score = (spent / available_mana) * 35.0 + 14.0
                    if any(c["is_draw"] for c in ordered): score += 20.0
                    if spent == available_mana: score += 26.0
                    candidates.append({"seq": ordered, "spent": spent, "score": score, "hp": False})
                    
                    # İki Kart + Hero Power (yüksek mana turlarında)
                    if hp_available and (spent + hero_power_cost <= available_mana):
                        hp_spent = spent + hero_power_cost
                        hp_score = (hp_spent / available_mana) * 35.0 + 22.0
                        if hp_spent == available_mana: hp_score += 28.0
                        hp_item = {"name": "Hero Power", "cost": hero_power_cost, "is_draw": False, "is_combo": False, "is_buff_or_prep": False}
                        candidates.append({"seq": ordered + [hp_item], "spent": hp_spent, "score": hp_score, "hp": True})

        # 2. C: Üç Kart Kombinasyonları (özellikle 0 mana veya düşük bedelli serilerde)
        if len(playable) >= 3:
            for i in range(len(playable)):
                for j in range(i + 1, len(playable)):
                    for k in range(j + 1, len(playable)):
                        c1, c2, c3 = playable[i], playable[j], playable[k]
                        spent = c1["cost"] + c2["cost"] + c3["cost"]
                        if spent <= available_mana:
                            cards_set = [c1, c2, c3]
                            cards_set.sort(key=lambda x: (0 if x["is_buff_or_prep"] else (1 if x["is_draw"] else 2)))
                            score = (spent / available_mana) * 35.0 + 18.0
                            if spent == available_mana: score += 30.0
                            candidates.append({"seq": cards_set, "spent": spent, "score": score, "hp": False})

        # 2. D: Sadece Hero Power
        if hp_available and hero_power_cost <= available_mana:
            hp_score = (hero_power_cost / available_mana) * 20.0
            hp_item = {"name": "Hero Power", "cost": hero_power_cost, "is_draw": False, "is_combo": False, "is_buff_or_prep": False}
            candidates.append({"seq": [hp_item], "spent": hero_power_cost, "score": hp_score, "hp": True})

        if not candidates:
            return {"active": False, "primary": None, "secondary": None}

        # Skorlama ve sıralama
        candidates.sort(key=lambda x: x["score"], reverse=True)
        best = candidates[0]
        
        # Farklı bir alternatif bul (aynı kart dizisi olmasın)
        second = None
        best_names = [x["name"] for x in best["seq"]]
        for cand in candidates[1:]:
            cand_names = [x["name"] for x in cand["seq"]]
            if cand_names != best_names:
                second = cand
                break

        def _format_item(item):
            parts = []
            for idx, s in enumerate(item["seq"], 1):
                c_name = s["name"]
                c_cost = s["cost"]
                parts.append(f"{idx}. {c_name} ({c_cost})")
            line = "  ➔  ".join(parts)
            rem = available_mana - item["spent"]
            if rem == 0:
                tag = t("turn.mana_zero_waste", mana=f"{item['spent']}/{available_mana}")
            else:
                tag = f"{item['spent']}/{available_mana} • " + t("turn.mana_floating", mana=rem)
            return {
                "line": line,
                "tag": tag,
                "spent": item["spent"],
                "score": round(item["score"], 1)
            }

        return {
            "active": True,
            "primary": _format_item(best),
            "secondary": _format_item(second) if second else None
        }
