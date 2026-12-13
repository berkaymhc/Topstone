import re
from typing import Dict, Any, List, Optional
from src.utils.i18n import t

ASSEMBLE_CARDS_META = {
    "EDR_102": ("dark_gift", 0, "impact.dark_gift_options"),
    "EDR_102t": ("dark_gift_choice", 0, "impact.dark_gift_options"),
    "BE_004": ("be004", 5, "impact.be004_card"),
    "BE_044": ("be044", 4, "impact.be044_card"),
    "BE_045": ("be045", 5, "impact.be045_card"),
    "BE_087": ("be087", 2, "impact.be087_card"),
    "BE_114": ("be114", 3, "impact.be114_card"),
    "BE_229": ("be229", 2, "impact.be229_card"),
    "BE_257": ("be257", 2, "impact.be257_card"),
    "BE_262": ("be262", 1, "impact.be262_card"),
    "BE_553": ("be553", 1, "impact.be553_card"),
    "BE_571": ("be571", 3, "impact.be571_card"),
    "BE_702": ("be702", 2, "impact.be702_card"),
    "BE_740": ("be740", 2, "impact.be740_card"),
    "BE_851": ("be851", 2, "impact.be851_card"),
}

class CardImpactDetector:
    """
    Firestone-style card impact and graveyard/resurrect/reborn/spell pool analyzer.
    """
    def __init__(self, card_db):
        self.card_db = card_db

    def _card_name(self, cid: str, fallback: str) -> str:
        if self.card_db and cid:
            c = self.card_db.get_by_id(cid)
            if c and c.get("name"):
                return c["name"]
        return fallback

    def _clean_text(self, text: Optional[str]) -> str:
        if not text:
            return ""
        # [x] texts carry hard line breaks ("died\nthis game"); flatten them so phrases match
        text = re.sub(r'<[^>]+>|\[x\]', '', text).replace('\xa0', ' ')
        return re.sub(r'\s+', ' ', text).strip().lower()

    def detect_impact(self, source_cid: str, game_state_dict: Dict[str, Any], is_friendly: bool = True) -> Optional[Dict[str, Any]]:
        """
        Inspects source_cid and returns the relevant impact/pool structure, or None.
        """
        if not source_cid:
            return None

        # 0.1 Virtual Creator Predictor (OTHER cards)
        if source_cid.startswith("CREATED_BY_"):
            creator_name = source_cid[len("CREATED_BY_"):].strip()
            return self._build_created_prediction(creator_name)
        elif source_cid == "CREATED_UNKNOWN":
            return {
                "type": "CREATED_CARD",
                "title": t("impact.generated_title"),
                "subtitle": t("impact.generated_subtitle"),
                "total_count": 1,
                "unique_count": 1,
                "cards": [
                    {"name": t("impact.unknown_generated"), "cost": 0, "count": 1, "prob": 100.0, "effect": t("impact.generated_by_effect")}
                ],
                "advice": t("impact.generated_unplayed_desc")
            }

        # 0.2 C'Thun the Shattered Parçaları
        if source_cid == "DMF_254" or source_cid.startswith("DMF_254t"):
            return self._build_cthun_shattered_pool()

        # 0.3 Nightmare Lord Xavius & Kabus Seçenekleri
        if source_cid == "EDR_845":
            return self._build_xavius_pool()

        # 0.4 Dark Gifts (Yalnızca genel Dark Gift üreticisinde havuzu göster; seçilmiş EDR_100t* kartında değil)
        if source_cid.startswith("EDR_100t"):
            return None
        if source_cid in ("EDR_102", "EDR_102t"):
            return self._build_dark_gifts_pool()

        # 0.5 Timethief Rafaam & Zaman Çizelgesi Kartları
        if source_cid == "TIME_005" or source_cid.startswith("TIME_005t"):
            return self._build_rafaam_pool()

        # 0.6 Portal to Argus Dizisi & Kaçan Minyonlar
        if source_cid.startswith("TIME_020"):
            return self._build_argus_pool()

        # 0.7 Sun's Reckoning & Final Reckoning
        if source_cid in ("BE_153", "BE_153t"):
            return self._build_suns_reckoning_pool()

        # 0.8 Vibrant Squirrel & Acorn
        if source_cid in ("SW_439", "CORE_SW_439", "SW_439t"):
            return self._build_squirrel_pool()

        # 0.9 Holy Eggbearer (Deste İçi 0-Saldırılı Minyonlar)
        if source_cid == "DINO_411":
            target_player = game_state_dict.get("player" if is_friendly else "opponent", {})
            deck_cards = target_player.get("in_deck", []) or target_player.get("cards", [])
            return self._build_holy_eggbearer_pool(deck_cards)

        if not self.card_db:
            return None

        cinfo = self.card_db.get_by_id(source_cid)
        if not cinfo:
            return None

        stext = self._clean_text(cinfo.get("text", ""))
        smechanics = [m.lower() for m in (cinfo.get("mechanics") or [])]

        if "0-attack minion" in stext:
            target_player = game_state_dict.get("player" if is_friendly else "opponent", {})
            deck_cards = target_player.get("in_deck", []) or target_player.get("cards", [])
            return self._build_holy_eggbearer_pool(deck_cards)

        target_player = game_state_dict.get("player" if is_friendly else "opponent", {})
        dead_minions = target_player.get("dead_minions", [])
        spells_cast = target_player.get("spells_cast", [])

        # 1. RESURRECT & MEZARLIK HAVUZU (Dirilme Havuzu)
        # Sadece ölen minyonları çağıran / dirilten kartlar (Hasar veren veya alakasız kartlar DEĞİL)
        is_resurrect = ("summon" in stext or "resurrect" in stext or "return" in stext or "raise dead" in stext) and any(p in stext for p in [
            "resurrect", "summon a friendly minion that died", 
            "summon 2 friendly minions that died", "summon 3 friendly minions that died",
            "summon all friendly minions that died", "friendly minions that died this game",
            "minions that died this game", "that died this game", "raise dead"
        ]) and "has died" not in stext  # Ysondre: "for each time Ysondre has died" is a counter, not a pool

        if is_resurrect:
            if "reborn minion" in stext or "reborn minions" in stext:
                eligible = [m for m in dead_minions if m.get("has_reborn")]
                return self._build_pool_result("REBORN", t("impact.reborn_title"), t("impact.reborn_sub"), eligible, t("impact.no_reborn"))
            elif "deathrattle minion" in stext or "deathrattle minions" in stext:
                eligible = [m for m in dead_minions if m.get("has_deathrattle")]
                m_min = re.search(r"costs? \((\d+)\) or more", stext)
                if m_min:
                    eligible = [m for m in eligible if int(m.get("cost", 0) or 0) >= int(m_min.group(1))]
                if "different" in stext:
                    eligible = [m for m in eligible if m.get("card_id") != source_cid]
                return self._build_pool_result("DEATHRATTLE", t("impact.deathrattle_title"), t("impact.deathrattle_sub"), eligible, t("impact.no_deathrattle"))
            elif "demon" in stext:
                eligible = self._apply_cost_pick(stext, [m for m in dead_minions if "DEMON" in m.get("races", [])])
                return self._build_pool_result("DEMON", t("impact.demon_title"), t("impact.demon_sub"), eligible, t("impact.no_demon"))
            elif "beast" in stext:
                eligible = self._apply_cost_pick(stext, [m for m in dead_minions if "BEAST" in m.get("races", [])])
                return self._build_pool_result("BEAST", t("impact.beast_title"), t("impact.beast_sub"), eligible, t("impact.no_beast"))
            elif "mech" in stext:
                eligible = self._apply_cost_pick(stext, [m for m in dead_minions if "MECH" in m.get("races", [])])
                return self._build_pool_result("MECH", t("impact.mech_title"), t("impact.mech_sub"), eligible, t("impact.no_mech"))
            elif "taunt" in stext:
                eligible = [m for m in dead_minions if m.get("has_taunt")]
                return self._build_pool_result("TAUNT", t("impact.taunt_title"), t("impact.taunt_sub"), eligible, t("impact.no_taunt"))
            else:
                race_words = {"undead": "UNDEAD", "dragon": "DRAGON", "murloc": "MURLOC", "elemental": "ELEMENTAL",
                              "pirate": "PIRATE", "naga": "NAGA", "totem": "TOTEM", "draenei": "DRAENEI", "quilboar": "QUILBOAR"}
                race = next((code for word, code in race_words.items() if re.search(rf"\b{word}s?\b", stext)), "")
                eligible = [m for m in dead_minions if race in (m.get("races") or [])] if race else list(dead_minions)
                title, sub = t("impact.all_dead_title"), t("impact.all_dead_sub")
                if race:
                    title = t("impact.race_dead_title", race=race.title())
                    sub = t("impact.race_dead_sub", race=race.title())
                return self._build_pool_result("RESURRECT", title, sub, self._apply_cost_pick(stext, eligible), t("impact.no_all_dead"))

        # 2. REBORN POOL
        is_reborn_pool = any(p in stext for p in [
            "reborn minions that died", "reborn minion that died", 
            "friendly reborn minions that died", "give your reborn minions",
            "summon each friendly reborn", "resurrect all reborn"
        ])
        if is_reborn_pool:
            eligible = [m for m in dead_minions if m.get("has_reborn")]
            return self._build_pool_result("REBORN", t("impact.reborn_title"), t("impact.reborn_sub"), eligible, t("impact.no_reborn"))

        # 3. DEATHRATTLE POOL
        is_deathrattle_pool = (
            (("trigger" in stext or "gain" in stext or "summon" in stext or "resurrect" in stext) and
             "deathrattle" in stext and any(p in stext for p in [
                "that died this game", "that died", "died this game", 
                "trigger the deathrattles of", "gain the deathrattles of", 
                "trigger each friendly deathrattle", "summon each friendly deathrattle",
                "deathrattles of friendly minions that died"
            ])) or 
            source_cid in ("OG_133", "SCH_162", "DMF_084", "BAR_735", "AV_207", "TRL_131")
        )
        if is_deathrattle_pool and ("adjacent" in stext or "has died" in stext):
            is_deathrattle_pool = False  # Primal Rockfang: adjacent minions on board, not the dead
        if is_deathrattle_pool:
            eligible = [m for m in dead_minions if m.get("has_deathrattle")]
            return self._build_pool_result("DEATHRATTLE", t("impact.deathrattle_title"), t("impact.deathrattle_sub"), eligible, t("impact.no_deathrattle"))

        # 3b. GAME-HISTORY POOLS (cards played / spells cast / minions died this game)
        hist = self._build_history_pool(source_cid, stext, game_state_dict, target_player, is_friendly)
        if hist is not None:
            return hist

        # 4a. DISCOVER/GET A COPY OF A SPELL YOU'VE CAST (Rewind: "Discover a copy of another spell you've cast this game")
        m_copy = re.search(r"\b(discover|get|add|cast)\b[^.]*?\b(?:a|another|random)\b(?:\s+copy of (?:a|another))?\s*(?:(\w+)\s+)?spell you'?ve cast this game", stext)
        if m_copy and "for each" not in stext:
            verb, school_word = m_copy.group(1), (m_copy.group(2) or "")
            pool = list(spells_cast)
            if "another" in stext:
                pool = [s for s in pool if s.get("card_id") != source_cid]
            schools = {"arcane", "fire", "frost", "nature", "holy", "shadow", "fel"}
            if school_word in schools:
                pool = [s for s in pool if (s.get("school") or "").lower() == school_word]
            res = self._build_spell_pool_result(
                title=t("impact.spells_title"),
                subtitle=t("impact.spells_sub"),
                items=pool,
                empty_msg=t("impact.no_spells"),
            )
            uniq = res["unique_count"]
            if uniq:
                # Discover offers 3 different cards; otherwise one random pick (weighted by copies cast)
                for c in res["cards"]:
                    if verb == "discover":
                        c["prob"] = round(min(1.0, 3.0 / uniq) * 100, 1)
                    else:
                        c["prob"] = round(c["count"] / max(1, res["total_count"]) * 100, 1)
            return res

        # 4. CAST SPELLS THIS GAME
        if any(p in stext for p in [
            "spells you've cast this game", "cast all spells you've cast",
            "cast a copy of each spell you've cast", "spells from another class you've cast"
        ]):
            return self._build_spell_pool_result(
                title=t("impact.spells_title"),
                subtitle=t("impact.spells_sub"),
                items=spells_cast,
                empty_msg=t("impact.no_spells")
            )

        # 5. STARSHIP POOL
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
            
            sub = t("impact.starship_sub", count=len(pieces), atk=total_atk, hp=total_hp)
            if total_armor > 0:
                sub += t("impact.armor_suffix", armor=total_armor)
            return {
                "type": "STARSHIP",
                "title": t("impact.starship_title"),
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
                "empty_msg": t("impact.no_starship")
            }

        # 6. RANDOM CARD IN YOUR HAND (Agent of N'Zoth, Shadewing, Floating Lessons...)
        if is_friendly:
            hand_pool = self._build_hand_pool(source_cid, stext, target_player.get("hand_cards") or [])
            if hand_pool:
                return hand_pool

        # Assemble cards get no hover pool: the parts are random and only known when the card is
        # played (the Discover helper covers that); a pool here would be a made-up single entry.
        return None

    _HAND_RANDOM_RX = re.compile(
        r"(?:a |two |the )?random (different )?([a-z' -]*?)\s*(minion|spell|card|one)s? in your hand")
    _HAND_QUALIFIERS = {
        "deathrattle": ("mech", "DEATHRATTLE"), "battlecry": ("mech", "BATTLECRY"), "taunt": ("mech", "TAUNT"),
        "rush": ("mech", "RUSH"), "divine shield": ("mech", "DIVINE_SHIELD"), "lifesteal": ("mech", "LIFESTEAL"),
        "arcane": ("school", "ARCANE"), "fire": ("school", "FIRE"), "frost": ("school", "FROST"),
        "holy": ("school", "HOLY"), "shadow": ("school", "SHADOW"), "nature": ("school", "NATURE"), "fel": ("school", "FEL"),
        "beast": ("race", "BEAST"), "demon": ("race", "DEMON"), "dragon": ("race", "DRAGON"), "elemental": ("race", "ELEMENTAL"),
        "mech": ("race", "MECHANICAL"), "murloc": ("race", "MURLOC"), "naga": ("race", "NAGA"), "pirate": ("race", "PIRATE"),
        "undead": ("race", "UNDEAD"), "draenei": ("race", "DRAENEI"), "totem": ("race", "TOTEM"),
    }

    def _build_hand_pool(self, source_cid: str, stext: str, hand_cards: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """'... a random (Deathrattle minion / Shadow spell / one) in your hand': which hand cards it can hit."""
        m = self._HAND_RANDOM_RX.search(stext)
        if not m or not self.card_db:
            return None
        different, quals, kind = m.group(1), (m.group(2) or "").strip(), m.group(3)
        if kind == "one":  # "Give a minion and a random one in your hand"
            kind = "minion"
        want_type = {"minion": "MINION", "spell": "SPELL"}.get(kind)
        filters = [v for word, v in self._HAND_QUALIFIERS.items() if re.search(rf"\b{word}\b", quals)]
        norm = lambda c: c[5:] if c.startswith("CORE_") else c
        items = []
        skipped_self = False
        for hc in hand_cards:
            cid = hc.get("card_id") or ""
            if cid == source_cid and not skipped_self:
                skipped_self = True  # the hovered card itself is still in hand
                continue
            info = self.card_db.get_by_id(cid) if cid else None
            if not info:
                continue
            if different and norm(cid) == norm(source_cid):
                continue
            if want_type and (info.get("type") or "").upper() != want_type:
                continue
            mechs = {str(x).upper() for x in (info.get("mechanics") or [])}
            races = {str(info.get("race") or "").upper()} | {str(r).upper() for r in (info.get("races") or [])}
            school = str(info.get("spellSchool") or "").upper()
            ok = True
            for kind_f, val in filters:
                if kind_f == "mech" and val not in mechs:
                    ok = False
                elif kind_f == "school" and school != val:
                    ok = False
                elif kind_f == "race" and val not in races and "ALL" not in races:
                    ok = False
            if ok:
                items.append({"card_id": cid, "name": info.get("name", cid), "cost": hc.get("cost", info.get("cost", 0))})
        return self._build_pool_result("HAND_RANDOM", t("impact.hand_pool_title"), t("impact.hand_pool_sub"),
                                       items, t("impact.hand_pool_empty"))

    def _get_assemble_card_desc(self, cid: str, name: str) -> Dict[str, Any]:
        """Returns localized strategy summary and option categories for Assemble cards."""
        meta = ASSEMBLE_CARDS_META.get(cid)
        if meta:
            prefix, cost, card_key = meta
            return {
                "subtitle": t(f"impact.{prefix}_sub"),
                "advice": t(f"impact.{prefix}_advice"),
                "cards": [{"name": t(card_key), "cost": cost, "count": 1, "prob": 100.0}]
            }
        return {
            "subtitle": t("impact.assemble_sub_named", name=name),
            "advice": t("impact.assemble_advice_default"),
            "cards": [{"name": t("impact.assemble_options"), "cost": 0, "count": 1, "prob": 100.0}]
        }

    @staticmethod
    def _apply_cost_pick(stext: str, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """'Summon the highest/lowest Cost ...' only ever picks the extreme-cost minions."""
        if not items:
            return items
        costs = [int(m.get("cost", 0) or 0) for m in items]
        if "highest cost" in stext or "highest-cost" in stext:
            top = max(costs)
            return [m for m, c in zip(items, costs) if c == top]
        if "lowest cost" in stext or "lowest-cost" in stext:
            low = min(costs)
            return [m for m, c in zip(items, costs) if c == low]
        return items

    _SCHOOLS = ("arcane", "fire", "frost", "nature", "holy", "shadow", "fel")

    def _history_result(self, title: str, subtitle: str, items: List[Dict[str, Any]], mode: str,
                        empty_msg: str, picks: int = 1) -> Dict[str, Any]:
        """Groups history items by card. mode: discover (3 options) | random (one weighted pick,
        `picks` times) | all (everything happens, no odds) | last (only the most recent one)."""
        if mode == "last":
            items = items[-1:]
        res = self._build_spell_pool_result(title, subtitle, items, empty_msg)
        res["type"] = "HISTORY_POOL"
        uniq, total = res["unique_count"], res["total_count"]
        for c in res["cards"]:
            if mode == "discover" and uniq:
                c["prob"] = round(min(1.0, 3.0 / uniq) * 100, 1)
            elif mode == "random" and total:
                miss = 1.0
                for k in range(min(picks, total)):  # chance at least one of `picks` draws (no repeat) hits it
                    miss *= max(0.0, (total - c["count"] - k) / (total - k))
                c["prob"] = round((1.0 - miss) * 100, 1)
            elif mode == "last":
                c["prob"] = 100.0
        return res

    def _build_history_pool(self, source_cid: str, stext: str, gs: Dict[str, Any],
                            tp: Dict[str, Any], is_friendly: bool) -> Optional[Dict[str, Any]]:
        if not is_friendly:
            return None
        spells = list(tp.get("spells_cast") or [])
        played = list(tp.get("cards_played") or [])
        dead = list(tp.get("dead_minions") or [])
        turn = int(gs.get("turn", 0) or 0)
        hero_cls = str((tp.get("hero") or {}).get("class") or "").upper()
        no_spell, no_card, no_dead = t("impact.no_spells"), t("impact.no_cards_played"), t("impact.no_all_dead")
        sp_title, pl_title = t("impact.spells_title"), t("impact.played_title")
        ret_mode = lambda: "discover" if stext.lstrip().startswith("discover") or " discover " in stext else "random"

        def not_self(items):
            return [i for i in items if i.get("card_id") != source_cid]

        def school_of(sp):
            return (sp.get("school") or "").lower()

        # --- Spells cast this game -------------------------------------------------
        if "spell school you've cast this game" in stext and "from each" in stext:  # Magister Dawngrasp
            res = self._history_result(sp_title, t("impact.per_school_sub"), [s for s in spells if s.get("school")], "all", no_spell)
            by_school: Dict[str, int] = {}
            for s in spells:
                if s.get("school"):
                    by_school[s["school"]] = by_school.get(s["school"], 0) + 1
            for c in res["cards"]:
                n = by_school.get(c.get("school", ""), 0)
                c["prob"] = round(c["count"] / n * 100, 1) if n else 0.0
            return res
        if "random spell of each cost you've cast" in stext:  # Galactic Projection Orb
            res = self._history_result(sp_title, t("impact.per_cost_sub"), spells, "all", no_spell)
            by_cost: Dict[int, int] = {}
            for s in spells:
                by_cost[s.get("cost", 0)] = by_cost.get(s.get("cost", 0), 0) + 1
            for c in res["cards"]:
                c["prob"] = round(c["count"] / max(1, by_cost.get(c["cost"], 0)) * 100, 1)
            return res
        m = re.search(r"cast all (?:(\w+) )?spells you've (?:played|cast) this game", stext)
        if m:  # Zul'jin, Jace Darkweaver
            school = m.group(1) if m.group(1) in self._SCHOOLS else ""
            pool = [s for s in spells if not school or school_of(s) == school]
            return self._history_result(sp_title, t("impact.spells_sub"), pool, "all", no_spell)
        if "each spell you cast on friendly characters" in stext:  # Lady Liadrin
            pool = [s for s in spells if s.get("target_friendly")]
            return self._history_result(sp_title, t("impact.liadrin_sub"), pool, "all", t("impact.no_friendly_target_spells"))
        if "replay every spell you've cast between now and then" in stext:  # Mistah Vistah
            mv = [p for p in played if str(p.get("card_id", "")).endswith("VAC_519")]
            if not mv:
                return self._history_result(sp_title, t("impact.mistah_sub"), [], "all", t("impact.mistah_not_played"))
            m0 = max(mv, key=lambda p: int(p.get("seq", 0) or 0))
            pool = [s for s in spells if int(s.get("seq", 0) or 0) > int(m0.get("seq", 0) or 0)
                    and int(s.get("turn", 0) or 0) < int(m0.get("turn", 0) or 0) + 6]
            return self._history_result(sp_title, t("impact.mistah_sub"), pool, "all", t("impact.no_spells"))
        if "spell you've cast this game that didn't start in your deck" in stext:  # Rommath
            pool = [s for s in spells if s.get("started_in_deck") is False]
            return self._history_result(sp_title, t("impact.not_in_deck_sub"), pool, "all", no_spell)
        m = re.search(r"repeat the last spell you've cast that costs \((\d+)\) or more", stext)
        if m:  # Grey Sage Parrot
            pool = [s for s in spells if int(s.get("cost", 0) or 0) >= int(m.group(1))]
            return self._history_result(sp_title, t("impact.last_sub"), pool, "last", no_spell)
        if "last choose one spell you've cast" in stext:  # Pathmaker
            pool = [s for s in spells if "choose_one" in [x.lower() for x in ((self.card_db.get_by_id(s.get("card_id", "")) or {}).get("mechanics") or [])]]
            return self._history_result(sp_title, t("impact.last_sub"), pool, "last", no_spell)
        if "cast a spell you've cast this turn" in stext:  # Archmage Vargoth
            pool = [s for s in spells if int(s.get("turn", -1) or -1) == turn]
            return self._history_result(sp_title, t("impact.this_turn_sub"), pool, "random", no_spell)
        if "spell schools you haven't cast this game" in stext or "spell school you haven't cast this game" in stext:
            cast = {school_of(s) for s in spells}
            rows = [{"card_id": "", "name": t("impact.school_" + sc), "cost": 0, "count": 1, "prob": 0.0}
                    for sc in self._SCHOOLS if sc not in cast]
            return {"type": "HISTORY_POOL", "title": t("impact.missing_schools_title"), "subtitle": t("impact.missing_schools_sub"),
                    "total_count": len(rows), "unique_count": len(rows), "cards": rows, "empty_msg": t("impact.no_missing_schools")}

        # --- Friendly minions that died -------------------------------------------
        m = re.search(r"\b(discover|add|get|shuffle)\b[^.]*?\b(?:(\d+|a|an|five|three|two) )?(?:random )?(?:copies of )?(?:\d+ random )?(friendly )?(deathrattle )?minions? that died this (game|turn)", stext)
        if m and "summon" not in stext.split(m.group(1))[0]:
            pool = [d for d in dead if (not m.group(4) or d.get("has_deathrattle"))]
            if m.group(5) == "turn":
                pool = [d for d in pool if int(d.get("turn", -1) or -1) == turn]
            mode = "discover" if m.group(1) == "discover" else ("all" if "copies of all" in stext else "random")
            picks = 5 if "5 random" in stext else 1
            title = t("impact.deathrattle_title") if m.group(4) else t("impact.all_dead_title")
            return self._history_result(title, t("impact.all_dead_sub"), pool, mode, no_dead, picks)
        if "last friendly deathrattle minion that died" in stext:  # Monstrous Parrot
            return self._history_result(t("impact.deathrattle_title"), t("impact.last_sub"),
                                        [d for d in dead if d.get("has_deathrattle")], "last", no_dead)
        m = re.search(r"summon your (\w+?)s? that died this turn", stext)
        if m:  # Revenge of the Wild
            race = m.group(1).upper()
            pool = [d for d in dead if int(d.get("turn", -1) or -1) == turn and race in (d.get("races") or [])]
            return self._history_result(t("impact.all_dead_title"), t("impact.this_turn_sub"), pool, "all", no_dead)

        # --- Cards you've played this game -----------------------------------------
        if "you've played this game" in stext or "you played this game" in stext or "you've played between" in stext:
            pool = None
            if "1-cost minion you've played" in stext:  # Confront the Tol'vir
                pool = [p for p in played if p.get("type") == "MINION" and int(p.get("cost", 0) or 0) == 1]
            elif "demon you played this game that didn't start in your deck" in stext:  # Archimonde
                pool = [p for p in played if "DEMON" in (p.get("races") or []) and not p.get("started_in_deck")]
            elif "minion you've played this game that did not start in your deck" in stext:  # Ra-den
                pool = [p for p in not_self(played) if p.get("type") == "MINION" and not p.get("started_in_deck")]
            elif "battlecries from cards you played" in stext:  # Shudderwock
                pool = [p for p in not_self(played) if "battlecry" in (p.get("mechanics") or [])]
            elif "draenei you played this game" in stext:  # Velen
                pool = [p for p in not_self(played) if "DRAENEI" in (p.get("races") or [])]
            elif "1-attack or 1-health minion you've played" in stext:  # Joymancer Jepetto
                pool = [p for p in played if p.get("type") == "MINION" and (p.get("attack") == 1 or p.get("health") == 1)]
            elif "deathrattle card you've played" in stext:  # Return Policy
                pool = [p for p in played if p.get("has_deathrattle")]
            elif "from other classes you've played" in stext or "from another class you've played" in stext:  # Contraband Stash, Tess
                pool = [p for p in not_self(played) if p.get("card_class") not in ("", "NEUTRAL", hero_cls)]
            if pool is not None:
                picks = 5 if re.search(r"\b5 cards\b", stext) else 1
                mode = "discover" if stext.startswith("discover") else ("random" if picks > 1 else "all")
                return self._history_result(pl_title, t("impact.played_sub"), pool, mode, no_card, picks)

        # --- Cards you discarded this game -----------------------------------------
        m = re.search(r"(?:(\d+) random )?(?:random )?(cards?|minions?) you discarded this game", stext)
        if m and "for each" not in stext:  # Cho'gall, Soulwarden, Cruel Dinomancer
            pool = list(tp.get("cards_discarded") or [])
            if m.group(2).startswith("minion"):
                pool = [d for d in pool if d.get("type") == "MINION"]
            picks = int(m.group(1)) if m.group(1) else 1
            mode = "all" if "all cards you discarded" in stext else "random"
            return self._history_result(t("impact.discarded_title"), t("impact.discarded_sub"), pool, mode,
                                        t("impact.no_discarded"), picks)

        # --- Opponent's played cards (Mixtape) -------------------------------------
        if "card your opponent played this game" in stext:
            opp = (gs.get("opponent") or {}).get("played_cards") or []
            items = [{"card_id": c.get("card_id"), "name": c.get("name"), "cost": c.get("cost", 0)}
                     for c in opp for _ in range(int(c.get("count", 1) or 1))]
            return self._history_result(t("impact.opp_played_title"), t("impact.opp_played_sub"), items, ret_mode(), no_card)
        return None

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

    def _build_cthun_shattered_pool(self) -> Dict[str, Any]:
        return {
            "type": "C_THUN_SHATTERED",
            "title": t("impact.cthun_title"),
            "subtitle": t("impact.cthun_sub"),
            "total_count": 4,
            "unique_count": 4,
            "cards": [
                {"card_id": "DMF_254t", "name": self._card_name("DMF_254t", "Body of C'Thun"), "cost": 5, "count": 1, "prob": 25.0, "effect": t("impact.cthun_e_body")},
                {"card_id": "DMF_254t2", "name": self._card_name("DMF_254t2", "Eye of C'Thun"), "cost": 5, "count": 1, "prob": 25.0, "effect": t("impact.cthun_e_eye")},
                {"card_id": "DMF_254t3", "name": self._card_name("DMF_254t3", "Heart of C'Thun"), "cost": 5, "count": 1, "prob": 25.0, "effect": t("impact.cthun_e_heart")},
                {"card_id": "DMF_254t4", "name": self._card_name("DMF_254t4", "Claw of C'Thun"), "cost": 5, "count": 1, "prob": 25.0, "effect": t("impact.cthun_e_claw")}
            ],
            "advice": t("impact.cthun_advice")
        }

    def _build_xavius_pool(self) -> Dict[str, Any]:
        return {
            "type": "XAVIUS_CHOICES",
            "title": t("impact.xavius_title"),
            "subtitle": t("impact.xavius_sub"),
            "total_count": 5,
            "unique_count": 5,
            "cards": [
                {"card_id": "DREAM_01", "name": self._card_name("DREAM_01", "Laughing Sister"), "cost": 3, "count": 1, "prob": 20.0, "effect": t("impact.dream_1")},
                {"card_id": "DREAM_02", "name": self._card_name("DREAM_02", "Ysera Awakens"), "cost": 2, "count": 1, "prob": 20.0, "effect": t("impact.dream_2")},
                {"card_id": "DREAM_03", "name": self._card_name("DREAM_03", "Emerald Drake"), "cost": 4, "count": 1, "prob": 20.0, "effect": t("impact.dream_3")},
                {"card_id": "DREAM_04", "name": self._card_name("DREAM_04", "Dream"), "cost": 0, "count": 1, "prob": 20.0, "effect": t("impact.dream_4")},
                {"card_id": "DREAM_05", "name": self._card_name("DREAM_05", "Nightmare"), "cost": 1, "count": 1, "prob": 20.0, "effect": t("impact.dream_5")}
            ],
            "advice": t("impact.xavius_advice")
        }

    def _build_dark_gifts_pool(self) -> Dict[str, Any]:
        return {
            "type": "DARK_GIFTS",
            "title": t("impact.dg_title"),
            "subtitle": t("impact.dg_sub"),
            "total_count": 8,
            "unique_count": 8,
            "cards": [
                {"card_id": "EDR_100t13", "name": self._card_name("EDR_100t13", "Harpy's Talons"), "cost": 0, "count": 1, "prob": 12.5, "effect": t("impact.dg_talons")},
                {"card_id": "EDR_100t6", "name": self._card_name("EDR_100t6", "Sleepwalker"), "cost": 0, "count": 1, "prob": 12.5, "effect": t("impact.dg_sleepwalker")},
                {"card_id": "EDR_100t5", "name": self._card_name("EDR_100t5", "Living Nightmare"), "cost": 0, "count": 1, "prob": 12.5, "effect": t("impact.dg_nightmare")},
                {"card_id": "EDR_100t", "name": self._card_name("EDR_100t", "Waking Terror"), "cost": 0, "count": 1, "prob": 12.5, "effect": t("impact.dg_terror")},
                {"card_id": "EDR_100t1", "name": self._card_name("EDR_100t1", "Well Rested"), "cost": 0, "count": 1, "prob": 12.5, "effect": t("impact.dg_rested")},
                {"card_id": "EDR_100t3", "name": self._card_name("EDR_100t3", "Bundled Up"), "cost": 0, "count": 1, "prob": 12.5, "effect": t("impact.dg_bundled")},
                {"card_id": "EDR_100t4", "name": self._card_name("EDR_100t4", "Inner Demons"), "cost": 0, "count": 1, "prob": 12.5, "effect": t("impact.dg_demons")},
                {"card_id": "EDR_100t9", "name": self._card_name("EDR_100t9", "Persisting Horror"), "cost": 0, "count": 1, "prob": 12.5, "effect": t("impact.dg_persisting")}
            ],
            "advice": t("impact.dg_advice")
        }

    def _build_rafaam_pool(self) -> Dict[str, Any]:
        rafaams = [
            ("TIME_005t1", "Tiny Rafaam", 1),
            ("TIME_005t2", "Green Rafaam", 2),
            ("TIME_005t3", "Explorer Rafaam", 3),
            ("TIME_005t4", "Warchief Rafaam", 4),
            ("TIME_005t6", "Calamitous Rafaam", 6),
            ("TIME_005t7", "Giant Rafaam", 7),
            ("TIME_005t8", "Murloc Rafaam", 8),
            ("TIME_005t9", "Archmage Rafaam", 9),
        ]
        return {
            "type": "RAFAAM_POOL",
            "title": t("impact.rafaam_title"),
            "subtitle": t("impact.rafaam_sub"),
            "total_count": len(rafaams),
            "unique_count": len(rafaams),
            "cards": [
                {"card_id": cid, "name": self._card_name(cid, fb), "cost": cost, "count": 1, "prob": 12.5, "effect": t("impact.rafaam_cost", cost=cost)}
                for cid, fb, cost in rafaams
            ],
            "advice": t("impact.rafaam_advice")
        }

    def _build_argus_pool(self) -> Dict[str, Any]:
        return {
            "type": "PORTAL_ARGUS",
            "title": t("impact.argus_title"),
            "subtitle": t("impact.argus_sub"),
            "total_count": 4,
            "unique_count": 4,
            "cards": [
                {"card_id": "TIME_020t2", "name": self._card_name("TIME_020t2", "First Portal"), "cost": 2, "count": 1, "prob": 100.0, "effect": t("impact.argus_1")},
                {"card_id": "TIME_020t3", "name": self._card_name("TIME_020t3", "Second Portal"), "cost": 3, "count": 1, "prob": 100.0, "effect": t("impact.argus_2")},
                {"card_id": "TIME_020t4", "name": self._card_name("TIME_020t4", "Third Portal"), "cost": 4, "count": 1, "prob": 100.0, "effect": t("impact.argus_3")},
                {"card_id": "TIME_020t5", "name": self._card_name("TIME_020t5", "Final Portal"), "cost": 5, "count": 1, "prob": 100.0, "effect": t("impact.argus_4")}
            ],
            "advice": t("impact.argus_advice")
        }

    def _build_suns_reckoning_pool(self) -> Dict[str, Any]:
        return {
            "type": "SUNS_RECKONING",
            "title": t("impact.suns_title"),
            "subtitle": t("impact.suns_sub"),
            "total_count": 1,
            "unique_count": 1,
            "cards": [
                {"card_id": "BE_153t", "name": self._card_name("BE_153t", "Final Reckoning"), "cost": 3, "count": 1, "prob": 100.0, "effect": t("impact.suns_eff")}
            ],
            "advice": t("impact.suns_advice")
        }

    def _build_squirrel_pool(self) -> Dict[str, Any]:
        return {
            "type": "VIBRANT_SQUIRREL",
            "title": t("impact.squirrel_title"),
            "subtitle": t("impact.squirrel_sub"),
            "total_count": 4,
            "unique_count": 1,
            "cards": [
                {"card_id": "SW_439t", "name": self._card_name("SW_439t", "Acorn"), "cost": 1, "count": 4, "prob": 100.0, "effect": t("impact.squirrel_eff")}
            ],
            "advice": t("impact.squirrel_advice")
        }

    def _build_holy_eggbearer_pool(self, deck_cards: List[Dict[str, Any]]) -> Dict[str, Any]:
        eligible = []
        for c in deck_cards:
            cid = c.get("card_id", "")
            cnt = c.get("count", 0)
            if cnt <= 0 or not cid:
                continue
            info = self.card_db.get_by_id(cid) if self.card_db else None
            if info and info.get("type") == "MINION" and info.get("attack") == 0:
                for _ in range(cnt):
                    eligible.append({
                        "card_id": cid,
                        "name": info.get("name", c.get("name", cid)),
                        "cost": info.get("cost", c.get("cost", 0)),
                        "attack": 0,
                        "health": info.get("health", 0),
                        "race": info.get("race", "")
                    })
        return self._build_pool_result(
            pool_type="TUTOR_0_ATTACK",
            title=t("impact.holy_title"),
            subtitle=t("impact.holy_sub"),
            items=eligible,
            empty_msg=t("impact.holy_empty")
        )

    def _build_created_prediction(self, creator_name: str) -> Optional[Dict[str, Any]]:
        c_low = creator_name.lower()
        if "sun's reckoning" in c_low or "sun reckoning" in c_low:
            return self._build_suns_reckoning_pool()
        if "xavius" in c_low:
            return self._build_xavius_pool()
        if "c'thun" in c_low:
            return self._build_cthun_shattered_pool()
        if "rafaam" in c_low:
            return self._build_rafaam_pool()
        if "portal to argus" in c_low or "argus" in c_low:
            return self._build_argus_pool()
        if "squirrel" in c_low or "acorn" in c_low:
            return self._build_squirrel_pool()
        if "dark gift" in c_low:
            return self._build_dark_gifts_pool()
        if "marin" in c_low:
            return {
                "type": "MARIN_TREASURES",
                "title": t("impact.marin_title"),
                "subtitle": t("impact.marin_sub", creator=creator_name),
                "total_count": 4,
                "unique_count": 4,
                "cards": [
                    {"card_id": "LOOT_357t1", "name": self._card_name("LOOT_357t1", "Golden Kobold"), "cost": 3, "count": 1, "prob": 25.0, "effect": t("impact.marin_1")},
                    {"card_id": "LOOT_357t2", "name": self._card_name("LOOT_357t2", "Tol'vir Goblet"), "cost": 3, "count": 1, "prob": 25.0, "effect": t("impact.marin_2")},
                    {"card_id": "LOOT_357t3", "name": self._card_name("LOOT_357t3", "Zarog's Crown"), "cost": 3, "count": 1, "prob": 25.0, "effect": t("impact.marin_3")},
                    {"card_id": "LOOT_357t4", "name": self._card_name("LOOT_357t4", "Wondrous Wand"), "cost": 3, "count": 1, "prob": 25.0, "effect": t("impact.marin_4")}
                ],
                "advice": t("impact.marin_advice")
            }
        return {
            "type": "CREATED_CARD",
            "title": t("impact.created_pred_title"),
            "subtitle": t("impact.marin_sub", creator=creator_name),
            "total_count": 1,
            "unique_count": 1,
            "cards": [
                {"name": t("impact.created_from_name", creator=creator_name), "cost": 0, "count": 1, "prob": 100.0, "effect": t("impact.created_unplayed_effect")}
            ],
            "advice": t("impact.created_advice", creator=creator_name)
        }
