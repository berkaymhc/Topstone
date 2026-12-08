import json
import os
import threading
from typing import Any, Dict, List, Optional

from src.utils.paths import get_writable_data_path


PACK_EXPANSIONS: List[Dict[str, str]] = [
    {"code": "ESCAPEFROM_VIOLET_HOLD", "name": "Escape from Violet Hold"},
    {"code": "CATACLYSM", "name": "Cataclysm"},
    {"code": "TIME_TRAVEL", "name": "Across the Timeways"},
    {"code": "THE_LOST_CITY", "name": "The Lost City of Un'Goro"},
    {"code": "EMERALD_DREAM", "name": "Into the Emerald Dream"},
    {"code": "SPACE", "name": "The Great Dark Beyond"},
    {"code": "ISLAND_VACATION", "name": "Perils in Paradise"},
    {"code": "WHIZBANGS_WORKSHOP", "name": "Whizbang's Workshop"},
    {"code": "STANDARD", "name": "Standard Pack"},
    {"code": "CLASS", "name": "Class Pack"},
    {"code": "WILD", "name": "Wild Pack"},
]

PACK_TYPES: Dict[str, Dict[str, Any]] = {
    "normal": {
        "label": "Normal",
        "avg_dust": 102,
        "leg_base_pct": 5.0,
        "leg_pity": 40,
        "leg_first10_pity": 10,
        "epic_base_pct": 21.0,
        "epic_pity": 10,
        "sig_base_pct": 0.55,
        "sig_pity": 361,
        "gleg_base_pct": 0.55,
        "gleg_pity": 361,
        "primary_key": "legendary",
        "primary_title": "LEGENDARY",
        "primary_color": "#f97316",
        "secondary_title": "EPIC",
        "secondary_color": "#a855f7",
    },
    "golden": {
        "label": "Golden",
        "avg_dust": 468,
        "leg_base_pct": 5.0,
        "leg_pity": 40,
        "leg_first10_pity": 10,
        "epic_base_pct": 21.0,
        "epic_pity": 10,
        "sig_base_pct": 5.0,
        "sig_pity": 40,
        "gleg_base_pct": 5.0,
        "gleg_pity": 40,
        "primary_key": "legendary",
        "primary_title": "GOLDEN LEG.",
        "primary_color": "#fbbf24",
        "secondary_title": "GOLDEN EPIC",
        "secondary_color": "#c084fc",
    },
    "signature_golden": {
        "label": "Sig. Golden",
        "avg_dust": 580,
        "leg_base_pct": 5.0,
        "leg_pity": 40,
        "leg_first10_pity": 10,
        "epic_base_pct": 21.0,
        "epic_pity": 10,
        "sig_base_pct": 15.1,
        "sig_pity": 14,
        "gleg_base_pct": 5.0,
        "gleg_pity": 40,
        "primary_key": "signature",
        "primary_title": "SIGNATURE LEG.",
        "primary_color": "#38bdf8",
        "secondary_title": "GOLDEN EPIC",
        "secondary_color": "#c084fc",
    },
}


def compute_pity_chance(base_pct: float, packs_since: int, pity_cap: int) -> float:
    """
    Computes the live next-pack drop probability (%) given official base average rate,
    packs opened since last hit, and the hard pity timer ceiling.
    Hits 100.0% when packs_since >= pity_cap - 1 (guaranteed on the very next pack).
    """
    cap = max(1, int(pity_cap))
    since = max(0, int(packs_since))
    remaining = cap - since
    if remaining <= 1:
        return 100.0
    pity_ramp = 100.0 / float(remaining)
    return round(min(100.0, max(float(base_pct), pity_ramp)), 1)


