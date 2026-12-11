import re
from typing import Dict, Any, List, Set, Optional

from src.utils.i18n import t

TRIBES = {
    "beast": "BEAST",
    "demon": "DEMON",
    "dragon": "DRAGON",
    "draenei": "DRAENEI",
    "elemental": "ELEMENTAL",
    "mech": "MECH",
    "murloc": "MURLOC",
    "naga": "NAGA",
    "pirate": "PIRATE",
    "quilboar": "QUILBOAR",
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

# The Old Gods themselves (for "Draw an Old God" - Drest'agath)
OLD_GOD_IDS = {
    "BE_009", "BE_013", "BE_017", "BE_784",
    "DMF_002", "DMF_004", "DMF_188", "DMF_254",
    "OG_042", "OG_133", "OG_134", "OG_280", "WON_135", "YOG_516",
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
        # [x] texts carry hard line breaks ("in your\ndeck"); flatten them so phrases match
        text = re.sub(r'<[^>]+>|\[x\]', '', text).replace('\xa0', ' ')
        return re.sub(r'\s+', ' ', text).strip().lower()

    def _normalize_cid(self, cid: str) -> str:
        if not cid:
            return ""
        if cid.startswith("CORE_"):
            return cid[5:]
        return cid

    @staticmethod
    def _get_card_races(cinfo: Dict[str, Any]) -> Set[str]:
        races: Set[str] = set()
        r = (cinfo.get("race") or "").upper()
        if r and r != "NONE":
            races.add(r)
        for rr in (cinfo.get("races") or []):
            rru = str(rr or "").upper()
            if rru and rru != "NONE":
                races.add(rru)
        return races

    def find_synergies(self, source_cid: str, candidate_cids: List[str], include_self_copy: bool = True) -> Set[str]:
        """
        source_cid kartının candidate_cids listesindeki hangi kartlarla
        sinerjisi olduğunu tespit edip eşleşen kart ID'leri kümesini döner.
        """
        if not source_cid or not candidate_cids:
            return set()

        cache_key = (source_cid, tuple(candidate_cids), bool(include_self_copy))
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
        # Only "Discover ... from/in your deck" pulls from the deck. "Discover a spell. Shuffle it into your
        # deck" or "If your deck has no minions, Discover ..." are generic Discovers.
        is_discover_deck = bool(re.search(r"discover[^.]{0,60}\b(?:from|in) your deck", stext))
        is_dredge = "dredge" in stext
        
        # Büyü Discover / Tutor (yalnızca desteden çekme/keşfetme yapan kartlar)
        discover_spell = is_discover_deck and "spell" in stext
        tutor_spell = discover_spell or ("spell" in stext and any(p in stext for p in [
            "draw a spell", "draw 2 spells", "draw 3 spells", "draw two spells", "draw three spells",
            "cast a spell from your deck", "cast all spells in your deck",
            "move all spells in your deck to the top", "spells from your deck"
        ]))

        # Minyon Discover / Tutor (yalnızca desteden çekme/keşfetme yapan kartlar)
        discover_minion = is_discover_deck and "minion" in stext
        tutor_minion = discover_minion or ("minion" in stext and any(p in stext for p in [
            "draw a minion", "draw 2 minions", "draw 3 minions", "draw two minions", "draw three minions",
            "summon a minion from your deck", "recruit a minion", "minions from your deck"
        ]))

        # Silah Discover / Tutor
        tutor_weapon = "draw a weapon" in stext or ("equip a weapon" in stext and "deck" in stext) or (is_discover_deck and "weapon" in stext)
        
        # Secret Discover / Tutor
        tutor_secret = "draw a secret" in stext or ("cast a secret" in stext and "deck" in stext) or (is_discover_deck and "secret" in stext)
        
        # Deathrattle Discover / Tutor
        tutor_deathrattle = "deathrattle" in stext and (
            any(p in stext for p in ["draw a deathrattle", "trigger a deathrattle", "deathrattle card from your deck"])
            or (is_discover_deck and "deathrattle" in stext)
        )
        
        # Taunt Discover / Tutor
        tutor_taunt = "taunt" in stext and ("draw a taunt" in stext or (is_discover_deck and "taunt" in stext))

        # Attack Tutor (Örn: Holy Eggbearer DINO_411 - "Draw a 0-Attack minion")
        target_attack = None
        m_atk = re.search(r'draw an?\s*(\d+)-attack\s+minion', stext)
        if m_atk:
            target_attack = int(m_atk.group(1))
        elif source_cid == "DINO_411" or "holy eggbearer" in stext:
            target_attack = 0
        # Several attack values (Zer'Ontu: "Summon a 0, 1, and 2-Attack minion from your deck")
        target_attacks: Set[int] = set()
        m_atks = re.search(r'((?:\d+,?\s*(?:and|or)?\s*)+)-attack minions? from your deck', stext)
        if m_atks:
            target_attacks = {int(x) for x in re.findall(r'\d+', m_atks.group(1))}
        tutor_old_god = "draw an old god" in stext or "old god from your deck" in stext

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
            "minions in your hand and deck",
            "double the stats of all minions in your deck", "set the cost of all minions in your deck"
        ])
        buffs_all_deck_spells = any(p in stext for p in [
            "spells in your deck", "all spells in your deck", "spells in your hand and deck"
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

        # C'Thun / Galakrond / Özel İsimler / Ek Tutor Türleri
        check_cthun = "c'thun" in stext
        check_galakrond = "galakrond" in stext or "invoke" in stext
        tutor_legendary = any(p in stext for p in ("draw a legendary", "discover a legendary from your deck", "legendary minion from your deck"))
        tutor_location = "draw a location" in stext or (is_discover_deck and "location" in stext)
        tutor_hero = "draw a hero" in stext or "hero card from your deck" in stext
        tutor_highest_cost = "highest-cost" in stext or "highest cost" in stext
        tutor_lowest_cost = "lowest-cost" in stext or "lowest cost" in stext
        check_menagerie = any(p in stext for p in ("each minion type", "different minion type", "minion type you've", "minion type you haven't"))

        # Precompute highest/lowest cost among candidates if needed
        cand_max_cost = None
        cand_min_cost = None
        if tutor_highest_cost or tutor_lowest_cost:
            costs = []
            want_minion = "minion" in stext
            want_spell = "spell" in stext
            for tc in candidate_cids:
                ti = self.card_db.get_by_id(tc) if tc else None
                if not ti:
                    continue
                tt = (ti.get("type") or "").upper()
                if want_minion and not want_spell and tt != "MINION":
                    continue
                if want_spell and not want_minion and tt != "SPELL":
                    continue
                if ti.get("cost") is not None:
                    costs.append(int(ti["cost"]))
            if costs:
                cand_max_cost = max(costs)
                cand_min_cost = min(costs)

        matched = set()

        for t_cid in candidate_cids:
            if not t_cid:
                continue

            # 1. Aynı kart kopyası kontrolü (Örn: destedeki 2. kopya veya eldeki kopyası)
            norm_t = self._normalize_cid(t_cid)
            if norm_t == norm_source:
                if include_self_copy:
                    matched.add(t_cid)
                continue

            tinfo = self.card_db.get_by_id(t_cid) or {}
            ttext = self._clean_text(tinfo.get("text", ""))
            tmechanics = [m.lower() for m in tinfo.get("mechanics", [])]
            traces = self._get_card_races(tinfo)
            tschool = (tinfo.get("spellSchool") or "").upper()
            ttype = (tinfo.get("type") or "").upper()
            trarity = (tinfo.get("rarity") or "").upper()

            # 2. Attack Tutor Eşleşmesi (Holy Eggbearer -> Nerubian Egg ve tüm 0-Atk minyonlar)
            if target_attack is not None:
                if ttype == "MINION" and tinfo.get("attack") == target_attack:
                    matched.add(t_cid)
                    continue

            if target_attacks:
                if ttype == "MINION" and tinfo.get("attack") in target_attacks:
                    matched.add(t_cid)
                continue
            if tutor_old_god:
                if norm_t in OLD_GOD_IDS or t_cid in OLD_GOD_IDS:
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

            # 3. Kabile Eşleşmesi (Beast, Dragon, Murloc, Elemental, Pirate + Multi-Tribe + Amalgam ALL)
            if target_tribes and (traces & target_tribes or "ALL" in traces):
                matched.add(t_cid)
                continue

            if check_menagerie and ttype == "MINION" and traces:
                matched.add(t_cid)
                continue

            # 4. Büyü Okulu Eşleşmesi (Shadow, Holy, Fire vb.)
            if target_schools and tschool in target_schools:
                matched.add(t_cid)
                continue

            # 5. Kart Tipi / Nadirlik / Maliyet Tutor Eşleşmesi
            if tutor_highest_cost and cand_max_cost is not None and tinfo.get("cost") == cand_max_cost:
                if ("minion" not in stext or "spell" in stext or ttype == "MINION") and ("spell" not in stext or "minion" in stext or ttype == "SPELL"):
                    matched.add(t_cid)
                    continue
            if tutor_lowest_cost and cand_min_cost is not None and tinfo.get("cost") == cand_min_cost:
                if ("minion" not in stext or "spell" in stext or ttype == "MINION") and ("spell" not in stext or "minion" in stext or ttype == "SPELL"):
                    matched.add(t_cid)
                    continue
            if tutor_legendary and trarity == "LEGENDARY":
                matched.add(t_cid)
                continue
            if tutor_location and ttype == "LOCATION":
                matched.add(t_cid)
                continue
            if tutor_hero and ttype == "HERO":
                matched.add(t_cid)
                continue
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
            # Tutors need the card to actually BE a Secret / have Deathrattle / Taunt. Matching the word
            # in the text also caught cards that only mention it (e.g. Tricksy Improviser "cast two
            # random Mage Secrets" lit up for "Draw a Secret").
            if tutor_secret and self._has_keyword(tmechanics, ttext, "secret"):
                matched.add(t_cid)
                continue
            if tutor_deathrattle and self._has_keyword(tmechanics, ttext, "deathrattle"):
                matched.add(t_cid)
                continue
            if tutor_taunt and self._has_keyword(tmechanics, ttext, "taunt"):
                matched.add(t_cid)
                continue

            # 6. Karşılıklı Anahtar Kelime Sinerjisi (Örn: Deathrattle tetikleyici, Combo vb.)
            if "deathrattle" in active_keywords and ("deathrattle" in ttext or "deathrattle" in tmechanics):
                # Only cards that act on Deathrattles ("trigger a friendly minion's Deathrattle"),
                # not cards whose own Deathrattle happens to draw.
                if re.search(r"(?:trigger|draw)[^.]{0,40}deathrattle", stext):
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

    @staticmethod
    def _has_keyword(mechanics: List[str], clean_text: str, kw: str) -> bool:
        """True if the card itself has the keyword (mechanics tag; text only as a fallback when the
        card data has no mechanics list, and only as a leading keyword like 'Secret: ...')."""
        if mechanics:
            return kw in mechanics
        text = re.sub(r"^\s*\[x\]", "", clean_text or "")
        return bool(re.match(rf"\s*(?:[a-z ]+\.\s*)*{kw}\b", text))

    def is_explicit_deck_tutor(self, source_cid: str) -> bool:
        """Returns True if source_cid explicitly draws, tutors, or buffs specific cards from the deck."""
        if not source_cid or not self.card_db:
            return False
        sinfo = self.card_db.get_by_id(source_cid) or {}
        stext = self._clean_text(sinfo.get("text", ""))
        if not stext:
            return False
        if "from your deck" in stext or "in your deck" in stext or "hand and deck" in stext or "dredge" in stext:
            return True
        # Selective only if some "draw ..." clause names what it draws; "draw a card" / "draw two
        # cards" / "draw cards equal to ..." is plain card draw even when the rest of the text
        # mentions minions or spells (Icebelt Magi, Elder Word: Foresight).
        for m in re.finditer(r'\bdraw (?:a|an|your|two|three|\d+|the)\b([^.]{0,40})', stext):
            if not re.match(r'\s*(?:different\s+)?cards?\b(?!\s+(?:that|with|which|of)\b)', m.group(1)):
                return True
        return False

    def build_discover_deck_impact(self, source_cid: str, deck_cards: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """
        Builds a CardImpactPopup payload showing which remaining cards in the player's deck
        are affected / drawn / synergized by hovering a Discover choice card.
        """
        if not source_cid or not self.card_db:
            return None
        remaining = [
            c for c in (deck_cards or [])
            if c.get("card_id") and not c.get("is_drawn", False) and int(c.get("count", 0) or 0) > 0
        ]
        cand_cids = [c["card_id"] for c in remaining]
        is_tutor = self.is_explicit_deck_tutor(source_cid)
        if not is_tutor:
            # A generic Discover option (Spire of Solitude: "Summon a Demon") does not touch the deck;
            # listing deck cards that merely share a word confused more than it helped.
            return None
        matched_cids = self.find_synergies(source_cid, cand_cids, include_self_copy=False)

        sinfo = self.card_db.get_by_id(source_cid) or {}
        sname = sinfo.get("name", source_cid)
        matched_rows = [c for c in remaining if c["card_id"] in matched_cids]
        total_cnt = sum(int(c.get("count", 1) or 1) for c in matched_rows)
        cards_out = []
        for c in matched_rows:
            cnt = int(c.get("count", 1) or 1)
            # Draw odds only make sense when the card really pulls from the deck; for a generic
            # Discover (random cards from the whole card pool) these are just related cards.
            prob = round((cnt / total_cnt) * 100.0, 1) if (is_tutor and total_cnt > 0) else 0.0
            cards_out.append({
                "card_id": c["card_id"],
                "name": c.get("name", c["card_id"]),
                "cost": int(c.get("cost", 0) or 0),
                "count": cnt,
                "prob": prob,
            })
        cards_out.sort(key=lambda x: (x["cost"], x["name"]))
        return {
            "type": "DISCOVER_DECK_TARGETS",
            "title": f"🎯 {sname}",
            "subtitle": t("impact.deck_targets") if is_tutor else t("impact.deck_synergies_generic"),
            "is_tutor": is_tutor,
            "total_count": total_cnt,
            "cards": cards_out,
            "empty_msg": t("impact.no_matching_left"),
        }
