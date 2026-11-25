import re
from typing import Dict, Any, List, Optional

class CardImpactDetector:
    """
    Firestone stili Kart Etki ve Mezarlık/Dirilme/Reborn Havuzu Analiz Motoru.
    Bir kartın üzerine gelindiğinde (Reborn minyon etkileşimleri, Dirilme havuzları,
    ölen kabile minyonları veya maç boyunca oynanan büyüler gibi) ilgili havuzu tespit eder
    ve oyuncuya anında görsel bilgi sunar.
    """
    def __init__(self, card_db):
        self.card_db = card_db

    def _clean_text(self, text: Optional[str]) -> str:
        if not text:
            return ""
        return re.sub(r'<[^>]+>', '', text).lower().replace('\xa0', ' ')

    def detect_impact(self, source_cid: str, game_state_dict: Dict[str, Any], is_friendly: bool = True) -> Optional[Dict[str, Any]]:
        """
        source_cid kartının metnini ve özelliklerini inceleyerek
        hangi mezarlık veya etki havuzunu ilgilendirdiğini tespit eder.
        Eğer bir etki havuzuyla ilgiliyse veriyi sözlük olarak döner; aksi halde None.
        """
        if not source_cid or not self.card_db:
            return None

        cinfo = self.card_db.get_by_id(source_cid)
        if not cinfo:
            return None

        stext = self._clean_text(cinfo.get("text", ""))
        smechanics = [m.lower() for m in (cinfo.get("mechanics") or [])]

        target_player = game_state_dict.get("player" if is_friendly else "opponent", {})
        dead_minions = target_player.get("dead_minions", [])
        spells_cast = target_player.get("spells_cast", [])

        # 1. RESURRECT & MEZARLIK HAVUZU (Dirilme Havuzu)
        # Örnek: "Resurrect", "summon a friendly minion that died", "friendly minions that died this game", "Raise Dead"
        is_resurrect = any(p in stext for p in [
            "resurrect", "summon a friendly minion that died", 
            "summon 2 friendly minions that died", "summon 3 friendly minions that died",
            "summon all friendly minions that died", "friendly minions that died this game",
            "died this game", "raise dead"
        ])

        if is_resurrect:
            if "reborn minion" in stext or "reborn minions" in stext:
                eligible = [m for m in dead_minions if m.get("has_reborn")]
                return self._build_pool_result(
                    pool_type="REBORN",
                    title="✨ REBORN HAVUZU",
                    subtitle="Ölen Reborn Minyonlar",
                    items=eligible,
                    empty_msg="Henüz ölen Reborn minyon yok"
                )
            elif "deathrattle minion" in stext or "deathrattle minions" in stext:
                eligible = [m for m in dead_minions if m.get("has_deathrattle")]
                return self._build_pool_result(
                    pool_type="DEATHRATTLE",
                    title="💀 DEATHRATTLE HAVUZU",
                    subtitle="Ölen Deathrattle Minyonlar",
                    items=eligible,
                    empty_msg="Henüz ölen Deathrattle minyon yok"
                )
            elif "demon" in stext:
                eligible = [m for m in dead_minions if "DEMON" in m.get("races", [])]
                return self._build_pool_result(
                    pool_type="DEMON",
                    title="😈 DEMON HAVUZU",
                    subtitle="Ölen Demon Minyonlar",
                    items=eligible,
                    empty_msg="Henüz ölen Demon minyon yok"
                )
            elif "beast" in stext:
                eligible = [m for m in dead_minions if "BEAST" in m.get("races", [])]
                return self._build_pool_result(
                    pool_type="BEAST",
                    title="🐾 BEAST HAVUZU",
                    subtitle="Ölen Hayvan Minyonlar",
                    items=eligible,
                    empty_msg="Henüz ölen Beast minyon yok"
                )
            elif "mech" in stext:
                eligible = [m for m in dead_minions if "MECH" in m.get("races", [])]
                return self._build_pool_result(
                    pool_type="MECH",
                    title="⚙️ MECH HAVUZU",
                    subtitle="Ölen Robot Minyonlar",
                    items=eligible,
                    empty_msg="Henüz ölen Mech minyon yok"
                )
            elif "taunt" in stext:
                eligible = [m for m in dead_minions if m.get("has_taunt")]
                return self._build_pool_result(
                    pool_type="TAUNT",
                    title="🛡️ TAUNT HAVUZU",
                    subtitle="Ölen Taunt Minyonlar",
                    items=eligible,
                    empty_msg="Henüz ölen Taunt minyon yok"
                )
            else:
                # Genel Dirilme Havuzu
                return self._build_pool_result(
                    pool_type="RESURRECT",
                    title="⚰️ DIRILME HAVUZU",
                    subtitle="Ölen Tüm Dost Minyonlar",
                    items=dead_minions,
                    empty_msg="Henüz hiçbir dost minyon ölmedi"
                )

        # 2. REBORN HAVUZU (Örn: Ölen Reborn minyonlarını dirilten veya etkileyen kartlar)
        is_reborn_pool = any(p in stext for p in [
            "reborn minions that died", "reborn minion that died", 
            "friendly reborn minions that died", "give your reborn minions",
            "summon each friendly reborn", "resurrect all reborn"
        ])
        if is_reborn_pool:
            eligible = [m for m in dead_minions if m.get("has_reborn")]
            return self._build_pool_result(
                pool_type="REBORN",
                title="✨ REBORN HAVUZU",
                subtitle="Ölen Reborn Minyonlar",
                items=eligible,
                empty_msg="Henüz ölen Reborn minyon yok"
            )

        # 3. DEATHRATTLE HAVUZU (Örn: N'Zoth, Da Undatakah, Vectus, Jewel of N'Zoth)
        # Sadece ölen Deathrattle minyonlarını dirilten/etkileştiren kartlar (Vibrant Squirrel gibi kendi deathrattle'ı çağıran minyonlar DEĞİL!)
        is_deathrattle_pool = (
            ("deathrattle" in stext and any(p in stext for p in [
                "that died this game", "that died", "died this game", 
                "trigger the deathrattles of", "gain the deathrattles of", 
                "trigger each friendly deathrattle", "summon each friendly deathrattle",
                "deathrattles of friendly minions that died"
            ])) or 
            source_cid in ("OG_133", "SCH_162", "DMF_084", "BAR_735", "AV_207")
        )
        if is_deathrattle_pool:
            eligible = [m for m in dead_minions if m.get("has_deathrattle")]
            return self._build_pool_result(
                pool_type="DEATHRATTLE",
                title="💀 DEATHRATTLE HAVUZU",
                subtitle="Ölen Deathrattle Minyonlar",
                items=eligible,
                empty_msg="Henüz ölen Deathrattle minyon yok"
            )

        # 4. BU SEZON/MAÇTA OYNANAN BÜYÜLER (Rommath, Yogg, Zul'jin, Tess, Contraband Stash vb.)
        if any(p in stext for p in [
            "spells you've cast this game", "cast all spells you've cast",
            "cast a copy of each spell you've cast", "spells from another class you've cast"
        ]):
            return self._build_spell_pool_result(
                title="📜 OYNANAN BÜYÜLER",
                subtitle="Bu Maç Oynanan Büyüler",
                items=spells_cast,
                empty_msg="Henüz hiçbir büyü oynanmadı"
            )

        # 5. STARSHIP HAVUZU (Montajlanan Parçalar ve Fırlatma İstatistikleri)
        is_starship = (
            "starship piece" in stext or 
            "starship" in stext or 
            "launch your starship" in stext or 
            "launch starship" in stext or 
            source_cid.startswith("GDB_100") or 
            source_cid == "GDB_905" or
            source_cid.startswith("SC_400") or
            source_cid.startswith("SC_401") or
            source_cid.startswith("SC_403") or
            source_cid.startswith("SC_410")
        )
        if is_starship:
            starship_data = target_player.get("starship", {})
            pieces = starship_data.get("pieces", [])
            total_atk = starship_data.get("attack", 0)
            total_hp = starship_data.get("health", 0)
            total_armor = starship_data.get("armor", 0)
            
            sub = f"Montajlanan Parçalar ({len(pieces)}) • {total_atk}/{total_hp}"
            if total_armor > 0:
                sub += f" (+{total_armor} Zırh)"
            return {
                "type": "STARSHIP",
                "title": "🚀 STARSHIP HAVUZU",
                "subtitle": sub,
                "total_count": len(pieces),
                "unique_count": len(pieces),
                "cards": [
                    {
                        "card_id": p.get("card_id", ""),
                        "name": p.get("name", ""),
                        "cost": p.get("cost", 0),
                        "atk": p.get("attack", 0),
                        "hp": p.get("health", 0),
                        "count": 1,
                        "prob": 100.0,
                        "effect": re.sub(r'<[^>]+>', '', p.get("text", "")).strip()
                    }
                    for p in pieces
                ],
                "empty_msg": "Henüz hiçbir Starship parçası yok edilmedi (Ölen parçalar fırlatmaya eklenir)"
            }

        # 6. ASSEMBLE HAVUZU (Özel Minyon Parça Birleştirme Mekaniği)
        is_assemble = (
            "assemble a" in stext or 
            "assemble" in stext or
            source_cid.startswith("EDR_102") or
            source_cid.startswith("EDR_100") or
            source_cid.startswith("BE_004") or 
            source_cid.startswith("BE_044") or 
            source_cid.startswith("BE_045") or 
            source_cid.startswith("BE_087") or 
            source_cid.startswith("BE_114") or 
            source_cid.startswith("BE_229") or 
            source_cid.startswith("BE_257") or 
            source_cid.startswith("BE_262") or 
            source_cid.startswith("BE_553") or 
            source_cid.startswith("BE_571") or 
            source_cid.startswith("BE_702") or 
            source_cid.startswith("BE_740") or 
            source_cid.startswith("BE_851")
        )
        if is_assemble:
            assemble_desc = self._get_assemble_card_desc(source_cid, cinfo.get("name", ""))
            return {
                "type": "ASSEMBLE",
                "title": "🛠️ ASSEMBLE HAVUZU",
                "subtitle": assemble_desc.get("subtitle", "Özel Minyon Birleştirme"),
                "total_count": len(assemble_desc.get("cards", [])),
                "unique_count": len(assemble_desc.get("cards", [])),
                "cards": assemble_desc.get("cards", []),
                "advice": assemble_desc.get("advice", "En yüksek tempo ve kombo sinerjisine sahip parçayı seçin."),
                "empty_msg": "Assemble seçenekleri kart oynandığında seçim ekranında sunulur"
            }

        return None

    def _get_assemble_card_desc(self, cid: str, name: str) -> Dict[str, Any]:
        """Assemble kartlarına özel kural ve strateji özeti döner."""
        mapping = {
            "EDR_102": {
                "subtitle": "Dark Gift (Karanlık Armağan) Montajı",
                "advice": "Minyona eklenen Dark Gift bonusuna göre en yüksek tempo (Charge/Windfury) veya hayatta kalma (Taunt/Lifesteal) parçasını seçin.",
                "cards": [{"name": "Dark Gift Seçenekleri", "cost": 0, "count": 1, "prob": 100.0}]
            },
            "EDR_102t": {
                "subtitle": "Dark Gift (Karanlık Armağan) Seçimi",
                "advice": "Minyonunuzu güçlendirecek en verimli etkiyi seçin (Taunt, Lifesteal, Charge, vb.).",
                "cards": [{"name": "Dark Gift Seçenekleri", "cost": 0, "count": 1, "prob": 100.0}]
            },
            "BE_004": {
                "subtitle": "Her Sınıftan Minyon (3 Katı İstatistik!)",
                "advice": "3 katı stat sağladığı için Divine Shield veya Windfury taşıyan parçalar anında ölümcül olur.",
                "cards": [{"name": "Yüksek Can & Saldırı", "cost": 5, "count": 1, "prob": 100.0}]
            },
            "BE_044": {
                "subtitle": "4-Mana Özel Minyon Birleştirir",
                "advice": "4 Mana eğrisinde tahta kontrolü için Rush veya Taunt parçalarını seçin.",
                "cards": [{"name": "4-Mana Minyon Parçaları", "cost": 4, "count": 1, "prob": 100.0}]
            },
            "BE_045": {
                "subtitle": "Rakip Sınıftan Minyon Birleştirir",
                "advice": "Rakip sınıfın güçlü Battlecry yeteneklerini kendi lehinize kullanın.",
                "cards": [{"name": "Rakip Sınıf Parçaları", "cost": 5, "count": 1, "prob": 100.0}]
            },
            "BE_087": {
                "subtitle": "2x 0/3 Taunt Muhafız & Minyon Birleştirir",
                "advice": "Taunt duvarı arkasında hayatta kalıp değer üretecek büyü veya stat parçası seçin.",
                "cards": [{"name": "Savunma & Destek Parçaları", "cost": 2, "count": 1, "prob": 100.0}]
            },
            "BE_114": {
                "subtitle": "Minyon Birleştirir ((2) Daha Ucuz)",
                "advice": "2 Mana indirimi sayesinde pahalı ve güçlü gövdeleri erken turlarda sahaya sürün.",
                "cards": [{"name": "İndirimli Güçlü Parçalar", "cost": 3, "count": 1, "prob": 100.0}]
            },
            "BE_229": {
                "subtitle": "Tur Sonu Etkili Minyon Birleştirir",
                "advice": "Her tur sonu kart çeken veya hasar veren pasif yetenekler en yüksek değere sahiptir.",
                "cards": [{"name": "Tur Sonu Pasif Etkiler", "cost": 2, "count": 1, "prob": 100.0}]
            },
            "BE_257": {
                "subtitle": "Mage Minyonu Birleştirir (Her tur (1) ucuzlar)",
                "advice": "Spell Damage veya büyü kopyalama odaklı parçaları seçip bekleterek büyük tempo yaratın.",
                "cards": [{"name": "Büyü Hasarı & Kopyalama", "cost": 2, "count": 1, "prob": 100.0}]
            },
            "BE_262": {
                "subtitle": "1-Mana Minyon Birleştirir",
                "advice": "1 Mana için Reborn veya Deathrattle kart çekme etkileri en verimli seçimdir.",
                "cards": [{"name": "1-Mana Hızlı Parçalar", "cost": 1, "count": 1, "prob": 100.0}]
            },
            "BE_553": {
                "subtitle": "Robot (Mech) Birleştirir & 'Overdrive' Verir",
                "advice": "Magnetic ve Overdrive ile tahtaya anında devasa hasar verecek parçaları birleştirin.",
                "cards": [{"name": "Magnetic Mech & Overdrive", "cost": 1, "count": 1, "prob": 100.0}]
            },
            "BE_571": {
                "subtitle": "Deathrattle Birleştirir & Eldeki Herkese Verir!",
                "advice": "Eldeki tüm minyonlara geçeceği için 'Kart Çekme' veya 'Hasar' deathrattle'ı muazzam avantajdır.",
                "cards": [{"name": "Tüm Ele Geçen Deathrattle", "cost": 3, "count": 1, "prob": 100.0}]
            },
            "BE_702": {
                "subtitle": "Başka Bir Sınıftan Minyon Birleştirir (Kombo)",
                "advice": "Kombo ile tetiklendiğinde rakibin tahmin edemeyeceği beklenmedik sınıflardan parça seçin.",
                "cards": [{"name": "Kombo Sınıf Parçaları", "cost": 2, "count": 1, "prob": 100.0}]
            },
            "BE_740": {
                "subtitle": "Taunt Minyon Birleştirir (+2/+3 Buff)",
                "advice": "+2/+3 ekleneceği için Divine Shield veya Lifesteal taşıyan parçalar tahtayı kilitler.",
                "cards": [{"name": "Bufflı Taunt Parçaları", "cost": 2, "count": 1, "prob": 100.0}]
            },
            "BE_851": {
                "subtitle": "Canavar (Beast) Minyon Birleştirir",
                "advice": "Beast kabile sinerjisi ve hücum (Rush/Charge) sağlayan parçalara odaklanın.",
                "cards": [{"name": "Beast Sinerjisi & Rush", "cost": 2, "count": 1, "prob": 100.0}]
            }
        }
        return mapping.get(cid, {
            "subtitle": f"{name} • Özel Minyon Birleştirme",
            "advice": "En yüksek tempo, hayatta kalma veya kombo sinerjisine sahip parçayı seçin.",
            "cards": [{"name": "Assemble Seçenekleri", "cost": 0, "count": 1, "prob": 100.0}]
        })

    def _build_pool_result(self, pool_type: str, title: str, subtitle: str, items: List[Dict[str, Any]], empty_msg: str) -> Dict[str, Any]:
        """Ölen minyonları kart kimliğine göre gruplar ve dirilme olasılıklarını hesaplar."""
        total_count = len(items)
        grouped = {}
        for it in items:
            cid = it.get("card_id", "")
            if not cid:
                continue
            if cid not in grouped:
                grouped[cid] = {
                    "card_id": cid,
                    "name": it.get("name", cid),
                    "cost": it.get("cost", 0),
                    "race": it.get("race", ""),
                    "count": 0,
                    "prob": 0.0
                }
            grouped[cid]["count"] += 1

        card_list = list(grouped.values())
        if total_count > 0:
            for c in card_list:
                c["prob"] = round((c["count"] / total_count) * 100.0, 1)

        # Mana maliyetine ve isme göre sırala
        card_list.sort(key=lambda x: (x["cost"], x["name"]))

        return {
            "type": pool_type,
            "title": title,
            "subtitle": subtitle,
            "total_count": total_count,
            "unique_count": len(card_list),
            "cards": card_list,
            "empty_msg": empty_msg
        }

    def _build_spell_pool_result(self, title: str, subtitle: str, items: List[Dict[str, Any]], empty_msg: str) -> Dict[str, Any]:
        """Oynanan büyüleri gruplar."""
        total_count = len(items)
        grouped = {}
        for it in items:
            cid = it.get("card_id", "")
            if not cid:
                continue
            if cid not in grouped:
                grouped[cid] = {
                    "card_id": cid,
                    "name": it.get("name", cid),
                    "cost": it.get("cost", 0),
                    "school": it.get("school", ""),
                    "count": 0,
                    "prob": 0.0
                }
            grouped[cid]["count"] += 1

        card_list = list(grouped.values())
        card_list.sort(key=lambda x: (x["cost"], x["name"]))

        return {
            "type": "SPELLS_CAST",
            "title": title,
            "subtitle": subtitle,
            "total_count": total_count,
            "unique_count": len(card_list),
            "cards": card_list,
            "empty_msg": empty_msg
        }