class PackProbabilityTracker:
    """
    Tracks per-expansion / per-pack-type pity timers and computes official Blizzard
    Hearthstone pack drop probabilities (Normal, Golden, Signature Golden).
    100% local persistence in data/pack_pity.json with zero memory reading.
    """

    def __init__(self, data_file: Optional[str] = None):
        self.data_file = data_file or get_writable_data_path("pack_pity.json", seed_from_bundle=False)
        self.lock = threading.RLock()
        os.makedirs(os.path.dirname(self.data_file), exist_ok=True)
        self._store: Dict[str, Any] = self._load()

    def _load(self) -> Dict[str, Any]:
        if os.path.exists(self.data_file):
            try:
                with open(self.data_file, "r", encoding="utf-8") as f:
                    d = json.load(f)
                    if isinstance(d, dict) and isinstance(d.get("trackers"), dict):
                        return d
            except Exception:
                pass
        return {
            "selected_set": PACK_EXPANSIONS[0]["code"],
            "selected_type": "normal",
            "trackers": {},
        }

    def _save(self) -> None:
        try:
            with open(self.data_file, "w", encoding="utf-8") as f:
                json.dump(self._store, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _bucket_key(self, set_code: str, pack_type: str) -> str:
        s = (set_code or PACK_EXPANSIONS[0]["code"]).strip().upper()
        p = pack_type if pack_type in PACK_TYPES else "normal"
        return f"{s}__{p}"

    def _get_entry(self, set_code: str, pack_type: str) -> Dict[str, Any]:
        key = self._bucket_key(set_code, pack_type)
        trackers = self._store.setdefault("trackers", {})
        if key not in trackers or not isinstance(trackers[key], dict):
            trackers[key] = {
                "total_opened": 0,
                "since_legendary": 0,
                "since_epic": 0,
                "since_signature": 0,
                "first_10_active": True,
                "history": [],
            }
        entry = trackers[key]
        entry.setdefault("total_opened", 0)
        entry.setdefault("since_legendary", 0)
        entry.setdefault("since_epic", 0)
        entry.setdefault("since_signature", 0)
        entry.setdefault("first_10_active", True)
        entry.setdefault("history", [])
        return entry

    def get_selection(self) -> Dict[str, str]:
        with self.lock:
            set_code = str(self._store.get("selected_set") or PACK_EXPANSIONS[0]["code"])
            pack_type = str(self._store.get("selected_type") or "normal")
            if pack_type not in PACK_TYPES:
                pack_type = "normal"
            return {"set_code": set_code, "pack_type": pack_type}

    def set_selection(self, set_code: Optional[str] = None, pack_type: Optional[str] = None) -> None:
        with self.lock:
            if set_code:
                self._store["selected_set"] = str(set_code).strip().upper()
            if pack_type and pack_type in PACK_TYPES:
                self._store["selected_type"] = pack_type
            self._save()

    def toggle_first_10(self, set_code: str, pack_type: str) -> bool:
        with self.lock:
            entry = self._get_entry(set_code, pack_type)
            entry["first_10_active"] = not bool(entry.get("first_10_active", True))
            self._save()
            return bool(entry["first_10_active"])

    def record_pack(
        self,
        set_code: str,
        pack_type: str,
        got_epic: bool = False,
        got_legendary: bool = False,
        got_signature: bool = False,
    ) -> Dict[str, Any]:
        with self.lock:
            entry = self._get_entry(set_code, pack_type)
            # Save undo snapshot (keep last 40 steps)
            snap = {
                "total_opened": int(entry["total_opened"]),
                "since_legendary": int(entry["since_legendary"]),
                "since_epic": int(entry["since_epic"]),
                "since_signature": int(entry["since_signature"]),
                "first_10_active": bool(entry["first_10_active"]),
            }
            hist = entry.setdefault("history", [])
            hist.append(snap)
            if len(hist) > 40:
                del hist[:-40]

            entry["total_opened"] = int(entry["total_opened"]) + 1

            if got_legendary:
                entry["since_legendary"] = 0
                entry["first_10_active"] = False
            else:
                entry["since_legendary"] = int(entry["since_legendary"]) + 1
                if entry["first_10_active"] and entry["since_legendary"] >= 10:
                    entry["first_10_active"] = False

            if got_epic:
                entry["since_epic"] = 0
            else:
                entry["since_epic"] = int(entry["since_epic"]) + 1

            if got_signature:
                entry["since_signature"] = 0
            else:
                entry["since_signature"] = int(entry["since_signature"]) + 1

            self._save()
            return self.get_snapshot(set_code, pack_type)

    def undo_last(self, set_code: str, pack_type: str) -> Dict[str, Any]:
        with self.lock:
            entry = self._get_entry(set_code, pack_type)
            hist = entry.get("history", [])
            if hist:
                prev = hist.pop()
                entry["total_opened"] = int(prev.get("total_opened", 0))
                entry["since_legendary"] = int(prev.get("since_legendary", 0))
                entry["since_epic"] = int(prev.get("since_epic", 0))
                entry["since_signature"] = int(prev.get("since_signature", 0))
                entry["first_10_active"] = bool(prev.get("first_10_active", True))
                self._save()
            return self.get_snapshot(set_code, pack_type)

    def reset_set(self, set_code: str, pack_type: str) -> Dict[str, Any]:
        with self.lock:
            key = self._bucket_key(set_code, pack_type)
            self._store.setdefault("trackers", {})[key] = {
                "total_opened": 0,
                "since_legendary": 0,
                "since_epic": 0,
                "since_signature": 0,
                "first_10_active": True,
                "history": [],
            }
            self._save()
            return self.get_snapshot(set_code, pack_type)

    def get_snapshot(self, set_code: Optional[str] = None, pack_type: Optional[str] = None) -> Dict[str, Any]:
        with self.lock:
            sel = self.get_selection()
            s_code = (set_code or sel["set_code"]).strip().upper()
            p_type = pack_type if (pack_type in PACK_TYPES) else sel["pack_type"]
            meta = PACK_TYPES[p_type]
            entry = self._get_entry(s_code, p_type)

            first_10 = bool(entry.get("first_10_active", True))
            total_opened = int(entry.get("total_opened", 0))
            since_leg = int(entry.get("since_legendary", 0))
            since_epic = int(entry.get("since_epic", 0))
            since_sig = int(entry.get("since_signature", 0))

            leg_cap = meta["leg_first10_pity"] if first_10 else meta["leg_pity"]
            leg_base = 10.0 if first_10 else meta["leg_base_pct"]
            leg_next_pct = compute_pity_chance(leg_base, since_leg, leg_cap)
            leg_left = max(1, leg_cap - since_leg)

            epic_cap = meta["epic_pity"]
            epic_next_pct = compute_pity_chance(meta["epic_base_pct"], since_epic, epic_cap)
            epic_left = max(1, epic_cap - since_epic)

            sig_cap = meta["sig_pity"]
            sig_next_pct = compute_pity_chance(meta["sig_base_pct"], since_sig, sig_cap)
            sig_left = max(1, sig_cap - since_sig)

            if p_type == "normal":
                rows = [
                    {
                        "name": "Legendary",
                        "color": "#f97316",
                        "next_pct": f"{leg_next_pct:.1f}%",
                        "avg": "1 in 20 (5.0%)",
                        "pity": f"{min(since_leg, leg_cap)}/{leg_cap}",
                        "highlight": leg_next_pct >= 20.0,
                        "tooltip": "Guaranteed within 40 packs (or first 10 packs of a new expansion). Avg ~1.0% per card slot.",
                    },
                    {
                        "name": "Epic",
                        "color": "#a855f7",
                        "next_pct": f"{epic_next_pct:.1f}%",
                        "avg": "1 in 5 (21.0%)",
                        "pity": f"{min(since_epic, epic_cap)}/{epic_cap}",
                        "highlight": epic_next_pct >= 50.0,
                        "tooltip": "Guaranteed at least 1 Epic within 10 packs. Avg ~4.2% per card slot.",
                    },
                    {
                        "name": "Rare",
                        "color": "#3b82f6",
                        "next_pct": "100%",
                        "avg": "~1.14 / pack",
                        "pity": "Every pack",
                        "highlight": False,
                        "tooltip": "Every pack guarantees at least 1 Rare (or better) card. Avg ~22.8% per card.",
                    },
                    {
                        "name": "Common",
                        "color": "#94a3b8",
                        "next_pct": "~70%/card",
                        "avg": "~3.50 / pack",
                        "pity": "—",
                        "highlight": False,
                        "tooltip": "Standard Common cards account for ~70% of all individual card drops.",
                    },
                    {
                        "name": "Signature Leg.",
                        "color": "#38bdf8",
                        "next_pct": f"{sig_next_pct:.2f}%" if sig_next_pct < 1.0 else f"{sig_next_pct:.1f}%",
                        "avg": "1 in 181 (0.6%)",
                        "pity": f"{min(since_sig, sig_cap)}/{sig_cap}",
                        "highlight": False,
                        "tooltip": "Replaces a Common slot in Normal Packs. Hard pity timer: 361 packs.",
                    },
                    {
                        "name": "Golden Leg.",
                        "color": "#fbbf24",
                        "next_pct": "0.6%",
                        "avg": "1 in 181 (0.6%)",
                        "pity": "361 max",
                        "highlight": False,
                        "tooltip": "Golden Legendary drop rate in Normal Packs (~0.55% per pack, pity timer 361).",
                    },
                    {
                        "name": "Golden Epic",
                        "color": "#e879f9",
                        "next_pct": "1.4%",
                        "avg": "1 in 71 (1.4%)",
                        "pity": "142 max",
                        "highlight": False,
                        "tooltip": "Golden Epic drop rate in Normal Packs (~1.4% per pack, pity timer 142).",
                    },
                    {
                        "name": "Golden Rare",
                        "color": "#60a5fa",
                        "next_pct": "6.9%",
                        "avg": "1 in 15",
                        "pity": "—",
                        "highlight": False,
                        "tooltip": "Golden Rare drop rate in Normal Packs (~1.4% per card, ~1 in 15 packs).",
                    },
                    {
                        "name": "Golden Common",
                        "color": "#cbd5e1",
                        "next_pct": "7.9%",
                        "avg": "1 in 13",
                        "pity": "—",
                        "highlight": False,
                        "tooltip": "Golden Common drop rate in Normal Packs (~1.6% per card, ~1 in 13 packs).",
                    },
                ]
                primary_card = {
                    "title": "LEGENDARY",
                    "color": "#f97316",
                    "next_pct": leg_next_pct,
                    "since": since_leg,
                    "cap": leg_cap,
                    "left": leg_left,
                    "guaranteed_next": leg_left <= 1,
                }
            elif p_type == "golden":
                rows = [
                    {
                        "name": "Golden Leg.",
                        "color": "#fbbf24",
                        "next_pct": f"{leg_next_pct:.1f}%",
                        "avg": "1 in 20 (5.0%)",
                        "pity": f"{min(since_leg, leg_cap)}/{leg_cap}",
                        "highlight": leg_next_pct >= 20.0,
                        "tooltip": "Golden Packs guarantee a Golden Legendary within 40 packs (first 10 packs for a new set).",
                    },
                    {
                        "name": "Signature Leg.",
                        "color": "#38bdf8",
                        "next_pct": f"{sig_next_pct:.1f}%",
                        "avg": "1 in 20 (5.0%)",
                        "pity": f"{min(since_sig, sig_cap)}/{sig_cap}",
                        "highlight": sig_next_pct >= 20.0,
                        "tooltip": "In standard Golden Packs, Signature Legendaries average 1 in 20 packs (pity timer 40).",
                    },
                    {
                        "name": "Golden Epic",
                        "color": "#c084fc",
                        "next_pct": f"{epic_next_pct:.1f}%",
                        "avg": "1 in 5 (21.0%)",
                        "pity": f"{min(since_epic, epic_cap)}/{epic_cap}",
                        "highlight": epic_next_pct >= 50.0,
                        "tooltip": "Guaranteed at least 1 Golden Epic within 10 Golden Packs.",
                    },
                    {
                        "name": "Golden Rare",
                        "color": "#60a5fa",
                        "next_pct": "100%",
                        "avg": "~1.14 / pack",
                        "pity": "Every pack",
                        "highlight": False,
                        "tooltip": "Every Golden Pack guarantees at least 1 Golden Rare or better.",
                    },
                    {
                        "name": "Golden Common",
                        "color": "#cbd5e1",
                        "next_pct": "~70%/card",
                        "avg": "~3.50 / pack",
                        "pity": "—",
                        "highlight": False,
                        "tooltip": "All remaining cards in a Golden Pack are Golden Commons.",
                    },
                ]
                primary_card = {
                    "title": "GOLDEN LEG.",
                    "color": "#fbbf24",
                    "next_pct": leg_next_pct,
                    "since": since_leg,
                    "cap": leg_cap,
                    "left": leg_left,
                    "guaranteed_next": leg_left <= 1,
                }
            else:  # signature_golden
                rows = [
                    {
                        "name": "Signature Leg.",
                        "color": "#38bdf8",
                        "next_pct": f"{sig_next_pct:.1f}%",
                        "avg": "1 in 7 (15.1%)",
                        "pity": f"{min(since_sig, sig_cap)}/{sig_cap}",
                        "highlight": sig_next_pct >= 25.0,
                        "tooltip": "Signature Golden Packs have a massive 15.1% avg Signature Legendary rate with a 14-pack pity timer!",
                    },
                    {
                        "name": "Golden Leg.",
                        "color": "#fbbf24",
                        "next_pct": f"{leg_next_pct:.1f}%",
                        "avg": "1 in 20 (5.0%)",
                        "pity": f"{min(since_leg, leg_cap)}/{leg_cap}",
                        "highlight": leg_next_pct >= 20.0,
                        "tooltip": "Independent Golden Legendary pity timer (40 packs / first 10 packs).",
                    },
                    {
                        "name": "Golden Epic",
                        "color": "#c084fc",
                        "next_pct": f"{epic_next_pct:.1f}%",
                        "avg": "1 in 5 (21.0%)",
                        "pity": f"{min(since_epic, epic_cap)}/{epic_cap}",
                        "highlight": epic_next_pct >= 50.0,
                        "tooltip": "Guaranteed at least 1 Golden Epic within 10 packs.",
                    },
                    {
                        "name": "Golden Rare",
                        "color": "#60a5fa",
                        "next_pct": "100%",
                        "avg": "~1.14 / pack",
                        "pity": "Every pack",
                        "highlight": False,
                        "tooltip": "Guaranteed at least 1 Golden Rare or better per pack.",
                    },
                    {
                        "name": "Golden Common",
                        "color": "#cbd5e1",
                        "next_pct": "~65%/card",
                        "avg": "~3.25 / pack",
                        "pity": "—",
                        "highlight": False,
                        "tooltip": "Remaining slots are Golden Commons.",
                    },
                ]
                primary_card = {
                    "title": "SIGNATURE LEG.",
                    "color": "#38bdf8",
                    "next_pct": sig_next_pct,
                    "since": since_sig,
                    "cap": sig_cap,
                    "left": sig_left,
                    "guaranteed_next": sig_left <= 1,
                }

            secondary_card = {
                "title": meta["secondary_title"],
                "color": meta["secondary_color"],
                "next_pct": epic_next_pct,
                "since": since_epic,
                "cap": epic_cap,
                "left": epic_left,
                "guaranteed_next": epic_left <= 1,
            }

            return {
                "set_code": s_code,
                "pack_type": p_type,
                "pack_type_label": meta["label"],
                "avg_dust": meta["avg_dust"],
                "total_opened": total_opened,
                "first_10_active": first_10,
                "can_undo": bool(entry.get("history")),
                "primary_pity": primary_card,
                "secondary_pity": secondary_card,
                "rows": rows,
            }
