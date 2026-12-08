import re
import threading
from typing import Any, Dict, List, Optional, Set, Tuple


class SecretTracker:
    """
    Tracks active opponent Secrets and narrows down possible candidates in real time
    based on official card text trigger classification + player actions that did NOT trigger them.
    Zero memory reading — powered purely by Power.log zone transitions and block events.
    """

    SECRET_CLASSES = ("MAGE", "HUNTER", "ROGUE", "PALADIN")

    def __init__(self, card_db):
        self.card_db = card_db
        self.lock = threading.RLock()
        self.active_secrets: Dict[int, Dict[str, Any]] = {}
        self.manual_eliminated: Set[str] = set()
        self.revealed_in_play: Set[str] = set()
        self._pool_cache: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}

    def reset(self):
        with self.lock:
            self.active_secrets.clear()
            self.manual_eliminated.clear()
            self.revealed_in_play.clear()

    @staticmethod
    def _clean_text(raw: str) -> str:
        txt = re.sub(r"<[^>]+>", "", (raw or "").replace("[x]", "").replace("\xa0", " "))
        return re.sub(r"\s+", " ", txt).strip()

    @classmethod
    def classify_secret(cls, card_info: Dict[str, Any]) -> Tuple[Set[str], str]:
        """
        Classifies a Secret's unconditional trigger actions from its official card text.
        Returns (eliminatable_on_actions, short_hint_label).
        Only marks actions that would UNCONDITIONALLY trigger the secret so we never false-eliminate.
        """
        txt = cls._clean_text(card_info.get("text", "")).lower()
        actions: Set[str] = set()
        hint = "Special"

        # Spell-cast triggers
        if re.search(r"(?:when|after) your opponent casts a spell\b", txt):
            if not any(cond in txt for cond in ("target", "minion", "two", "three", "cost", "3 or more", "4 or more")):
                actions.add("CAST_SPELL")
            hint = "On Spell"
        elif "casts a spell on a minion" in txt or "targets a minion with a spell" in txt:
            hint = "On Minion Spell"

        # Minion-play triggers
        elif re.search(r"(?:when|after) your opponent plays a minion\b", txt):
            if not any(cond in txt for cond in ("3 or more", "three", "four", "control", "mana", "cost", "next to")):
                actions.add("PLAY_MINION")
            hint = "On Minion"

        # Attack triggers
        elif re.search(r"(?:when|after) (?:your hero is attacked|an enemy attacks your hero)\b", txt):
            if "damage" not in txt or "attacks your hero" in txt or "hero is attacked" in txt:
                actions.add("ATTACK_HERO")
            hint = "On Hero Attack"
        elif re.search(r"(?:when|after) (?:a friendly minion is attacked|an enemy attacks a friendly minion)\b", txt):
            actions.add("ATTACK_MINION")
            hint = "On Minion Attack"
        elif re.search(r"(?:when|after) an enemy attacks\b", txt):
            if "minion" not in txt and "other" not in txt:
                actions.add("ATTACK_HERO")
                actions.add("ATTACK_MINION")
            hint = "On Attack"

        # Minion death triggers
        elif re.search(r"(?:when|after) a friendly minion dies\b", txt):
            if "only" not in txt and "another" not in txt and "2 or more" not in txt:
                actions.add("KILL_OPP_MINION")
            hint = "On Minion Death"

        # Hero Power triggers
        elif "uses their hero power" in txt:
            actions.add("HERO_POWER")
            hint = "On Hero Power"

        # Turn / Draw / Card count triggers
        elif "three cards in a turn" in txt or "plays three cards" in txt:
            hint = "3 Cards / Turn"
        elif "spends all their mana" in txt:
            hint = "0 Mana Left"
        elif "draws a card" in txt or "second card" in txt:
            hint = "On Draw"
        elif "start of your turn" in txt:
            hint = "Opp Turn Start"
        elif "end of your opponent's turn" in txt or "at the end of" in txt:
            hint = "On Turn End"
        elif "takes damage" in txt or "fatal damage" in txt:
            hint = "On Hero Damage"

        return actions, hint

    def _get_secret_pool(self, secret_class: str, game_format: str = "STANDARD") -> List[Dict[str, Any]]:
        cls_u = str(secret_class or "MAGE").upper()
        fmt_u = "WILD" if str(game_format or "STANDARD").upper() == "WILD" else "STANDARD"
        cache_key = (cls_u, fmt_u)
        if cache_key in self._pool_cache:
            return self._pool_cache[cache_key]

        if not self.card_db:
            return []

        by_name: Dict[str, Dict[str, Any]] = {}
        for cid, c in (getattr(self.card_db, "cards_by_id", {}) or {}).items():
            if not c or not c.get("collectible"):
                continue
            mechs = [str(m).upper() for m in (c.get("mechanics") or [])]
            if "SECRET" not in mechs:
                continue
            ccls = str(c.get("cardClass") or "").upper()
            if ccls != cls_u:
                continue
            name = str(c.get("name") or "").strip()
            if not name or name.startswith("[CORE "):
                continue
            if fmt_u == "STANDARD" and hasattr(self.card_db, "is_standard_card"):
                if not self.card_db.is_standard_card(cid):
                    continue

            actions, hint = self.classify_secret(c)
            entry = {
                "card_id": cid,
                "name": name,
                "cost": int(c.get("cost", 0) or 0),
                "class": cls_u,
                "hint": hint,
                "triggers": actions,
            }
            norm = name.lower()
            # Prefer CORE_ version in Standard, non-CORE in Wild
            prev = by_name.get(norm)
            if prev is None:
                by_name[norm] = entry
            elif fmt_u == "STANDARD" and cid.startswith("CORE_") and not prev["card_id"].startswith("CORE_"):
                by_name[norm] = entry
            elif fmt_u == "WILD" and not cid.startswith("CORE_") and prev["card_id"].startswith("CORE_"):
                by_name[norm] = entry

        pool = sorted(by_name.values(), key=lambda x: (x["name"], x["card_id"]))
        self._pool_cache[cache_key] = pool
        return pool

    def is_actual_secret_card(self, card_id: str) -> bool:
        """Returns True if card_id is a real Secret (not a Paladin Aura, Quest, Sigil, or Objective)."""
        if not card_id or not self.card_db:
            return False
        c = self.card_db.get_by_id(card_id)
        if not c:
            return False
        mechs = [str(m).upper() for m in (c.get("mechanics") or [])]
        return "SECRET" in mechs

    def reject_if_not_secret(self, entity_id: int, card_id: str) -> None:
        """If an entity in ZONE=SECRET is revealed as an Aura/Quest/Sigil/Objective, remove it immediately."""
        if not entity_id or not card_id:
            return
        if not self.is_actual_secret_card(card_id):
            self.on_secret_removed(entity_id)

    def on_secret_added(self, entity_id: int, secret_class: str, game_format: str = "STANDARD", turn: int = 1, known_cid: str = "") -> None:
        if not entity_id:
            return
        # Never track Paladin Auras (e.g. Reinforcement Aura), Quests, Sigils, or Objectives that share ZONE=SECRET!
        if known_cid and not self.is_actual_secret_card(known_cid):
            self.on_secret_removed(entity_id)
            return
        with self.lock:
            cls_u = str(secret_class or "").upper()
            if cls_u not in self.SECRET_CLASSES:
                # Fallback: if class not recognized (e.g. stolen secret without CLASS tag), default to MAGE/HUNTER/ROGUE/PALADIN
                cls_u = cls_u if cls_u else "MAGE"
            pool = self._get_secret_pool(cls_u, game_format)
            if known_cid:
                self.revealed_in_play.add(known_cid)
            self.active_secrets[int(entity_id)] = {
                "entity_id": int(entity_id),
                "class": cls_u,
                "format": game_format or "STANDARD",
                "turn_played": int(turn or 1),
                "known_cid": known_cid or "",
                "candidates": [p["card_id"] for p in pool],
                "eliminated": set(),
            }

    def on_secret_removed(self, entity_id: int, revealed_cid: str = "") -> None:
        with self.lock:
            removed = self.active_secrets.pop(int(entity_id), None)
            if revealed_cid:
                self.revealed_in_play.discard(revealed_cid)
                # Since Hearthstone prevents duplicate active secrets, remove revealed_cid from any older remaining secrets
                for sec in self.active_secrets.values():
                    if removed and sec["turn_played"] <= removed["turn_played"]:
                        sec["eliminated"].add(revealed_cid)
            if not self.active_secrets:
                self.manual_eliminated.clear()

    def on_player_action(self, action_type: str) -> bool:
        """
        Called after a friendly action resolves (BLOCK_END) while opponent secrets are still in play.
        Eliminates any candidate secret that would have unconditionally triggered on action_type.
        """
        act = str(action_type or "").upper()
        if not act:
            return False
        changed = False
        with self.lock:
            if not self.active_secrets:
                return False
            for sec in self.active_secrets.values():
                if sec.get("known_cid"):
                    continue
                pool = self._get_secret_pool(sec["class"], sec["format"])
                by_id = {p["card_id"]: p for p in pool}
                for cid in sec["candidates"]:
                    if cid in sec["eliminated"]:
                        continue
                    info = by_id.get(cid)
                    if info and act in info["triggers"]:
                        sec["eliminated"].add(cid)
                        changed = True
        return changed

    def toggle_manual_elimination(self, card_id: str) -> None:
        if not card_id:
            return
        with self.lock:
            if card_id in self.manual_eliminated:
                self.manual_eliminated.remove(card_id)
            else:
                self.manual_eliminated.add(card_id)

    def get_view(self) -> Dict[str, Any]:
        """Returns combined active opponent secret state for HUD rendering."""
        with self.lock:
            if not self.active_secrets:
                return {
                    "active_count": 0,
                    "remaining_count": 0,
                    "classes": [],
                    "candidates": [],
                }

            classes: List[str] = []
            # A secret card_id is still possible if ANY active secret slot has it un-eliminated
            merged: Dict[str, Dict[str, Any]] = {}
            possible_any: Set[str] = set()

            for sec in self.active_secrets.values():
                cls_u = sec["class"]
                if cls_u not in classes:
                    classes.append(cls_u)
                pool = self._get_secret_pool(cls_u, sec["format"])
                by_id = {p["card_id"]: p for p in pool}
                for cid in sec["candidates"]:
                    info = by_id.get(cid)
                    if not info:
                        continue
                    if cid not in merged:
                        merged[cid] = {
                            "card_id": cid,
                            "name": info["name"],
                            "cost": info["cost"],
                            "class": info["class"],
                            "hint": info["hint"],
                        }
                    if cid not in sec["eliminated"] and cid not in self.manual_eliminated:
                        possible_any.add(cid)

            out_list = []
            for cid, item in merged.items():
                is_elim = cid not in possible_any
                out_list.append({
                    **item,
                    "eliminated": is_elim,
                })
            # Possible secrets first (alphabetical), eliminated secrets dimmed at bottom
            out_list.sort(key=lambda x: (1 if x["eliminated"] else 0, x["name"]))
            rem_cnt = sum(1 for x in out_list if not x["eliminated"])

            return {
                "active_count": len(self.active_secrets),
                "remaining_count": rem_cnt,
                "classes": classes,
                "candidates": out_list,
            }
