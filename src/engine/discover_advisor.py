import re
from typing import List, Dict, Any, Optional, Tuple
from src.utils.i18n import t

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

        # Custom / variable craft picks (e.g., Godfather Kazakus sham trials, Kazakus Potions/Golems)
        # cannot be meaningfully scored statically — hide overlay instead of showing constant percentages.
        source_cid = (context or {}).get("source_cid", "")
        if source_cid in ("CAP_405", "BAR_079", "CFM_621") or any(
            cid.startswith(("CAP_405", "BAR_079t", "CFM_621t")) for cid in card_ids
        ):
            return []

        # Rewind Mekaniği Kontrolü (Keep Timeline: TIME_000ta, Rewind Timeline: TIME_000tb)
        if any(cid in ("TIME_000ta", "TIME_000tb") for cid in card_ids):
            return self._evaluate_rewind_choices(card_ids, deck, current_turn, player_class, context or {})

        # C'Thun, Eye of the Empire (BE_013) Choose One Yetenek Analizi
        if any(cid in ("BE_013t1", "BE_013t2", "BE_013t3", "BE_013t4", "BE_013t6") for cid in card_ids):
            return self._evaluate_cthun_choices(card_ids, current_turn, context or {})

        # Assemble ("Choose One Replacement") 4-Slot Combination Evaluator
        if (context or {}).get("is_assemble") and len(card_ids) >= 2:
            return self._evaluate_assemble_choices(card_ids, deck, current_turn, player_class, context or {})

        # Give-to-Opponent / Discard Choices (e.g. Dark Bribe, Zuramat's Prison):
        # Objective is INVERTED — recommend the safest / least harmful card to give away or discard!
        neg_mode = self._detect_negative_choice_mode(source_cid, (context or {}).get("source_name", ""))
        if neg_mode:
            return self._evaluate_give_or_discard_choices(
                card_ids, deck, current_turn, player_class, available_mana, mode=neg_mode
            )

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

            # 1. Real remaining mana & tempo analysis
            if cost == 0:
                score += 26.0
                tags.append(t("discover.zero_mana"))
            elif real_mana > 0 and cost <= real_mana:
                score += 24.0
                tags.append(t("discover.playable_this_turn"))
            elif real_mana == 0:
                if cost == next_turn_mana:
                    score += 17.0
                    tags.append(t("discover.next_turn_curve"))
                elif cost <= 2:
                    score += 12.0
                    tags.append(t("discover.low_cost"))
                elif cost >= 6:
                    score += 6.0
                    tags.append(t("discover.high_value"))
                else:
                    score += 9.0
                    tags.append(t("discover.later_turns"))
            else:
                diff = cost - real_mana
                if cost == next_turn_mana:
                    score += 16.0
                    tags.append(t("discover.next_turn_curve"))
                elif diff <= 2:
                    score += 10.0
                    tags.append(t("discover.missing_mana", diff=diff))
                else:
                    score += 5.0
                    tags.append(t("discover.high_value"))

            # 2. Tribe Synergy
            if race and race.upper() in deck_tribes:
                cnt = deck_tribes[race.upper()]
                boost = min(28.0, 15.0 + cnt * 3.0)
                score += boost
                r_key = f"tribe.{race.upper()}"
                r_name = t(r_key)
                if r_name == r_key:
                    r_name = race.capitalize()
                tags.append(t("discover.tribe_synergy", tribe=r_name))

            # 3. Spell School Synergy
            if school and school.upper() in deck_spell_schools:
                cnt = deck_spell_schools[school.upper()]
                boost = min(25.0, 14.0 + cnt * 3.0)
                score += boost
                s_key = f"school.{school.upper()}"
                s_name = t(s_key)
                if s_name == s_key:
                    s_name = school.capitalize()
                tags.append(t("discover.spell_school", school=s_name))

            # 4. Imbue & Mechanic Synergies
            lower_text = raw_text.lower()
            if "imbue" in lower_text or (has_imbue_deck and ("power" in lower_text or "buff" in lower_text)):
                score += 26.0
                tags.append(t("discover.imbue_buff"))

            # 5. Rogue / Combo Synergy
            if player_class.upper() == "ROGUE":
                if cost <= 1 or "combo" in lower_text:
                    score += 20.0
                    tags.append(t("discover.combo_enabler"))

            # 6. Card Advantage (Draw / Discover / Copy / Deck Tutor)
            if "draw" in lower_text or "discover" in lower_text:
                score += 18.0
                tags.append(t("discover.card_advantage"))
            elif ("add a copy" in lower_text or "get a copy" in lower_text or ("add " in lower_text and "to your hand" in lower_text)):
                if "7, 8, 9" in lower_text and deck:
                    # e.g. Arcane Brilliance: count distinct 7/8/9/10-Cost spells in deck
                    hit_costs = set()
                    for d_cid, d_cnt in deck.items():
                        if d_cnt <= 0:
                            continue
                        d_info = self.card_db.get_by_id(d_cid)
                        if d_info and str(d_info.get("type", "")).upper() == "SPELL":
                            d_cost = int(d_info.get("cost", 0) or 0)
                            if d_cost in (7, 8, 9, 10):
                                hit_costs.add(d_cost)
                    if hit_costs:
                        score += min(30.0, 9.0 * len(hit_costs))
                        tags.append(t("discover.card_advantage"))
                    else:
                        score -= 10.0
                else:
                    score += 14.0
                    tags.append(t("discover.card_advantage"))

            # 7. Removal / Control / Transform / Secret
            if "damage to all" in lower_text or "destroy all" in lower_text or "silence" in lower_text or "destroy a" in lower_text:
                score += 22.0
                tags.append(t("discover.aoe_removal"))
            elif "transform" in lower_text:
                score += 16.0
                tags.append(t("discover.aoe_removal"))
            elif "deal " in lower_text and "damage" in lower_text:
                score += 10.0
            elif "secret:" in lower_text or "SECRET" in [str(m).upper() for m in ((cinfo.get("mechanics") if cinfo else None) or [])]:
                score += 7.0
                tags.append("Secret")

            # 8. Assemble Synergy
            source_cid = (context or {}).get("source_cid", "")
            attachments = (context or {}).get("attachments", {})
            is_assemble_context = (
                source_cid.startswith(("BE_004", "BE_044", "BE_045", "BE_087", "BE_114", "BE_229",
                                       "BE_257", "BE_262", "BE_553", "BE_571", "BE_702", "BE_740",
                                       "BE_851", "EDR_102", "EDR_100")) or bool(attachments) or
                "assemble" in (context or {}).get("source_name", "").lower() or
                "dark gift" in (context or {}).get("source_name", "").lower()
            )
            if is_assemble_context:
                if "divine shield" in lower_text or "windfury" in lower_text:
                    score += 28.0
                    tags.append(t("discover.superior_stats"))
                elif "rush" in lower_text or "charge" in lower_text:
                    score += 24.0
                    tags.append(t("discover.instant_board"))
                elif "lifesteal" in lower_text:
                    score += 20.0
                    tags.append(t("discover.survival"))
                elif "deathrattle" in lower_text:
                    score += 22.0
                    tags.append(t("discover.deathrattle_synergy"))
                elif "taunt" in lower_text:
                    score += 18.0
                    tags.append(t("discover.defensive_wall"))
                else:
                    score += 15.0
                    tags.append(t("discover.assemble_piece"))

            # 8.1 Dark Gift / Attachment detection
            att = attachments.get(cid) or attachments.get(orig_idx) or {}
            att_name = att.get("name", "")
            att_text = (att.get("text", "") or "").lower()
            if att_name or att_text:
                lower_att = f"{att_name} {att_text}".lower()
                if "charge" in lower_att or "hücum" in lower_att:
                    score += 32.0
                    tags.insert(0, t("discover.charge"))
                elif "windfury" in lower_att or "rüzgaröfkesi" in lower_att:
                    score += 28.0
                    tags.insert(0, t("discover.windfury"))
                elif "divine shield" in lower_att or "ilahi kalkan" in lower_att:
                    score += 26.0
                    tags.insert(0, t("discover.divine_shield"))
                elif "taunt" in lower_att or "health" in lower_att or "+can" in lower_att:
                    score += 25.0
                    tags.insert(0, f"🛡️ {att_name}" if att_name else t("discover.taunt_health"))
                elif "lifesteal" in lower_att or "attack" in lower_att or "+saldırı" in lower_att:
                    score += 24.0
                    tags.insert(0, f"❤️ {att_name}" if att_name else t("discover.lifesteal_atk"))
                elif "reborn" in lower_att or "yeniden doğuş" in lower_att:
                    score += 22.0
                    tags.insert(0, t("discover.reborn"))
                elif "poisonous" in lower_att or "zehirli" in lower_att:
                    score += 24.0
                    tags.insert(0, t("discover.poisonous"))
                else:
                    score += 18.0
                    tags.insert(0, f"🎁 {att_name}" if att_name else t("discover.buff"))

            # 9. Rarity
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

        evaluated.sort(key=lambda x: x["raw_score"], reverse=True)

        # If every option is an unresolvable unknown dummy card with zero differentiation, stay hidden.
        # For real cards with very close scores, still show the overlay with honest close ratings!
        is_close_tie = False
        if len(evaluated) >= 2:
            raw_scores = [x["raw_score"] for x in evaluated]
            if (max(raw_scores) - min(raw_scores)) < 1.0:
                if all(x["name"] == x["card_id"] for x in evaluated):
                    return []
                is_close_tie = True

        results = []
        base_percentages = [86, 68, 48, 36]
        
        for idx, item in enumerate(evaluated):
            target_pct = base_percentages[min(idx, len(base_percentages) - 1)]
            if is_close_tie:
                pct = max(58, min(74, 70 - idx * 2))
                label = t("discover.alternative")
                color = "#38bdf8"
                border_color = "#7dd3fc"
            elif idx == 0:
                pct = min(94, target_pct + int((item["raw_score"] - 70) * 0.2))
                pct = max(76, pct)
                label = t("discover.best_pick")
                color = "#10b981"
                border_color = "#34d399"
            elif idx == 1:
                pct = min(74, target_pct + int((item["raw_score"] - 60) * 0.15))
                pct = max(55, pct)
                label = t("discover.alternative")
                color = "#38bdf8"
                border_color = "#7dd3fc"
            else:
                pct = min(52, target_pct + int((item["raw_score"] - 50) * 0.1))
                pct = max(32, pct)
                label = t("discover.low_priority")
                color = "#94a3b8"
                border_color = "#64748b"

            item_tags = item["tags"]
            if not item_tags:
                item_tags = [t("discover.general_value")]

            impact_val = round((pct - 50.0) * 0.1, 2)
            impact_str = f"+{impact_val:.2f}" if impact_val >= 0 else f"{impact_val:.2f}"

            results.append({
                "orig_idx": item["orig_idx"],
                "card_id": item["card_id"],
                "name": item["name"],
                "cost": item["cost"],
                "rarity": item["rarity"],
                "percentage": pct,
                "percentage_str": f"{pct}%",
                "impact_str": impact_str,
                "label": label,
                "color": color,
                "border_color": border_color,
                "tags": item_tags[:2]
            })

        # Orijinal Discover seçenek sırasına (slot 0, 1, 2) göre geri diz (Kopya kartlar dahil birebir korunur)
        results.sort(key=lambda r: r["orig_idx"])
        return results

    @staticmethod
    def _split_assemble_halves(raw_text: str) -> Tuple[str, str]:
        """Splits a card's text into (trigger/top half, effect/bottom half) for Assemble crafting."""
        clean = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", (raw_text or "").replace("[x]", ""))).strip()
        if not clean:
            return ("", "")
        # Common trigger-colon format ("Battlecry: ...", "Deathrattle: ...", "Spellburst: ...")
        m_col = re.match(r"^((?:Battlecry|Deathrattle|Combo|Inspire|Spellburst|Frenzy|Honorable Kill|Finale|Quickdraw|Overkill|Outcast)\s*:)\s*(.+)$", clean, re.IGNORECASE)
        if m_col:
            return (m_col.group(1).strip(), m_col.group(2).strip())
        # Common comma-separated trigger clause ("Whenever you cast a spell, ...", "At the end of your turn, ...")
        m_com = re.match(r"^((?:Whenever|After|At the end of|At the start of|When|Each time|If)[^,]{3,55},)\s*(.+)$", clean, re.IGNORECASE)
        if m_com:
            return (m_com.group(1).strip(), m_com.group(2).strip())
        # Fallback split at first colon or comma
        if ":" in clean:
            a, b = clean.split(":", 1)
            return (a.strip() + ":", b.strip())
        if "," in clean:
            a, b = clean.split(",", 1)
            return (a.strip() + ",", b.strip())
        return ("", clean)

    def _evaluate_assemble_choices(
        self,
        card_ids: List[str],
        deck: Dict[str, int],
        current_turn: int,
        player_class: str,
        context: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        """
        Evaluates all 4 Assemble replacement boxes (Left-Top, Left-Bottom, Right-Top, Right-Bottom)
        by scoring the ACTUAL resulting combined card (Trigger × Effect + Deck Synergy).
        """
        base_cid = context.get("assemble_base_cid", "")
        base_info = self._resolve_card(base_cid) if base_cid else None
        base_trigger, base_effect = self._split_assemble_halves((base_info or {}).get("text", ""))
        slots = context.get("assemble_slots") or []

        # Profile player's deck (spell-heavy vs minion-heavy vs deathrattle)
        spell_cnt = 0
        minion_cnt = 0
        dr_cnt = 0
        for dcid, cnt in (deck or {}).items():
            di = self._resolve_card(dcid)
            if not di:
                continue
            dt = (di.get("type") or "").upper()
            n = int(cnt or 1)
            if dt == "SPELL":
                spell_cnt += n
            elif dt == "MINION":
                minion_cnt += n
            if "deathrattle" in (di.get("text") or "").lower():
                dr_cnt += n
        spell_heavy = spell_cnt >= 12 or player_class.upper() in ("MAGE", "ROGUE")

        def _score_trigger(trig: str) -> Tuple[float, str, bool]:
            tl = (trig or "").lower()
            if "whenever you cast a spell" in tl or "after you cast a spell" in tl:
                return (28.0 if spell_heavy else 12.0, "Repeatable Spell", True)
            if "at the end of your turn" in tl:
                return (24.0, "End-of-Turn Repeat", True)
            if "battlecry" in tl:
                return (22.0, "Instant Battlecry", False)
            if "at the start of your turn" in tl:
                return (14.0, "Start-of-Turn", True)
            if "whenever" in tl or "after you" in tl or "each time" in tl:
                return (19.0, "Repeatable Trigger", True)
            if "deathrattle" in tl:
                return (12.0 if dr_cnt >= 5 else 6.0, "Slow 1x Deathrattle", False)
            return (12.0, "Trigger", False)

        def _score_effect(eff: str) -> Tuple[float, str, bool]:
            el = (eff or "").lower()
            is_static_debuff = ("set the attack" in el and "to 1" in el) or ("freeze" in el and "deal" not in el)
            if "summon two" in el or "summon three" in el or re.search(r"summon\s+(?:a|an|\d+)\s+\d+", el):
                return (29.0, "Huge Board Summon", is_static_debuff)
            if "summon" in el:
                return (22.0, "Board Summon", is_static_debuff)
            if "fireball" in el or "pyroblast" in el or re.search(r"deal\s+\$?\d+\s+damage", el):
                return (23.0, "Burn / Damage", is_static_debuff)
            if "destroy" in el or "clear" in el:
                return (21.0, "Removal", is_static_debuff)
            if is_static_debuff:
                return (17.0, "Enemy Debuff", True)
            if "draw" in el or "discover" in el or "add " in el or "get " in el:
                return (18.0, "Card Value", is_static_debuff)
            if "restore" in el or "armor" in el or "gain +" in el:
                return (14.0, "Stats / Sustain", is_static_debuff)
            return (14.0, "Effect", is_static_debuff)

        evaluated = []
        for orig_idx, cid in enumerate(card_ids):
            slot_meta = slots[orig_idx] if orig_idx < len(slots) else {}
            slot_pos = slot_meta.get("slot", "TOP" if (orig_idx % 2 == 0) else "BOTTOM")
            slot_side = slot_meta.get("side", "LEFT" if orig_idx < 2 else "RIGHT")

            opt_info = self._resolve_card(cid)
            opt_name = opt_info.get("name", cid) if opt_info else cid
            opt_trig, opt_eff = self._split_assemble_halves((opt_info or {}).get("text", ""))

            if slot_pos == "TOP":
                res_trig = opt_trig or base_trigger
                res_eff = base_effect or opt_eff
            else:
                res_trig = base_trigger or opt_trig
                res_eff = opt_eff or base_effect

            t_score, t_tag, t_repeat = _score_trigger(res_trig)
            e_score, e_tag, e_static = _score_effect(res_eff)
            combo = t_score + e_score

            tags: List[str] = []
            # Trigger × Effect synergy multiplier
            if t_repeat and not e_static and e_score >= 21.0:
                combo += 18.0
                tags.append(f"🔥 {t_tag}")
                tags.append(e_tag)
            elif t_repeat and e_static:
                combo -= 10.0
                tags.append("Redundant Repeat")
                tags.append(e_tag)
            elif not t_repeat and "deathrattle" in res_trig.lower() and e_score <= 23.0:
                combo -= 10.0
                tags.append("Slow 1x Trigger")
                tags.append(e_tag)
            else:
                tags.append(t_tag)
                tags.append(e_tag)

            evaluated.append({
                "orig_idx": orig_idx,
                "card_id": cid,
                "name": opt_name,
                "cost": int((base_info or opt_info or {}).get("cost", 0) or 0),
                "rarity": (opt_info or {}).get("rarity", "COMMON"),
                "raw_score": combo,
                "tags": tags,
                "assemble_side": slot_side,
                "assemble_pos": slot_pos,
            })

        evaluated.sort(key=lambda x: x["raw_score"], reverse=True)
        base_pcts = [92, 74, 56, 38]
        results = []
        for rank, item in enumerate(evaluated):
            pos_arrow = "▲ TOP" if item["assemble_pos"] == "TOP" else "▼ BOT"
            pct = base_pcts[min(rank, len(base_pcts) - 1)]
            if rank == 0:
                pct = max(84, min(96, pct + int((item["raw_score"] - 65) * 0.15)))
                lbl = f"★ {pos_arrow} BEST"
                col, bcol = "#10b981", "#34d399"
            elif rank == 1:
                pct = max(62, min(80, pct + int((item["raw_score"] - 50) * 0.12)))
                lbl = f"{pos_arrow} STRONG"
                col, bcol = "#38bdf8", "#7dd3fc"
            elif rank == 2:
                pct = max(44, min(60, pct + int((item["raw_score"] - 40) * 0.10)))
                lbl = f"{pos_arrow} OK"
                col, bcol = "#fbbf24", "#fcd34d"
            else:
                pct = max(24, min(42, pct + int((item["raw_score"] - 30) * 0.10)))
                lbl = f"{pos_arrow} WEAK"
                col, bcol = "#94a3b8", "#64748b"

            impact_val = round((pct - 50.0) * 0.1, 2)
            results.append({
                "orig_idx": item["orig_idx"],
                "card_id": item["card_id"],
                "name": item["name"],
                "cost": item["cost"],
                "rarity": item["rarity"],
                "percentage": pct,
                "percentage_str": f"{pct}%",
                "impact_str": f"+{impact_val:.2f}" if impact_val >= 0 else f"{impact_val:.2f}",
                "label": lbl,
                "color": col,
                "border_color": bcol,
                "tags": item["tags"][:2],
                "layout_mode": "assemble",
                "assemble_side": item["assemble_side"],
                "assemble_pos": item["assemble_pos"],
            })

        results.sort(key=lambda r: r["orig_idx"])
        return results

    def _detect_negative_choice_mode(self, source_cid: str = "", source_name: str = "") -> str:
        """
        Detects choices where the picked card is GIVEN to the opponent ('give')
        or DISCARDED ('discard') instead of kept by the player.
        """
        if source_cid in ("JAIL_206",):
            return "give"
        if source_cid in ("JAIL_887",):
            return "discard"
        src = self._resolve_card(source_cid) if source_cid else None
        if not src and source_name and self.card_db:
            src = self.card_db.get_by_name(source_name)
        if not src:
            return ""
        txt = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", (src.get("text") or ""))).lower()
        if any(p in txt for p in (
            "pick one to give to your opponent",
            "choose a card to give to your opponent",
            "give one to your opponent",
        )):
            return "give"
        if any(p in txt for p in (
            "choose a card to discard",
            "pick one to discard",
            "pick a card to discard",
        )):
            return "discard"
        return ""

    def _evaluate_give_or_discard_choices(
        self,
        card_ids: List[str],
        deck: Dict[str, int],
        current_turn: int,
        player_class: str,
        available_mana: Optional[int],
        mode: str = "give",
    ) -> List[Dict[str, Any]]:
        """
        Inverted Discover evaluator for Give-to-Opponent (Dark Bribe) and Discard (Zuramat's Prison).
        Higher score = SAFEST / LEAST HARMFUL card to give away or discard.
        """
        turn_cap = max(1, min(10, current_turn))
        opp_next_mana = min(10, turn_cap + 1)
        evaluated = []

        for orig_idx, cid in enumerate(card_ids):
            cinfo = self._resolve_card(cid)
            name = cinfo.get("name", cid) if cinfo else cid
            cost = int(cinfo.get("cost", 0) or 0) if cinfo else 0
            rarity = (cinfo.get("rarity", "COMMON") or "COMMON").upper() if cinfo else "COMMON"
            text = (cinfo.get("text", "") or "") if cinfo else ""
            raw_text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", text)).strip()
            lower = raw_text.lower()

            # Start neutral; positive = good to give/discard, negative = keep!
            give_score = 50.0
            tags: List[str] = []

            # 1. Cost / Tempo impact for opponent (expensive clunky cards are much safer to give)
            if cost == 0:
                give_score -= 22.0
                tags.append("0-Mana • Keep!")
            elif cost <= 2:
                give_score -= 14.0
                tags.append("Cheap Tempo")
            elif cost >= opp_next_mana + 2:
                give_score += 20.0
                tags.append("Too Slow for Opp" if mode == "give" else "High Cost")
            elif cost >= opp_next_mana:
                give_score += 12.0
                tags.append("Clunky Cost")
            else:
                give_score += 4.0

            # 2. Narrow / situational tech cards are ideal to give away or discard
            if any(k in lower for k in (
                "7 or more attack", "destroy your opponent's weapon", "silence",
                "secret", "if your deck", "if you're holding", "your starship",
                "your c'thun", "your hero power",
            )):
                give_score += 18.0
                tags.append("Situational Tech")

            # 3. Own combo / quest / portal / draw / win-condition cards are critical to KEEP
            if any(k in lower for k in ("shuffle the next portal", "broxigar", "quest", "imbue")):
                give_score -= 20.0
                tags.append("Core Deck Piece")
            if any(k in lower for k in ("draw", "discover")):
                give_score -= 10.0
            if any(k in lower for k in ("rush", "charge", "lifesteal", "deal ", "summon ")):
                if "for your opponent" not in lower:
                    give_score -= 9.0
                    if mode == "give":
                        tags.append("Immediate Threat")
            if rarity == "LEGENDARY":
                give_score -= 8.0

            evaluated.append({
                "orig_idx": orig_idx,
                "card_id": cid,
                "name": name,
                "cost": cost,
                "rarity": rarity,
                "raw_score": give_score,
                "tags": tags,
            })

        evaluated.sort(key=lambda x: x["raw_score"], reverse=True)
        base_percentages = [88, 66, 40, 30]
        best_lbl = "★ BEST TO GIVE" if mode == "give" else "★ BEST TO DISCARD"
        alt_lbl = "SAFE ALTERNATIVE"
        worst_lbl = "⛔ KEEP THIS"

        results = []
        for idx, item in enumerate(evaluated):
            target_pct = base_percentages[min(idx, len(base_percentages) - 1)]
            if idx == 0:
                pct = max(78, min(95, target_pct + int((item["raw_score"] - 65) * 0.2)))
                label = best_lbl
                color = "#10b981"
                border_color = "#34d399"
            elif idx == 1:
                pct = max(52, min(74, target_pct + int((item["raw_score"] - 50) * 0.15)))
                label = alt_lbl
                color = "#38bdf8"
                border_color = "#7dd3fc"
            else:
                pct = max(22, min(46, target_pct + int((item["raw_score"] - 40) * 0.15)))
                label = worst_lbl
                color = "#ef4444"
                border_color = "#f87171"

            item_tags = item["tags"] or (["Safest to Give"] if idx == 0 else ["Keep Value"])
            impact_val = round((pct - 50.0) * 0.1, 2)
            impact_str = f"+{impact_val:.2f}" if impact_val >= 0 else f"{impact_val:.2f}"

            results.append({
                "orig_idx": item["orig_idx"],
                "card_id": item["card_id"],
                "name": item["name"],
                "cost": item["cost"],
                "rarity": item["rarity"],
                "percentage": pct,
                "percentage_str": f"{pct}%",
                "impact_str": impact_str,
                "label": label,
                "color": color,
                "border_color": border_color,
                "tags": item_tags[:2],
            })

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
            notes.append(t("discover.kw_windfury"))
        if "lifesteal" in text:
            val += 4.5
            notes.append(t("discover.kw_lifesteal"))
        if "immune" in text:
            val += 4.0
            notes.append(t("discover.kw_immune"))
        if "draw" in text:
            val += 3.5
            notes.append(t("discover.kw_draw"))
        elif "deathrattle" in text:
            val += 2.5
            notes.append(t("discover.kw_deathrattle"))
        if "poisonous" in text:
            val += 5.0
            notes.append(t("discover.kw_poisonous"))
            
        return val, notes

    def _eval_stadium_announcer(self, friendly_weapon: Optional[Dict[str, Any]], opponent_weapon: Optional[Dict[str, Any]]) -> Tuple[int, int, str, str, List[str], List[str]]:
        f_val, f_notes = self._score_weapon(friendly_weapon, is_friendly=True)
        o_val, o_notes = self._score_weapon(opponent_weapon, is_friendly=False)
        
        w_word = t("discover.weapon_word")
        f_name = friendly_weapon.get("name", w_word) if friendly_weapon else w_word
        f_atk = friendly_weapon.get("atk", 0) if friendly_weapon else 0
        f_dur = friendly_weapon.get("durability", 0) if friendly_weapon else 0
        
        o_name = opponent_weapon.get("name", w_word) if opponent_weapon else w_word
        o_atk = opponent_weapon.get("atk", 0) if opponent_weapon else 0
        o_dur = opponent_weapon.get("durability", 0) if opponent_weapon else 0

        best_lbl = t("discover.best_pick")
        alt_lbl = t("discover.alternative")
        low_lbl = t("discover.low_priority")

        if f_val <= -40.0:
            return (12, 95, low_lbl, best_lbl, [t("discover.cursed_deadly"), t("discover.cursed_double_dmg")], [t("discover.rewind_mandatory"), t("discover.cursed_reset")])
        if o_val <= -40.0:
            return (96, 10, best_lbl, low_lbl, [t("discover.opp_cursed"), t("discover.opp_double_dmg")], [t("discover.never_rewind"), t("discover.opp_vulnerable")])

        delta = f_val - o_val
        o_text = (opponent_weapon.get("text", "") if opponent_weapon else "").lower()

        if delta >= 3.5:
            k_pct = min(94, 82 + int(delta * 1.4))
            r_pct = max(20, 100 - k_pct)
            return (k_pct, r_pct, best_lbl, low_lbl, [f"{f_name} ({f_atk}/{f_dur})", t("discover.superior_weapon")], [t("discover.unnecessary_risk"), t("discover.opp_weapon", name=o_name, atk=o_atk, dur=o_dur)])
        elif delta <= -3.0 or o_atk >= 5 or (o_atk >= 3 and "windfury" in o_text):
            r_pct = min(94, 80 + int(abs(delta) * 1.4))
            k_pct = max(18, 100 - r_pct)
            return (k_pct, r_pct, low_lbl, best_lbl, [t("discover.opp_weapon_better"), t("discover.risky_state", atk=f_atk, dur=f_dur)], [t("discover.opp_has_weapon", name=o_name, atk=o_atk, dur=o_dur), t("discover.reset_danger")])
        else:
            if delta >= 0:
                return (68, 52, best_lbl, alt_lbl, [f"{f_name} (+1/+1)", t("discover.acceptable")], [t("discover.alt_chance"), t("discover.opp_short", name=o_name, atk=o_atk, dur=o_dur)])
            else:
                return (54, 66, alt_lbl, best_lbl, [f"{f_name} ({f_atk}/{f_dur})", t("discover.medium_value")], [t("discover.try_better"), t("discover.opp_weapon", name=o_name, atk=o_atk, dur=o_dur)])

    def _eval_portal_minion(self, recent_hand: List[Dict[str, Any]]) -> Tuple[int, int, str, str, List[str], List[str]]:
        best_lbl, alt_lbl, low_lbl = t("discover.best_pick"), t("discover.alternative"), t("discover.low_priority")
        if not recent_hand:
            return 60, 55, best_lbl, alt_lbl, [t("discover.three_mana_discount"), t("discover.current_minion")], [t("discover.rewind"), t("discover.alt_chance")]
        last_card = recent_hand[-1]
        cid = last_card.get("card_id", "")
        cinfo = self._resolve_card(cid) if cid else None
        name = (cinfo.get("name") if cinfo else "") or last_card.get("name", t("discover.minion_word"))
        cost = int(cinfo.get("cost", 4) if cinfo else 4)
        rarity = cinfo.get("rarity", "COMMON") if cinfo else "COMMON"
        disc_cost = max(0, cost - 3)

        if cost >= 6 or rarity == "LEGENDARY":
            return (90, 30, best_lbl, low_lbl, [f"{name} ({disc_cost} Mana)", t("discover.big_threat")], [t("discover.unnecessary_risk"), t("discover.three_mana_discount")])
        elif cost <= 2:
            return (28, 88, low_lbl, best_lbl, [t("discover.weak_minion"), f"{name} ({disc_cost} Mana)"], [t("discover.rewind_full"), t("discover.find_stronger")])
        else:
            return (68, 52, best_lbl, alt_lbl, [f"{name} ({disc_cost} Mana)", t("discover.good_tempo")], [t("discover.alt_chance"), t("discover.rewind")])

    def _eval_summons(self, recent_summons: List[Dict[str, Any]], source_cid: str) -> Tuple[int, int, str, str, List[str], List[str]]:
        best_lbl, alt_lbl, low_lbl = t("discover.best_pick"), t("discover.alternative"), t("discover.low_priority")
        if not recent_summons:
            return 60, 55, best_lbl, alt_lbl, [t("discover.current_board"), t("discover.keep")], [t("discover.rewind"), t("discover.alternative").title()]
        total_atk = sum(int(s.get("atk", 0) or 0) for s in recent_summons)
        total_hp = sum(int(s.get("health", 0) or 0) for s in recent_summons)
        total_stats = total_atk + total_hp
        threshold = 15 if "014" in source_cid else 13
        
        if total_stats >= threshold:
            return (91, 28, best_lbl, low_lbl, [t("discover.total_stats", total=total_stats), t("discover.strong_board")], [t("discover.unnecessary_risk"), t("discover.board_great")])
        elif total_stats <= (threshold - 5):
            return (26, 89, low_lbl, best_lbl, [t("discover.weak_board"), t("discover.low_stats", total=total_stats)], [t("discover.rewind_full"), t("discover.find_higher_stats")])
        else:
            return (65, 55, best_lbl, alt_lbl, [t("discover.total_stats", total=total_stats), t("discover.medium_board")], [t("discover.alt_chance"), t("discover.rewind")])

    def _eval_sands_of_time(self, recent_hand: List[Dict[str, Any]], player_class: str) -> Tuple[int, int, str, str, List[str], List[str]]:
        best_lbl, alt_lbl, low_lbl = t("discover.best_pick"), t("discover.alternative"), t("discover.low_priority")
        if not recent_hand:
            return 62, 58, best_lbl, alt_lbl, [t("discover.out_class_spell"), t("discover.keep")], [t("discover.pick_own_class"), t("discover.alternative").title()]
        last = recent_hand[-1]
        cid = last.get("card_id", "")
        cinfo = self._resolve_card(cid) if cid else None
        name = (cinfo.get("name") if cinfo else "") or t("discover.spell_word")
        ccls = (cinfo.get("cardClass") if cinfo else "") or ""
        is_same_class = ccls.upper() == player_class.upper()
        if is_same_class or (cinfo and cinfo.get("rarity") in ("EPIC", "LEGENDARY")):
            return (88, 35, best_lbl, low_lbl, [f"{name}", t("discover.strong_spell")], [t("discover.unnecessary_risk"), t("discover.card_great")])
        else:
            return (52, 68, alt_lbl, best_lbl, [f"{name}", t("discover.out_class")], [t("discover.pick_own_hint"), t("discover.higher_synergy")])

    def _evaluate_rewind_choices(self, card_ids: List[str], deck: Dict[str, int], current_turn: int, player_class: str, context: Dict[str, Any]) -> List[Dict[str, Any]]:
        source_cid = context.get("source_cid", "")
        source_name = context.get("source_name", "")
        friendly_weapon = context.get("friendly_weapon")
        opponent_weapon = context.get("opponent_weapon")
        recent_hand = context.get("recent_hand_cards", [])
        recent_summons = context.get("recent_summons", [])

        keep_pct = 60
        rewind_pct = 55
        keep_label = t("discover.best_pick")
        rewind_label = t("discover.alternative")
        keep_tags = [t("discover.current_outcome"), t("discover.keep")]
        rewind_tags = [t("discover.rewind_full"), t("discover.alt_chance")]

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

            if lbl == t("discover.best_pick"):
                col = "#10b981"
                b_col = "#34d399"
            elif lbl == t("discover.alternative"):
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
                "percentage_str": f"{pct}%",
                "impact_str": impact_str,
                "label": lbl,
                "color": col,
                "border_color": b_col,
                "tags": tags[:2]
            })

        return results

    def _evaluate_cthun_choices(self, card_ids: List[str], current_turn: int, context: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Scores C'Thun (BE_013) Choose One abilities dynamically by live board state and 4/4 progress."""
        canonical_map = {
            "BE_013t1": "Wrath of C'Thun",
            "BE_013t2": "Domain of C'Thun",
            "BE_013t3": "Glare of C'Thun",
            "BE_013t6": "Glare of C'Thun",
            "BE_013t4": "Servants of C'Thun",
        }
        done_abilities = {str(a).strip().lower() for a in (context.get("cthun_abilities") or []) if a}
        done_count = min(4, len(done_abilities))

        f_minions = list(context.get("friendly_minions") or [])
        o_minions = list(context.get("opponent_minions") or [])
        n_f = len(f_minions)
        n_o = len(o_minions)
        board_space = max(0, 7 - n_f)

        f_hp = int(context.get("friendly_hero_hp", 30) or 30)
        f_max_hp = int(context.get("friendly_hero_max_hp", 30) or 30)
        missing_hp = max(0, f_max_hp - f_hp)
        o_hp = int(context.get("opponent_hero_hp", 30) or 30)
        o_armor = int(context.get("opponent_hero_armor", 0) or 0)
        o_eff_hp = o_hp + o_armor

        o_total_atk = sum(int(m.get("atk", 0) or 0) for m in o_minions)
        o_total_hp = sum(int(m.get("health", 0) or 0) for m in o_minions)
        f_total_atk = sum(int(m.get("atk", 0) or 0) for m in f_minions)

        scored = []
        for orig_idx, cid in enumerate(card_ids):
            cinfo = self._resolve_card(cid)
            name = (cinfo.get("name") if cinfo else None) or canonical_map.get(cid, cid)
            cost = int((cinfo.get("cost", 0) if cinfo else 0) or 0)
            canon = canonical_map.get(cid, name)
            already_done = canon.lower() in done_abilities

            score = 50.0
            tags: List[str] = []

            # 1. C'Thun 4/4 Completion Priority
            if done_count >= 4:
                tags.append(t("discover.cthun_complete"))
            elif not already_done:
                if done_count == 3:
                    score += 36.0
                    tags.append(t("discover.cthun_finisher"))
                elif done_count == 2:
                    score += 20.0
                    tags.append(t("discover.cthun_missing", done=done_count))
                elif done_count == 1:
                    score += 14.0
                    tags.append(t("discover.cthun_missing", done=done_count))
                else:
                    score += 8.0
            else:
                penalty = -24.0 if done_count == 3 else (-18.0 if done_count == 2 else -14.0)
                score += penalty
                tags.append(t("discover.cthun_repeat", done=done_count))

            # 2. Live Board & Survival Evaluation per Ability
            if cid == "BE_013t1":  # Wrath of C'Thun: 6 dmg randomly split among enemies
                if n_o == 0 and o_eff_hp <= 6:
                    score += 44.0
                    tags.insert(0, t("discover.cthun_lethal"))
                elif n_o == 0:
                    face_bonus = 12.0 + (8.0 if o_eff_hp <= 12 else 0.0)
                    score += face_bonus
                    tags.append(t("discover.instant_board"))
                else:
                    low_hp_cnt = sum(1 for m in o_minions if 1 <= int(m.get("health", 0) or 0) <= 3)
                    if low_hp_cnt >= 2:
                        score += 22.0
                        tags.append(t("discover.aoe_removal"))
                    elif o_total_hp <= 6:
                        score += 16.0
                        tags.append(t("discover.aoe_removal"))
                    elif n_o == 1 and int(o_minions[0].get("health", 0) or 0) <= 5:
                        score += 12.0
                        tags.append(t("discover.aoe_removal"))
                    else:
                        score += 8.0 + min(8.0, n_o * 2.5)
                        tags.append(t("discover.aoe_removal"))

            elif cid == "BE_013t2":  # Domain of C'Thun: Give two other random friendly minions +2/+2
                if n_f == 0:
                    score -= 26.0
                    tags.insert(0, t("discover.cthun_no_targets"))
                elif n_f == 1:
                    score += 2.0
                    tags.append(t("discover.buff"))
                else:
                    buff_bonus = 24.0 + (4.0 if n_f >= 3 else 0.0)
                    if f_total_atk + 4 >= o_eff_hp and o_eff_hp <= 16:
                        buff_bonus += 10.0
                        tags.insert(0, t("discover.cthun_lethal"))
                    else:
                        tags.append(t("discover.superior_stats"))
                    score += buff_bonus

            elif cid in ("BE_013t3", "BE_013t6"):  # Glare of C'Thun: Lifesteal. Deal 5 damage to an enemy minion
                if n_o == 0:
                    score -= 28.0
                    tags.insert(0, t("discover.cthun_no_targets"))
                else:
                    clean_kill = any(2 <= int(m.get("health", 0) or 0) <= 5 for m in o_minions)
                    big_threat = max((int(m.get("atk", 0) or 0) for m in o_minions), default=0) >= 4
                    rem_bonus = 10.0 + (14.0 if clean_kill else 6.0) + (4.0 if big_threat else 0.0)
                    heal_gain = min(5, missing_hp)
                    heal_bonus = (heal_gain * 2.5) + (12.0 if f_hp <= 12 else (6.0 if f_hp <= 20 else 0.0))
                    score += rem_bonus + heal_bonus
                    if heal_gain > 0 and (f_hp <= 22 or heal_gain >= 3):
                        tags.insert(0, t("discover.cthun_heal", hp=heal_gain))
                    else:
                        tags.append(t("discover.aoe_removal"))

            elif cid == "BE_013t4":  # Servants of C'Thun: Summon two 2/2 Fanatics with Taunt
                if board_space == 0:
                    score -= 30.0
                    tags.insert(0, t("discover.cthun_no_targets"))
                elif board_space == 1:
                    score -= 4.0
                    tags.append(t("discover.defensive_wall"))
                else:
                    wall_bonus = 18.0
                    if n_f == 0:
                        wall_bonus += 10.0
                    if o_total_atk >= 4 or f_hp <= 18:
                        wall_bonus += 10.0
                        tags.insert(0, t("discover.defensive_wall"))
                    else:
                        tags.append(t("discover.cthun_board_wall"))
                    score += wall_bonus

            pct = int(max(12, min(97, round(score))))
            scored.append({
                "orig_idx": orig_idx,
                "card_id": cid,
                "name": name,
                "cost": cost,
                "rarity": cinfo.get("rarity", "LEGENDARY") if cinfo else "LEGENDARY",
                "percentage": pct,
                "tags": tags,
                "already_done": already_done,
            })

        scored_sorted = sorted(scored, key=lambda x: x["percentage"], reverse=True)
        best_pct = scored_sorted[0]["percentage"] if scored_sorted else 50

        results = []
        for idx_rank, item in enumerate(scored_sorted):
            pct = item["percentage"]
            if idx_rank == 0 and pct >= 55:
                label = t("discover.best_pick")
                col = "#10b981"
                b_col = "#34d399"
            elif pct >= max(50, best_pct - 14) and idx_rank <= 2:
                label = t("discover.alternative")
                col = "#38bdf8"
                b_col = "#7dd3fc"
            else:
                label = t("discover.low_priority")
                col = "#94a3b8"
                b_col = "#64748b"

            impact_val = round((pct - 50.0) * 0.1, 2)
            impact_str = f"+{impact_val:.2f}" if impact_val >= 0 else f"{impact_val:.2f}"

            results.append({
                "orig_idx": item["orig_idx"],
                "card_id": item["card_id"],
                "name": item["name"],
                "cost": item["cost"],
                "rarity": item["rarity"],
                "percentage": pct,
                "percentage_str": f"{pct}%",
                "impact_str": impact_str,
                "label": label,
                "color": col,
                "border_color": b_col,
                "tags": item["tags"][:2],
            })

        results.sort(key=lambda r: r["orig_idx"])
        return results
