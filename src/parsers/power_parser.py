import re
import time
from typing import Optional, Dict, Any, Set, List
from src.utils.errlog import log_exception

START_OF_GAME_CARD_IDS = {
    "REV_018", "REV_784", "REV_785", "CORE_REV_018",  # Prince Renathal
    "GIL_826", "CORE_GIL_826",  # Baku the Mooneater
    "GIL_692", "CORE_GIL_692",  # Genn Greymane
    "KAR_096",  # Prince Malchezaar
    "SW_448",   # Darkbishop Benedictus
    "DMF_254",  # C'Thun, the Shattered
    "JAIL_384", # Chainbreaker Hogger
    "JAIL_397", # Commander Beatrix
    "JAIL_509", # Godfrey the Betrayer
    "JAIL_430", # Azalina Soulsever
    "JAIL_800", # Mug'Zee
    "JAIL_860", # Chef Neth'rek
    "EDR_000", "EDR_000t", # Ysera, Emerald Aspect
    "CORE_TOY_366", "TOY_366", # Harth Stonebrew
}


class PowerParser:
    """
    Hearthstone Power.log ve GameState log satırlarını ayrıştırarak GameState modelini günceller.
    Friendly/Opponent oyuncu kimliğini hatasız belirler, çekilen ve oynanan kartları çift sayımı
    önleyerek dinamik olarak takip eder.
    """
    def __init__(self, game_state, card_db, logs_dir: Optional[str] = None, ai_brain=None):
        from src.utils.paths import detect_hearthstone_logs_path

        self.state = game_state
        self.duos_name_pid: Dict[str, int] = {}
        self.card_db = card_db
        self.logs_dir = logs_dir or detect_hearthstone_logs_path()
        self.ai_brain = ai_brain
        
        self.re_tag = re.compile(r'TAG_CHANGE Entity=(?P<entity>.+?) tag=(?P<tag>\w+) value=(?P<val>\w+)')
        self.re_show = re.compile(r'SHOW_ENTITY - Updating Entity=(?P<entity>.+?)\s+CardID=(?P<card_id>\w+)?')
        self.re_full_update = re.compile(r'FULL_ENTITY - (?:Updating|Creating ID=(?P<cid_eid>\d+))\s*(?P<entity>.*?)\s*CardID=(?P<card_id>\w+)?')
        self.re_player = re.compile(r'Player EntityID=(?P<eid>\d+) PlayerID=(?P<pid>\d+)')
        self.re_game_player = re.compile(r'PlayerID=(?P<pid>\d+),\s*PlayerName=(?P<pname>[^\r\n]+)')
        self.re_block_play = re.compile(r'BLOCK_START BlockType=PLAY Entity=(?P<entity>.+?)(?=\s+EffectCardId=|\s+EffectIndex=|\s+Target=|$)')

        self.entities: Dict[int, Dict[str, Any]] = {}
        self.hero_entity_to_player: Dict[int, int] = {}
        self.current_player_pid: Optional[int] = None
        self.current_entity_id: Optional[int] = None
        
        self.seen_opponent_entities: Set[int] = set()
        self.seen_friendly_draw_entities: Set[int] = set()
        self.seen_friendly_cards: Set[str] = set()
        self.mulligan_eids: Set[int] = set()
        self.friendly_tag: Optional[str] = None
        self.last_create_game_time = 0.0
        self.all_saved_decks = None
        self.match_recorded = False
        self.in_discover_choices = False
        self.current_choice_id = None
        self.current_discover_cids = []
        self.friendly_weapon_eid: Optional[int] = None
        self.opponent_weapon_eid: Optional[int] = None
        self.current_discover_source_cid: str = ""
        self.current_discover_source_name: str = ""
        self.current_assemble_target_eid: Optional[int] = None
        self.assemble_half_by_eid: Dict[int, str] = {}
        self.recent_friendly_hand_cards: List[Dict[str, Any]] = []
        self.recent_friendly_summons: List[Dict[str, Any]] = []
        self.player_timeouts: Dict[int, int] = {}
        self.opponent_coin_eid: Optional[int] = None
        self.block_source_stack: Dict[str, List[Dict[str, Any]]] = {"GS": [], "PTL": []}
        self.shatter_groups: Dict[int, set] = {}
        self.pending_shatter_combined_eid: Dict[str, Optional[int]] = {"GS": None, "PTL": None}
        self.mulligan_deck_finalized: bool = False
        self.seen_triggered_secret_eids: set = set()
        self._last_resources_spent: int = 0
        self._last_cards_drawn_turn: int = 0
        self._last_choice_source_cid: str = ""
        self._counted_discover_choices: set = set()
        self._choice_is_general: bool = False

    _PLAGUE_IDS = frozenset({"TTN_450t", "TTN_450t2", "TTN_450t3"})

    def _in_game_reset_block(self) -> bool:
        return any(b.get("type") == "GAME_RESET" for b in self.block_source_stack.get("GS", []))

    def _is_friendly_hero_entity(self, eid, ent: Dict[str, Any]) -> bool:
        return (self.hero_entity_to_player.get(eid) == self.state.friendly_id) or (
            (ent.get("card_type") or "").upper() == "HERO" and ent.get("controller") == self.state.friendly_id
            and ent.get("zone") == "PLAY")

    def _maybe_record_friendly_summon(self, eid) -> None:
        """A minion of ours is on the board (GS lines only): feed the summoned-minion history."""
        if not eid or self._in_game_reset_block():
            return
        ent = self.entities.get(eid)
        if not ent or ent.get("zone") != "PLAY" or ent.get("controller") != self.state.friendly_id:
            return
        cid = ent.get("card_id") or ""
        if not cid:
            return
        ctype = (ent.get("card_type") or "").upper()
        if not ctype and self.card_db:
            ci = self.card_db.get_by_id(cid)
            ctype = ((ci or {}).get("type") or "").upper()
        if ctype == "MINION":
            self.state.record_friendly_summon(eid, cid)

    def _maybe_record_plague(self, eid) -> None:
        """A Plague (Titans) entered the opponent's deck (GS lines only)."""
        if not eid or self._in_game_reset_block():
            return
        ent = self.entities.get(eid)
        if not ent or ent.get("zone") != "DECK" or not self.state.opponent_id:
            return
        if ent.get("controller") != self.state.opponent_id:
            return
        base = re.sub(r"^(?:CORE_|VAN_)", "", ent.get("card_id") or "")
        if base not in self._PLAGUE_IDS or eid in self.state._seen_plague_eids:
            return
        self.state._seen_plague_eids.add(eid)
        self.state.add_player_counter(True, "TOPSTONE_PLAGUES", 1)

    def _maybe_count_discover(self, choice_id) -> None:
        """A friendly GENERAL choice was resolved: count it when it was a real Discover."""
        if choice_id is None or choice_id in self._counted_discover_choices:
            return
        if not getattr(self, "in_discover_choices", False) or not self._choice_is_general:
            return
        self._counted_discover_choices.add(choice_id)
        real = False
        for e in getattr(self, "current_discover_eids", []) or []:
            if (self.entities.get(e) or {}).get("was_discover"):
                real = True
                break
        src = self.current_discover_source_cid
        if not real and src and self.card_db:
            info = self.card_db.get_by_id(src) or {}
            mech = [str(m).upper() for m in (info.get("mechanics") or [])]
            text = re.sub(r"<[^>]+>|\[x\]", "", str(info.get("text") or "")).lower()
            real = "DISCOVER" in mech or "discover" in text
        if real:
            self.state.add_player_counter(True, "TOPSTONE_DISCOVERED", 1)

    def _is_real_hero_entity(self, eid: Optional[int], plr: Optional[int], estr: str) -> bool:
        """A HERO card in SETASIDE (copies, Duos teammate hero) is not the player's hero."""
        if "zone=SETASIDE" in (estr or ""):
            return False
        if getattr(self.state, "is_duos", False) and eid:
            known = [e for e, p in self.hero_entity_to_player.items() if p == plr]
            if known and eid not in known:
                return False
        return True

    # --- Animal Companion tracking ---
    def _mark_companion_block(self, b_info: Dict[str, Any], b_cid: str, b_eid: Optional[int], b_ctrl: Optional[int]) -> None:
        try:
            gs_cls = type(self.state)
            replacers = getattr(gs_cls, "COMPANION_REPLACERS", {})
            summoners = getattr(gs_cls, "COMPANION_SUMMONERS", set())
            if not b_cid or (b_cid not in replacers and b_cid not in summoners):
                return
            # Aynı kartın iç içe PLAY/POWER blokları için sadece en dıştakini işaretle
            for blk in self.block_source_stack.get("GS", []):
                if blk.get("companion_kind") and blk.get("eid") == (b_eid or 0):
                    return
            b_info["companion_kind"] = "replace" if b_cid in replacers else "summon"
            b_info["companion_ctrl"] = b_ctrl
            b_info["companion_eids"] = []
        except Exception as e:
            log_exception("parser.companion_mark", e)

    def _collect_companion_entity(self, eid: int, cid: str) -> None:
        for blk in reversed(self.block_source_stack.get("GS", [])):
            if blk.get("companion_kind"):
                if cid != blk.get("cid"):
                    blk["companion_eids"].append(eid)
                return

    def _finish_companion_block(self, blk: Dict[str, Any]) -> None:
        try:
            ctrl = blk.get("companion_ctrl")
            if ctrl is None or ctrl not in (self.state.friendly_id, self.state.opponent_id):
                return
            is_friendly = ctrl == self.state.friendly_id
            cids: List[str] = []
            for eid in blk.get("companion_eids", []):
                ent = self.entities.get(eid) or {}
                ecid = ent.get("card_id") or ""
                ctype = (ent.get("card_type") or "").upper()
                if not ctype and ecid and self.card_db:
                    info = self.card_db.get_by_id(ecid)
                    ctype = (info.get("type") or "").upper() if info else ""
                if not ecid or ctype != "MINION":
                    continue
                if blk["companion_kind"] == "summon" and (ent.get("zone") or "").upper() not in ("PLAY", "HAND"):
                    continue
                cids.append(ecid)
            if blk["companion_kind"] == "replace":
                self.state.record_companion_replace(blk.get("cid", ""), cids, is_friendly=is_friendly)
            else:
                self.state.record_companion_summon(blk.get("cid", ""), cids, is_friendly=is_friendly)
        except Exception as e:
            log_exception("parser.companion_finish", e)

    def _extract_id(self, entity_str: str) -> Optional[int]:
        s = entity_str.strip()
        if s.isdigit():
            return int(s)
        m = re.search(r'\bid=(\d+)\b', s)
        if m:
            return int(m.group(1))
        return None

    def _extract_player(self, entity_str: str) -> Optional[int]:
        m = re.search(r'\bplayer=(\d+)\b', entity_str)
        return int(m.group(1)) if m else None

    def _extract_card_id(self, entity_str: str) -> Optional[str]:
        m = re.search(r'\bcardId=(\w+)\b', entity_str)
        return m.group(1) if m else None

    def _extract_entity_name(self, entity_str: str) -> Optional[str]:
        m = re.search(r'\bentityName=([^\]]+?)(?:\s+\w+=|\])', entity_str)
        if m:
            n = m.group(1).strip()
            if not n.startswith("UNKNOWN ENTITY"):
                return n
        return None

    def _is_real_playable_card(self, cid: str, cinfo: Optional[Dict[str, Any]] = None) -> bool:
        """Gerçek oynanabilir kart kontrolü (Başlangıç kahramanları, skinler, büyü efektleri ve çağırma tokenlarını filtreler)."""
        if not cid:
            return False
        if cid == "GAME_005" or "COIN" in cid.upper():
            return True
        # Portal to Argus kaçan minyon tokenları (rakip oynamaz, dost büyü çağırır: TIME_020t2t..t5t)
        if cid.startswith("TIME_020t") and cid.endswith("t"):
            return False
        if cid.startswith("HERO_"):
            if not cinfo and self.card_db:
                cinfo = self.card_db.get_by_id(cid)
            # Başlangıç kahramanları (HERO_01..HERO_11) ve skinler oynanan kart değildir
            if not cinfo or cinfo.get("set") in ("BASIC", "VANILLA", "LEGACY", "CORE", "HERO_SKINS") or cinfo.get("rarity") == "FREE" or not cinfo.get("collectible", False):
                return False
        if not cinfo and self.card_db:
            cinfo = self.card_db.get_by_id(cid)
        if not cinfo:
            return True
        ctype = cinfo.get("type", "")
        if ctype in ("ENCHANTMENT", "HERO_POWER"):
            return False
        if ctype == "HERO" and (cinfo.get("set") in ("BASIC", "VANILLA", "LEGACY", "CORE", "HERO_SKINS") or cinfo.get("rarity") == "FREE"):
            return False
        return ctype in ("MINION", "SPELL", "WEAPON", "LOCATION", "HERO")

    def _is_opponent_card_created(self, ent: Dict[str, Any], old_zone: str, cid: str = "") -> bool:
        """Determines whether an opponent hand card is generated rather than native/Start-of-Game/opening-hand."""
        if ent.get("creator_name") or ent.get("creator_cid") or ent.get("was_discover"):
            return True
        if ent.get("is_start_of_game") or self._is_start_of_game_card(cid):
            return False
        if self.state.mulligan_active or self.state.turn == 0:
            return False
        return old_zone in ("SETASIDE", "GRAVEYARD", "UNKNOWN")

    _HIDDEN_OPPONENT_ZONES = frozenset({"DECK", "HAND", "SETASIDE", "UNKNOWN", ""})

    def _in_start_of_game_block(self, stream: str = "GS") -> bool:
        return any(b.get("is_start_of_game") for b in self.block_source_stack.get(stream, []))

    def _is_start_of_game_card(self, cid: str, cinfo: Optional[Dict[str, Any]] = None) -> bool:
        """True for Start of Game cards (explicit set or CardDB START_OF_GAME mechanic)."""
        if not cid:
            return False
        if cid in START_OF_GAME_CARD_IDS:
            return True
        info = cinfo if cinfo is not None else (self.card_db.get_by_id(cid) if self.card_db else None)
        if info:
            mechs = info.get("mechanics") or []
            if "START_OF_GAME_KEYWORD" in mechs or "START_OF_GAME" in mechs:
                return True
        return False

    def _is_opponent_controller(self, ctrl: Optional[int]) -> bool:
        """True for the opponent or any non-friendly player (e.g. Duos second opponent)."""
        if not ctrl:
            return False
        if self.state.opponent_id and ctrl == self.state.opponent_id:
            return True
        if self.state.friendly_id and ctrl != self.state.friendly_id:
            return True
        return False

    def _is_hidden_opponent_entity(self, ent: Optional[Dict[str, Any]], cid: str = "", ctrl: Optional[int] = None) -> bool:
        """True for a non-friendly entity in a hidden zone without a publicly revealed CardID."""
        if not ent:
            return False
        eff_ctrl = ctrl if ctrl is not None else ent.get("controller", 0)
        if not self._is_opponent_controller(eff_ctrl):
            return False
        if cid or ent.get("card_id"):
            return False
        return (ent.get("zone") or "") in self._HIDDEN_OPPONENT_ZONES

    def _is_hidden_dark_gift_card(self, cid: str, ent: Optional[Dict[str, Any]] = None) -> bool:
        """True for internal Dark Gift choice/bonus spell entities (EDR_102t / EDR_100t*)."""
        if cid and (cid == "EDR_102t" or cid.startswith("EDR_100t")):
            return True
        return bool(ent and ent.get("is_nightmare_bonus"))

    def _scrub_hidden_opponent_entity(self, eid: int, ent: Dict[str, Any]) -> None:
        """Clears leaked identity fields from a hidden opponent entity (e.g. after HIDE_ENTITY)."""
        ent["card_id"] = ""
        ent["name"] = ""
        ent.pop("cost", None)
        ent.pop("card_type", None)
        ent.pop("dark_gift_eid", None)
        ent.pop("dark_gift_cid", None)
        ent.pop("dark_gift_name", None)
        self.state.clear_opponent_hand_card_identity(eid)

    def _get_entity(self, eid: int) -> Dict[str, Any]:
        if eid not in self.entities:
            self.entities[eid] = {
                "id": eid,
                "card_id": "",
                "zone": "UNKNOWN",
                "controller": 0
            }
        return self.entities[eid]

    def _mark_card_drawn(self, eid: Optional[int], card_id: str, counts_as_draw: bool = True):
        """Oyuncunun destesinden kart çekildiğinde desteden düşer. Her varlık kimliği (eid) yalnızca 1 kez düşülebilir."""
        if not card_id:
            return
        if eid is not None and eid > 0:
            if eid in self.seen_friendly_draw_entities:
                return
            self.seen_friendly_draw_entities.add(eid)
            self.state.deck_bottom_entity_left(eid)
        self.seen_friendly_cards.add(card_id) if hasattr(self, "seen_friendly_cards") else None
        self.state.card_drawn_by_friendly(card_id)
        if counts_as_draw:
            if hasattr(self.state, "quests_mgr"):
                self.state.quests_mgr.on_card_drawn(1, is_friendly=True)
            if not self.state.mulligan_active and self.state.turn > 0:
                cinfo = self.card_db.get_by_id(card_id) if self.card_db else None
                cname = cinfo.get("name", card_id) if cinfo else card_id
                self._record_replay("draw", f"Drew {cname}", actor="friendly", card_id=card_id)

    def _get_weapon_info(self, eid: Optional[int]) -> Optional[Dict[str, Any]]:
        if not eid or eid not in self.entities:
            return None
        ent = self.entities[eid]
        cid = ent.get("card_id", "")
        cinfo = self.card_db.get_by_id(cid) if self.card_db and cid else None
        name = (cinfo.get("name") if cinfo else "") or ent.get("name", "Silah")
        atk = ent.get("atk", cinfo.get("attack", 0) if cinfo else 0)
        dur = ent.get("health", cinfo.get("durability", 0) if cinfo else 0)
        cost = ent.get("cost", cinfo.get("cost", 0) if cinfo else 0)
        text = (cinfo.get("text", "") if cinfo else "") or ""
        return {
            "eid": eid,
            "card_id": cid,
            "name": name,
            "atk": int(atk) if atk is not None else 0,
            "durability": int(dur) if dur is not None else 0,
            "cost": int(cost) if cost is not None else 0,
            "text": text,
            "rarity": cinfo.get("rarity", "COMMON") if cinfo else "COMMON"
        }

    def _collect_live_board(self) -> Dict[str, Any]:
        """Collects live board minions, hero HP/armor, and weapons once for both Discover & Replay."""
        f_weid = self.friendly_weapon_eid
        o_weid = self.opponent_weapon_eid
        if not f_weid or not o_weid:
            for e in self.entities.values():
                if e.get("zone") == "PLAY" and e.get("card_type") == "WEAPON":
                    if e.get("controller") == self.state.friendly_id and not f_weid:
                        f_weid = e.get("id")
                    elif e.get("controller") == self.state.opponent_id and not o_weid:
                        o_weid = e.get("id")

        friendly_minions = []
        opponent_minions = []
        friendly_hero_hp = 30
        friendly_hero_max_hp = 30
        friendly_hero_armor = 0
        opponent_hero_hp = 30
        opponent_hero_max_hp = 30
        opponent_hero_armor = 0

        for e in self.entities.values():
            if e.get("zone") != "PLAY":
                continue
            ctrl = e.get("controller", 0)
            ctype = (e.get("card_type") or "").upper()
            ecid = e.get("card_id", "")
            ci = self.card_db.get_by_id(ecid) if (ecid and self.card_db) else None
            if not ctype and ci:
                ctype = (ci.get("type") or "").upper()

            if ctype == "MINION":
                atk = int(e.get("atk", ci.get("attack", 0) if ci else 0) or 0)
                max_hp = int(e.get("health", ci.get("health", 1) if ci else 1) or 1)
                dmg = int(e.get("damage", 0) or 0)
                m_data = {
                    "eid": e.get("id"),
                    "pos": int(e.get("zone_position", 0) or 0),
                    "card_id": ecid,
                    "name": e.get("name", "") or (ci.get("name", "") if ci else ""),
                    "atk": atk,
                    "health": max(0, max_hp - dmg),
                    "max_health": max_hp,
                    "taunt": bool(e.get("taunt")),
                    "divine_shield": bool(e.get("divine_shield")),
                }
                if ctrl == self.state.friendly_id and self.state.friendly_id > 0:
                    friendly_minions.append(m_data)
                elif ctrl == self.state.opponent_id and self.state.opponent_id > 0:
                    opponent_minions.append(m_data)
            elif ctype == "HERO":
                max_hp = int(e.get("health", 30) or 30)
                dmg = int(e.get("damage", 0) or 0)
                armor = int(e.get("armor", 0) or 0)
                cur_hp = max(0, max_hp - dmg)
                if ctrl == self.state.friendly_id and self.state.friendly_id > 0:
                    friendly_hero_hp = cur_hp
                    friendly_hero_max_hp = max_hp
                    friendly_hero_armor = armor
                elif ctrl == self.state.opponent_id and self.state.opponent_id > 0:
                    opponent_hero_hp = cur_hp
                    opponent_hero_max_hp = max_hp
                    opponent_hero_armor = armor

        friendly_minions.sort(key=lambda m: (m["pos"], m["eid"] or 0))
        opponent_minions.sort(key=lambda m: (m["pos"], m["eid"] or 0))

        return {
            "friendly_weapon": self._get_weapon_info(f_weid),
            "opponent_weapon": self._get_weapon_info(o_weid),
            "friendly_minions": friendly_minions,
            "opponent_minions": opponent_minions,
            "friendly_hero_hp": friendly_hero_hp,
            "friendly_hero_max_hp": friendly_hero_max_hp,
            "friendly_hero_armor": friendly_hero_armor,
            "opponent_hero_hp": opponent_hero_hp,
            "opponent_hero_max_hp": opponent_hero_max_hp,
            "opponent_hero_armor": opponent_hero_armor,
        }

    def _build_replay_snapshot(self) -> Dict[str, Any]:
        board = self._collect_live_board()
        f_hand = [
            {
                "card_id": c.get("card_id", ""),
                "name": c.get("name", ""),
                "cost": int(c.get("cost", 0) or 0),
                "is_created": bool(c.get("is_created", False)),
            }
            for c in getattr(self.state, "player_hand_cards", [])
        ]
        o_hand = [
            {
                "card_id": c.get("card_id", ""),
                "name": c.get("name", ""),
                "cost": int(c.get("cost", 0) or 0),
                "is_created": bool(c.get("is_created", False)),
                "is_coin": bool(c.get("is_coin", False)),
                "creator_cid": c.get("creator_cid", ""),
                "creator_name": c.get("creator_name", ""),
            }
            for c in getattr(self.state, "opponent_hand_cards", [])
        ]
        f_deck = (
            self.state.friendly_deck_count
            if self.state.friendly_deck_count is not None
            else sum(self.state.remaining_deck.values())
        )
        return {
            "friendly_hp": board["friendly_hero_hp"],
            "friendly_armor": board["friendly_hero_armor"],
            "friendly_mana": getattr(self.state, "available_mana", 0),
            "friendly_max_mana": getattr(self.state, "mana_resources", 0),
            "opponent_hp": board["opponent_hero_hp"],
            "opponent_armor": board["opponent_hero_armor"],
            "friendly_weapon": board["friendly_weapon"],
            "opponent_weapon": board["opponent_weapon"],
            "friendly_minions": board["friendly_minions"],
            "opponent_minions": board["opponent_minions"],
            "friendly_hand": f_hand,
            "opponent_hand": o_hand,
            "friendly_deck_size": int(f_deck or 0),
            "opponent_deck_size": int(getattr(self.state, "opponent_deck_count", 0) or 0),
        }

    def _record_replay(
        self,
        event_type: str,
        summary: str,
        actor: str = "friendly",
        card_id: str = "",
        target_card_id: str = "",
    ) -> None:
        rec = getattr(self.state, "replay_recorder", None)
        if not rec:
            return
        try:
            rec.record_event(
                event_type=event_type,
                summary=summary,
                actor=actor,
                card_id=card_id,
                target_card_id=target_card_id,
                board_snapshot=self._build_replay_snapshot(),
                state=self.state,
            )
        except Exception as _e:
            log_exception("power_parser._record_replay", _e)

    def _record_opponent_play_replay(self, eid: int, cid: str, cinfo: Optional[Dict[str, Any]] = None) -> None:
        if not eid or eid in self.seen_opponent_entities:
            return
        self.seen_opponent_entities.add(eid)
        self.state.card_played_by_opponent(cid)
        if self.state.mulligan_active or self.state.turn <= 0:
            return
        ent = self.entities.get(eid, {})
        info = cinfo or (self.card_db.get_by_id(cid) if (cid and self.card_db) else None)
        opp_cname = (info.get("name") if info else None) or ent.get("name", "") or cid or "Card"
        self._record_replay("play", f"Played {opp_cname}", actor="opponent", card_id=cid)

    def _build_discover_context(self) -> Dict[str, Any]:
        board = self._collect_live_board()
        attachments = {}
        if hasattr(self, "current_discover_eids") and self.current_discover_eids:
            for deid in self.current_discover_eids:
                dent = self._get_entity(deid)
                dcid = dent.get("card_id", "")
                gift_cid = dent.get("dark_gift_cid", "")
                gift_eid = dent.get("dark_gift_eid")
                if not gift_cid and gift_eid:
                    gent = self._get_entity(gift_eid)
                    gift_cid = gent.get("card_id", "")
                gift_name = dent.get("dark_gift_name", "")
                if not gift_name and gift_cid:
                    cinfo = self.card_db.get_by_id(gift_cid) if self.card_db else None
                    gift_name = cinfo.get("name", gift_cid) if cinfo else gift_cid
                if gift_cid:
                    att_info = {"card_id": gift_cid, "name": gift_name}
                    if dcid:
                        attachments[dcid] = att_info
                    attachments[str(deid)] = att_info

        assemble_slots = []
        is_assemble = False
        assemble_base_cid = ""
        if getattr(self, "current_discover_eids", None):
            asm_map = getattr(self, "assemble_half_by_eid", {}) or {}
            if any(e in asm_map for e in self.current_discover_eids):
                is_assemble = True
                if getattr(self, "current_assemble_target_eid", None):
                    base_ent = self.entities.get(self.current_assemble_target_eid) or {}
                    assemble_base_cid = base_ent.get("card_id", "")
                for i_e, deid in enumerate(self.current_discover_eids):
                    dent = self.entities.get(deid) or {}
                    slot_pos = asm_map.get(deid, "TOP" if (i_e % 2 == 0) else "BOTTOM")
                    assemble_slots.append({
                        "eid": deid,
                        "card_id": dent.get("card_id", ""),
                        "slot": slot_pos,
                        "side": "LEFT" if i_e < 2 else "RIGHT",
                    })

        return {
            "source_cid": getattr(self, "current_discover_source_cid", ""),
            "source_name": getattr(self, "current_discover_source_name", ""),
            "is_assemble": is_assemble,
            "assemble_base_cid": assemble_base_cid,
            "assemble_slots": assemble_slots,
            "friendly_weapon": board["friendly_weapon"],
            "opponent_weapon": board["opponent_weapon"],
            "recent_hand_cards": list(getattr(self, "recent_friendly_hand_cards", [])),
            "recent_summons": list(getattr(self, "recent_friendly_summons", [])),
            "attachments": attachments,
            "friendly_minions": board["friendly_minions"],
            "opponent_minions": board["opponent_minions"],
            "friendly_hero_hp": board["friendly_hero_hp"],
            "friendly_hero_max_hp": board["friendly_hero_max_hp"],
            "friendly_hero_armor": board["friendly_hero_armor"],
            "opponent_hero_hp": board["opponent_hero_hp"],
            "opponent_hero_max_hp": board["opponent_hero_max_hp"],
            "opponent_hero_armor": board["opponent_hero_armor"],
            "cthun_abilities": list(getattr(self.state, "friendly_cthun_abilities", [])),
        }

    def _is_discoverable_card(self, cid: str) -> bool:
        """Discover veya Choose One ekranında gerçek kart olmayan UI/aksiyon butonlarını (örn. JAIL_319t Refresh butonu) eler."""
        if not cid:
            return False
        # The Skeleton Key "Transform the Key!" ve bilinen reroll/refresh butonları
        if cid in ("JAIL_319t", "TB_BaconShop_1p_Reroll_Button", "TB_BaconShop_8p_Reroll_Button"):
            return False
        c_data = self.card_db.get_by_id(cid) if self.card_db else None
        if not c_data:
            return True
        if c_data.get("type") in ("HERO_POWER", "ENCHANTMENT", "GAME_MODE_BUTTON"):
            return False
        # hideStats olan ve koleksiyonluk olmayan kartlar UI butonları veya sistem efektleridir (Örn: JAIL_319t "Transform the Key! / Refresh")
        if c_data.get("hideStats") and not c_data.get("collectible", False):
            return False
        c_name = (c_data.get("name") or "").lower()
        if "transform the key" in c_name or c_name == "refresh":
            return False
        return True

    def _sync_deck_counts_now(self):
        """Oyuncu ve rakibin fiziksel deste kart sayılarını (zone=DECK varlıkları) canlı olarak senkronize eder."""
        f_id = getattr(self.state, "friendly_id", 0)
        o_id = getattr(self.state, "opponent_id", 0)
        if f_id:
            f_deck = sum(1 for e in self.entities.values() if e.get("controller") == f_id and e.get("zone") == "DECK")
            self.state.set_physical_deck_count(f_deck)
        if o_id:
            o_deck = sum(1 for e in self.entities.values() if e.get("controller") == o_id and e.get("zone") == "DECK")
            if o_deck > 0:
                self.state.opponent_deck_count = o_deck

    def _refresh_active_deck(self):
        """Yeni maç başladığında Decks.log'daki en güncel 'Finding Game With Deck:' destesini yükler."""
        try:
            if getattr(self.state, "is_brawl", False) or getattr(self.state, "game_mode", "") in ("TAVERN_BRAWL", "BATTLEGROUNDS", "MERCENARIES"):
                return
            from main import get_latest_queued_deck
            latest = get_latest_queued_deck(self.logs_dir)
            if latest:
                self.state.set_deck(latest["name"], latest["cards"], latest.get("deckstring", ""), deck_id=latest.get("id", ""))
                print(f"[Deck] Aktif deste güncellendi: {latest['name']}")
        except Exception as e:
            print(f"[Deck] Deste yükleme hatası: {e}")

    def _validate_and_realign_friendly_deck(self):
        """Kahraman sınıfı açığa çıktığında deste sınıfı ile kahraman sınıfının uyumunu denetler ve gerekirse düzeltir."""
        if getattr(self.state, "is_brawl", False) or getattr(self.state, "game_mode", "") in ("TAVERN_BRAWL", "BATTLEGROUNDS", "MERCENARIES") or getattr(self.state, "is_dynamic_deck", False):
            return
        friendly_class = (self.state.friendly_hero.get("class") or "").upper()
        if not friendly_class or friendly_class == "UNKNOWN":
            return
            
        # Mevcut seçili destenin sınıfını kontrol et
        has_mismatch = False
        if self.state.initial_deck:
            for cid in self.state.initial_deck.keys():
                cinfo = self.card_db.get_by_id(cid)
                if cinfo:
                    ccls = (cinfo.get("cardClass") or "NEUTRAL").upper()
                    classes = [c.upper() for c in (cinfo.get("classes") or [])]
                    if ccls != "NEUTRAL" and ccls != friendly_class and friendly_class not in classes:
                        has_mismatch = True
                        break

        # Eğer mevcut deste zaten kahraman sınıfına uyuyorsa ASLA değiştirme!
        if not has_mismatch and self.state.initial_deck and self.state.deck_name not in ("Seçili Deste", "Bilinmeyen Deste", ""):
            return
                        
        if has_mismatch or not self.state.initial_deck or self.state.deck_name in ("Seçili Deste", "Bilinmeyen Deste", ""):
            if not self.all_saved_decks:
                try:
                    from main import get_all_decks
                    self.all_saved_decks = get_all_decks(self.logs_dir)
                except Exception as _e:
                    log_exception("power_parser._validate_and_realign_friendly_deck", _e)
                    
            if self.all_saved_decks:
                # 1. Öncelik: deck_id eşleşmesi
                cur_id = getattr(self.state, "deck_id", "")
                if cur_id:
                    for d in self.all_saved_decks:
                        if str(d.get("id")) == str(cur_id) and (d.get("hero_class") or "").upper() == friendly_class:
                            self.state.set_deck(d["name"], d["cards"], d.get("deckstring", ""), deck_id=d.get("id", ""))
                            return

                # 2. Öncelik: deste adı eşleşmesi
                cur_name = getattr(self.state, "deck_name", "")
                if cur_name and cur_name not in ("Seçili Deste", "Bilinmeyen Deste", ""):
                    for d in self.all_saved_decks:
                        if d.get("name") == cur_name and (d.get("hero_class") or "").upper() == friendly_class:
                            self.state.set_deck(d["name"], d["cards"], d.get("deckstring", ""), deck_id=d.get("id", ""))
                            return

                # 3. Son çare: o sınıfa ait ilk deste
                for d in self.all_saved_decks:
                    d_cls = (d.get("hero_class") or "").upper()
                    if d_cls == friendly_class:
                        self.state.set_deck(d["name"], d["cards"], d.get("deckstring", ""), deck_id=d.get("id", ""))
                        print(f"[AutoDeck] Kahraman sınıfı ({friendly_class}) ile deste uyuşmazlığı giderildi: {d['name']}")
                        return

    def _snapshot_mulligan_if_needed(self, force_refresh: bool = False) -> None:
        """Captures offered vs. kept opening-hand cards right as Mulligan completes."""
        if (force_refresh or not self.state.mulligan_offered_cards) and getattr(self, "mulligan_ordered_eids", None):
            offered: List[str] = []
            kept: List[str] = []
            for meid in self.mulligan_ordered_eids:
                ment = self.entities.get(meid)
                if not ment:
                    continue
                mcid = ment.get("card_id", "")
                if not mcid or mcid == "GAME_005":
                    continue
                offered.append(mcid)
                if ment.get("zone") == "HAND":
                    kept.append(mcid)
            if offered:
                self.state.mulligan_offered_cards = offered
                self.state.mulligan_kept_cards = kept

    def _sync_friendly_hand_now(self):
        valid = {
            eid for eid, e in self.entities.items()
            if e.get("controller") == self.state.friendly_id
            and e.get("zone") == "HAND"
            and eid not in self.hero_entity_to_player
            and not (e.get("card_id") or "").startswith("HERO_")
            and (e.get("card_type") in ("MINION", "SPELL", "WEAPON", "HERO", "LOCATION", None, "") or "COIN" in (e.get("card_id") or "").upper() or e.get("name") == "The Coin")
        }
        self.state.sync_friendly_hand(valid, self.entities)

    def _mark_godfrey(self, is_friendly: bool) -> None:
        if is_friendly:
            self.state.has_godfrey = True
        else:
            self.state.opponent_has_godfrey = True

    def _count_godfrey_return(self, ent: Dict[str, Any]) -> None:
        if ent.get("card_id") == "GBL_003e" and "godfrey_owner_friendly" in ent and not ent.get("godfrey_return_counted"):
            ent["godfrey_return_counted"] = True
            self.state.note_godfrey_return(ent["godfrey_owner_friendly"])

    def _apply_creator_tag(self, ent: Dict[str, Any], tag_name: str, val_str: str) -> None:
        """Resolves creator card name and CardID from CREATOR, DISPLAYED_CREATOR, or CREATOR_DBID."""
        if not ent or not val_str:
            return
        try:
            ival = int(val_str)
        except (TypeError, ValueError):
            return
        if ival <= 0:
            return

        cr_name = ""
        cr_cid = ""
        if tag_name == "CREATOR_DBID":
            if self.card_db:
                cinfo = self.card_db.get_by_dbfid(ival)
                if cinfo:
                    cr_cid = cinfo.get("id", "")
                    cr_name = cinfo.get("name", "")
        else:
            creator_ent = self.entities.get(ival, {})
            cr_cid = creator_ent.get("card_id", "")
            if tag_name == "CREATOR" and cr_cid == "JAIL_509e":
                # Created by Godfrey's Atlas: stored copies of overdrawn cards, and a "costs (1) less"
                # enchantment (GBL_003e) each time one comes back to hand.
                ent["godfrey_owner_friendly"] = creator_ent.get("controller") == self.state.friendly_id
                self._mark_godfrey(ent["godfrey_owner_friendly"])
                self._count_godfrey_return(ent)
            cr_name = creator_ent.get("name", "")
            if not cr_name and cr_cid and self.card_db:
                cinfo = self.card_db.get_by_id(cr_cid)
                if cinfo:
                    cr_name = cinfo.get("name", "")
            elif not cr_cid and cr_name and self.card_db:
                cinfo = self.card_db.get_by_name(cr_name)
                if cinfo:
                    cr_cid = cinfo.get("id", "")

        if cr_cid and hasattr(self.state, "_resolve_creator_cid"):
            resolved = self.state._resolve_creator_cid(cr_cid, cr_name)
            if resolved:
                cr_cid = resolved
                if self.card_db:
                    rinfo = self.card_db.get_by_id(resolved)
                    if rinfo and rinfo.get("name"):
                        cr_name = rinfo["name"]

        if cr_name and not ent.get("creator_name"):
            ent["creator_name"] = cr_name
        elif cr_name and tag_name == "DISPLAYED_CREATOR":
            ent["creator_name"] = cr_name
        if cr_cid and (not ent.get("creator_cid") or tag_name == "DISPLAYED_CREATOR"):
            ent["creator_cid"] = cr_cid
        if (cr_name or cr_cid) and ent.get("zone") in ("SETASIDE", "HAND", "DECK", "GRAVEYARD"):
            ent["is_created"] = True

        if ent.get("controller") == self.state.opponent_id and ent.get("zone") == "HAND":
            self._sync_opponent_hand_now()

    _HIDE_IN_ENEMY_DECK_RX = re.compile(r"\b(?:hide|shuffle this)\b[^.]*\b(?:enemy'?s|your opponent'?s|opponent'?s) deck")

    def _identify_hidden_card_from_opponent(self, eid: int, ent: Dict[str, Any]) -> None:
        """An opponent card hid *itself* in our deck (King Llane: "Hide from Garona in the enemy's deck").
        The new deck entity has no CardID, but the enclosing block's source tells us what it is."""
        for blk in reversed(self.block_source_stack.get("GS") or []):
            src_eid, src_cid = blk.get("eid"), blk.get("cid") or ""
            if not src_eid or not src_cid:
                continue
            src = self.entities.get(src_eid, {})
            if src.get("controller") != self.state.opponent_id:
                return
            info = self.card_db.get_by_id(src_cid) if self.card_db else None
            text = re.sub(r"<[^>]+>|\[x\]", "", str((info or {}).get("text") or "")).replace("\n", " ").lower()
            if not self._HIDE_IN_ENEMY_DECK_RX.search(text):
                return
            ent["card_id"] = src_cid
            ent["is_created"] = True
            ent["name"] = (info or {}).get("name", "")
            self.state.friendly_card_shuffled_to_deck(eid, src_cid, is_created=True)
            return

    _PUT_ON_BOTTOM_RX = re.compile(r"\b(?:on|to|with) the bottom of your deck")

    def _text_puts_on_bottom(self, src_cid: str) -> bool:
        info = self.card_db.get_by_id(src_cid) or {}
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>|\[x\]", "", str(info.get("text") or "")).replace("\xa0", " ")).strip().lower()
        return bool(self._PUT_ON_BOTTOM_RX.search(text)) and "shuffle" not in text

    def _source_puts_on_bottom(self, line: str, ent: Optional[Dict[str, Any]] = None) -> bool:
        """The effect that is moving a card into our deck puts it on the bottom (Imp Gang Stooge,
        Meadowstrider, Kaldorei Cultivator) rather than shuffling it in."""
        if not self.card_db:
            return False
        stream = "GS" if "GameState.DebugPrint" in line else "PTL"
        stack = self.block_source_stack.get(stream) or []
        for blk in reversed(stack):
            src_cid = blk.get("cid") or ""
            if not src_cid:
                continue
            return self._text_puts_on_bottom(src_cid)
        if not stack:
            # Right after a resolved choice (DebugPrintEntitiesChosen) the cards move outside any block:
            # fall back to the source of that choice / the creator of the moved entity (Kaldorei Cultivator).
            for src_cid in (self._last_choice_source_cid, (ent or {}).get("creator_cid") or ""):
                if src_cid:
                    return self._text_puts_on_bottom(src_cid)
        return False

    def _arm_bottom_tracking(self) -> None:
        """Our choice is being resolved: if its source puts the other options on the bottom of the deck,
        remember the options so the picked one can be told apart from the put-back ones."""
        _src_now = getattr(self, "current_discover_source_cid", "") or ""
        if _src_now:
            self._last_choice_source_cid = _src_now
        if getattr(self, "_pending_bottom", None) is not None or not self.card_db:
            return
        eids = list(getattr(self, "current_discover_eids", None) or [])
        info = self.card_db.get_by_id(getattr(self, "current_discover_source_cid", "") or "")
        txt = re.sub(r"<[^>]+>|\s+", " ", str((info or {}).get("text") or "")).lower()
        if eids and "bottom" in txt and "your deck" in txt:
            self._pending_bottom = {"eids": eids, "chosen": set()}

    def _apply_copied_from_entity(self, ent: Dict[str, Any], src_eid_str: str) -> None:
        """
        Propagates known card identity bidirectionally across COPIED_FROM_ENTITY_ID.
        - Forward (src -> ent): when copying a visible entity (e.g. Zola, Sonya, Synchronize).
        - Reverse (ent -> src): when a revealed display copy exposes a hidden original entity
          (e.g. Godfrey the Betrayer's overdrawn card reveal: ID=108 Drain Soul -> COPIED_FROM=107).
        """
        try:
            src_eid = int(src_eid_str)
        except (TypeError, ValueError):
            return
        if src_eid <= 0:
            return
        src_ent = self._get_entity(src_eid)
        ent["copied_from"] = src_eid
        src_cid = src_ent.get("card_id", "")
        ent_cid = ent.get("card_id", "")

        cr_cids = {ent.get("creator_cid", ""), src_ent.get("creator_cid", "")}
        cr_names = (ent.get("creator_name", "") + " " + src_ent.get("creator_name", "")).lower()
        # Only actual Godfrey overdraw reveals (never SETASIDE Start-of-Game helper proxies of JAIL_509 itself).
        is_godfrey = (
            (ent.get("zone") or "") != "SETASIDE"
            and (
                any(c == "JAIL_509e" for c in cr_cids)
                or ("JAIL_509" in cr_cids and not ent.get("is_start_of_game"))
                or "godfrey" in cr_names
            )
        )

        # 1. Forward propagation: source is known, copy is hidden
        if src_cid and not ent_cid:
            # Never leak hidden/proxy identity into a hidden opponent/non-friendly entity (only visible board copies or Godfrey overdraw).
            if (
                self._is_opponent_controller(ent.get("controller"))
                and (ent.get("zone") or "") in self._HIDDEN_OPPONENT_ZONES
                and not is_godfrey
                and src_ent.get("zone") != "PLAY"
            ):
                return
            src_info = self.card_db.get_by_id(src_cid) if self.card_db else None
            if self._is_real_playable_card(src_cid, src_info):
                ent["card_id"] = src_cid
                if src_info:
                    ent["name"] = ent.get("name") or src_info.get("name", "")
                    ent["cost"] = src_info.get("cost", ent.get("cost", 0))
                    ent["card_type"] = ent.get("card_type") or src_info.get("type", "")
                if ent.get("zone") == "HAND" and ent.get("controller") == self.state.opponent_id:
                    self._sync_opponent_hand_now()

        # 2. Reverse propagation: revealed copy exposes hidden source (e.g. Godfrey overdraw)
        elif ent_cid and not src_cid:
            # Never propagate identity from a SETASIDE/GRAVEYARD proxy into a hidden opponent/non-friendly hand/deck entity.
            if (
                self._is_opponent_controller(src_ent.get("controller"))
                and (src_ent.get("zone") or "") in self._HIDDEN_OPPONENT_ZONES
                and not is_godfrey
            ):
                return
            ent_info = self.card_db.get_by_id(ent_cid) if self.card_db else None
            if self._is_real_playable_card(ent_cid, ent_info):
                src_ent["card_id"] = ent_cid
                if ent_info:
                    src_ent["name"] = src_ent.get("name") or ent_info.get("name", "")
                    src_ent["card_type"] = src_ent.get("card_type") or ent_info.get("type", "")
                    base_cost = ent.get("cost", ent_info.get("cost", 0))
                else:
                    base_cost = ent.get("cost", 0)

                if is_godfrey:
                    src_ent["is_overdrawn"] = True
                    src_ent["cost"] = max(0, int(base_cost or 0) - 1)
                else:
                    src_ent["cost"] = int(base_cost or 0)

                if src_ent.get("zone") == "HAND" and src_ent.get("controller") == self.state.opponent_id:
                    self._sync_opponent_hand_now()

    def _sync_opponent_hand_now(self):
        valid = {
            eid for eid, e in self.entities.items()
            if e.get("controller") == self.state.opponent_id
            and e.get("zone") == "HAND"
            and eid not in self.hero_entity_to_player
            and not (e.get("card_id") or "").startswith("HERO_")
            and (e.get("card_type") in ("MINION", "SPELL", "WEAPON", "HERO", "LOCATION", None, "") or "COIN" in (e.get("card_id") or "").upper() or e.get("name") == "The Coin")
        }
        self.state.sync_opponent_hand(valid, self.state.turn, coin_eid=getattr(self, "opponent_coin_eid", None), entities_dict=self.entities)

    def _match_deck_from_drawn_cards(self):
        """Çekilen kartlar ile Decks.log'daki kayıtlı desteleri karşılaştırarak desteyi otomatik tespit eder."""
        if getattr(self.state, "is_brawl", False) or getattr(self.state, "game_mode", "") in ("TAVERN_BRAWL", "BATTLEGROUNDS", "MERCENARIES") or getattr(self.state, "is_dynamic_deck", False):
            return
        # Eğer aktif deste zaten tanımlanmış ve geçerli bir deste ise, kesinlikle ezme!
        if self.state.initial_deck and self.state.deck_name and self.state.deck_name not in ("Seçili Deste", "Bilinmeyen Deste", ""):
            return

        if not self.all_saved_decks:
            try:
                from main import get_all_decks
                self.all_saved_decks = get_all_decks(self.logs_dir)
            except Exception as _e:
                log_exception("power_parser._match_deck_from_drawn_cards", _e)
                
        if not self.all_saved_decks:
            return
            
        drawn_cids = set(self.seen_friendly_cards)
        if not drawn_cids:
            return

        friendly_class = (self.state.friendly_hero.get("class") or "").upper()
            
        best_deck = None
        best_score = 0
        for deck in self.all_saved_decks:
            # Sınıf kontrolü: Kahraman sınıfı biliniyorsa başka bir sınıfın destesi asla seçilemez
            deck_class = (deck.get("hero_class") or deck.get("class") or "").upper()
            if friendly_class and deck_class and deck_class != friendly_class:
                continue

            deck_cids = set()
            for dbf_id in deck["cards"].keys():
                c = self.card_db.get_by_dbfid(dbf_id)
                if c:
                    cid = c.get("id")
                    deck_cids.add(cid)
                    if cid.startswith("CORE_"):
                        deck_cids.add(cid[5:])
                    else:
                        deck_cids.add("CORE_" + cid)
                        
            matches = sum(1 for dc in drawn_cids if dc in deck_cids)
            if matches > best_score:
                best_score = matches
                best_deck = deck
                
        if best_deck and best_score >= min(2, len(drawn_cids)):
            print(f"[AutoDeck] Çekilen kartlarla deste otomatik belirlendi: {best_deck['name']} ({best_score} kart eşleşti)")
            self.state.set_deck(best_deck["name"], best_deck["cards"], best_deck.get("deckstring", ""), deck_id=best_deck.get("id", ""))

    def parse_line(self, line: str):
        if "tag=CONTROLLER value=" in line and not getattr(self.state, "brawl_extra_players", True):
            m_c = re.search(r'tag=CONTROLLER value=(\d+)', line)
            if m_c and int(m_c.group(1)) > 2:
                self.state.brawl_extra_players = True
        # 1. Yeni Maç Başlangıcı (CREATE_GAME) - Çift tetiklemeleri (GameState + PowerTaskList) önlemek için debounce
        if "CREATE_GAME" in line:
            now = time.time()
            m_lts = re.search(r'[A-Z]\s+(\d{2}:\d{2}:\d{2}\.\d+)', line)
            log_ts = m_lts.group(1) if m_lts else (line[:10] if len(line) >= 10 else "")
            last_ts = getattr(self, "last_create_game_log_ts", "")
            if log_ts and last_ts:
                if log_ts == last_ts:
                    return
            elif hasattr(self, "last_create_game_time") and (now - self.last_create_game_time) < 6.0:
                return
            self.last_create_game_time = now
            self.last_create_game_log_ts = log_ts

            self.match_recorded = False
            self.in_discover_choices = False
            self.current_discover_cids.clear()
            self.current_discover_source_cid = ""
            self.current_discover_source_name = ""
            self.current_assemble_target_eid = None
            self.assemble_half_by_eid.clear()
            self.friendly_weapon_eid = None
            self.opponent_weapon_eid = None
            self.recent_friendly_hand_cards.clear()
            self.recent_friendly_summons.clear()
            self.seen_triggered_secret_eids.clear()
            self._last_resources_spent = 0
            self._last_cards_drawn_turn = 0
            self._last_choice_source_cid = ""
            self._counted_discover_choices.clear()
            self._choice_is_general = False
            self.duos_name_pid = {}
            self._friendly_pid_guessed = False
            self.state.clear_discover_choices()
            if getattr(self.state, "is_brawl", False) or getattr(self.state, "game_mode", "") == "TAVERN_BRAWL" or getattr(self.state, "screen_mode", "") == "TAVERN_BRAWL":
                self.state.set_brawl_mode()
            elif getattr(self.state, "game_mode", "") == "BATTLEGROUNDS" or getattr(self.state, "screen_mode", "") == "BACON":
                self.state.set_battlegrounds_mode()
            else:
                self._refresh_active_deck()
            self.state.reset_for_new_game()
            if hasattr(self.state, "replay_recorder") and self.state.replay_recorder:
                self.state.replay_recorder.start_match(self.state)
            self.entities.clear()
            self.hero_entity_to_player.clear()
            self.seen_opponent_entities.clear()
            self.seen_friendly_draw_entities.clear()
            self.seen_friendly_cards.clear()
            self.mulligan_eids.clear()
            self.opponent_coin_eid = None
            self.shatter_groups.clear()
            self.pending_shatter_combined_eid = {"GS": None, "PTL": None}
            self.mulligan_deck_finalized = False
            if hasattr(self, "mulligan_ordered_eids"):
                self.mulligan_ordered_eids.clear()
            self.player_timeouts.clear()
            self.player_names_by_pid = {}
            self.friendly_hero_power_count = 0
            self.current_player_pid = None
            self.current_entity_id = None
            self.block_source_stack = {"GS": [], "PTL": []}
            return

        # "Discover a card from your deck. The others get put on the bottom." (Waveshaping...):
        # the options are copies linked to real deck cards; the ones not picked now sit at the bottom.
        pend = getattr(self, "_pending_bottom", None)
        if pend is not None:
            if ("m_chosenEntities[" in line or ("DebugPrintEntitiesChosen()" in line and "Entities[" in line)):
                m_pick = re.search(r'\bid=(\d+)\b', line)
                if m_pick:
                    pend["chosen"].add(int(m_pick.group(1)))
                return
            if line.strip() and "DebugPrintEntitiesChosen() - id=" not in line:
                self._pending_bottom = None
                put_back = []
                for opt in pend["eids"]:
                    if opt in pend["chosen"]:
                        continue
                    o_ent = self.entities.get(opt) or {}
                    deck_eid = o_ent.get("copied_from")
                    if deck_eid:
                        put_back.append((deck_eid, o_ent.get("card_id") or self.entities.get(deck_eid, {}).get("card_id", "")))
                if put_back and pend["chosen"]:
                    self.state.mark_deck_bottom(put_back)

        if "GameState.SendChoices" in line:
            if "ChoiceType=TARGET" not in line:
                m_sc = re.search(r'SendChoices\(\) - id=(\d+)', line)
                if m_sc and int(m_sc.group(1)) == getattr(self, "current_choice_id", None):
                    self._maybe_count_discover(int(m_sc.group(1)))
                    self._arm_bottom_tracking()
                self.in_discover_choices = False
                self.current_discover_cids.clear()
                self.current_discover_source_cid = ""
                self.current_discover_source_name = ""
                self.current_assemble_target_eid = None
                self.assemble_half_by_eid.clear()
                if hasattr(self, "current_discover_eids"):
                    self.current_discover_eids.clear()
                self.state.clear_discover_choices()
            if "BE_013t" in line:
                m_chosen = re.search(r'm_chosenEntities\[\d+\]=\[[^\]]*?\bcardId=(BE_013t[12346])\b[^\]]*?player=(\d+)', line, re.I)
                if m_chosen:
                    cid_val = m_chosen.group(1)
                    plr_val = int(m_chosen.group(2))
                    is_friendly = (plr_val == self.state.friendly_id) if self.state.friendly_id > 0 else (plr_val != self.state.opponent_id)
                    self.state.record_cthun_ability(cid_val, is_friendly=is_friendly)

        if "PowerTaskList.DebugDump" in line or "EndCurrentTaskList" in line:
            self.block_source_stack["PTL"].clear()

        if "DebugPrint" not in line:
            return

        # 0.9 C'Thun Yetenek Seçimi ve Kullanımı (BE_013t1..t4, t6 - Wrath, Domain, Glare, Servants)
        # Not: SHOW_ENTITY, SETASIDE veya GRAVEYARD kesinlikle tetiklenmemelidir! Sadece seçilen veya doğrudan oynanan yetenek sayılır.
        if "BE_013t" in line and ("DebugPrintEntitiesChosen" in line or "BLOCK_START BlockType=POWER Entity=[" in line):
            m_cthun_chosen = re.search(r'Entities\[\d+\]=\[[^\]]*?\bcardId=(BE_013t[12346])\b[^\]]*?player=(\d+)', line, re.I)
            m_cthun_cast = re.search(r'BLOCK_START\s+BlockType=POWER\s+Entity=\[[^\]]*?\bcardId=(BE_013t[12346])\b[^\]]*?player=(\d+)', line, re.I)
            m_match = m_cthun_chosen or m_cthun_cast
            if m_match:
                cid_val = m_match.group(1)
                plr_val = int(m_match.group(2))
                is_friendly = (plr_val == self.state.friendly_id) if self.state.friendly_id > 0 else (plr_val != self.state.opponent_id)
                self.state.record_cthun_ability(cid_val, is_friendly=is_friendly)

        # 0.95 Timethief Rafaam Sayaç Takibi (TIME_005 ve TIME_005t1..t9)
        if re.search(r'TIME_005', line, re.I) and "DONT_PICK_FROM_SUBSETS" not in line and "FULL_ENTITY - Creating" not in line:
            m_raf_cid = re.search(r'\bcardId=(TIME_005(?:t\d)?)\b', line, re.I)
            is_valid_raf_line = ("SHOW_ENTITY" in line or "BlockType=POWER" in line or "BlockType=PLAY" in line or "value=PLAY" in line)
            if "Target=" in line:
                t_idx = line.find("Target=")
                m_sub = re.search(r'\bcardId=(TIME_005(?:t\d)?)\b', line[:t_idx], re.I)
                if not m_sub:
                    is_valid_raf_line = False
            if m_raf_cid and is_valid_raf_line:
                r_cid = m_raf_cid.group(1)
                m_plr = re.search(r'\bplayer=(\d+)\b', line, re.I)
                plr_val = int(m_plr.group(1)) if m_plr else None
                if plr_val == self.state.friendly_id and self.state.friendly_id > 0:
                    self.state.record_rafaam_played(r_cid, is_friendly=True)
                elif plr_val == self.state.opponent_id and self.state.opponent_id > 0:
                    # Unpicked Discover / Deck-Discover proxies in SETASIDE are not played cards.
                    if "zone=SETASIDE" not in line:
                        self.state.record_rafaam_played(r_cid, is_friendly=False)
                elif plr_val is None:
                    is_friendly = (getattr(self.state, "active_player_id", 0) == getattr(self.state, "friendly_id", 0))
                    self.state.record_rafaam_played(r_cid, is_friendly=is_friendly)

        # 1.0 Start of Game Kart Algılama (Prince Renathal, Baku, Genn, Malchezaar, Benedictus vb.)
        if "START_OF_GAME" in line or "DECK_RULE_MOD_DECK_SIZE" in line:
            m_scid = re.search(r'\bcardId=(\w+)\b', line)
            m_sname = re.search(r'entityName=([^\]]+?)(?:\s+\w+=|\])', line)
            m_splr = re.search(r'\bplayer=(\d+)\b', line)
            m_seid = re.search(r'\bid=(\d+)\b', line)
            scid = m_scid.group(1) if m_scid else ""
            sname = m_sname.group(1).strip() if m_sname else ""
            splr = int(m_splr.group(1)) if m_splr else 0
            seid = int(m_seid.group(1)) if m_seid else 0
            
            if not scid and seid and seid in self.entities:
                scid = self.entities[seid].get("card_id", "")
            if not sname and seid and seid in self.entities:
                sname = self.entities[seid].get("name", "")
            if not splr and seid and seid in self.entities:
                splr = self.entities[seid].get("controller", 0)

            if sname and ("UNKNOWN ENTITY" in sname.upper() or "cardType=" in sname):
                sname = ""
                
            if splr == self.state.opponent_id or (self.state.opponent_id == 0 and splr > 0 and splr != self.state.friendly_id):
                if seid:
                    sent = self._get_entity(seid)
                    sent["is_start_of_game"] = True
                    if not sent.get("creator_name") and not sent.get("creator_cid"):
                        sent["is_created"] = False
                if scid or sname:
                    self.state.record_opponent_start_of_game(scid, sname)

        # Creator tracking via enclosing BLOCK_START (fallback when CREATOR tag is omitted, e.g. Looping Time)
        _stream = "GS" if "GameState.DebugPrint" in line else "PTL"
        if "BLOCK_START" in line:
            m_bt = re.search(r'BlockType=(\w+)\s+Entity=(?P<ent>.+?)(?=\s+EffectCardId=|\s+EffectIndex=|\s+Target=|$)', line)
            b_info: Dict[str, Any] = {
                "type": m_bt.group(1) if m_bt else "",
                "cid": "",
                "name": "",
                "is_start_of_game": "START_OF_GAME" in line,
            }
            if m_bt:
                b_ent_str = m_bt.group("ent")
                b_eid = self._extract_id(b_ent_str)
                b_cid = self._extract_card_id(b_ent_str) or ""
                b_name = self._extract_entity_name(b_ent_str) or ""
                if b_eid and b_eid in self.entities:
                    b_ent = self.entities[b_eid]
                    b_cid = b_cid or b_ent.get("card_id", "")
                    b_name = b_name or b_ent.get("name", "")
                if (b_cid or b_name) and hasattr(self.state, "_resolve_creator_cid"):
                    res_cid = self.state._resolve_creator_cid(b_cid, b_name)
                    if res_cid:
                        b_cid = res_cid
                        if self.card_db:
                            rinfo = self.card_db.get_by_id(res_cid)
                            if rinfo and rinfo.get("name"):
                                b_name = rinfo["name"]
                b_info["cid"] = b_cid
                b_info["name"] = b_name
                b_info["eid"] = b_eid or 0
                if _stream == "GS":
                    b_type = b_info["type"]
                    b_ctrl = None
                    if b_eid and b_eid in self.entities:
                        b_ctrl = self.entities[b_eid].get("controller")
                    if b_ctrl is None:
                        m_bp = re.search(r'\bplayer=(\d+)\b', b_ent_str)
                        if m_bp:
                            b_ctrl = int(m_bp.group(1))
                    self._mark_companion_block(b_info, b_cid, b_eid, b_ctrl)
                    b_info["ctrl"] = b_ctrl
                    if b_ctrl == self.state.friendly_id and b_type == "TRIGGER" and "TriggerKeyword=SECRET" in line:
                        if b_eid and b_eid not in self.seen_triggered_secret_eids:
                            self.seen_triggered_secret_eids.add(b_eid)
                            self.state.add_player_counter(True, "TOPSTONE_SECRETS_TRIGGERED", 1)
                    if b_ctrl == self.state.friendly_id:
                        if b_type == "PLAY":
                            m_ptgt = re.search(r'\bTarget=(?P<tgt>.+?)(?=\s+SubOption=|\s+TriggerKeyword=|$)', line)
                            if m_ptgt:
                                b_info["target_eid"] = self._extract_id(m_ptgt.group("tgt")) or 0
                            b_ctype = (self.entities.get(b_eid, {}).get("card_type") or "").upper() if b_eid else ""
                            if not b_ctype and b_cid and self.card_db:
                                _bi = self.card_db.get_by_id(b_cid)
                                b_ctype = (_bi.get("type") or "").upper() if _bi else ""
                            if b_ctype == "SPELL":
                                b_info["secret_test"] = "CAST_SPELL"
                                m_stgt = re.search(r'\bTarget=(?P<tgt>.+?)(?=\s+SubOption=|\s+TriggerKeyword=|$)', line)
                                if m_stgt:
                                    tgt_s = m_stgt.group("tgt")
                                    t_eid = self._extract_id(tgt_s)
                                    t_ent = self.entities.get(t_eid, {}) if t_eid else {}
                                    t_ctrl = t_ent.get("controller") or self._extract_player(tgt_s)
                                    m_tz = re.search(r'\bzone=(\w+)', tgt_s)
                                    t_zone = (m_tz.group(1) if m_tz else "") or t_ent.get("zone", "")
                                    t_cid = self._extract_card_id(tgt_s) or t_ent.get("card_id", "") or ""
                                    t_ctype = (t_ent.get("card_type") or "").upper()
                                    if not t_ctype and t_cid and self.card_db:
                                        t_ctype = ((self.card_db.get_by_id(t_cid) or {}).get("type") or "").upper()
                                    b_info["target_friendly"] = bool(
                                        t_ctrl == self.state.friendly_id and t_zone == "PLAY"
                                        and (t_ctype in ("MINION", "HERO") or (t_eid in self.hero_entity_to_player) or t_cid.startswith("HERO_")))
                            elif b_ctype == "MINION":
                                b_info["secret_test"] = "PLAY_MINION"
                        elif b_type == "POWER":
                            b_ctype = (self.entities.get(b_eid, {}).get("card_type") or "").upper() if b_eid else ""
                            if not b_ctype and b_cid and self.card_db:
                                _bi = self.card_db.get_by_id(b_cid)
                                b_ctype = (_bi.get("type") or "").upper() if _bi else ""
                            if b_ctype == "HERO_POWER":
                                b_info["secret_test"] = "HERO_POWER"
                        elif b_type == "ATTACK":
                            m_tgt = re.search(r'\bTarget=(?P<tgt>.+?)(?=\s+SubOption=|\s+TriggerKeyword=|$)', line)
                            if m_tgt:
                                tgt_str = m_tgt.group("tgt")
                                t_eid = self._extract_id(tgt_str)
                                t_ctype = (self.entities.get(t_eid, {}).get("card_type") or "").upper() if t_eid else ""
                                t_cid = self._extract_card_id(tgt_str) or (self.entities.get(t_eid, {}).get("card_id") if t_eid else "") or ""
                                if not t_ctype and t_cid and self.card_db:
                                    _ti = self.card_db.get_by_id(t_cid)
                                    t_ctype = (_ti.get("type") or "").upper() if _ti else ""
                                if t_ctype == "HERO" or t_cid.startswith("HERO_"):
                                    b_info["secret_test"] = "ATTACK_HERO"
                                elif t_ctype == "MINION":
                                    b_info["secret_test"] = "ATTACK_MINION"
            if b_info.get("type") == "GAME_RESET":
                # Duos: oyun tüm durumu baştan gönderir; açık kalmış bloklar (ör. seçim bekleyen bir TRIGGER)
                # yeniden oluşturulan her kartın "yaratıcısı" sanılmasın.
                self.block_source_stack[_stream].clear()
            self.block_source_stack[_stream].append(b_info)
        elif "BLOCK_END" in line:
            if self.block_source_stack[_stream]:
                popped_block = self.block_source_stack[_stream].pop()
                if popped_block.get("has_shatter_combine"):
                    self.pending_shatter_combined_eid[_stream] = None
                if _stream == "GS" and popped_block.get("companion_kind"):
                    self._finish_companion_block(popped_block)
                if _stream == "GS" and popped_block.get("secret_test") and hasattr(self.state, "secret_tracker"):
                    if self.state.secret_tracker.on_player_action(popped_block["secret_test"]):
                        self.state.notify()
        elif "SUB_SPELL_START" in line and "CATAFX_Shattered_Combined" in line:
            m_src = re.search(r'\bSource=(\d+)\b', line)
            if m_src:
                comb_eid = int(m_src.group(1))
                comb_ent = self._get_entity(comb_eid)
                comb_ent["is_shattered"] = True
                comb_ent["is_shatter_combined"] = True
                self.pending_shatter_combined_eid[_stream] = comb_eid
                if self.block_source_stack[_stream]:
                    self.block_source_stack[_stream][-1]["has_shatter_combine"] = True
                    # If the triggering half already had a known card_id, resolve the combined base card right away
                    blk_cid = self.block_source_stack[_stream][-1].get("cid", "")
                    if blk_cid and hasattr(self.state, "get_shatter_base_cid"):
                        base_cid = self.state.get_shatter_base_cid(blk_cid)
                        if base_cid and not comb_ent.get("card_id"):
                            comb_ent["card_id"] = base_cid
                            cinfo = self.card_db.get_by_id(base_cid) if self.card_db else None
                            if cinfo:
                                comb_ent["name"] = cinfo.get("name", base_cid)
                                comb_ent["cost"] = cinfo.get("cost", 0)
                            self.state.reveal_opponent_shatter_sibling(comb_eid, base_cid, is_combined=True)
                            self._sync_opponent_hand_now()

        if "SendChoices" in line or "DebugPrintEntitiesChosen" in line:
            self.in_mulligan_choices = False

        # A resolved choice always closes the Discover helper (safety net if SendChoices was missed)
        if "DebugPrintEntitiesChosen() - id=" in line and getattr(self, "current_choice_id", None) is not None:
            m_ch = re.search(r'\bid=(\d+)\b', line)
            if m_ch and int(m_ch.group(1)) == self.current_choice_id:
                self._maybe_count_discover(self.current_choice_id)
                self._arm_bottom_tracking()
                self.current_choice_id = None
                self.in_discover_choices = False
                self.current_discover_cids.clear()
                if hasattr(self, "current_discover_eids"):
                    self.current_discover_eids.clear()
                self.state.clear_discover_choices()

        # 1.1 Choice Headers (Mulligan & Discover / Choose One)
        if "DebugPrintEntityChoices" in line and "ChoiceType=" in line:
            if "ChoiceType=MULLIGAN" in line:
                m_p = re.search(r'Player=([^\s]+)', line)
                m_id = re.search(r'\bid=(\d+)\b', line)
                m_cnt = re.search(r'CountMax=(\d+)', line)
                pname = m_p.group(1) if m_p else ""
                pid = int(m_id.group(1)) if m_id else 0
                count_max = int(m_cnt.group(1)) if m_cnt else 3

                # Identify friendly mulligan via friendly_name / friendly_tag / friendly_id / UNKNOWN HUMAN PLAYER
                is_friendly = False
                if self.friendly_tag and self.friendly_tag in pname:
                    is_friendly = True
                elif self.state.friendly_name and self.state.friendly_name not in ("Player", "") and self.state.friendly_name in pname:
                    is_friendly = True
                elif self.state.friendly_id > 0 and pid == self.state.friendly_id:
                    is_friendly = True
                elif self.state.opponent_id > 0 and pid == self.state.opponent_id:
                    is_friendly = False
                elif "UNKNOWN HUMAN PLAYER" in pname:
                    is_friendly = False

                self.state.mulligan_active = True
                
                # The Coin kime ait? (CountMax=5 olan oyuncu 2. başlamıştır ve The Coin'e sahiptir)
                if count_max >= 5:
                    if is_friendly:
                        self.state.has_coin = True
                    else:
                        self.state.has_coin = False
                        self.state.opponent_has_coin = True
                elif count_max <= 3:
                    if is_friendly:
                        self.state.has_coin = False
                    else:
                        self.state.has_coin = True

                if is_friendly:
                    self.in_mulligan_choices = True
                    self.in_discover_choices = False
                    self.mulligan_eids.clear()
                    self.mulligan_ordered_eids = []
                    self.state.mulligan_cards.clear()
                else:
                    self.in_mulligan_choices = False
                return
            elif "ChoiceType=GENERAL" in line or "ChoiceType=SEARCH" in line:
                self.in_mulligan_choices = False

                # Yogg-Saron, Tendril veya otomatik rastgele kart seçimlerini filtrele (Oyuncu seçimi değildir)
                line_lower = line.lower()
                if "yogg" in line_lower or "tendril" in line_lower:
                    self.in_discover_choices = False
                    self.current_discover_cids.clear()
                    if hasattr(self, "current_discover_eids"):
                        self.current_discover_eids.clear()
                    self.state.clear_discover_choices()
                    return

                # Whose choice is it? Decide by the Player= name only. (The old "id={friendly_id}" check
                # matched the choice id: player 1 turned opponent choice id=12/13/... into ours.)
                m_cp = re.search(r'Player=(.+?)\s+(?:TaskList|ChoiceType)=', line)
                cp_name = m_cp.group(1).strip() if m_cp else ""
                f_name = self.state.friendly_name if self.state.friendly_name not in ("Player", "") else ""
                is_friendly_choice = False
                if cp_name and self.friendly_tag:
                    is_friendly_choice = cp_name == self.friendly_tag
                elif cp_name and f_name:
                    is_friendly_choice = cp_name.split("#")[0] == f_name
                elif cp_name and "UNKNOWN HUMAN PLAYER" in cp_name:
                    is_friendly_choice = False
                elif getattr(self.state, "active_player_id", 0) > 0 and getattr(self.state, "active_player_id", 0) == getattr(self.state, "friendly_id", 0):
                    # Name unknown: fall back to whose turn it is
                    is_friendly_choice = True

                if is_friendly_choice:
                    m_cid_hdr = re.search(r'\bid=(\d+)\b', line)
                    self.current_choice_id = int(m_cid_hdr.group(1)) if m_cid_hdr else None
                    self.in_discover_choices = True
                    self.current_discover_cids.clear()
                    self.current_discover_eids = []
                    self.current_discover_source_cid = ""
                    self._choice_is_general = "ChoiceType=GENERAL" in line
                elif getattr(self, "current_choice_id", None) is not None or getattr(self, "in_discover_choices", False):
                    # Opponent's choice header while ours is still open: leave our Discover untouched.
                    pass
                else:
                    self.in_discover_choices = False
                    self.current_discover_cids.clear()
                    if hasattr(self, "current_discover_eids"):
                        self.current_discover_eids.clear()
                    self.state.clear_discover_choices()
                return
            elif "ChoiceType=TARGET" in line:
                # Hedef seçimi (Targeting) Discover veya Choose One seçimini kapatmaz
                return
            else:
                self.in_mulligan_choices = False
                self.in_discover_choices = False
                self.current_discover_cids.clear()
                if hasattr(self, "current_discover_eids"):
                    self.current_discover_eids.clear()
                self.state.clear_discover_choices()
                return

        # Discover Source Kontrolü (Yogg-Saron veya Tendril kaynaklı seçimleri filtrele)
        if getattr(self, "in_discover_choices", False) and "Source=" in line:
            m_scid = re.search(r'\bcardId=(\w+)\b', line)
            m_sname = re.search(r'entityName=([^\]]+?)(?:\s+\w+=|\])', line)
            if m_scid:
                self.current_discover_source_cid = m_scid.group(1)
                self._last_choice_source_cid = m_scid.group(1)
            if m_sname:
                self.current_discover_source_name = m_sname.group(1).strip()

            src_lower = line.lower()
            if "yogg" in src_lower or "tendril" in src_lower:
                self.in_discover_choices = False
                self.current_discover_cids.clear()
                if hasattr(self, "current_discover_eids"):
                    self.current_discover_eids.clear()
                self.state.clear_discover_choices()
                return

        # Discover Kart Entity Satırları (Entities[0]=[... cardId=...])
        if getattr(self, "in_discover_choices", False) and "Entities[" in line:
            m_eid = re.search(r'\bid=(\d+)\b', line)
            m_cid = re.search(r'\bcardId=(\w+)\b', line)
            eid_val = int(m_eid.group(1)) if m_eid else None
            cid_val = m_cid.group(1) if m_cid else ""
            if not cid_val and eid_val and eid_val in self.entities:
                cid_val = self.entities[eid_val].get("card_id", "")

            if not hasattr(self, "current_discover_eids"):
                self.current_discover_eids = []
            if eid_val and eid_val not in self.current_discover_eids:
                self.current_discover_eids.append(eid_val)

            if cid_val:
                if not self._is_discoverable_card(cid_val):
                    return
                is_asm_choice = bool(eid_val and eid_val in getattr(self, "assemble_half_by_eid", {}))
                if is_asm_choice or cid_val not in self.current_discover_cids:
                    self.current_discover_cids.append(cid_val)
                    ctx = self._build_discover_context()
                    self.state.set_discover_choices(self.current_discover_cids, source_cid=self.current_discover_source_cid, context=ctx)
            return

        # Mulligan entity satırları (Entities[0]=... id=12, Entities[4]=The Coin id=72)
        if getattr(self, "in_mulligan_choices", False) and "Entities[" in line:
            m_eid = re.search(r'\bid=(\d+)\b', line)
            m_cid = re.search(r'\bcardId=(\w+)\b', line)
            m_zone = re.search(r'\bzone=(\w+)\b', line)
            m_pos = re.search(r'\bzonePos=(\d+)\b', line)
            m_plr = re.search(r'\bplayer=(\d+)\b', line)
            if m_eid:
                eid_val = int(m_eid.group(1))
                # Starting Hero entities (HERO_01..HERO_11 / HERO_SKINS) are never mulligan hand cards,
                # whereas playable Hero Cards (e.g. Deathwing, Worldbreaker CATA_190h, Reno WW_0700) ARE!
                if eid_val in self.hero_entity_to_player:
                    return
                cid_val = m_cid.group(1) if m_cid else ""
                ent_existing = self.entities.get(eid_val, {})
                eff_mull_cid = cid_val or ent_existing.get("card_id", "")
                if eff_mull_cid.startswith("HERO_"):
                    return
                if ent_existing.get("card_type") == "HERO":
                    cinfo_chk = self.card_db.get_by_id(eff_mull_cid) if (eff_mull_cid and self.card_db) else None
                    is_starting_hero = (
                        not eff_mull_cid
                        or (cinfo_chk and (cinfo_chk.get("set") in ("HERO_SKINS", "BASIC", "VANILLA", "LEGACY", "CORE") or cinfo_chk.get("rarity") == "FREE" or not cinfo_chk.get("collectible", False)))
                    )
                    if is_starting_hero:
                        return
                self.mulligan_eids.add(eid_val)
                zone_val = m_zone.group(1) if m_zone else "HAND"
                pos_val = int(m_pos.group(1)) if m_pos else 5
                plr_val = int(m_plr.group(1)) if m_plr else (self.state.friendly_id or 1)
                m_slot = re.search(r'Entities\[(\d+)\]=', line)
                
                is_coin = "The Coin" in line or "COIN" in line or eff_mull_cid in ("GAME_005", "TIME_EVENT_COIN", "TTN_COIN2", "CORE_CS2_036")
                if is_coin:
                    self.state.has_coin = True
                    coin_cid = eff_mull_cid or "GAME_005"
                    ent = self._get_entity(eid_val)
                    ent["card_id"] = coin_cid
                    ent["name"] = "The Coin"
                    ent["controller"] = self.state.friendly_id or plr_val
                    ent["zone"] = "HAND"
                    ent["zone_position"] = pos_val
                    ent["card_type"] = "SPELL"
                    ent["cost"] = 0
                    ent["is_created"] = True
                    self.state.friendly_card_added_to_hand(eid_val, coin_cid, is_created=True)
                else:
                    if not hasattr(self, "mulligan_ordered_eids"):
                        self.mulligan_ordered_eids = []
                    slot_idx = int(m_slot.group(1)) if m_slot else len(self.mulligan_ordered_eids)
                    while len(self.mulligan_ordered_eids) <= slot_idx:
                        self.mulligan_ordered_eids.append(0)
                    self.mulligan_ordered_eids[slot_idx] = eid_val
                    cid_val = eff_mull_cid
                    if cid_val:
                        self.state.set_mulligan_card_at(slot_idx, cid_val)
                        ent = self._get_entity(eid_val)
                        ent["card_id"] = cid_val
                        ent["controller"] = self.state.friendly_id or plr_val
                        ent["zone"] = "HAND"
                        ent["zone_position"] = pos_val or (slot_idx + 1)
                        self.state.friendly_card_added_to_hand(eid_val, cid_val, is_created=False)
            return

        # 1.2 Girintili Tag Satırları (FULL_ENTITY altındaki tag=CONTROLLER, tag=ZONE vb.)
        if ("    tag=" in line or "        tag=" in line) and self.current_entity_id:
            m_tag_sub = re.search(r'tag=(?P<tag>\w+)\s+value=(?P<val>\w+)', line)
            if m_tag_sub:
                stag = m_tag_sub.group("tag")
                sval = m_tag_sub.group("val")
                ent = self._get_entity(self.current_entity_id)
                if stag in ("937", "FORMAT_TYPE"):
                    fmt_map = {"1": "WILD", "2": "STANDARD", "3": "CLASSIC", "4": "TWIST", 
                               "FT_WILD": "WILD", "FT_STANDARD": "STANDARD", "FT_CLASSIC": "CLASSIC", "FT_TWIST": "TWIST"}
                    self.state.game_format = fmt_map.get(str(sval), "STANDARD")
                    print(f"[Format] Oyun formatı algılandı: {self.state.game_format}")
                elif stag == "CONTROLLER":
                    try:
                        c_val = int(sval)
                        ent["controller"] = c_val
                        if "PowerTaskList." not in line:
                            if ent.get("zone") == "PLAY":
                                self._maybe_record_friendly_summon(self.current_entity_id)
                            elif ent.get("zone") == "DECK":
                                self._maybe_record_plague(self.current_entity_id)
                        if ent.get("zone") == "HAND":
                            if c_val == self.state.friendly_id:
                                cid_val = ent.get("card_id", "")
                                if cid_val and not cid_val.startswith("HERO_"):
                                    self.state.friendly_card_added_to_hand(self.current_entity_id, cid_val, is_created=False)
                                self._sync_friendly_hand_now()
                            elif c_val == self.state.opponent_id:
                                # PowerTaskList repeats the game-start FULL_ENTITY block after GameState already
                                # dealt the cards: an opening-hand card must not come back as a "created" card.
                                already_in_hand = any(h.get("entity_id") == self.current_entity_id for h in self.state.opponent_hand_cards)
                                if "PowerTaskList." not in line and not already_in_hand:
                                    cid_val = ent.get("card_id", "")
                                    created = not (self.state.mulligan_active or self.state.turn <= 0)
                                    ent["is_created"] = created
                                    self.state.opponent_card_added_to_hand(self.current_entity_id, self.state.turn, is_created=created, card_id=cid_val)
                                    self._sync_opponent_hand_now()
                        elif ent.get("zone") == "DECK":
                            if c_val == self.state.friendly_id and not ent.get("card_id") and "PowerTaskList." not in line:
                                self._identify_hidden_card_from_opponent(self.current_entity_id, ent)
                            self._sync_deck_counts_now()
                    except ValueError:
                        pass
                elif stag == "COST":
                    try:
                        parsed_cost = int(sval)
                        ent["cost"] = parsed_cost
                        if (
                            "PowerTaskList." not in line
                            and self.card_db
                            and not getattr(self.state, "_is_backfill", False)
                        ):
                            cid_now = ent.get("card_id")
                            if cid_now:
                                cinfo_now = self.card_db.get_by_id(cid_now)
                                if cinfo_now is not None and cinfo_now.get("cost") is not None:
                                    if int(cinfo_now["cost"]) != parsed_cost:
                                        if hasattr(self.card_db, "check_for_update_in_background"):
                                            self.card_db.check_for_update_in_background(min_interval_sec=600.0)
                    except ValueError:
                        pass
                elif stag == "CARDTYPE":
                    ent["card_type"] = sval
                elif stag == "ATK":
                    try: ent["atk"] = int(sval)
                    except ValueError: pass
                elif stag == "HEALTH":
                    try: ent["health"] = int(sval)
                    except ValueError: pass
                elif stag == "DAMAGE":
                    if "PowerTaskList." not in line:
                        try: ent["damage"] = int(sval)
                        except ValueError: pass
                elif stag == "ARMOR":
                    try:
                        ent["armor"] = int(sval)
                        if "PowerTaskList." not in line:
                            ent["gs_armor"] = int(sval)
                    except ValueError: pass
                elif stag == "EXHAUSTED":
                    ent["exhausted"] = (sval in ("1", 1, True, "True"))
                elif stag == "TAUNT":
                    ent["taunt"] = (sval in ("1", 1, True, "True"))
                elif stag == "DIVINE_SHIELD":
                    ent["divine_shield"] = (sval in ("1", 1, True, "True"))
                elif stag == "MAIN_HAND_WEAPON_ENTITY":
                    try:
                        w_eid = int(sval)
                        if ent.get("controller") == self.state.friendly_id:
                            self.friendly_weapon_eid = w_eid if w_eid > 0 else None
                        elif ent.get("controller") == self.state.opponent_id:
                            self.opponent_weapon_eid = w_eid if w_eid > 0 else None
                    except Exception as _e:
                        log_exception("power_parser.parse_line", _e)
                elif stag == "GAME_SEED":
                    if sval and str(sval) != "0":
                        self.state.current_game_seed = str(sval)
                elif stag == "SHATTERED":
                    if sval in ("1", 1, True, "True"):
                        ent["is_shattered"] = True
                        ent["is_created"] = True
                        _grp = int(ent.get("shatter_group_id", 0) or 0)
                        if not _grp:
                            for _blk in reversed(self.block_source_stack.get(_stream, [])):
                                if _blk.get("eid"):
                                    _grp = int(_blk["eid"])
                                    break
                        if _grp and self.current_entity_id:
                            ent["shatter_group_id"] = _grp
                            self.shatter_groups.setdefault(_grp, set()).add(self.current_entity_id)
                        if ent.get("zone") == "HAND" and ent.get("controller") == self.state.opponent_id:
                            self._sync_opponent_hand_now()
                elif stag in ("QUEST", "SIGIL", "OBJECTIVE", "SIDEQUEST", "QUESTLINE"):
                    if sval in ("1", 1, True, "True"):
                        ent["is_non_secret_zone"] = True
                        if self.current_entity_id and hasattr(self.state, "secret_tracker"):
                            self.state.secret_tracker.on_secret_removed(self.current_entity_id)
                elif stag == "CLASS":
                    ent["card_class"] = sval
                    if ent.get("zone") == "SECRET" and not ent.get("is_non_secret_zone") and ent.get("controller") == self.state.opponent_id and self.current_entity_id:
                        if hasattr(self.state, "secret_tracker"):
                            _fmt = getattr(self.state, "game_format", "STANDARD") or "STANDARD"
                            self.state.secret_tracker.on_secret_added(
                                self.current_entity_id, sval, game_format=_fmt, turn=self.state.turn, known_cid=ent.get("card_id", "")
                            )
                            self.state.notify()
                elif stag == "ZONE":
                    if "PowerTaskList." in line:
                        return
                    old_zone = ent.get("zone")
                    ent["zone"] = sval
                    ctrl = ent.get("controller") or self.current_player_pid
                    cid_val = ent.get("card_id", "")
                    if sval == "PLAY" and old_zone != "PLAY":
                        self._maybe_record_friendly_summon(self.current_entity_id)
                    elif sval == "DECK" and old_zone != "DECK":
                        self._maybe_record_plague(self.current_entity_id)
                    if ent.get("card_type") == "WEAPON":
                        if sval == "PLAY":
                            if ctrl == self.state.friendly_id:
                                self.friendly_weapon_eid = self.current_entity_id
                            elif ctrl == self.state.opponent_id:
                                self.opponent_weapon_eid = self.current_entity_id
                        elif sval in ("GRAVEYARD", "SETASIDE", "REMOVEDFROMGAME"):
                            if self.current_entity_id == self.friendly_weapon_eid:
                                self.friendly_weapon_eid = None
                            elif self.current_entity_id == self.opponent_weapon_eid:
                                self.opponent_weapon_eid = None
                    if ctrl == self.state.friendly_id:
                        if sval == "HAND" and old_zone != "HAND":
                            is_coin = "COIN" in (cid_val or "").upper() or ent.get("name") == "The Coin"
                            is_in_deck = bool(cid_val and self.state.initial_deck and (
                                cid_val in self.state.initial_deck or 
                                ("CORE_" + cid_val) in self.state.initial_deck or 
                                cid_val.replace("CORE_", "") in self.state.initial_deck
                            ))
                            if is_coin:
                                is_created = True
                            elif ent.get("was_discover") or ent.get("is_created") or old_zone in ("SETASIDE", "GRAVEYARD"):
                                is_created = True
                            elif is_in_deck:
                                is_created = False
                            else:
                                is_created = old_zone == "UNKNOWN"
                            
                            ent["is_created"] = is_created
                            if cid_val:
                                self.state.friendly_card_added_to_hand(self.current_entity_id, cid_val, is_created=is_created)
                                if old_zone == "DECK" and not self.state.mulligan_active:
                                    self._mark_card_drawn(self.current_entity_id, cid_val)
                            self._sync_friendly_hand_now()
                        elif sval == "DECK" and old_zone != "DECK":
                            if self.current_entity_id:
                                self.seen_friendly_draw_entities.discard(self.current_entity_id)
                            if old_zone == "HAND":
                                self.state.friendly_card_removed_from_hand(self.current_entity_id, sval, cid_val)
                                if cid_val:
                                    self.state.card_returned_to_deck(
                                        cid_val, is_created=bool(ent.get("is_created")), entity_id=self.current_entity_id,
                                        to_bottom=(not self.state.mulligan_active and self._source_puts_on_bottom(line, ent)))
                                self._sync_friendly_hand_now()
                            elif cid_val and self.state.turn > 0 and not self.state.mulligan_active:
                                cinfo_dk = self.card_db.get_by_id(cid_val) if self.card_db else None
                                dk_type = ((cinfo_dk.get("type") if cinfo_dk else "") or ent.get("card_type") or "").upper()
                                if dk_type not in ("ENCHANTMENT", "HERO_POWER", "GAME_MODE_BUTTON", "INVALID"):
                                    self.state.friendly_card_shuffled_to_deck(self.current_entity_id, cid_val, is_created=True,
                                                                              to_bottom=self._source_puts_on_bottom(line, ent))
                            self._sync_deck_counts_now()
                        elif old_zone == "HAND" and sval != "HAND":
                            self.state.friendly_card_removed_from_hand(self.current_entity_id, sval, cid_val)
                            self._sync_friendly_hand_now()
                        elif old_zone == "DECK" and sval != "DECK":
                            if cid_val and (not self.state.mulligan_active or sval in ("SETASIDE", "REMOVEDFROMGAME")):
                                self._mark_card_drawn(
                                    self.current_entity_id,
                                    cid_val,
                                    counts_as_draw=(sval not in ("SETASIDE", "REMOVEDFROMGAME")),
                                )
                                if sval == "GRAVEYARD" and not self.state.mulligan_active:
                                    self.state.record_overdrawn_card(
                                        cid_val, is_friendly=True, name=ent.get("name", ""),
                                        subtract_deck=False, entity_id=self.current_entity_id,
                                    )
                    elif ctrl == self.state.opponent_id:
                        if sval == "PLAY" and not self._is_hidden_dark_gift_card(cid_val, ent):
                            ent["was_in_play"] = True
                        if sval == "HAND" and old_zone != "HAND":
                            is_created = self._is_opponent_card_created(ent, old_zone, cid_val)
                            ent["is_created"] = is_created
                            pos = ent.get("zone_position", 0)
                            is_coin = ((self.state.turn <= 1 or self.state.mulligan_active) and pos == 5 and not getattr(self.state, "has_coin", False)) or ("COIN" in (cid_val or "").upper())
                            if is_coin:
                                self.opponent_coin_eid = self.current_entity_id
                            is_sog_hidden = (
                                (bool(ent.get("is_start_of_game")) or self._in_start_of_game_block(_stream))
                                and not ent.get("was_in_play")
                                and not is_created
                            )
                            self.state.opponent_card_added_to_hand(
                                self.current_entity_id,
                                self.state.turn,
                                is_created,
                                is_coin=is_coin,
                                card_id="" if is_sog_hidden else cid_val,
                                creator_name=ent.get("creator_name", ""),
                                creator_cid=ent.get("creator_cid", ""),
                                is_shattered=bool(ent.get("is_shattered", False)),
                                shatter_group_id=int(ent.get("shatter_group_id", 0) or 0),
                            )
                            if old_zone == "DECK":
                                self.state.remove_opponent_deck_card(self.current_entity_id)
                            self._sync_opponent_hand_now()
                        elif old_zone == "HAND" and sval != "HAND":
                            if self.current_entity_id == getattr(self, "opponent_coin_eid", None):
                                self.opponent_coin_eid = None
                            self.state.opponent_card_removed_from_hand(self.current_entity_id)
                            self._sync_opponent_hand_now()
                            if sval in ("PLAY", "SECRET") and cid_val:
                                cinfo = self.card_db.get_by_id(cid_val) if self.card_db else None
                                if self._is_real_playable_card(cid_val, cinfo):
                                    self._record_opponent_play_replay(self.current_entity_id, cid_val, cinfo)
                                    cid_lower = cid_val.lower()
                                    if cid_lower in ("be_013t1", "be_013t2", "be_013t3", "be_013t4", "be_013t6"):
                                        self.state.record_cthun_ability(cid_val, is_friendly=False)
                                    elif cid_lower.startswith("time_005"):
                                        self.state.record_rafaam_played(cid_val, is_friendly=False)
                                    elif cid_lower in ("dmf_254t3", "dmf_254t4", "dmf_254t5", "dmf_254t7"):
                                        self.state.record_shattered_cthun_piece(cid_val, is_friendly=False)
                        elif sval == "DECK" and cid_val:
                            cr_name = ent.get("creator_name", "")
                            is_sog_reveal = (
                                (bool(ent.get("is_start_of_game")) or self._is_start_of_game_card(cid_val) or self._in_start_of_game_block(_stream))
                                and not cr_name
                                and not ent.get("creator_cid")
                                and old_zone in ("DECK", None, "")
                            )
                            if not is_sog_reveal:
                                self.state.record_opponent_deck_card(self.current_entity_id, cid_val, creator_name=cr_name)
                        elif sval == "GRAVEYARD":
                            if self.current_entity_id == getattr(self, "opponent_coin_eid", None):
                                self.opponent_coin_eid = None
                            self.state.opponent_card_removed_from_hand(self.current_entity_id)
                            self._sync_opponent_hand_now()
                            # Ignore SETASIDE -> GRAVEYARD unpicked Discover options and hidden Dark Gift spells.
                            if cid_val and old_zone == "PLAY" and not self._is_hidden_dark_gift_card(cid_val, ent):
                                cinfo = self.card_db.get_by_id(cid_val) if self.card_db else None
                                ctype = cinfo.get("type", "") if cinfo else ent.get("card_type", "")
                                if ctype == "MINION":
                                    self.state.record_opponent_minion_died(self.current_entity_id, cid_val, self.state.turn)
                                elif ctype == "SPELL":
                                    self.state.record_opponent_spell_cast(self.current_entity_id, cid_val, self.state.turn)
                        elif sval in ("DECK", "SETASIDE"):
                            if self.current_entity_id == getattr(self, "opponent_coin_eid", None):
                                self.opponent_coin_eid = None
                            self.state.opponent_card_removed_from_hand(self.current_entity_id)
                            self._sync_opponent_hand_now()
                        if hasattr(self.state, "secret_tracker") and self.current_entity_id:
                            if sval == "SECRET" and old_zone != "SECRET" and not ent.get("is_non_secret_zone"):
                                _sc_info = self.card_db.get_by_id(cid_val) if (cid_val and self.card_db) else None
                                _sec_cls = ent.get("card_class") or (_sc_info.get("cardClass") if _sc_info else "") or getattr(self.state, "opponent_class", "") or "MAGE"
                                _fmt = getattr(self.state, "game_format", "STANDARD") or "STANDARD"
                                self.state.secret_tracker.on_secret_added(
                                    self.current_entity_id, _sec_cls, game_format=_fmt, turn=self.state.turn, known_cid=cid_val or ""
                                )
                                self.state.notify()
                            elif old_zone == "SECRET" and sval != "SECRET":
                                self.state.secret_tracker.on_secret_removed(self.current_entity_id, revealed_cid=cid_val or "")
                                self.state.notify()

                    self._sync_deck_counts_now()
                elif stag == "WAS_DISCOVER_OPTION":
                    if sval == "1":
                        ent["was_discover"] = True
                        ent["is_created"] = True
                elif stag == "ZONE_POSITION":
                    try:
                        pos = int(sval)
                        ent["zone_position"] = pos
                        ctrl = ent.get("controller")
                        if ctrl == self.state.opponent_id:
                            if pos == 5 and (self.state.turn <= 1 or self.state.mulligan_active) and not getattr(self.state, "has_coin", False):
                                self.opponent_coin_eid = self.current_entity_id
                            self._sync_opponent_hand_now()
                        elif ctrl == self.state.friendly_id:
                            self._sync_friendly_hand_now()
                    except ValueError:
                        pass
                elif stag == "CARDTYPE":
                    ent["card_type"] = sval
                elif stag == "DARK_GIFT_ENTITY":
                    try:
                        gift_eid = int(sval)
                        ctrl = ent.get("controller") or self.current_player_pid
                        # For opponent cards, only record Dark Gift once the card is publicly on board (PLAY).
                        if ctrl == self.state.opponent_id:
                            if ent.get("zone") == "PLAY":
                                gift_ent = self._get_entity(gift_eid)
                                gift_cid = gift_ent.get("card_id", "")
                                if gift_cid:
                                    cinfo = self.card_db.get_by_id(gift_cid) if self.card_db else None
                                    g_name = cinfo.get("name", gift_cid) if cinfo else gift_cid
                                    ent["dark_gift_eid"] = gift_eid
                                    ent["dark_gift_cid"] = gift_cid
                                    ent["dark_gift_name"] = g_name
                                    self.state.record_opponent_dark_gift(gift_eid, gift_cid, name=g_name, target_eid=self.current_entity_id)
                        else:
                            ent["dark_gift_eid"] = gift_eid
                            gift_ent = self._get_entity(gift_eid)
                            gift_cid = gift_ent.get("card_id", "")
                            if gift_cid:
                                cinfo = self.card_db.get_by_id(gift_cid) if self.card_db else None
                                g_name = cinfo.get("name", gift_cid) if cinfo else gift_cid
                                ent["dark_gift_cid"] = gift_cid
                                ent["dark_gift_name"] = g_name
                            if getattr(self, "in_discover_choices", False) and self.current_discover_cids:
                                ctx = self._build_discover_context()
                                self.state.set_discover_choices(self.current_discover_cids, source_cid=getattr(self, "current_discover_source_cid", ""), context=ctx)
                    except ValueError:
                        pass
                elif stag == "ATTACHED":
                    try:
                        target_eid = int(sval)
                        target_ent = self._get_entity(target_eid)
                        cid_self = ent.get("card_id", "")
                        if cid_self and self._is_hidden_dark_gift_card(cid_self, ent):
                            if target_ent.get("controller") == self.state.opponent_id:
                                if target_ent.get("zone") == "PLAY":
                                    cinfo = self.card_db.get_by_id(cid_self) if self.card_db else None
                                    g_name = cinfo.get("name", cid_self) if cinfo else cid_self
                                    target_ent["dark_gift_cid"] = cid_self
                                    target_ent["dark_gift_name"] = g_name
                                    self.state.record_opponent_dark_gift(self.current_entity_id, cid_self, name=g_name, target_eid=target_eid)
                            else:
                                cinfo = self.card_db.get_by_id(cid_self) if self.card_db else None
                                g_name = cinfo.get("name", cid_self) if cinfo else cid_self
                                target_ent["dark_gift_cid"] = cid_self
                                target_ent["dark_gift_name"] = g_name
                    except ValueError:
                        pass
                elif stag in ("CREATOR", "DISPLAYED_CREATOR", "CREATOR_DBID"):
                    self._apply_creator_tag(ent, stag, sval)
                elif stag == "COPIED_FROM_ENTITY_ID":
                    self._apply_copied_from_entity(ent, sval)
                elif stag == "IS_NIGHTMARE_BONUS":
                    if sval == "1":
                        ent["is_nightmare_bonus"] = True
                elif stag == "START_OF_GAME_KEYWORD":
                    if sval == "1":
                        ent["is_start_of_game"] = True
                        if ent.get("controller") == self.state.opponent_id and not ent.get("was_in_play"):
                            if ent.get("card_id") or ent.get("name"):
                                self.state.record_opponent_start_of_game(ent.get("card_id", ""), ent.get("name", ""))
                            self.state.remove_opponent_deck_card(self.current_entity_id)
                            self.state.clear_opponent_hand_card_identity(self.current_entity_id)
                elif stag == "HERO_ENTITY" and self.current_player_pid:
                    self.hero_entity_to_player[int(sval)] = self.current_player_pid
            return

        # 2. PlayerID ve Oyuncu İsmi Tanımı (GameState.DebugPrintGame)
        if "GameType=" in line:
            m_gt = re.search(r'GameType=(GT_[A-Z0-9_]+)', line)
            if m_gt:
                gt = m_gt.group(1)
                self.state.set_game_type(gt)
            return

        if "ScenarioID=" in line and "DebugPrintGame" in line:
            m_sc = re.search(r'ScenarioID=(\d+)', line)
            if m_sc:
                self.state.brawl_scenario_id = int(m_sc.group(1))
            return

        if "FormatType=" in line:
            m_ft = re.search(r'FormatType=(FT_[A-Z0-9_]+)', line)
            if m_ft:
                ft = m_ft.group(1)
                fmt_map = {
                    "FT_STANDARD": "STANDARD",
                    "FT_WILD": "WILD",
                    "FT_CLASSIC": "CLASSIC",
                    "FT_TWIST": "TWIST"
                }
                if ft in fmt_map and not getattr(self.state, "is_brawl", False):
                    self.state.game_format = fmt_map[ft]
            return

        if "PlayerID=" in line and "PlayerName=" in line:
            m_gp = self.re_game_player.search(line)
            if m_gp:
                prev_fid, prev_oid = self.state.friendly_id, self.state.opponent_id
                pid = int(m_gp.group("pid"))
                pname = m_gp.group("pname").strip()
                if not hasattr(self, "player_names_by_pid"):
                    self.player_names_by_pid = {}
                if pname and "UNKNOWN HUMAN PLAYER" not in pname:
                    self.player_names_by_pid[pid] = pname
                if "UNKNOWN HUMAN PLAYER" in pname:
                    self.state.opponent_id = pid
                    # Duos'ta oyuncu 3/4 olabilir: isimli (bizim) pid zaten görüldüyse onu kullan
                    _named = [p for p in self.player_names_by_pid if p != pid]
                    self.state.friendly_id = _named[0] if _named else (1 if pid == 2 else 2)
                    self._friendly_pid_guessed = not _named
                    known_f = self.player_names_by_pid.get(self.state.friendly_id, "")
                    if known_f:
                        self.friendly_tag = known_f
                        self.state.friendly_name = known_f.split('#')[0]
                        if self.state.opponent_name == self.state.friendly_name:
                            self.state.opponent_name = "Opponent"
                elif pname:
                    if getattr(self, "_friendly_pid_guessed", False) and pid != self.state.opponent_id:
                        self.state.friendly_id = pid
                        self._friendly_pid_guessed = False
                    if self.state.friendly_id == pid:
                        self.friendly_tag = pname
                        self.state.friendly_name = pname.split('#')[0]
                    elif self.state.opponent_id == pid:
                        self.state.opponent_name = pname.split('#')[0]
                    elif self.state.friendly_id == 0:
                        # Player 1 often logs before Player 2 (UNKNOWN HUMAN PLAYER); store provisionally
                        self.state.opponent_name = pname.split('#')[0]
                if (prev_fid or prev_oid) and (self.state.friendly_id, self.state.opponent_id) != (prev_fid, prev_oid):
                    self._sync_friendly_hand_now()
                    self._sync_opponent_hand_now()
                self.state.notify()
            return

        # 3. Player Tanımı ve Hero Entity Bağlantısı
        m_plr = self.re_player.search(line)
        if m_plr:
            eid = int(m_plr.group("eid"))
            pid = int(m_plr.group("pid"))
            self.current_player_pid = pid
            ent = self._get_entity(eid)
            ent["player_id"] = pid
            
            return

        if "tag=HERO_ENTITY" in line and self.current_player_pid:
            m_val = re.search(r'value=(\d+)', line)
            if m_val:
                self.hero_entity_to_player[int(m_val.group(1))] = self.current_player_pid
            return

        # 4. FULL_ENTITY (Kahraman tespiti ve Varlık Başlangıcı)
        m_full = self.re_full_update.search(line)
        if m_full:
            estr = m_full.group("entity")
            cid = m_full.group("card_id") or ""
            eid = int(m_full.group("cid_eid")) if m_full.group("cid_eid") else self._extract_id(estr)
            plr = self.hero_entity_to_player.get(eid) or self._extract_player(estr)
            
            if eid:
                self.current_entity_id = eid
                ent = self._get_entity(eid)
                if cid:
                    ent["card_id"] = cid
                    if cid == "GBL_003e":
                        self._count_godfrey_return(ent)
                    cinfo = self.card_db.get_by_id(cid) if self.card_db else None
                    if not cinfo and self.card_db and hasattr(self.card_db, "refresh_in_background_if_stale"):
                        now_ts = time.time()
                        if now_ts - getattr(self, "_last_patch_refresh", 0.0) > 1800.0:
                            self._last_patch_refresh = now_ts
                            self.card_db.refresh_in_background_if_stale(max_age_hours=0.0)
                    if cinfo:
                        if not ent.get("name"):
                            ent["name"] = cinfo.get("name", "")
                        if "cost" not in ent:
                            ent["cost"] = cinfo.get("cost", 0)
                        if not ent.get("card_type"):
                            ent["card_type"] = cinfo.get("type", "")
                if plr:
                    ent["controller"] = plr
                else:
                    plr = ent.get("controller", 0)
                if "Creating ID=" in line and "GameState.DebugPrint" in line and not ent.get("creator_cid") and not ent.get("creator_name"):
                    _blk_stack = self.block_source_stack.get("GS", [])
                    for blk in reversed(_blk_stack):
                        if blk.get("type") in ("TRIGGER", "POWER", "PLAY") and (blk.get("cid") or blk.get("name")):
                            ent["creator_cid"] = blk.get("cid", "")
                            ent["creator_name"] = blk.get("name", "")
                            ent["is_created"] = True
                            break
                if "Creating ID=" in line and "GameState.DebugPrint" in line and cid:
                    self._collect_companion_entity(eid, cid)

                if getattr(self, "in_discover_choices", False) and hasattr(self, "current_discover_eids") and eid in self.current_discover_eids and cid:
                    if self._is_discoverable_card(cid) and cid not in self.current_discover_cids:
                        self.current_discover_cids.append(cid)
                        ctx = self._build_discover_context()
                        self.state.set_discover_choices(self.current_discover_cids, source_cid=getattr(self, "current_discover_source_cid", ""), context=ctx)

                # If an entity in ZONE=SECRET is revealed as a non-Secret (Paladin Aura, Quest, Sigil, Objective), remove it from SecretTracker
                if cid and eid and plr == self.state.opponent_id and hasattr(self.state, "secret_tracker"):
                    if ent.get("zone") == "SECRET" or eid in self.state.secret_tracker.active_secrets:
                        self.state.secret_tracker.reject_if_not_secret(eid, cid)
                        if not self.state.secret_tracker.is_actual_secret_card(cid):
                            ent["is_non_secret_zone"] = True
                            self.state.notify()

                # Shatter re-combine & sibling reveal:
                # 1) When two Shattered halves re-combine (CATAFX_Shattered_Combined), Hearthstone reveals the consumed half
                #    via SHOW_ENTITY (e.g. CATA_479t2 -> GRAVEYARD). Map it to the combined base card (CATA_479) and reveal!
                # 2) Otherwise, when opponent plays one Shattered half (e.g. CATA_134t), reveal its sibling half (CATA_134t2) in hand.
                if cid and plr == self.state.opponent_id:
                    _comb_eid = self.pending_shatter_combined_eid.get(_stream)
                    _base_cid = self.state.get_shatter_base_cid(cid) if hasattr(self.state, "get_shatter_base_cid") else ""
                    if _comb_eid and _base_cid:
                        comb_ent = self.entities.get(_comb_eid)
                        if comb_ent and comb_ent.get("controller") == self.state.opponent_id and not comb_ent.get("card_id"):
                            comb_ent["card_id"] = _base_cid
                            comb_ent["is_shattered"] = True
                            comb_ent["is_shatter_combined"] = True
                            base_info = self.card_db.get_by_id(_base_cid) if self.card_db else None
                            if base_info:
                                comb_ent["name"] = base_info.get("name", _base_cid)
                                comb_ent["cost"] = base_info.get("cost", 0)
                            self.state.reveal_opponent_shatter_sibling(_comb_eid, _base_cid, is_combined=True)
                            self._sync_opponent_hand_now()
                        self.pending_shatter_combined_eid[_stream] = None
                    elif hasattr(self.state, "get_shatter_sibling_cid"):
                        sib_cid = self.state.get_shatter_sibling_cid(cid)
                        if sib_cid:
                            _grp = int(ent.get("shatter_group_id", 0) or ent.get("creator_eid", 0) or 0)
                            cand_eids = list(self.shatter_groups.get(_grp, set())) if _grp else []
                            if not cand_eids:
                                # Fallback: find any unrevealed shattered half currently in opponent's hand
                                cand_eids = [
                                    oeid for oeid, oent in self.entities.items()
                                    if oeid != eid
                                    and oent.get("controller") == self.state.opponent_id
                                    and oent.get("zone") == "HAND"
                                    and oent.get("is_shattered")
                                    and not oent.get("is_shatter_combined")
                                    and not oent.get("card_id")
                                ]
                            for sib_eid in cand_eids:
                                if sib_eid == eid:
                                    continue
                                sib_ent = self.entities.get(sib_eid)
                                if sib_ent and sib_ent.get("zone") == "HAND" and not sib_ent.get("card_id"):
                                    sib_ent["card_id"] = sib_cid
                                    sib_ent["is_shattered"] = True
                                    sib_info = self.card_db.get_by_id(sib_cid) if self.card_db else None
                                    if sib_info:
                                        sib_ent["name"] = sib_info.get("name", sib_cid)
                                        sib_ent["cost"] = sib_info.get("cost", 0)
                                    self.state.reveal_opponent_shatter_sibling(sib_eid, sib_cid)
                                    self._sync_opponent_hand_now()
                                    break
                
            if cid.startswith("HERO_"):
                cinfo = self.card_db.get_by_id(cid)
                if cinfo and cinfo.get("type") == "HERO":
                    hero_data = {
                        "name": cinfo.get("name", "Hero"),
                        "card_id": cid,
                        "class": cinfo.get("cardClass", "UNKNOWN")
                    }
                    if not self._is_real_hero_entity(eid, plr, estr):
                        pass
                    elif plr and plr == self.state.friendly_id and self.state.friendly_id > 0:
                        self.state.friendly_hero = hero_data
                        self.state.notify()
                        self._validate_and_realign_friendly_deck()
                    elif plr and plr == self.state.opponent_id and self.state.opponent_id > 0:
                        self.state.update_opponent_hero(hero_data)
            return

        # 5. SHOW_ENTITY (Kart Çekimi veya Rakibin Kart Oynaması)
        m_show = self.re_show.search(line)
        if m_show:
            estr = m_show.group("entity")
            cid = m_show.group("card_id") or ""
            eid = self._extract_id(estr)
            plr = self._extract_player(estr)

            if eid:
                self.current_entity_id = eid
                ent = self._get_entity(eid)
                if cid:
                    ent["card_id"] = cid
                    cinfo = self.card_db.get_by_id(cid) if self.card_db else None
                    if not cinfo and self.card_db and hasattr(self.card_db, "refresh_in_background_if_stale"):
                        now_ts = time.time()
                        if now_ts - getattr(self, "_last_patch_refresh", 0.0) > 1800.0:
                            self._last_patch_refresh = now_ts
                            self.card_db.refresh_in_background_if_stale(max_age_hours=0.0)
                    if cinfo:
                        if not ent.get("name"):
                            ent["name"] = cinfo.get("name", "")
                        if "cost" not in ent:
                            ent["cost"] = cinfo.get("cost", 0)
                        if not ent.get("card_type"):
                            ent["card_type"] = cinfo.get("type", "")
                if plr:
                    ent["controller"] = plr
                else:
                    plr = ent.get("controller", 0)
                if "Creating ID=" in line and "GameState.DebugPrint" in line and not ent.get("creator_cid") and not ent.get("creator_name"):
                    _blk_stack = self.block_source_stack.get("GS", [])
                    for blk in reversed(_blk_stack):
                        if blk.get("type") in ("TRIGGER", "POWER", "PLAY") and (blk.get("cid") or blk.get("name")):
                            ent["creator_cid"] = blk.get("cid", "")
                            ent["creator_name"] = blk.get("name", "")
                            ent["is_created"] = True
                            break

                if getattr(self, "in_discover_choices", False) and hasattr(self, "current_discover_eids") and eid in self.current_discover_eids and cid:
                    if self._is_discoverable_card(cid) and cid not in self.current_discover_cids:
                        self.current_discover_cids.append(cid)
                        ctx = self._build_discover_context()
                        self.state.set_discover_choices(self.current_discover_cids, source_cid=getattr(self, "current_discover_source_cid", ""), context=ctx)

                # If an entity in ZONE=SECRET is revealed as a non-Secret (Paladin Aura, Quest, Sigil, Objective), remove it from SecretTracker
                if cid and eid and plr == self.state.opponent_id and hasattr(self.state, "secret_tracker"):
                    if ent.get("zone") == "SECRET" or eid in self.state.secret_tracker.active_secrets:
                        self.state.secret_tracker.reject_if_not_secret(eid, cid)
                        if not self.state.secret_tracker.is_actual_secret_card(cid):
                            ent["is_non_secret_zone"] = True
                            self.state.notify()

                # Shatter re-combine & sibling reveal:
                # 1) When two Shattered halves re-combine (CATAFX_Shattered_Combined), Hearthstone reveals the consumed half
                #    via SHOW_ENTITY (e.g. CATA_479t2 -> GRAVEYARD). Map it to the combined base card (CATA_479) and reveal!
                # 2) Otherwise, when opponent plays one Shattered half (e.g. CATA_134t), reveal its sibling half (CATA_134t2) in hand.
                if cid and plr == self.state.opponent_id:
                    _comb_eid = self.pending_shatter_combined_eid.get(_stream)
                    _base_cid = self.state.get_shatter_base_cid(cid) if hasattr(self.state, "get_shatter_base_cid") else ""
                    if _comb_eid and _base_cid:
                        comb_ent = self.entities.get(_comb_eid)
                        if comb_ent and comb_ent.get("controller") == self.state.opponent_id and not comb_ent.get("card_id"):
                            comb_ent["card_id"] = _base_cid
                            comb_ent["is_shattered"] = True
                            comb_ent["is_shatter_combined"] = True
                            base_info = self.card_db.get_by_id(_base_cid) if self.card_db else None
                            if base_info:
                                comb_ent["name"] = base_info.get("name", _base_cid)
                                comb_ent["cost"] = base_info.get("cost", 0)
                            self.state.reveal_opponent_shatter_sibling(_comb_eid, _base_cid, is_combined=True)
                            self._sync_opponent_hand_now()
                        self.pending_shatter_combined_eid[_stream] = None
                    elif hasattr(self.state, "get_shatter_sibling_cid"):
                        sib_cid = self.state.get_shatter_sibling_cid(cid)
                        if sib_cid:
                            _grp = int(ent.get("shatter_group_id", 0) or ent.get("creator_eid", 0) or 0)
                            cand_eids = list(self.shatter_groups.get(_grp, set())) if _grp else []
                            if not cand_eids:
                                # Fallback: find any unrevealed shattered half currently in opponent's hand
                                cand_eids = [
                                    oeid for oeid, oent in self.entities.items()
                                    if oeid != eid
                                    and oent.get("controller") == self.state.opponent_id
                                    and oent.get("zone") == "HAND"
                                    and oent.get("is_shattered")
                                    and not oent.get("is_shatter_combined")
                                    and not oent.get("card_id")
                                ]
                            for sib_eid in cand_eids:
                                if sib_eid == eid:
                                    continue
                                sib_ent = self.entities.get(sib_eid)
                                if sib_ent and sib_ent.get("zone") == "HAND" and not sib_ent.get("card_id"):
                                    sib_ent["card_id"] = sib_cid
                                    sib_ent["is_shattered"] = True
                                    sib_info = self.card_db.get_by_id(sib_cid) if self.card_db else None
                                    if sib_info:
                                        sib_ent["name"] = sib_info.get("name", sib_cid)
                                        sib_ent["cost"] = sib_info.get("cost", 0)
                                    self.state.reveal_opponent_shatter_sibling(sib_eid, sib_cid)
                                    self._sync_opponent_hand_now()
                                    break

            cinfo = self.card_db.get_by_id(cid)
            is_skin = cid.startswith("HERO_") and (
                cinfo.get("set") == "HERO_SKINS" or 
                cinfo.get("rarity") == "FREE" or 
                not cinfo.get("collectible", False)
            ) if cinfo else cid.startswith("HERO_")
            is_coin = (cid == "GAME_005") or ("COIN" in (cid or "").upper())
            is_real_card = ((cinfo and not is_skin and cinfo.get("type") in ("MINION", "SPELL", "WEAPON", "LOCATION", "HERO")) or is_coin) and (not cinfo or cinfo.get("type") != "ENCHANTMENT")

            # Kahraman dönüşümü (Örn. Lord Jaraxxus veya Hero Card)
            if cid.startswith("HERO_") and cinfo and cinfo.get("type") == "HERO":
                hero_data = {
                    "name": cinfo.get("name", "Hero"),
                    "card_id": cid,
                    "class": cinfo.get("cardClass", "UNKNOWN")
                }
                if not self._is_real_hero_entity(eid, plr, estr):
                    pass
                elif plr and plr == self.state.friendly_id and self.state.friendly_id > 0:
                    self.state.friendly_hero = hero_data
                    self.state.notify()
                    self._validate_and_realign_friendly_deck()
                elif plr and plr == self.state.opponent_id and self.state.opponent_id > 0:
                    self.state.update_opponent_hero(hero_data)
                return

            # Mulligan / ilk kartlar açığa çıktığında SADECE friendly_id henüz bilinmiyorsa ata
            # (Rakip start-of-game kartları — örn. Commander Beatrix — açılış elinden önce SHOW_ENTITY olur; friendly_id'yi ezmemelidir)
            if (
                plr
                and is_real_card
                and self.state.friendly_id == 0
                and not self._is_start_of_game_card(cid, cinfo)
                and not self._in_start_of_game_block(_stream)
                and not ent.get("is_start_of_game")
            ):
                self.state.friendly_id = plr
                self.state.opponent_id = 1 if plr == 2 else 2
                self.state.notify()

            # Oyuncu kart çektiğinde veya başlangıç kartı açığa çıktığında (Friendly)
            if plr == self.state.friendly_id and cid and is_real_card and "PowerTaskList." not in line:
                old_zone = ent.get("zone", "") if eid else ""
                m_zone = re.search(r'\bzone=(\w+)\b', estr)
                if m_zone:
                    old_zone = m_zone.group(1)

                is_from_deck = (old_zone == "DECK") or (self.state.mulligan_active and old_zone in ("DECK", "HAND", ""))
                is_created = (old_zone in ("SETASIDE", "GRAVEYARD", "UNKNOWN")) and not self.state.mulligan_active

                if eid:
                    ent = self._get_entity(eid)
                    ent["card_id"] = cid
                    ent["controller"] = plr
                    if cinfo:
                        ent["card_type"] = cinfo.get("type", "")
                        ent["cost"] = cinfo.get("cost", 0)
                        ent["name"] = cinfo.get("name", "")
                        if cinfo.get("attack") is not None and "atk" not in ent:
                            ent["atk"] = cinfo.get("attack", 0)
                        if cinfo.get("health") is not None and "health" not in ent:
                            ent["health"] = cinfo.get("health", 1)
                    
                    # YALNIZCA kart el bölgesine geliyorsa ele ekle (SETASIDE, DECK ve PLAY'deki kartlar eli ASLA şişiremez)
                    is_hero = eid in self.hero_entity_to_player or cid.startswith("HERO_") or (cinfo and cinfo.get("type") in ("HERO", "HERO_POWER") and cinfo.get("set") == "HERO_SKINS")
                    target_zone = ent.get("zone", old_zone)
                    if not is_hero:
                        is_hand_card = (target_zone == "HAND") or (self.state.mulligan_active and old_zone in ("HAND", "") and target_zone != "DECK")
                        if is_hand_card:
                            ent["zone"] = "HAND"
                            self.state.friendly_card_added_to_hand(eid, cid, is_created=is_created)
                            self._sync_friendly_hand_now()

                    # Mulligan kartları eşleştirmesi (Birebir ekran sırasıyla slot 0..3)
                    if hasattr(self, "mulligan_ordered_eids") and eid in self.mulligan_ordered_eids:
                        m_idx = self.mulligan_ordered_eids.index(eid)
                        self.state.set_mulligan_card_at(m_idx, cid)

                target_zone = ent.get("zone", old_zone) if eid else old_zone
                if eid:
                    self.seen_friendly_cards.add(cid)
                        
                    if (not self.state.initial_deck or self.state.deck_name in ("Seçili Deste", "Bilinmeyen Deste", "")) and len(self.seen_friendly_cards) >= 2:
                        self._match_deck_from_drawn_cards()
                        
                    # YALNIZCA normal oyun sırasında desteden ayrılan kartlar destedeki kalan sayıyı düşürür!
                    # Deste içinde kalan/açığa çıkan kartlar (Start of Game - Medivh, Karazhan, Atiesh, Azalina vb.) ASLA çekilmiş sayılmaz!
                    if is_from_deck and target_zone != "DECK" and not self.state.mulligan_active:
                        self._mark_card_drawn(eid, cid)
                    self._sync_deck_counts_now()

            # Rakip kart oynadığında / açığa çıktığında (Opponent)
            elif plr == self.state.opponent_id and self.state.opponent_id > 0 and cid and self._is_real_playable_card(cid, cinfo) and "PowerTaskList." not in line:
                ezone = ent.get("zone") if eid else ""
                m_zone = re.search(r'\bzone=(\w+)\b', estr)
                if m_zone:
                    ezone = m_zone.group(1)
                is_sog_show = (
                    (self._is_start_of_game_card(cid, cinfo) or self._in_start_of_game_block(_stream) or bool(ent.get("is_start_of_game")))
                    and ezone != "SETASIDE"
                    and not ent.get("was_discover")
                    and not ent.get("creator_name")
                    and not ent.get("creator_cid")
                )
                if is_sog_show:
                    if eid:
                        sent = self._get_entity(eid)
                        sent["is_start_of_game"] = True
                        sent["is_created"] = False
                    self.state.record_opponent_start_of_game(cid, ent.get("name", ""))
                if not self.state.mulligan_active and self.state.turn > 0:
                    if eid and (eid in self.mulligan_eids or eid in self.seen_friendly_draw_entities or ent.get("controller") == self.state.friendly_id):
                        return
                    # Yalnızca elden oynanan kartlar oynanmış sayılır
                    # Tokens (Fleeing Ur'zul vb.) ve Başlangıç kahramanları ASLA oynanmış kart değildir!
                    if ezone in ("PLAY", "SECRET"):
                        is_from_hand = (ent.get("zone") == "HAND") or ("zone=HAND" in estr)
                        if eid:
                            self.state.opponent_card_removed_from_hand(eid)
                            self.state.remove_opponent_deck_card(eid)
                            self._sync_opponent_hand_now()
                        if is_from_hand and eid and eid not in self.seen_opponent_entities:
                            self._record_opponent_play_replay(eid, cid, cinfo)
                    elif ezone == "DECK":
                        if not is_sog_show:
                            self.state.record_opponent_deck_card(eid, cid, creator_name=ent.get("creator_name", ""))
                    elif ezone == "HAND":
                        if not (is_sog_show and not ent.get("was_in_play")):
                            self._sync_opponent_hand_now()
            return

        # 6.0 BLOCK_START BlockType=FATIGUE (Yorgunluk hasarı başladığında deste sıfırlanır)
        if "BLOCK_START BlockType=FATIGUE" in line:
            m_p = re.search(r'player=(\d+)', line)
            if m_p:
                f_pid = int(m_p.group(1))
                is_f = (f_pid == getattr(self.state, "friendly_id", 1))
                self.state.record_fatigue(is_friendly=is_f)
            else:
                self.state.record_fatigue(is_friendly=True)

        # 6. BLOCK_START BlockType=ATTACK (Saldırı başladığında Discover kapanır + Replay kaydedilir)
        if "BLOCK_START BlockType=ATTACK" in line:
            if getattr(self.state, "discover_active", False):
                self.in_discover_choices = False
                self.current_discover_cids.clear()
                if hasattr(self, "current_discover_eids"):
                    self.current_discover_eids.clear()
                self.state.clear_discover_choices()
            if "GameState.DebugPrintPower()" in line:
                m_att = re.search(r'Entity=(\[[^\]]+\]|\S+).*?Target=(\[[^\]]+\]|\S+)', line)
                if m_att:
                    att_eid = self._extract_id(m_att.group(1))
                    tgt_eid = self._extract_id(m_att.group(2))
                    att_ent = self.entities.get(att_eid, {}) if att_eid else {}
                    tgt_ent = self.entities.get(tgt_eid, {}) if tgt_eid else {}
                    att_cid = att_ent.get("card_id", "") or (self._extract_card_id(m_att.group(1)) or "")
                    tgt_cid = tgt_ent.get("card_id", "") or (self._extract_card_id(m_att.group(2)) or "")
                    att_name = att_ent.get("name", "") or (self._extract_entity_name(m_att.group(1)) or att_cid or "Minion")
                    tgt_name = tgt_ent.get("name", "") or (self._extract_entity_name(m_att.group(2)) or tgt_cid or "Target")
                    actor = "friendly" if att_ent.get("controller") == self.state.friendly_id else "opponent"
                    self._record_replay(
                        "attack",
                        f"{att_name} → {tgt_name}",
                        actor=actor,
                        card_id=att_cid,
                        target_card_id=tgt_cid,
                    )

        m_play = self.re_block_play.search(line)
        if m_play:
            estr = m_play.group("entity")
            eid = self._extract_id(estr)
            plr = self._extract_player(estr)
            m_cid = re.search(r'\bcardId=(\w+)\b', estr)
            cid = m_cid.group(1) if m_cid else ""

            if not cid and eid:
                cid = self.entities.get(eid, {}).get("card_id", "")

            cinfo = self.card_db.get_by_id(cid)
            is_skin = cid.startswith("HERO_") and (
                cinfo.get("set") == "HERO_SKINS" or 
                cinfo.get("rarity") == "FREE" or 
                not cinfo.get("collectible", False)
            ) if cinfo else cid.startswith("HERO_")
            is_coin = (cid == "GAME_005") or ("COIN" in (cid or "").upper())
            is_real_card = ((cinfo and not is_skin and cinfo.get("type") in ("MINION", "SPELL", "WEAPON", "LOCATION", "HERO")) or is_coin) and (not cinfo or cinfo.get("type") != "ENCHANTMENT")

            if plr == self.state.opponent_id and self.state.opponent_id > 0 and cid and is_real_card:
                if not self.state.mulligan_active and self.state.turn > 0:
                    ent_data = self.entities.get(eid, {})
                    if eid and (eid in self.mulligan_eids or eid in self.seen_friendly_draw_entities or ent_data.get("controller") == self.state.friendly_id):
                        return
                    if eid:
                        self.state.opponent_card_removed_from_hand(eid)
                        self._sync_opponent_hand_now()
                    if eid and eid not in self.seen_opponent_entities:
                        self._record_opponent_play_replay(eid, cid, cinfo)
            return

        # 6.5 HIDE_ENTITY (Mulligan, Tradeable, Typhoon veya desteye dönen kartlar)
        if "HIDE_ENTITY" in line and "PowerTaskList." not in line:
            m_hid_eid = re.search(r'(?:\bid=|\bEntity=)(\d+)\b', line)
            m_hid_zone = re.search(r'tag=ZONE\s+value=(\w+)', line)
            if m_hid_eid:
                h_eid = int(m_hid_eid.group(1))
                h_ent = self._get_entity(h_eid)
                h_old_zone = h_ent.get("zone")
                h_new_zone = m_hid_zone.group(1) if m_hid_zone else "DECK"
                h_cid = self._extract_card_id(line) or h_ent.get("card_id", "")
                if h_cid and not h_ent.get("card_id"):
                    h_ent["card_id"] = h_cid
                h_ctrl = h_ent.get("controller") or self._extract_player(line)
                h_ent["zone"] = h_new_zone

                if h_ctrl == self.state.friendly_id:
                    if h_old_zone == "PLAY" and h_new_zone in ("HAND", "DECK") and not self._in_game_reset_block():
                        self.state.forget_friendly_summon(h_eid)
                    if h_new_zone == "DECK" and h_old_zone != "DECK":
                        self.seen_friendly_draw_entities.discard(h_eid)
                        if h_old_zone == "HAND":
                            self.state.friendly_card_removed_from_hand(h_eid, "DECK", h_cid)
                            if h_cid:
                                self.state.card_returned_to_deck(
                                    h_cid, is_created=bool(h_ent.get("is_created")), entity_id=h_eid,
                                    to_bottom=(not self.state.mulligan_active and self._source_puts_on_bottom(line, h_ent)))
                        elif h_cid and not self.state.mulligan_active:
                            cinfo_h = self.card_db.get_by_id(h_cid) if self.card_db else None
                            htype = ((cinfo_h.get("type") if cinfo_h else "") or h_ent.get("card_type") or "").upper()
                            if htype not in ("ENCHANTMENT", "HERO_POWER", "GAME_MODE_BUTTON", "INVALID"):
                                self.state.friendly_card_shuffled_to_deck(h_eid, h_cid, is_created=True,
                                                                          to_bottom=self._source_puts_on_bottom(line, h_ent))
                    self._sync_friendly_hand_now()
                    self._sync_deck_counts_now()
                elif self._is_opponent_controller(h_ctrl):
                    was_public_on_board = (h_old_zone == "PLAY") or bool(h_ent.get("was_in_play"))
                    is_sog_hide = (
                        not was_public_on_board
                        and (
                            bool(h_ent.get("is_start_of_game"))
                            or self._is_start_of_game_card(h_cid)
                            or self._in_start_of_game_block("GS")
                        )
                    )
                    is_hidden_reveal = (
                        is_sog_hide
                        or (h_old_zone == "DECK" and h_new_zone == "DECK")
                    )
                    if is_hidden_reveal and h_new_zone in ("HAND", "DECK", "SETASIDE"):
                        self._scrub_hidden_opponent_entity(h_eid, h_ent)
                        self.state.remove_opponent_deck_card(h_eid)
                    elif h_ctrl == self.state.opponent_id:
                        if h_new_zone == "DECK" and h_old_zone != "DECK":
                            self._maybe_record_plague(h_eid)
                            if h_cid:
                                self.state.record_opponent_deck_card(h_eid, h_cid, creator_name=h_ent.get("creator_name", ""))
                        elif h_old_zone == "DECK" and h_new_zone != "DECK":
                            self.state.remove_opponent_deck_card(h_eid)
                    if h_ctrl == self.state.opponent_id:
                        self._sync_opponent_hand_now()
                        self._sync_deck_counts_now()
                elif not self.state.friendly_id and h_old_zone == "DECK" and h_new_zone == "DECK":
                    # Pre-mulligan Start of Game DECK->DECK hide before friendly_id is resolved (e.g. Commander Beatrix).
                    self._scrub_hidden_opponent_entity(h_eid, h_ent)
            return

        # 7. TAG_CHANGE
        m_tag = self.re_tag.search(line)
        if m_tag:
            self.current_entity_id = None
            estr = m_tag.group("entity").strip()
            tag = m_tag.group("tag")
            val = m_tag.group("val")
            eid = self._extract_id(estr)
            cid = self._extract_card_id(estr)
            ename = self._extract_entity_name(estr)
            ent = self._get_entity(eid) if eid else None

            if ent:
                p_from_str = self._extract_player(estr)
                if p_from_str and not ent.get("controller"):
                    ent["controller"] = p_from_str
                eff_cid = cid or ent.get("card_id", "")
                if eff_cid:
                    ent["card_id"] = eff_cid
                    cinfo = self.card_db.get_by_id(eff_cid) if self.card_db else None
                    if cinfo:
                        if not ent.get("name"):
                            ent["name"] = cinfo.get("name", "")
                        if "cost" not in ent:
                            ent["cost"] = cinfo.get("cost", 0)
                        if not ent.get("card_type"):
                            ent["card_type"] = cinfo.get("type", "")
                is_coin_tag = (
                    "The Coin" in estr
                    or (cid and "COIN" in cid.upper())
                    or (ename and "Coin" in ename)
                )
                # Never identify a hidden opponent entity from leaked entityName when cardId is empty.
                is_hidden_opp = (
                    not is_coin_tag
                    and self._is_hidden_opponent_entity(ent, cid=cid or "", ctrl=p_from_str or ent.get("controller", 0))
                )
                if ename and not ent.get("name") and not is_hidden_opp:
                    ent["name"] = ename
                if is_coin_tag:
                    ent["name"] = "The Coin"
                    ent["card_type"] = "SPELL"
                    ent["cost"] = 0
                    ent["is_created"] = True
                if eid and (cid or ename) and not is_hidden_opp:
                    self.state.update_entity_card(eid, cid or ent.get("card_id", ""), ename or ent.get("name", ""))

            # Oyun Formatı Tespiti (Standard vs Wild vs Twist)
            if tag in ("937", "FORMAT_TYPE"):
                fmt_map = {"1": "WILD", "2": "STANDARD", "3": "CLASSIC", "4": "TWIST", 
                           "FT_WILD": "WILD", "FT_STANDARD": "STANDARD", "FT_CLASSIC": "CLASSIC", "FT_TWIST": "TWIST"}
                if not getattr(self.state, "is_brawl", False):
                    self.state.game_format = fmt_map.get(str(val), "STANDARD")
                    print(f"[Format] Oyun formatı algılandı: {self.state.game_format}")

            # Duos (2v2): oyuncu adını oyuncu numarasına bağla (tag 2166 = çekilen kartın entity id'si)
            duos_pid = 0
            if getattr(self.state, "is_duos", False) and "#" in estr:
                _btag = estr.strip()
                if tag == "2166":
                    try:
                        _ctrl = self.entities.get(int(val), {}).get("controller")
                        if _ctrl:
                            self.duos_name_pid[_btag] = int(_ctrl)
                    except ValueError:
                        pass
                duos_pid = self.duos_name_pid.get(_btag, 0)

            # Dost oyuncu tespiti
            is_friendly_player = False
            if self.friendly_tag and self.friendly_tag in estr:
                is_friendly_player = True
            elif self.state.friendly_name and (self.state.friendly_name in estr or estr.startswith(self.state.friendly_name)):
                is_friendly_player = True
            elif eid and (eid == self.state.friendly_id or eid == self.hero_entity_to_player.get(self.state.friendly_id)):
                is_friendly_player = True

            # Duos: takım arkadaşının ve ikinci rakibin oyuncu-seviyesi olayları bizim/rakip sayaçlarına yazılmasın
            if getattr(self.state, "is_duos", False) and "#" in estr and not is_friendly_player:
                if tag in ("PLAYSTATE",) and val in ("WON", "LOST", "TIED", "CONCEDED"):
                    pass  # sonuç aşağıda takım bazında işlenir
                elif duos_pid != self.state.opponent_id:
                    return

            # Counter pack: player-level game counters (Corpses, spells cast, minions died...)
            if (tag in self.state.PLAYER_COUNTER_TAG_NAMES and "[" not in estr and estr != "GameEntity" and not estr.isdigit()
                    and "PowerTaskList." not in line and self.state.game_status != "MATCH_OVER"):
                try:
                    self.state.set_player_tag(is_friendly_player, tag, int(val))
                except ValueError:
                    pass

            # Gerçek Mana Kristalleri Takibi (Available Mana)
            if is_friendly_player:
                if tag == "NUM_TIMES_HERO_POWER_USED_THIS_GAME":
                    try:
                        new_val_hp = int(val)
                        cur_val_hp = getattr(self, "friendly_hero_power_count", 0)
                        if new_val_hp > cur_val_hp:
                            diff = new_val_hp - cur_val_hp
                            self.friendly_hero_power_count = new_val_hp
                            if hasattr(self.state, "quests_mgr"):
                                self.state.quests_mgr.on_hero_power_used(diff)
                                self.state.notify()
                    except ValueError:
                        pass
                elif tag == "RESOURCES":
                    try:
                        self.state.update_mana(resources=int(val))
                    except ValueError:
                        pass
                elif tag == "RESOURCES_USED":
                    try:
                        self.state.update_mana(used=int(val))
                    except ValueError:
                        pass
                elif tag == "TEMP_RESOURCES":
                    try:
                        self.state.update_mana(temp=int(val))
                    except ValueError:
                        pass

            # Topstone event counters fed by player-level tags (GameState lines only: PowerTaskList repeats them)
            if is_friendly_player and "PowerTaskList." not in line:
                if tag == "NUM_RESOURCES_SPENT_THIS_GAME":
                    try:
                        _new_sp = int(val)
                        _delta_sp = _new_sp - self._last_resources_spent
                        self._last_resources_spent = _new_sp
                        if _delta_sp > 0 and not self._in_game_reset_block():
                            _gs_play = [b for b in (self.block_source_stack.get("GS") or []) if b.get("type") == "PLAY"]
                            if _gs_play and _gs_play[-1].get("secret_test") == "CAST_SPELL":
                                self.state.add_player_counter(True, "TOPSTONE_SPELL_MANA", _delta_sp)
                    except ValueError:
                        pass
                elif tag == "NUM_CARDS_DRAWN_THIS_TURN":
                    try:
                        _new_dr = int(val)
                        if _new_dr <= 0:
                            self._last_cards_drawn_turn = 0
                        else:
                            _delta_dr = _new_dr - self._last_cards_drawn_turn
                            self._last_cards_drawn_turn = _new_dr
                            if _delta_dr > 0 and not self.state.mulligan_active and not self._in_game_reset_block():
                                self.state.add_player_counter(True, "TOPSTONE_CARDS_DRAWN", _delta_dr)
                    except ValueError:
                        pass

            # Özel Mekanik Sayaç Etiketleri (Excavate, C'Thun, Godfrey)
            if tag in ("2824", "CURRENT_EXCAVATE_TIER") and "PowerTaskList." not in line and not self._in_game_reset_block():
                try:
                    self.state.update_excavate_tier(int(val), is_friendly=is_friendly_player)
                except ValueError:
                    pass
            elif tag in ("1036", "CTHUN_ATTACK"):
                try:
                    self.state.update_cthun_stats(attack=int(val), is_friendly=is_friendly_player)
                except ValueError:
                    pass
            elif tag in ("1037", "CTHUN_HEALTH"):
                try:
                    self.state.update_cthun_stats(health=int(val), is_friendly=is_friendly_player)
                except ValueError:
                    pass
            elif tag in ("CTHUN_ABILITY1_USED", "CTHUN_ABILITY2_USED", "CTHUN_ABILITY3_USED", "CTHUN_ABILITY4_USED"):
                try:
                    if int(val) > 0:
                        tag_to_cid = {
                            "CTHUN_ABILITY1_USED": "BE_013t1",
                            "CTHUN_ABILITY2_USED": "BE_013t2",
                            "CTHUN_ABILITY3_USED": "BE_013t3",
                            "CTHUN_ABILITY4_USED": "BE_013t4",
                        }
                        self.state.record_cthun_ability(tag_to_cid[tag], is_friendly=is_friendly_player)
                except ValueError:
                    pass

            if tag in ("FATIGUE", "22"):
                try:
                    if int(val) > 0:
                        self.state.record_fatigue(is_friendly=is_friendly_player)
                except ValueError:
                    pass

            if "JAIL_509" in line or "Godfrey the Betrayer" in line:
                if is_friendly_player:
                    self.state.has_godfrey = True
                else:
                    self.state.opponent_has_godfrey = True

            # Rakip BattleTag tespiti
            if "#" in estr and getattr(self.state, "is_duos", False):
                if duos_pid and duos_pid == self.state.opponent_id:
                    self.state.opponent_name = estr.strip().split('#')[0]
            elif "#" in estr:
                btag = estr.strip()
                if self.friendly_tag and btag != self.friendly_tag:
                    self.state.opponent_name = btag.split('#')[0]
                    self.state.notify()
                elif not self.friendly_tag and self.state.friendly_name and not btag.startswith(self.state.friendly_name):
                    self.state.opponent_name = btag.split('#')[0]
                    self.state.notify()

            # CONTROLLER ve ZONE_POSITION güncellemesi
            if tag == "CONTROLLER" and ent:
                try:
                    ent["controller"] = int(val)
                except ValueError:
                    pass
            elif tag == "ZONE_POSITION" and ent:
                try:
                    pos = int(val)
                    ent["zone_position"] = pos
                    ctrl = ent.get("controller") or self._extract_player(estr)
                    if ctrl == self.state.opponent_id:
                        if pos == 5 and (self.state.turn <= 1 or self.state.mulligan_active) and not getattr(self.state, "has_coin", False):
                            self.opponent_coin_eid = eid
                        self._sync_opponent_hand_now()
                    elif ctrl == self.state.friendly_id:
                        self._sync_friendly_hand_now()
                except ValueError:
                    pass

            if tag == "TIMEOUT":
                try:
                    to_val = int(val)
                    pid = 0
                    if eid == 2:
                        pid = 1
                    elif eid == 3:
                        pid = 2
                    else:
                        if self.friendly_tag and self.friendly_tag in estr:
                            pid = self.state.friendly_id
                        elif self.state.friendly_name and estr.startswith(self.state.friendly_name):
                            pid = self.state.friendly_id
                        elif self.state.opponent_name and self.state.opponent_name in estr:
                            pid = self.state.opponent_id
                        elif self.state.friendly_id > 0:
                            pid = self.state.friendly_id if "player=1" in estr and self.state.friendly_id == 1 else self.state.opponent_id
                    if pid:
                        self.player_timeouts[pid] = to_val
                    if pid == self.state.active_player_id or not self.state.active_player_id:
                        self.state.turn_timeout = to_val
                        self.state.notify()
                except ValueError:
                    pass

            elif tag == "DARK_GIFT_ENTITY" and ent:
                try:
                    gift_eid = int(val)
                    ctrl = ent.get("controller") or self._extract_player(estr)
                    if ctrl == self.state.opponent_id:
                        # Only record opponent Dark Gift once the card is publicly on board (PLAY).
                        if ent.get("zone") == "PLAY":
                            gift_ent = self._get_entity(gift_eid)
                            gift_cid = gift_ent.get("card_id", "")
                            if gift_cid:
                                cinfo = self.card_db.get_by_id(gift_cid) if self.card_db else None
                                g_name = cinfo.get("name", gift_cid) if cinfo else gift_cid
                                ent["dark_gift_eid"] = gift_eid
                                ent["dark_gift_cid"] = gift_cid
                                ent["dark_gift_name"] = g_name
                                self.state.record_opponent_dark_gift(gift_eid, gift_cid, name=g_name, target_eid=eid)
                    else:
                        ent["dark_gift_eid"] = gift_eid
                        gift_ent = self._get_entity(gift_eid)
                        gift_cid = gift_ent.get("card_id", "")
                        if gift_cid:
                            cinfo = self.card_db.get_by_id(gift_cid) if self.card_db else None
                            g_name = cinfo.get("name", gift_cid) if cinfo else gift_cid
                            ent["dark_gift_cid"] = gift_cid
                            ent["dark_gift_name"] = g_name
                        if getattr(self, "in_discover_choices", False) and self.current_discover_cids:
                            ctx = self._build_discover_context()
                            self.state.set_discover_choices(self.current_discover_cids, source_cid=getattr(self, "current_discover_source_cid", ""), context=ctx)
                except ValueError:
                    pass

            elif tag == "ATTACHED" and ent:
                try:
                    target_eid = int(val)
                    target_ent = self._get_entity(target_eid)
                    cid_self = ent.get("card_id", "")
                    if cid_self and self._is_hidden_dark_gift_card(cid_self, ent):
                        if target_ent.get("controller") == self.state.opponent_id:
                            if target_ent.get("zone") == "PLAY":
                                cinfo = self.card_db.get_by_id(cid_self) if self.card_db else None
                                g_name = cinfo.get("name", cid_self) if cinfo else cid_self
                                target_ent["dark_gift_cid"] = cid_self
                                target_ent["dark_gift_name"] = g_name
                                self.state.record_opponent_dark_gift(eid, cid_self, name=g_name, target_eid=target_eid)
                        else:
                            cinfo = self.card_db.get_by_id(cid_self) if self.card_db else None
                            g_name = cinfo.get("name", cid_self) if cinfo else cid_self
                            target_ent["dark_gift_cid"] = cid_self
                            target_ent["dark_gift_name"] = g_name
                except ValueError:
                    pass

            elif tag in ("CREATOR", "DISPLAYED_CREATOR", "CREATOR_DBID") and ent:
                self._apply_creator_tag(ent, tag, val)
                if ent.get("zone") == "HAND" and ent.get("controller") == self.state.opponent_id:
                    self._sync_opponent_hand_now()

            elif tag == "COPIED_FROM_ENTITY_ID" and ent:
                self._apply_copied_from_entity(ent, val)

            elif tag == "IS_NIGHTMARE_BONUS" and ent:
                if val == "1":
                    ent["is_nightmare_bonus"] = True

            elif tag == "ASSEMBLE_TARGET":
                try:
                    self.current_assemble_target_eid = int(val)
                except ValueError:
                    pass

            elif tag == "CRAFTABLE_SECOND_HALF_DBID" and eid:
                if val == "1":
                    self.assemble_half_by_eid[eid] = "TOP"

            elif tag == "CRAFTABLE_FIRST_HALF_DBID" and eid:
                if val == "1":
                    self.assemble_half_by_eid[eid] = "BOTTOM"

            elif tag == "STEP":
                # Hearthstone'da asıl hamle sırası ve ip sayacı YALNIZCA MAIN_ACTION adımında başlar!
                # Her tur yalnızca bir defa (ilk MAIN_ACTION) zamanlayıcıyı başlatır, animasyon tekrarlarında sıfırlanmaz!
                if val == "MAIN_ACTION" and (estr == "GameEntity" or eid == 1 or not estr):
                    self.state.mulligan_active = False
                    self._snapshot_mulligan_if_needed()
                    self.in_mulligan_choices = False
                    turn_key = (self.state.turn, self.state.active_player_id)
                    if getattr(self, "_last_timer_turn_key", None) != turn_key:
                        self._last_timer_turn_key = turn_key
                        self.state.turn_start_time = time.time()
                    
                    to_val = self.player_timeouts.get(self.state.active_player_id)
                    if not to_val:
                        if self.state.turn in (1, 2):
                            to_val = 45
                        elif self.state.turn in (3, 4):
                            to_val = 55
                        else:
                            to_val = 75
                    self.state.turn_timeout = to_val
                    turn_actor = "friendly" if self.state.active_player_id == self.state.friendly_id else "opponent"
                    self._record_replay("turn_start", f"Turn {self.state.turn}", actor=turn_actor)
                    self.state.notify()
                elif val in ("MAIN_END", "FINAL_WRAPUP", "FINAL_GAMEOVER"):
                    self.state.turn_start_time = 0
                    self._last_timer_turn_key = None
                    self.state.notify()

            # Tur Takibi (Yalnızca maç genel turunu temsil eden GameEntity tag=TURN ile güncellenir)
            elif tag == "TURN" and (estr == "GameEntity" or eid == 1 or not estr):
                try:
                    _prev_turn = self.state.turn
                    self.state.turn = int(val)
                    if self.state.turn != _prev_turn and "PowerTaskList." not in line:
                        # New turn: NUM_CARDS_DRAWN_THIS_TURN restarts from 0 (the tag may not be re-sent
                        # after a GAME_RESET), and the last choice source no longer applies.
                        self._last_cards_drawn_turn = 0
                        self._last_choice_source_cid = ""
                    if self.state.turn >= 2:
                        self.state.mulligan_active = False
                        if self.state.turn == 2:
                            self._snapshot_mulligan_if_needed(force_refresh=True)
                        self.in_mulligan_choices = False
                    # Yeni tur başladığında harcanan manayı ve geçici kristalleri sıfırla
                    self.state.update_mana(used=0, temp=0)
                    to_val = self.player_timeouts.get(self.state.active_player_id)
                    if not to_val:
                        if self.state.turn in (1, 2):
                            to_val = 45
                        elif self.state.turn in (3, 4):
                            to_val = 55
                        else:
                            to_val = 75
                    self.state.turn_timeout = to_val
                    turn_actor = "friendly" if self.state.active_player_id == self.state.friendly_id else "opponent"
                    self._record_replay("turn_start", f"Turn {self.state.turn}", actor=turn_actor)
                    self.state.notify()
                except ValueError:
                    pass

            elif tag == "CURRENT_PLAYER" and val == "1":
                is_friendly = False
                if self.friendly_tag and estr == self.friendly_tag:
                    is_friendly = True
                elif self.state.friendly_name and estr.startswith(self.state.friendly_name):
                    is_friendly = True
                elif eid and eid == self.state.friendly_id:
                    is_friendly = True
                    
                new_active_id = self.state.friendly_id if is_friendly else self.state.opponent_id
                if self.state.active_player_id != new_active_id:
                    self.state.active_player_id = new_active_id
                    # Tur değiştiğinde Discover'ı kesinlikle sonlandır ve temizle
                    self.in_discover_choices = False
                    self.current_discover_cids.clear()
                    if hasattr(self, "current_discover_eids"):
                        self.current_discover_eids.clear()
                    self.state.clear_discover_choices()
                    if is_friendly and hasattr(self.state, "quests_mgr") and self.state.quests_mgr:
                        self.state.quests_mgr.on_turn_taken()
                    self.state.update_mana(used=0, temp=0)
                    to_val = self.player_timeouts.get(new_active_id)
                    if not to_val:
                        if self.state.turn in (1, 2):
                            to_val = 45
                        elif self.state.turn in (3, 4):
                            to_val = 55
                        else:
                            to_val = 75
                    self.state.turn_timeout = to_val
                    turn_actor = "friendly" if self.state.active_player_id == self.state.friendly_id else "opponent"
                    self._record_replay("turn_start", f"Turn {self.state.turn}", actor=turn_actor)
                    self.state.notify()

            # Mulligan Aşaması Takibi (Firestone)
            elif tag == "MULLIGAN_STATE":
                is_friendly_player = False
                if self.friendly_tag and self.friendly_tag in estr:
                    is_friendly_player = True
                elif self.state.friendly_name and self.state.friendly_name not in ("Player", "") and (self.state.friendly_name in estr or estr.startswith(self.state.friendly_name)):
                    is_friendly_player = True
                elif eid and (eid == self.state.friendly_id or eid == self.hero_entity_to_player.get(self.state.friendly_id)):
                    is_friendly_player = True
                elif "player=" in estr:
                    m_p = re.search(r'player=(\d+)', estr)
                    if m_p and int(m_p.group(1)) == self.state.friendly_id:
                        is_friendly_player = True

                if val == "INPUT":
                    self.state.mulligan_active = True
                    self.state.notify()
                elif val in ("DEALING", "DONE") and is_friendly_player:
                    self.state.mulligan_active = False
                    self._snapshot_mulligan_if_needed()
                    self.in_mulligan_choices = False
                    if val == "DONE" and "PowerTaskList." not in line and not self.mulligan_deck_finalized:
                        self.mulligan_deck_finalized = True
                        # Mulligan kesinleşti: başlangıç elindeki ve Start of Game ile SETASIDE/REMOVEDFROMGAME olan kartlar desteden düşülür
                        if self.state.initial_deck:
                            self.state.remaining_deck = dict(self.state.initial_deck)
                            for hc in self.state.player_hand_cards:
                                cid_h = hc.get("card_id", "")
                                eid_h = hc.get("entity_id")
                                is_cr = hc.get("is_created", False)
                                is_coin_card = "COIN" in cid_h.upper() or hc.get("name") == "The Coin"
                                if cid_h and not is_cr and not is_coin_card:
                                    if eid_h:
                                        self.seen_friendly_draw_entities.add(eid_h)
                                    self.state.card_drawn_by_friendly(cid_h)
                            # remaining_deck was just rebuilt from initial_deck, so set-aside deck cards must be
                            # subtracted again here: _mark_card_drawn already saw these entities during the
                            # mulligan and would skip them, but its earlier subtraction was wiped by the rebuild.
                            for e_id, e_obj in list(self.entities.items()):
                                if e_obj.get("controller") == self.state.friendly_id and e_obj.get("zone") in ("SETASIDE", "REMOVEDFROMGAME"):
                                    e_cid = e_obj.get("card_id", "")
                                    if e_cid and not e_cid.startswith("HERO_") and "COIN" not in e_cid.upper():
                                        if e_cid in self.state.initial_deck or ("CORE_" + e_cid) in self.state.initial_deck or e_cid.replace("CORE_", "") in self.state.initial_deck:
                                            # Only entities that actually left the DECK zone (tracked in
                                            # seen_friendly_draw_entities); created copies are skipped.
                                            if e_id not in self.seen_friendly_draw_entities:
                                                continue
                                            self.state.card_drawn_by_friendly(e_cid)
                    self.state.notify()

            # WAS_DISCOVER_OPTION tag takibi
            elif tag == "WAS_DISCOVER_OPTION" and ent:
                if val == "1":
                    ent["was_discover"] = True
                    ent["is_created"] = True

            # Minyon ve Karakter İstatistikleri
            elif tag == "COST" and ent and "PowerTaskList." not in line:
                try: ent["cost"] = int(val)
                except ValueError: pass
            elif tag == "ATK" and ent:
                try: ent["atk"] = int(val)
                except ValueError: pass
            elif tag == "HEALTH" and ent:
                try: ent["health"] = int(val)
                except ValueError: pass
            elif tag == "ARMOR" and ent:
                try:
                    new_arm = int(val)
                    ent["armor"] = new_arm
                    if "PowerTaskList." not in line:
                        old_arm = ent.get("gs_armor")
                        ent["gs_armor"] = new_arm
                        # Armor that absorbs damage counts as damage taken (Imprisoned Horror, Demon Seed, Vona).
                        if old_arm is not None and old_arm > new_arm and not self.state.mulligan_active \
                                and not self._in_game_reset_block() \
                                and self.state.friendly_id and self.state.active_player_id == self.state.friendly_id \
                                and self._is_friendly_hero_entity(eid, ent):
                            self.state.add_player_counter(True, "TOPSTONE_SELF_DAMAGE", old_arm - new_arm)
                except ValueError: pass
            elif tag == "DAMAGE" and ent:
                try:
                    new_dmg = int(val)
                    # PowerTaskList replays GameState lines late: it must never move ent["damage"] backwards
                    # (GS 0->5->10, then PTL 5 would make the next GS/PTL diff count twice).
                    if "PowerTaskList." not in line:
                        old_dmg = ent.get("damage", 0)
                        diff = new_dmg - old_dmg
                        ent["damage"] = new_dmg
                        if diff > 0 and not self.state.mulligan_active and not self._in_game_reset_block() \
                                and self.state.friendly_id and self.state.active_player_id == self.state.friendly_id:
                            if self._is_friendly_hero_entity(eid, ent):
                                self.state.add_player_counter(True, "TOPSTONE_SELF_DAMAGE", diff)
                        if diff > 0 and self.state.active_player_id == self.state.friendly_id:
                            if hasattr(self.state, "quests_mgr") and self.state.quests_mgr:
                                self.state.quests_mgr.on_damage_dealt(diff)
                except ValueError: pass
            elif tag == "ATTACKING" and ent:
                # Each attack is printed by GameState and again by PowerTaskList: count it once.
                if val == "1" and "GameState.DebugPrint" in line:
                    a_ctrl = ent.get("controller") or self._extract_player(estr)
                    if a_ctrl and a_ctrl in (self.state.friendly_id, self.state.opponent_id):
                        a_hero = ((ent.get("card_type") or "").upper() == "HERO" or eid in self.hero_entity_to_player
                                  or "cardId=HERO_" in estr)
                        self.state.record_attack(a_ctrl == self.state.friendly_id, bool(a_hero))
            elif tag == "EXHAUSTED" and ent:
                ent["exhausted"] = (val in ("1", 1, True, "True"))
            elif tag == "TAUNT" and ent:
                ent["taunt"] = (val in ("1", 1, True, "True"))
            elif tag == "DIVINE_SHIELD" and ent:
                ent["divine_shield"] = (val in ("1", 1, True, "True"))
            elif tag == "SHATTERED" and ent:
                if val in ("1", 1, True, "True"):
                    ent["is_shattered"] = True
                    ent["is_created"] = True
                    _grp = int(ent.get("shatter_group_id", 0) or 0)
                    if not _grp:
                        for _blk in reversed(self.block_source_stack.get(_stream, [])):
                            if _blk.get("eid"):
                                _grp = int(_blk["eid"])
                                break
                    if _grp and eid:
                        ent["shatter_group_id"] = _grp
                        self.shatter_groups.setdefault(_grp, set()).add(eid)
                    if ent.get("zone") == "HAND" and ent.get("controller") == self.state.opponent_id:
                        self._sync_opponent_hand_now()
            elif tag in ("QUEST", "SIGIL", "OBJECTIVE", "SIDEQUEST", "QUESTLINE") and ent:
                if val in ("1", 1, True, "True"):
                    ent["is_non_secret_zone"] = True
                    if eid and hasattr(self.state, "secret_tracker"):
                        self.state.secret_tracker.on_secret_removed(eid)
                        self.state.notify()
            elif tag == "CLASS" and ent:
                ent["card_class"] = val
                if ent.get("zone") == "SECRET" and not ent.get("is_non_secret_zone") and ent.get("controller") == self.state.opponent_id and eid:
                    if hasattr(self.state, "secret_tracker"):
                        _fmt = getattr(self.state, "game_format", "STANDARD") or "STANDARD"
                        self.state.secret_tracker.on_secret_added(
                            eid, val, game_format=_fmt, turn=self.state.turn, known_cid=ent.get("card_id", "")
                        )
                        self.state.notify()

            elif tag == "MAIN_HAND_WEAPON_ENTITY":
                try:
                    w_eid = int(val)
                    is_fr = False
                    if self.friendly_tag and self.friendly_tag in estr:
                        is_fr = True
                    elif self.state.friendly_name and (self.state.friendly_name in estr or estr.startswith(self.state.friendly_name)):
                        is_fr = True
                    elif eid and (eid == self.state.friendly_id or eid == self.hero_entity_to_player.get(self.state.friendly_id)):
                        is_fr = True

                    if is_fr:
                        self.friendly_weapon_eid = w_eid if w_eid > 0 else None
                    else:
                        self.opponent_weapon_eid = w_eid if w_eid > 0 else None
                except Exception as _e:
                    log_exception("power_parser.parse_line", _e)

            # ZONE Değişimi
            elif tag == "ZONE" and ent and "PowerTaskList." not in line:
                old_zone = ent.get("zone")
                ent["zone"] = val
                ctrl = ent.get("controller") or self._extract_player(estr)
                cid = ent.get("card_id")

                if old_zone == "PLAY" and val in ("HAND", "DECK") and ent.get("controller") == self.state.friendly_id \
                        and not self._in_game_reset_block():
                    self.state.forget_friendly_summon(eid)  # bounced: it counts again when it is re-summoned
                if val == "PLAY" and old_zone != "PLAY":
                    self._maybe_record_friendly_summon(eid)
                elif val == "DECK" and old_zone != "DECK":
                    self._maybe_record_plague(eid)
                elif val == "GRAVEYARD" and old_zone == "PLAY" and cid and not self._in_game_reset_block():
                    _ctype_g = (ent.get("card_type") or "").upper()
                    if not _ctype_g and self.card_db:
                        _ctype_g = ((self.card_db.get_by_id(cid) or {}).get("type") or "").upper()
                    if _ctype_g == "MINION":
                        # Photon Cannon: "if this kills a minion" -> the targeted minion died inside its PLAY block
                        for _b in reversed(self.block_source_stack.get("GS") or []):
                            if (_b.get("type") == "PLAY" and re.sub(r"^(?:CORE_|VAN_)", "", _b.get("cid") or "") == "SC_753"
                                    and _b.get("ctrl") == self.state.friendly_id):
                                if _b.get("target_eid") and eid != _b["target_eid"]:
                                    continue  # collateral death (other trigger), not the cannon's kill
                                if not _b.get("cannon_counted"):
                                    _b["cannon_counted"] = True
                                    self.state.add_player_counter(True, "TOPSTONE_PROTOSS_CANNON", 1)
                                break
                    elif _ctype_g == "WEAPON" and ctrl == self.state.friendly_id \
                            and re.sub(r"^(?:CORE_|VAN_)", "", cid) == "GDB_726":
                        self.state.add_player_counter(True, "TOPSTONE_LIBRAM_WEAPON_DR", 1)

                # Silah kuşanma veya düşme takibi
                if ent.get("card_type") == "WEAPON":
                    if val == "PLAY":
                        if ctrl == self.state.friendly_id:
                            self.friendly_weapon_eid = eid
                        elif ctrl == self.state.opponent_id:
                            self.opponent_weapon_eid = eid
                    elif val in ("GRAVEYARD", "SETASIDE", "REMOVEDFROMGAME"):
                        if eid == self.friendly_weapon_eid:
                            self.friendly_weapon_eid = None
                        elif eid == self.opponent_weapon_eid:
                            self.opponent_weapon_eid = None

                # Oyuncu elindeki ve destesindeki kart takibi (Firestone Deck Tracker)
                if ctrl == self.state.friendly_id:
                    # Kart DECK bölgesinden ayrıldıysa (Elden çekildi, mezara yakıldı/milled, tahtaya çağrıldı, secret oldu veya Start of Game ile SETASIDE oldu)
                    if old_zone == "DECK" and val != "DECK" and (not self.state.mulligan_active or val in ("SETASIDE", "REMOVEDFROMGAME")):
                        if cid:
                            self._mark_card_drawn(eid, cid, counts_as_draw=(val not in ("SETASIDE", "REMOVEDFROMGAME")))
                        if val == "GRAVEYARD" and cid and not self.state.mulligan_active:
                            self.state.record_overdrawn_card(
                                cid, is_friendly=True, name=ent.get("name", ""),
                                subtract_deck=False, entity_id=eid,
                            )

                    if val == "HAND" and old_zone != "HAND":
                        is_coin = "COIN" in (cid or "").upper() or ent.get("name") == "The Coin"
                        is_in_deck = bool(cid and self.state.initial_deck and (
                            cid in self.state.initial_deck or 
                            ("CORE_" + cid) in self.state.initial_deck or 
                            cid.replace("CORE_", "") in self.state.initial_deck
                        ))
                        if is_coin:
                            is_created = True
                        elif ent.get("was_discover") or ent.get("is_created") or old_zone in ("SETASIDE", "GRAVEYARD"):
                            is_created = True
                        elif is_in_deck:
                            is_created = False
                        else:
                            is_created = old_zone == "UNKNOWN"
                        ent["is_created"] = is_created
                        if cid:
                            self.state.friendly_card_added_to_hand(eid, cid, is_created)
                            self.recent_friendly_hand_cards.append({
                                "eid": eid,
                                "card_id": cid,
                                "name": ent.get("name", ""),
                                "time": time.time()
                            })
                            if len(self.recent_friendly_hand_cards) > 10:
                                self.recent_friendly_hand_cards = self.recent_friendly_hand_cards[-10:]
                    elif old_zone == "HAND" and val != "HAND":
                        self.state.friendly_card_removed_from_hand(eid, val, cid or "")
                        # Discard: HAND -> GRAVEYARD outside the card's own PLAY block (played cards
                        # always change zone inside BLOCK_START BlockType=PLAY Entity=<that card>).
                        _gs_blocks = self.block_source_stack.get("GS") or []
                        is_discard = (
                            val == "GRAVEYARD" and bool(_gs_blocks)
                            and not any(b.get("type") == "PLAY" and b.get("eid") == eid for b in _gs_blocks)
                        )
                        if is_discard and cid:
                            self.state.record_friendly_card_discarded(eid, cid, turn=self.state.turn)
                        if val in ("PLAY", "GRAVEYARD", "SECRET") and not is_discard:
                            card_info = self.card_db.get_by_id(cid) if cid else None
                            play_name = (card_info.get("name") if card_info else None) or ent.get("name", "") or cid
                            if cid and play_name:
                                self._record_replay("play", f"Played {play_name}", actor="friendly", card_id=cid)
                            if card_info:
                                cost = card_info.get("cost", 0)
                                self.state.record_friendly_card_played_mana(cost)
                                cname = (card_info.get("name") or "").lower()
                                if cid == "TIME_005" or cid.startswith("TIME_005t") or "rafaam" in cname:
                                    self.state.record_rafaam_played(cid, is_friendly=True)
                                elif cid in ("BE_013t1", "BE_013t2", "BE_013t3", "BE_013t4", "BE_013t6"):
                                    self.state.record_cthun_ability(cid, is_friendly=True)
                                elif cid.lower() in ("dmf_254t3", "dmf_254t4", "dmf_254t5", "dmf_254t7"):
                                    self.state.record_shattered_cthun_piece(cid, is_friendly=True)
                                elif cid == "JAIL_509":
                                    self.state.has_godfrey = True

                                if card_info.get("type") == "SPELL":
                                    _tf = None
                                    for _b in reversed(self.block_source_stack.get("GS") or []):
                                        if _b.get("type") == "PLAY" and _b.get("eid") == eid:
                                            _tf = _b.get("target_friendly")
                                            break
                                    self.state.record_friendly_spell_cast(eid, cid, turn=self.state.turn, target_friendly=_tf)
                                self.state.record_friendly_card_played(eid, cid, turn=self.state.turn, created=ent.get("is_created"),
                                                                       played_cost=ent.get("cost"))
                                if hasattr(self.state, "quests_mgr") and self.state.quests_mgr:
                                    self.state.quests_mgr.on_card_played(
                                        card_info.get("name", ""),
                                        card_info.get("type", ""),
                                        mechanics=card_info.get("mechanics", []),
                                        race=card_info.get("race", ""),
                                        is_friendly=True,
                                        is_ranked=(self.state.game_format != "CASUAL")
                                    )
                        if val == "PLAY" and ent.get("card_type") == "MINION":
                            self.recent_friendly_summons.append({
                                "eid": eid,
                                "card_id": cid or ent.get("card_id", ""),
                                "atk": ent.get("atk", 0),
                                "health": ent.get("health", 0),
                                "name": ent.get("name", ""),
                                "time": time.time()
                            })
                            if len(self.recent_friendly_summons) > 10:
                                self.recent_friendly_summons = self.recent_friendly_summons[-10:]
                        if val == "GRAVEYARD" and old_zone == "PLAY" and cid:
                            self.state.record_friendly_minion_died(eid, cid, turn=self.state.turn)
                        if val == "DECK":
                            if eid in self.seen_friendly_draw_entities:
                                self.seen_friendly_draw_entities.remove(eid)
                            if cid:
                                self.state.card_returned_to_deck(
                                    cid, is_created=bool(ent.get("is_created")), entity_id=eid,
                                    to_bottom=(not self.state.mulligan_active and self._source_puts_on_bottom(line, ent)))
                    elif old_zone == "DECK" and val == "GRAVEYARD" and cid and not self.state.mulligan_active:
                        # El doluyken çekilip yakılan (Overdrawn) kart (_mark_card_drawn yukarıda düşürdü)
                        self.state.record_overdrawn_card(
                            cid, is_friendly=True, name=ent.get("name", ""),
                            subtract_deck=False, entity_id=eid,
                        )
                    elif val in ("PLAY", "GRAVEYARD", "SECRET") and old_zone != "HAND":
                        if old_zone == "DECK" and not self.state.mulligan_active and cid:
                            self._mark_card_drawn(eid, cid)
                        # SETASIDE -> GRAVEYARD geçişleri seçilmeyen Discover alternatifleridir; sahaya oynanmış kart değildir!
                        is_discarded_discover = (old_zone == "SETASIDE" and val == "GRAVEYARD") or ent.get("was_discover", False)
                        if cid and not is_discarded_discover:
                            if val == "GRAVEYARD" and old_zone == "PLAY":
                                self.state.record_friendly_minion_died(eid, cid, turn=self.state.turn)
                            else:
                                cinfo_direct = self.card_db.get_by_id(cid) if self.card_db else None
                                direct_type = ((cinfo_direct.get("type") if cinfo_direct else "") or ent.get("card_type") or "").upper()
                                if direct_type not in ("ENCHANTMENT", "HERO_POWER", "GAME_MODE_BUTTON", "MOVE_MINION_HOVER_TARGET", "INVALID"):
                                    self.state.friendly_card_played_directly(eid, cid, val)
                                if val == "PLAY" and ent.get("card_type") == "MINION":
                                    self.recent_friendly_summons.append({
                                        "eid": eid,
                                        "card_id": cid,
                                        "atk": ent.get("atk", 0),
                                        "health": ent.get("health", 0),
                                        "name": ent.get("name", ""),
                                        "time": time.time()
                                    })
                                    if len(self.recent_friendly_summons) > 10:
                                        self.recent_friendly_summons = self.recent_friendly_summons[-10:]
                            card_info = self.card_db.get_by_id(cid) if cid else None
                            if card_info and hasattr(self.state, "quests_mgr") and self.state.quests_mgr:
                                self.state.quests_mgr.on_card_played(
                                    card_info.get("name", ""),
                                    card_info.get("type", ""),
                                    mechanics=card_info.get("mechanics", []),
                                    race=card_info.get("race", ""),
                                    is_friendly=True,
                                    is_ranked=(self.state.game_format != "CASUAL")
                                )
                    elif val == "DECK" and old_zone in ("SETASIDE", "GRAVEYARD", "UNKNOWN", "PLAY"):
                        self.seen_friendly_draw_entities.discard(eid)
                        if cid:
                            self.state.friendly_card_shuffled_to_deck(eid, cid, is_created=True,
                                                                      to_bottom=self._source_puts_on_bottom(line, ent))

                    # Canlı el ve fiziksel kesin deste senkronizasyonu (Authoritative Hand & Deck Sync)
                    self._sync_friendly_hand_now()
                    self._sync_deck_counts_now()


                # Rakip elindeki ve destesindeki kart takibi (Firestone Hand & Deck Tracker)
                if ctrl == self.state.opponent_id:
                    if val == "PLAY" and not self._is_hidden_dark_gift_card(cid or "", ent):
                        ent["was_in_play"] = True
                    creator_name = ent.get("creator_name", "")
                    is_sog_reveal = (
                        (bool(ent.get("is_start_of_game")) or self._is_start_of_game_card(cid or "") or self._in_start_of_game_block("GS"))
                        and not creator_name
                        and not ent.get("creator_cid")
                        and old_zone in ("DECK", None, "")
                    )
                    if val == "DECK" and cid and not is_sog_reveal:
                        self.state.record_opponent_deck_card(eid, cid, creator_name=creator_name)
                    elif old_zone == "DECK" and val == "GRAVEYARD":
                        # Rakibin eli doluyken yanan (Overdrawn) kart
                        eff_cid = cid or ent.get("card_id", "")
                        if eff_cid:
                            self.state.record_overdrawn_card(eff_cid, is_friendly=False, name=ent.get("name", ""))
                        self.state.remove_opponent_deck_card(eid)
                    elif old_zone == "DECK" and val != "DECK":
                        self.state.remove_opponent_deck_card(eid)

                    if val == "HAND" and old_zone != "HAND":
                        eff_hand_cid = cid or ent.get("card_id", "")
                        is_created = self._is_opponent_card_created(ent, old_zone, eff_hand_cid)
                        ent["is_created"] = is_created
                        pos = ent.get("zone_position", 0)
                        is_coin = ((self.state.turn <= 1 or self.state.mulligan_active) and pos == 5 and not getattr(self.state, "has_coin", False)) or ("COIN" in (cid or "").upper())
                        if is_coin:
                            self.opponent_coin_eid = eid

                        # Godfrey the Betrayer (Overdrawn kartın ele geri dönüşü)
                        is_overdrawn_card = bool(ent.get("is_overdrawn", False))
                        if not (cid or ent.get("card_id")) and self.state.opponent_overdrawn_queue and (self.state.opponent_has_godfrey or "Godfrey" in creator_name or "JAIL_509" in creator_name or is_created):
                            od_cid = self.state.opponent_overdrawn_queue.pop(0)
                            cid = od_cid
                            ent["card_id"] = od_cid
                            ent["is_overdrawn"] = True
                            is_overdrawn_card = True
                            od_info = self.card_db.get_by_id(od_cid) if self.card_db else None
                            if od_info:
                                ent["name"] = od_info.get("name", od_cid)
                                ent["cost"] = max(0, od_info.get("cost", 1) - 1)

                        is_sog_hidden = (
                            (bool(ent.get("is_start_of_game")) or self._in_start_of_game_block("GS"))
                            and not ent.get("was_in_play")
                            and not is_created
                        )
                        self.state.opponent_card_added_to_hand(
                            eid,
                            self.state.turn,
                            is_created,
                            is_coin=is_coin,
                            card_id="" if is_sog_hidden else (cid or ent.get("card_id", "")),
                            creator_name=creator_name,
                            is_overdrawn=is_overdrawn_card,
                            creator_cid=ent.get("creator_cid", ""),
                        )
                        if old_zone == "DECK" and not self.state.mulligan_active and self.state.turn > 0:
                            self._sync_opponent_hand_now()
                            self._sync_deck_counts_now()
                            self._record_replay("draw", "Drew a card", actor="opponent")
                    elif old_zone == "HAND" and val != "HAND":
                        if eid == getattr(self, "opponent_coin_eid", None):
                            self.opponent_coin_eid = None
                        self.state.opponent_card_removed_from_hand(eid)
                        self._sync_opponent_hand_now()
                        cinfo = self.card_db.get_by_id(cid) if cid else None
                        is_playable = self._is_real_playable_card(cid, cinfo)
                        if val in ("PLAY", "SECRET") and is_playable and eid not in self.seen_opponent_entities:
                            self._record_opponent_play_replay(eid, cid, cinfo)
                            if cid:
                                cname = (cinfo.get("name") or "").lower() if cinfo else ""
                                if cid == "TIME_005" or cid.startswith("TIME_005t") or "rafaam" in cname:
                                    self.state.record_rafaam_played(cid, is_friendly=False)
                                elif cid in ("BE_013t1", "BE_013t2", "BE_013t3", "BE_013t4", "BE_013t6"):
                                    self.state.record_cthun_ability(cid, is_friendly=False)
                                elif cid.lower() in ("dmf_254t3", "dmf_254t4", "dmf_254t5", "dmf_254t7"):
                                    self.state.record_shattered_cthun_piece(cid, is_friendly=False)
                                elif cid == "JAIL_509":
                                    self.state.opponent_has_godfrey = True
                    elif val in ("PLAY", "SECRET") and old_zone != "HAND":
                        # Internal Dark Gift spells (EDR_100t*) entering PLAY from SETASIDE are hidden; never record them here.
                        # old_zone != "HAND" olan minyonlar (Fleeing Ur'zul vb.), başlangıç kahramanları (HERO_04)
                        # ve çağırma tokenları ASLA rakip tarafından oynanmış sayılamaz!
                        self.state.remove_opponent_deck_card(eid)

                    if hasattr(self.state, "secret_tracker") and eid:
                        if val == "SECRET" and old_zone != "SECRET" and not ent.get("is_non_secret_zone"):
                            _sc_info = self.card_db.get_by_id(cid) if (cid and self.card_db) else None
                            _sec_cls = ent.get("card_class") or (_sc_info.get("cardClass") if _sc_info else "") or getattr(self.state, "opponent_class", "") or "MAGE"
                            _fmt = getattr(self.state, "game_format", "STANDARD") or "STANDARD"
                            self.state.secret_tracker.on_secret_added(eid, _sec_cls, game_format=_fmt, turn=self.state.turn, known_cid=cid or "")
                            self.state.notify()
                        elif old_zone == "SECRET" and val != "SECRET":
                            self.state.secret_tracker.on_secret_removed(eid, revealed_cid=cid or "")
                            self.state.notify()

                    if val == "GRAVEYARD" and old_zone in ("PLAY", "HAND") and cid and not self._is_hidden_dark_gift_card(cid, ent):
                        cinfo = self.card_db.get_by_id(cid) if cid else None
                        if cinfo:
                            ctype = cinfo.get("type", "")
                            if (ctype == "MINION" or ent.get("card_type") == "MINION") and old_zone == "PLAY":
                                self.state.record_opponent_minion_died(eid, cid, turn=self.state.turn)
                                if self.state.active_player_id == self.state.friendly_id and hasattr(self.state, "secret_tracker"):
                                    if self.state.secret_tracker.on_player_action("KILL_OPP_MINION"):
                                        self.state.notify()
                            elif ctype == "SPELL" or ent.get("card_type") == "SPELL":
                                self.state.record_opponent_spell_cast(eid, cid, turn=self.state.turn)
                            txt = (cinfo.get("text", "") or "").lower()
                            mech = [m.lower() for m in (cinfo.get("mechanics") or [])]
                            if ("starship piece" in txt or "starship piece" in mech) and old_zone == "PLAY":
                                self.state.record_starship_piece(eid, cid, is_friendly=False)

                    # Canlı senkronizasyon: Rakip elini ve fiziksel deste sayılarını güncelle
                    self._sync_opponent_hand_now()
                    self._sync_deck_counts_now()

            elif (tag == "PLAYSTATE" and val in ("WON", "LOST", "TIED", "CONCEDED")) or (tag == "STATE" and val == "COMPLETE"):
                self.state.game_status = "MATCH_OVER"
                self.state.mulligan_active = False
                self.state.clear_discover_choices()
                if not self.match_recorded and tag == "PLAYSTATE" and val in ("WON", "LOST", "CONCEDED") \
                        and getattr(self.state, "is_duos", False) and "#" in estr and self.state.friendly_id:
                    # Duos: oyuncu 1-2 ve 3-4 aynı takımda; sonucu takıma göre ver
                    _pid = self.duos_name_pid.get(estr.strip(), 0)
                    if _pid:
                        same_team = (_pid + 1) // 2 == (self.state.friendly_id + 1) // 2
                        won = val == "WON"
                        res = "WON" if (won == same_team) else "LOST"
                        self.match_recorded = True
                        self.state.record_match_result(res, replay_board=self._build_replay_snapshot())
                        self.state.reset_deck_on_match_end()
                if not self.match_recorded and tag == "PLAYSTATE" and val in ("WON", "LOST", "CONCEDED") \
                        and not getattr(self.state, "is_duos", False):
                    is_friendly = False
                    if self.friendly_tag and self.friendly_tag in estr:
                        is_friendly = True
                    elif self.state.friendly_name and (self.state.friendly_name in estr or estr.startswith(self.state.friendly_name)):
                        is_friendly = True
                    elif eid and (eid == self.state.friendly_id or eid == self.hero_entity_to_player.get(self.state.friendly_id)):
                        is_friendly = True

                    is_opponent = False
                    if self.state.opponent_name and self.state.opponent_name in estr:
                        is_opponent = True
                    elif eid and eid == self.state.opponent_id:
                        is_opponent = True

                    if is_friendly:
                        res = "LOST" if val in ("LOST", "CONCEDED") else "WON"
                        self.match_recorded = True
                        self.state.record_match_result(res, replay_board=self._build_replay_snapshot())
                        self.state.reset_deck_on_match_end()
                    elif is_opponent:
                        res = "WON" if val in ("LOST", "CONCEDED") else "LOST"
                        self.match_recorded = True
                        self.state.record_match_result(res, replay_board=self._build_replay_snapshot())
                        self.state.reset_deck_on_match_end()
                self.state.notify()
