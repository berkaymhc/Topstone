import re
from typing import List, Dict, Any, Optional, Tuple

class DiscoverAdvisor:
    """
    Topstone Akıllı Discover (Keşfet) Asistanı.
    Oyun içinde Discover yapıldığında ekrana gelen 2, 3 veya 4 kartı;
    - Güncel tur mana eğrisi ve tempo durumu (bu tur veya sonraki tur oynanabilirliği),
    - Destedeki sinerjiler (Kabile/Tribe, Büyü Okulu/Spell School, Imbue, Kombo),
    - Kart kalitesi ve oyun kazandırma potansiyeline göre analiz edip
    yüzdelik tavsiye ve sinerji etiketleri üretir.
    """
    def __init__(self, card_db):
        self.card_db = card_db

    def _resolve_card(self, card_id: str) -> Optional[Dict[str, Any]]:
        c = self.card_db.get_by_id(card_id)
        if not c:
            if card_id.startswith("CORE_"):
                c = self.card_db.get_by_id(card_id[5:])
            else:
                c = self.card_db.get_by_id("CORE_" + card_id)
        return c

    def evaluate_choices(self, card_ids: List[str], deck: Dict[str, int], current_turn: int, player_class: str, available_mana: Optional[int] = None, context: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        if not card_ids:
            return []

        # Rewind Mekaniği Kontrolü (Keep Timeline: TIME_000ta, Rewind Timeline: TIME_000tb)
        if any(cid in ("TIME_000ta", "TIME_000tb") for cid in card_ids):
            return self._evaluate_rewind_choices(card_ids, deck, current_turn, player_class, context or {})

        # Destedeki kabileler ve büyü okulları profilini çıkar
        deck_tribes: Dict[str, int] = {}
        deck_spell_schools: Dict[str, int] = {}
        has_imbue_deck = False

        for dcid in deck.keys():
            dinfo = self._resolve_card(dcid)
            if not dinfo:
                continue
            race = dinfo.get("race") or dinfo.get("raceText")
            if race and race != "NONE":
                deck_tribes[race.upper()] = deck_tribes.get(race.upper(), 0) + 1
            
            school = dinfo.get("spellSchool")
            if school and school != "NONE":
                deck_spell_schools[school.upper()] = deck_spell_schools.get(school.upper(), 0) + 1
                
            text = (dinfo.get("text") or "").lower()
            if "imbue" in text:
                has_imbue_deck = True

        turn_cap = max(1, min(10, current_turn))
        # Gerçek kalan mana (Oyuncunun turda henüz harcamadığı güncel manası)
        real_mana = available_mana if available_mana is not None else turn_cap
        next_turn_mana = min(10, turn_cap + 1)
        evaluated = []

        for orig_idx, cid in enumerate(card_ids):
            cinfo = self._resolve_card(cid)
            name = cinfo.get("name", cid) if cinfo else cid
            cost = cinfo.get("cost", 0) if cinfo else 0
            ctype = cinfo.get("type", "SPELL") if cinfo else "SPELL"
            rarity = cinfo.get("rarity", "COMMON") if cinfo else "COMMON"
            text = (cinfo.get("text", "") or "") if cinfo else ""
            raw_text = re.sub(r'<[^>]+>', '', text).strip()
            
            race = (cinfo.get("race") or cinfo.get("raceText") or "") if cinfo else ""
            school = (cinfo.get("spellSchool") or "") if cinfo else ""
            
            score = 50.0
            tags = []

            # 1. Gerçek Kalan Mana ve Tempo Analizi (Oynanabilirlik)
            if cost == 0:
                score += 26.0
                tags.append("0 Mana - Anında Oynanabilir")
            elif real_mana > 0 and cost <= real_mana:
                score += 24.0
                tags.append("Bu Tur Oynanabilir")
            elif real_mana == 0:
                # Oyuncunun mevcut turda manası bitmiş; asla 'Bu Tur Oynanabilir' denmez
                if cost == next_turn_mana:
                    score += 17.0
                    tags.append("Gelecek Tur Eğrisi")
                elif cost <= 2:
                    score += 12.0
                    tags.append("Düşük Maliyet")
                elif cost >= 6:
                    score += 6.0
                    tags.append("Yüksek Değer")
                else:
                    score += 9.0
                    tags.append("Sonraki Turlar")
            else:
                # real_mana > 0 ama cost > real_mana (mana yetersiz)
                diff = cost - real_mana
                if cost == next_turn_mana:
                    score += 16.0
                    tags.append("Gelecek Tur Eğrisi")
                elif diff <= 2:
                    score += 10.0
                    tags.append(f"Yetersiz Mana ({diff} Eksik)")
                else:
                    score += 5.0
                    tags.append("Yüksek Değer")

            # 2. Kabile (Tribe) Sinerjisi
            if race and race.upper() in deck_tribes:
                cnt = deck_tribes[race.upper()]
                boost = min(28.0, 15.0 + cnt * 3.0)
                score += boost
                r_tr = {"PIRATE": "Korsan", "BEAST": "Canavar", "DRAGON": "Ejderha", "ELEMENTAL": "Elemental", 
                        "MECH": "Mekanik", "UNDEAD": "Ölümsüz", "DEMON": "İblis", "MURLOC": "Murloc", 
                        "TOTEM": "Totem", "NAGA": "Naga"}.get(race.upper(), race.capitalize())
                tags.append(f"{r_tr} Sinerjisi")

            # 3. Büyü Okulu (Spell School) Sinerjisi
            if school and school.upper() in deck_spell_schools:
                cnt = deck_spell_schools[school.upper()]
                boost = min(25.0, 14.0 + cnt * 3.0)
                score += boost
                s_tr = {"SHADOW": "Gölge Büyüsü", "HOLY": "Kutsal Büyü", "FIRE": "Ateş Büyüsü", 
                        "FROST": "Buz Büyüsü", "NATURE": "Doğa Büyüsü", "FEL": "Fel Büyüsü", 
                        "ARCANE": "Gizemli Büyü"}.get(school.upper(), f"{school.capitalize()} Büyüsü")
                tags.append(s_tr)

            # 4. Imbue & Mekanik Sinerjileri
            lower_text = raw_text.lower()
            if "imbue" in lower_text or (has_imbue_deck and ("power" in lower_text or "buff" in lower_text)):
                score += 26.0
                tags.append("Imbue Güçlendirme")

            # 5. Rogue / Kombo Sinerjisi
            if player_class.upper() == "ROGUE":
                if cost <= 1 or "combo" in lower_text:
                    score += 20.0
                    tags.append("Kombo Tetikleyici")

            # 6. Kart Avantajı (Draw / Discover)
            if "draw" in lower_text or "discover" in lower_text:
                score += 18.0
                tags.append("Kart Avantajı")

            # 7. Alan Temizleme / Kontrol (AoE / Removal)
            if "damage to all" in lower_text or "destroy all" in lower_text or "silence" in lower_text or "destroy a" in lower_text:
                score += 22.0
                tags.append("Temizleme / Kontrol")

            # 8. Assemble ve Özel Minyon Birleştirme Sinerjisi
            source_cid = (context or {}).get("source_cid", "")
            attachments = (context or {}).get("attachments", {})
            is_assemble_context = (
                source_cid.startswith("BE_004") or source_cid.startswith("BE_044") or
                source_cid.startswith("BE_045") or source_cid.startswith("BE_087") or
                source_cid.startswith("BE_114") or source_cid.startswith("BE_229") or
                source_cid.startswith("BE_257") or source_cid.startswith("BE_262") or
                source_cid.startswith("BE_553") or source_cid.startswith("BE_571") or
                source_cid.startswith("BE_702") or source_cid.startswith("BE_740") or
                source_cid.startswith("BE_851") or source_cid.startswith("EDR_102") or
                source_cid.startswith("EDR_100") or bool(attachments) or
                "assemble" in (context or {}).get("source_name", "").lower() or
                "dark gift" in (context or {}).get("source_name", "").lower()
            )
            if is_assemble_context:
                if "divine shield" in lower_text or "windfury" in lower_text:
                    score += 28.0
                    tags.append("🛠️ Üstün Stat / Koruma")
                elif "rush" in lower_text or "charge" in lower_text:
                    score += 24.0
                    tags.append("⚡ Anında Tahta Etkisi")
                elif "lifesteal" in lower_text:
                    score += 20.0
                    tags.append("❤️ Hayatta Kalma")
                elif "deathrattle" in lower_text:
                    score += 22.0
                    tags.append("💀 Ölüm Efekti Sinerjisi")
                elif "taunt" in lower_text:
                    score += 18.0
                    tags.append("🛡️ Savunma Duvarı")
                else:
                    score += 15.0
                    tags.append("🛠️ Assemble Parçası")

            # 8.1. Seçenek Üzerine Eklenmiş Dark Gift / Eklenti (Attachment) Tespiti
            att = attachments.get(cid) or attachments.get(orig_idx) or {}
            att_name = att.get("name", "")
            att_text = (att.get("text", "") or "").lower()
            if att_name or att_text:
                lower_att = f"{att_name} {att_text}".lower()
                if "charge" in lower_att or "hücum" in lower_att:
                    score += 32.0
                    tags.insert(0, "⚡ Charge (Hücum)")
                elif "windfury" in lower_att or "rüzgaröfkesi" in lower_att:
                    score += 28.0
                    tags.insert(0, "🌪️ Windfury")
                elif "divine shield" in lower_att or "ilahi kalkan" in lower_att:
                    score += 26.0
                    tags.insert(0, "🛡️ İlahi Kalkan")
                elif "taunt" in lower_att or "health" in lower_att or "+can" in lower_att or "can" in lower_att:
                    score += 25.0
                    tags.insert(0, f"🛡️ {att_name}" if att_name else "🛡️ Taunt & +Can")
                elif "lifesteal" in lower_att or "attack" in lower_att or "+saldırı" in lower_att or "saldırı" in lower_att:
                    score += 24.0
                    tags.insert(0, f"❤️ {att_name}" if att_name else "❤️ Lifesteal & +Saldırı")
                elif "reborn" in lower_att or "yeniden doğuş" in lower_att:
                    score += 22.0
                    tags.insert(0, "✨ Reborn")
                elif "poisonous" in lower_att or "zehirli" in lower_att:
                    score += 24.0
                    tags.insert(0, "☠️ Zehirli")
                else:
                    score += 18.0
                    tags.insert(0, f"🎁 {att_name}" if att_name else "🎁 Güçlendirme")

            # 9. Kart Nadirliği
            if rarity == "LEGENDARY":
                score += 12.0
            elif rarity == "EPIC":
                score += 7.0

            evaluated.append({
                "orig_idx": orig_idx,
                "card_id": cid,
                "name": name,
                "cost": cost,
                "rarity": rarity,
                "raw_score": score,
                "tags": tags
            })

        # Skorlara göre sırala
        evaluated.sort(key=lambda x: x["raw_score"], reverse=True)

        # Doğal kazanma oranı yüzdelerine dönüştür (En iyi seçim %80-%90 arası, diğerleri kademeli)
        results = []
        base_percentages = [86, 68, 48, 36]
        
        for idx, item in enumerate(evaluated):
            target_pct = base_percentages[min(idx, len(base_percentages) - 1)]
            # Küçük fark varyasyonu ekle
            if idx == 0:
                pct = min(94, target_pct + int((item["raw_score"] - 70) * 0.2))
                pct = max(76, pct)
                label = "★ EN İYİ SEÇİM"
                color = "#10b981" # Yeşil
                border_color = "#34d399"
            elif idx == 1:
                pct = min(74, target_pct + int((item["raw_score"] - 60) * 0.15))
                pct = max(55, pct)
                label = "ALTERNATİF"
                color = "#38bdf8" # Açık Mavi
                border_color = "#7dd3fc"
            else:
                pct = min(52, target_pct + int((item["raw_score"] - 50) * 0.1))
                pct = max(32, pct)
                label = "DÜŞÜK ÖNCELİK"
                color = "#94a3b8" # Gri
                border_color = "#64748b"

            item_tags = item["tags"]
            if not item_tags:
                item_tags = ["Genel Değer"]

            impact_val = round((pct - 50.0) * 0.1, 2)
            impact_str = f"+{impact_val:.2f}" if impact_val >= 0 else f"{impact_val:.2f}"

            results.append({
                "orig_idx": item["orig_idx"],
                "card_id": item["card_id"],
                "name": item["name"],
                "cost": item["cost"],
                "rarity": item["rarity"],
                "percentage": pct,
                "percentage_str": f"%{pct}",
                "impact_str": impact_str,
                "label": label,
                "color": color,
                "border_color": border_color,
                "tags": item_tags[:2]
            })

        # Orijinal Discover seçenek sırasına (slot 0, 1, 2) göre geri diz (Kopya kartlar dahil birebir korunur)
        results.sort(key=lambda r: r["orig_idx"])
        return results

    def _score_weapon(self, w: Optional[Dict[str, Any]], is_friendly: bool) -> Tuple[float, List[str]]:
        if not w:
            return 0.0, ["Silah Yok"]
        
        cid = w.get("card_id", "")
        name = w.get("name", "Silah")
        atk = int(w.get("atk", 0) or 0)
        dur = int(w.get("durability", 0) or 0)
        cost = int(w.get("cost", 0) or 0)
        text = (w.get("text", "") or "").lower()
        
        # Cursed Blade (LOE_118): Oyuncu alırsa ölümcül felaket (-50), rakip alırsa bedava zafer (-50)
        if ("double" in text and "damage" in text) or cid in ("LOE_118", "LOE_118e"):
            return -50.0, ["Cursed Blade"]
            
        total_dmg = atk * dur
        val = (atk * 2.2) + (total_dmg * 0.9) + (dur * 0.5)
        
        notes = []
        if "windfury" in text:
            val += 6.5
            notes.append("Rüzgaröfkesi")
        if "lifesteal" in text:
            val += 4.5
            notes.append("Can Çalma")
        if "immune" in text:
            val += 4.0
            notes.append("Hasar Almaz")
        if "draw" in text:
            val += 3.5
            notes.append("Kart Çekme")
        elif "deathrattle" in text:
            val += 2.5
            notes.append("Ölüm Fısıltısı")
        if "poisonous" in text:
            val += 5.0
            notes.append("Zehirli")
            
        return val, notes

    def _eval_stadium_announcer(self, friendly_weapon: Optional[Dict[str, Any]], opponent_weapon: Optional[Dict[str, Any]]) -> Tuple[int, int, str, str, List[str], List[str]]:
        f_val, f_notes = self._score_weapon(friendly_weapon, is_friendly=True)
        o_val, o_notes = self._score_weapon(opponent_weapon, is_friendly=False)
        
        f_name = friendly_weapon.get("name", "Silah") if friendly_weapon else "Silah"
        f_atk = friendly_weapon.get("atk", 0) if friendly_weapon else 0
        f_dur = friendly_weapon.get("durability", 0) if friendly_weapon else 0
        
        o_name = opponent_weapon.get("name", "Silah") if opponent_weapon else "Silah"
        o_atk = opponent_weapon.get("atk", 0) if opponent_weapon else 0
        o_dur = opponent_weapon.get("durability", 0) if opponent_weapon else 0

        # Cursed Blade özel durumları
        if f_val <= -40.0:
            return (
                12, 95, 
                "DÜŞÜK ÖNCELİK", "★ EN İYİ SEÇİM",
                ["Cursed Blade (Ölümcül)", "2 Kat Hasar Alırsın"],
                ["MUTLAKA REWIND", "Cursed Blade'i Sıfırla"]
            )
        if o_val <= -40.0:
            return (
                96, 10,
                "★ EN İYİ SEÇİM", "DÜŞÜK ÖNCELİK",
                ["Rakipte Cursed Blade!", "Rakip 2 Kat Hasar Alır"],
                ["Sakın Çevirme", "Rakip Çok Savunmasız"]
            )

        delta = f_val - o_val
        o_text = (opponent_weapon.get("text", "") if opponent_weapon else "").lower()

        # Oyuncunun açık ara üstün silah aldığı durum
        if delta >= 3.5:
            k_pct = min(94, 82 + int(delta * 1.4))
            r_pct = max(20, 100 - k_pct)
            return (
                k_pct, r_pct,
                "★ EN İYİ SEÇİM", "DÜŞÜK ÖNCELİK",
                [f"{f_name} ({f_atk}/{f_dur})", "Üstün Silah Avantajı"],
                ["Gereksiz Risk", f"Rakip Silahı: {o_name} ({o_atk}/{o_dur})"]
            )
        # Rakibin tehlikeli silah aldığı durum (Yüksek hasar, Windfury veya ezici silah)
        elif delta <= -3.0 or o_atk >= 5 or (o_atk >= 3 and "windfury" in o_text):
            r_pct = min(94, 80 + int(abs(delta) * 1.4))
            k_pct = max(18, 100 - r_pct)
            return (
                k_pct, r_pct,
                "DÜŞÜK ÖNCELİK", "★ EN İYİ SEÇİM",
                ["Rakip Silahı Üstün", f"Riskli Durum ({f_atk}/{f_dur})"],
                [f"Rakipte {o_name} ({o_atk}/{o_dur})", "Tehlikeyi Sıfırla (Rewind)"]
            )
        else:
            # Yakın / dengeli durumlar
            if delta >= 0:
                return (
                    68, 52,
                    "★ EN İYİ SEÇİM", "ALTERNATİF",
                    [f"{f_name} (+1/+1)", "Kabul Edilebilir"],
                    ["Alternatif Şans", f"Rakip: {o_name} ({o_atk}/{o_dur})"]
                )
            else:
                return (
                    54, 66,
                    "ALTERNATİF", "★ EN İYİ SEÇİM",
                    [f"{f_name} ({f_atk}/{f_dur})", "Orta Değer"],
                    ["Daha İyisi Denenebilir", f"Rakip Silahı: {o_name} ({o_atk}/{o_dur})"]
                )

    def _eval_portal_minion(self, recent_hand: List[Dict[str, Any]]) -> Tuple[int, int, str, str, List[str], List[str]]:
        if not recent_hand:
            return 60, 55, "★ EN İYİ SEÇİM", "ALTERNATİF", ["3 Mana İndirim", "Mevcut Minyon"], ["Yeniden Çevir", "Alternatif Şans"]
        last_card = recent_hand[-1]
        cid = last_card.get("card_id", "")
        cinfo = self._resolve_card(cid) if cid else None
        name = (cinfo.get("name") if cinfo else "") or last_card.get("name", "Minyon")
        cost = int(cinfo.get("cost", 4) if cinfo else 4)
        rarity = cinfo.get("rarity", "COMMON") if cinfo else "COMMON"
        disc_cost = max(0, cost - 3)

        if cost >= 6 or rarity == "LEGENDARY":
            return (
                90, 30,
                "★ EN İYİ SEÇİM", "DÜŞÜK ÖNCELİK",
                [f"{name} ({disc_cost} Mana)", "Büyük Tehdit"],
                ["Gereksiz Risk", "3 Mana İndirim"]
            )
        elif cost <= 2:
            return (
                28, 88,
                "DÜŞÜK ÖNCELİK", "★ EN İYİ SEÇİM",
                ["Zayıf Minyon", f"{name} ({disc_cost} Mana)"],
                ["Yeniden Çevir (Rewind)", "Daha Güçlü Minyon Ara"]
            )
        else:
            return (
                68, 52,
                "★ EN İYİ SEÇİM", "ALTERNATİF",
                [f"{name} ({disc_cost} Mana)", "İyi Tempo"],
                ["Alternatif Şans", "Yeniden Çevir"]
            )

    def _eval_summons(self, recent_summons: List[Dict[str, Any]], source_cid: str) -> Tuple[int, int, str, str, List[str], List[str]]:
        if not recent_summons:
            return 60, 55, "★ EN İYİ SEÇİM", "ALTERNATİF", ["Mevcut Tahta", "Koru"], ["Yeniden Çevir", "Alternatif"]
        total_atk = sum(int(s.get("atk", 0) or 0) for s in recent_summons)
        total_hp = sum(int(s.get("health", 0) or 0) for s in recent_summons)
        total_stats = total_atk + total_hp
        threshold = 15 if "014" in source_cid else 13
        
        if total_stats >= threshold:
            return (
                91, 28,
                "★ EN İYİ SEÇİM", "DÜŞÜK ÖNCELİK",
                [f"{total_stats} Toplam Stat", "Güçlü Tahta"],
                ["Gereksiz Risk", "Tahta Çok İyi"]
            )
        elif total_stats <= (threshold - 5):
            return (
                26, 89,
                "DÜŞÜK ÖNCELİK", "★ EN İYİ SEÇİM",
                ["Zayıf Tahta", f"{total_stats} Düşük Stat"],
                ["Yeniden Çevir (Rewind)", "Daha Yüksek Stat Ara"]
            )
        else:
            return (
                65, 55,
                "★ EN İYİ SEÇİM", "ALTERNATİF",
                [f"{total_stats} Toplam Stat", "Orta Tahta"],
                ["Alternatif Şans", "Yeniden Çevir"]
            )

    def _eval_sands_of_time(self, recent_hand: List[Dict[str, Any]], player_class: str) -> Tuple[int, int, str, str, List[str], List[str]]:
        if not recent_hand:
            return 62, 58, "★ EN İYİ SEÇİM", "ALTERNATİF", ["Sınıf Dışı Büyü", "Koru"], ["Kendi Sınıfını Seç", "Alternatif"]
        last = recent_hand[-1]
        cid = last.get("card_id", "")
        cinfo = self._resolve_card(cid) if cid else None
        name = (cinfo.get("name") if cinfo else "") or "Büyü"
        ccls = (cinfo.get("cardClass") if cinfo else "") or ""
        is_same_class = ccls.upper() == player_class.upper()
        if is_same_class or (cinfo and cinfo.get("rarity") in ("EPIC", "LEGENDARY")):
            return (
                88, 35, 
                "★ EN İYİ SEÇİM", "DÜŞÜK ÖNCELİK", 
                [f"{name}", "Güçlü Büyü"], 
                ["Gereksiz Risk", "Kart Çok İyi"]
            )
        else:
            return (
                52, 68, 
                "ALTERNATİF", "★ EN İYİ SEÇİM", 
                [f"{name}", "Sınıf Dışı"], 
                ["Kendi Sınıfından Seç", "Daha Yüksek Sinerji"]
            )

    def _evaluate_rewind_choices(self, card_ids: List[str], deck: Dict[str, int], current_turn: int, player_class: str, context: Dict[str, Any]) -> List[Dict[str, Any]]:
        source_cid = context.get("source_cid", "")
        source_name = context.get("source_name", "")
        friendly_weapon = context.get("friendly_weapon")
        opponent_weapon = context.get("opponent_weapon")
        recent_hand = context.get("recent_hand_cards", [])
        recent_summons = context.get("recent_summons", [])

        keep_pct = 60
        rewind_pct = 55
        keep_label = "★ EN İYİ SEÇİM"
        rewind_label = "ALTERNATİF"
        keep_tags = ["Mevcut Sonuç", "Koru"]
        rewind_tags = ["Yeniden Çevir (Rewind)", "Alternatif Şans"]

        # 1. Stadium Announcer (TIME_034) - Silah Analizi ve Karşılaştırması
        if source_cid == "TIME_034" or "stadium" in source_name.lower() or (friendly_weapon and opponent_weapon):
            keep_pct, rewind_pct, keep_label, rewind_label, keep_tags, rewind_tags = self._eval_stadium_announcer(friendly_weapon, opponent_weapon)

        # 2. Semi-Stable Portal (TIME_000) - Ele Gelen Minyon Değeri (3 Mana İndirim)
        elif source_cid == "TIME_000" or "portal" in source_name.lower():
            keep_pct, rewind_pct, keep_label, rewind_label, keep_tags, rewind_tags = self._eval_portal_minion(recent_hand)

        # 3. Instant Multiverse (TIME_014) veya Mister Clocksworth (TIME_038) - Tahtaya Çağrılan Minyonlar
        elif source_cid in ("TIME_014", "TIME_038", "TIME_038t1", "TIME_038t2") or "multiverse" in source_name.lower() or "clocksworth" in source_name.lower():
            keep_pct, rewind_pct, keep_label, rewind_label, keep_tags, rewind_tags = self._eval_summons(recent_summons, source_cid)

        # 4. Sands of Time (TIME_EVENT_999) - Sınıf Dışı vs Kendi Sınıfı Büyüsü
        elif source_cid == "TIME_EVENT_999" or "sands" in source_name.lower():
            keep_pct, rewind_pct, keep_label, rewind_label, keep_tags, rewind_tags = self._eval_sands_of_time(recent_hand, player_class)

        results = []
        for orig_idx, cid in enumerate(card_ids):
            is_keep = (cid == "TIME_000ta")
            pct = keep_pct if is_keep else rewind_pct
            lbl = keep_label if is_keep else rewind_label
            tags = keep_tags if is_keep else rewind_tags
            cinfo = self._resolve_card(cid)
            name = (cinfo.get("name") if cinfo else cid) or ("Keep Timeline" if is_keep else "Rewind Timeline")

            if lbl == "★ EN İYİ SEÇİM":
                col = "#10b981"
                b_col = "#34d399"
            elif lbl == "ALTERNATİF":
                col = "#38bdf8"
                b_col = "#7dd3fc"
            else:
                col = "#94a3b8"
                b_col = "#64748b"

            impact_val = round((pct - 50.0) * 0.1, 2)
            impact_str = f"+{impact_val:.2f}" if impact_val >= 0 else f"{impact_val:.2f}"

            results.append({
                "orig_idx": orig_idx,
                "card_id": cid,
                "name": name,
                "cost": 0,
                "rarity": "COMMON",
                "percentage": pct,
                "percentage_str": f"%{pct}",
                "impact_str": impact_str,
                "label": lbl,
                "color": col,
                "border_color": b_col,
                "tags": tags[:2]
            })

        return results
