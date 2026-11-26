import re
from typing import Dict, Any, List, Set, Optional

TRIBES = {
    "beast": "BEAST",
    "demon": "DEMON",
    "dragon": "DRAGON",
    "elemental": "ELEMENTAL",
    "mech": "MECH",
    "murloc": "MURLOC",
    "naga": "NAGA",
    "pirate": "PIRATE",
    "totem": "TOTEM",
    "undead": "UNDEAD"
}

SPELL_SCHOOLS = {
    "arcane": "ARCANE",
    "fire": "FIRE",
    "frost": "FROST",
    "holy": "HOLY",
    "shadow": "SHADOW",
    "nature": "NATURE",
    "fel": "FEL"
}

KEYWORDS = [
    "imbue", "combo", "deathrattle", "excavate", "tradeable", 
    "forge", "outcast", "overheal", "infuse", "starship", 
    "manathirst", "finale", "quickdraw", "spellburst", "reborn"
]

class CardSynergyDetector:
    """
    Firestone stili Kart Sinerji ve Tetikleme (Trigger/Tutor/Synergy) Motoru.
    Bir kartın üzerine gelindiğinde (hover), destedeki ve eldeki hangi kartları
    tetikleyeceğini, çekeceğini (tutor), güçlendireceğini veya aynı mekaniği
    paylaştığını (örn. Imbue, Beast, Shadow spell vb.) analiz eder.
    """
    def __init__(self, card_db):
        self.card_db = card_db
        self._cache = {}

    def _clean_text(self, text: Optional[str]) -> str:
        if not text:
            return ""
        return re.sub(r'<[^>]+>', '', text).lower().replace('\xa0', ' ')

    def _normalize_cid(self, cid: str) -> str:
        if not cid:
            return ""
        if cid.startswith("CORE_"):
            return cid[5:]
        return cid

    def find_synergies(self, source_cid: str, candidate_cids: List[str]) -> Set[str]:
        """
        source_cid kartının candidate_cids listesindeki hangi kartlarla
        sinerjisi olduğunu tespit edip eşleşen kart ID'leri kümesini döner.
        """
        if not source_cid or not candidate_cids:
            return set()

        cache_key = (source_cid, tuple(candidate_cids))
        if cache_key in self._cache:
            return self._cache[cache_key]

        sinfo = self.card_db.get_by_id(source_cid) or {}
        stext = self._clean_text(sinfo.get("text", ""))
        smechanics = [m.lower() for m in sinfo.get("mechanics", [])]
        srace = (sinfo.get("race") or "").upper()
        sschool = (sinfo.get("spellSchool") or "").upper()
        stype = (sinfo.get("type") or "").upper()
        norm_source = self._normalize_cid(source_cid)

        # 1. Hangi özelliklerin arandığını tespit et (Rules)
        check_imbue = "imbue" in stext or "imbue" in smechanics
        
        # Minion ırkı tutor / tetikleme (Örn: "draw a beast", "summon an elemental")
        target_tribes = set()
        for t_word, t_enum in TRIBES.items():
            if t_word in stext:
                target_tribes.add(t_enum)
        # Eğer kartın kendisi bir ırka aitse ve kabile sinerjisi varsa
        if srace and ("elemental last turn" in stext or "dragon in your hand" in stext or "each pirate" in stext):
            target_tribes.add(srace)

        # Büyü okulu tutor / sinerji (Örn: "shadow spell", "holy spell")
        target_schools = set()
        for s_word, s_enum in SPELL_SCHOOLS.items():
            if f"{s_word} spell" in stext or f"{s_word} damage" in stext:
                target_schools.add(s_enum)

        # Discover & Deck Tutor Kuralları (Firestone Stili Deste Aydınlatma)
        is_discover_deck = "discover" in stext and ("deck" in stext or "from your deck" in stext or "in your deck" in stext)
        is_dredge = "dredge" in stext
        
        # Büyü Discover / Tutor
        discover_spell = (is_discover_deck and "spell" in stext) or ("discover a spell" in stext) or ("discover a copy of a spell" in stext)
        tutor_spell = discover_spell or ("spell" in stext and any(p in stext for p in [
            "draw a spell", "draw 2 spells", "draw 3 spells", 
            "cast a spell from your deck", "cast all spells in your deck",
            "move all spells in your deck to the top", "spells from your deck"
        ]))

        # Minyon Discover / Tutor
        discover_minion = (is_discover_deck and "minion" in stext) or ("discover a minion" in stext) or ("discover a copy of a minion" in stext)
        tutor_minion = discover_minion or ("minion" in stext and any(p in stext for p in [
            "draw a minion", "draw 2 minions", "draw 3 minions",
            "summon a minion from your deck", "recruit a minion", "minions from your deck"
        ]))

        # Silah Discover / Tutor
        tutor_weapon = "draw a weapon" in stext or "equip a weapon" in stext or (is_discover_deck and "weapon" in stext)
        
        # Secret Discover / Tutor
        tutor_secret = "draw a secret" in stext or "cast a secret" in stext or (is_discover_deck and "secret" in stext)
        
        # Deathrattle Discover / Tutor
        tutor_deathrattle = ("deathrattle" in stext and any(p in stext for p in [
            "draw a deathrattle", "trigger a deathrattle", "discover a deathrattle", "deathrattle card from your deck"
        ]))
        
        # Taunt Discover / Tutor
        tutor_taunt = ("taunt" in stext and any(p in stext for p in ["draw a taunt", "discover a taunt"]))

        # Attack Tutor (Örn: Holy Eggbearer DINO_411 - "Draw a 0-Attack minion")
        target_attack = None
        m_atk = re.search(r'draw an?\s*(\d+)-attack\s+minion', stext)
        if m_atk:
            target_attack = int(m_atk.group(1))
        elif source_cid == "DINO_411" or "holy eggbearer" in stext:
            target_attack = 0

        # Cost Tutor (Örn: "draw an 8-cost minion", "draw a 2-cost spell", "draw a 1-cost card")
        target_cost = None
        target_cost_type = None
        m_cost = re.search(r'draw an?\s*(\d+)-cost\s+(minion|spell|weapon|card)', stext)
        if m_cost:
            target_cost = int(m_cost.group(1))
            target_cost_type = m_cost.group(2).upper()
            if target_cost_type == "CARD":
                target_cost_type = None

        # Keyword Tutor (Örn: "draw a rush minion", "draw a deathrattle minion", "draw a combo card")
        target_kw = None
        m_kw = re.search(r'draw an?\s*(rush|taunt|divine shield|deathrattle|battlecry|reborn|lifesteal|combo|outcast|charge|windfury|stealth)\s+(minion|card|spell)', stext)
        if m_kw:
            target_kw = m_kw.group(1).lower()

        # Destedeki tüm minyonları/büyüleri etkileyen kartlar (Lor'themar, Keleseth, Embiggen vb.)
        buffs_all_deck_minions = any(p in stext for p in [
            "minions in your deck", "all minions in your deck", "deck have +", "deck gain",
            "double the stats of all minions in your deck", "set the cost of all minions in your deck"
        ])
        buffs_all_deck_spells = any(p in stext for p in [
            "spells in your deck", "all spells in your deck"
        ])

        # Genel Desteden Kart Keşfetme veya Dredge (Destedeki tüm kartları aydınlatır)
        tutor_any_card_from_deck = is_dredge or (
            is_discover_deck and not (discover_spell or discover_minion or target_tribes or target_schools)
        ) or any(p in stext for p in [
            "discover a card from your deck", "discover a copy of a card in your deck",
            "draw a card from your deck", "copy a card in your deck"
        ])

        # Özel anahtar kelimeler
        active_keywords = set()
        for kw in KEYWORDS:
            if kw in stext or kw in smechanics:
                active_keywords.add(kw)

        # C'Thun / Galakrond / Özel İsimler
        check_cthun = "c'thun" in stext
        check_galakrond = "galakrond" in stext or "invoke" in stext

        matched = set()

        for t_cid in candidate_cids:
            if not t_cid:
                continue

            # 1. Aynı kart kopyası kontrolü (Örn: destedeki 2. kopya veya eldeki kopyası)
            norm_t = self._normalize_cid(t_cid)
            if norm_t == norm_source:
                matched.add(t_cid)
                continue

            tinfo = self.card_db.get_by_id(t_cid) or {}
            ttext = self._clean_text(tinfo.get("text", ""))
            tmechanics = [m.lower() for m in tinfo.get("mechanics", [])]
            trace = (tinfo.get("race") or "").upper()
            tschool = (tinfo.get("spellSchool") or "").upper()
            ttype = (tinfo.get("type") or "").upper()

            # 2. Attack Tutor Eşleşmesi (Holy Eggbearer -> Nerubian Egg ve tüm 0-Atk minyonlar)
            if target_attack is not None:
                if ttype == "MINION" and tinfo.get("attack") == target_attack:
                    matched.add(t_cid)
                    continue

            # 3. Cost Tutor Eşleşmesi
            if target_cost is not None:
                if tinfo.get("cost") == target_cost:
                    if target_cost_type is None or ttype == target_cost_type:
                        matched.add(t_cid)
                        continue

            # 4. Keyword Tutor Eşleşmesi
            if target_kw is not None:
                if target_kw in ttext or target_kw in tmechanics:
                    matched.add(t_cid)
                    continue

            # 5. Destedeki tüm minyonları veya büyüleri güçlendiren/değiştiren kartlar
            if buffs_all_deck_minions and ttype == "MINION":
                matched.add(t_cid)
                continue
            if buffs_all_deck_spells and ttype == "SPELL":
                matched.add(t_cid)
                continue

            # 6. Karşılıklı Tutor Aydınlatması (Bidirectional):
            # Eğer destedeki 0-Saldırılı bir minyonun üzerine gelindiyse, eldeki/destedeki Holy Eggbearer da parlasın!
            if stype == "MINION" and sinfo.get("attack") == 0:
                if t_cid == "DINO_411" or "0-attack minion" in ttext:
                    matched.add(t_cid)
                    continue
            if stype == "MINION":
                s_atk = sinfo.get("attack")
                if s_atk is not None:
                    m_cand_atk = re.search(r'draw an?\s*(\d+)-attack\s+minion', ttext)
                    if m_cand_atk and int(m_cand_atk.group(1)) == s_atk:
                        matched.add(t_cid)
                        continue

            # 2. Imbue Eşleşmesi (Firestone İkinci Görsel Örneği)
            if check_imbue and ("imbue" in ttext or "imbue" in tmechanics):
                matched.add(t_cid)
                continue

            # 3. Kabile Eşleşmesi (Beast, Elemental, Pirate vb.)
            if target_tribes and trace in target_tribes:
                matched.add(t_cid)
                continue

            # 4. Büyü Okulu Eşleşmesi (Shadow, Holy, Fire vb.)
            if target_schools and tschool in target_schools:
                matched.add(t_cid)
                continue

            # 5. Kart Tipi Tutor Eşleşmesi
            if tutor_any_card_from_deck:
                matched.add(t_cid)
                continue
            if tutor_spell and ttype == "SPELL":
                matched.add(t_cid)
                continue
            if tutor_weapon and ttype == "WEAPON":
                matched.add(t_cid)
                continue
            if tutor_minion and ttype == "MINION":
                matched.add(t_cid)
                continue
            if tutor_secret and ("secret" in ttext or "secret" in tmechanics):
                matched.add(t_cid)
                continue
            if tutor_deathrattle and ("deathrattle" in ttext or "deathrattle" in tmechanics):
                matched.add(t_cid)
                continue
            if tutor_taunt and ("taunt" in ttext or "taunt" in tmechanics):
                matched.add(t_cid)
                continue

            # 6. Karşılıklı Anahtar Kelime Sinerjisi (Örn: Deathrattle tetikleyici, Combo vb.)
            if "deathrattle" in active_keywords and ("deathrattle" in ttext or "deathrattle" in tmechanics):
                if "trigger" in stext or "draw" in stext:
                    matched.add(t_cid)
                    continue
            if "overheal" in active_keywords and ("restore" in ttext or "heal" in ttext or "overheal" in ttext):
                matched.add(t_cid)
                continue
            if "excavate" in active_keywords and "excavate" in ttext:
                matched.add(t_cid)
                continue
            if "starship" in active_keywords and "starship" in ttext:
                matched.add(t_cid)
                continue

            # 7. C'Thun / Galakrond
            if check_cthun and "c'thun" in ttext:
                matched.add(t_cid)
                continue
            if check_galakrond and ("galakrond" in ttext or "invoke" in ttext):
                matched.add(t_cid)
                continue

        # Önbelleğe kaydet (maksimum 500 kayıt)
        if len(self._cache) > 500:
            self._cache.clear()
        self._cache[cache_key] = matched
        return matched
