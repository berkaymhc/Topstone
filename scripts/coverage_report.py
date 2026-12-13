"""Topstone card coverage report (read-only).

Finds collectible cards whose text depends on game history or a hidden counter ("this game",
"died", "discard", "corpse", "herald", "excavate", "while holding this"...) but that Topstone has
no handling for. Run it after every new expansion / balance patch to see what is missing before
players notice.

A card counts as covered when ANY of these is true:
  1. CardImpactDetector.detect_impact() returns a result for it (hover pools), using a synthetic
     game state that has spells cast, dead minions, played and discarded cards in it;
  2. its text matches a GameState.PLAYER_COUNTER_TAGS regex (counter pack);
  3. its card ID (or the ID without CORE_/VAN_ prefix) appears as a string literal in src/ or main.py
     (special-cased cards such as Rafaam, Starship pieces, King Llane...);
  4. it puts cards on the bottom of your deck and the parser's bottom-of-deck tracking recognises it;
  5. it is listed in scripts/coverage_reviewed.json: checked by hand, no tracker work needed (usually
     because Hearthstone already shows it: card glow, cost on the card, "(x left)" text). Edit that file
     when you review a card.
This is a heuristic: a "covered" card may still be wrong and a few "missing" cards may be handled
generically by the parser. Treat the list as a to-check list, sorted by how often the card is played.

Priority (kind):
  POOL    - the card picks something random/discovered from game history: a hover pool would help
  COUNTER - the card scales with a count the game does not show clearly
  OTHER   - mentions a tracked mechanic; low priority

Popularity comes from the cached HSReplay meta in data/live_meta_cache (games played by decks that
contain the card). Missing cache files just mean popularity 0.

Usage (project root):
  python scripts/coverage_report.py                 # cards seen in cached meta decks
  python scripts/coverage_report.py --format standard  # only cards in the Standard meta
  python scripts/coverage_report.py --all           # every collectible card
  python scripts/coverage_report.py --set TIME_TRAVEL --set THE_LOST_CITY
  python scripts/coverage_report.py --json out.json # also write machine-readable output
Report: community/coverage/coverage_YYYY-MM-DD[_standard|_wild].md (gitignored). Writes nothing else.
"""
import argparse
import datetime
import glob
import json
import os
import re
import sys
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# phrase regex -> mechanic label. Order matters only for the label shown in the report.
RELEVANT_PATTERNS: List[Tuple[str, str]] = [
    (r"you'?ve cast this game|spells? you'?ve cast|cast this game", "spells cast"),
    (r"died this (?:game|turn)|that died|has died", "minions died"),
    (r"you'?ve (?:played|summoned)[^.]*this game|played this game|summoned this game", "cards played"),
    (r"discard", "discard"),
    (r"\bcorpses?\b", "corpses"),
    (r"\bherald", "herald"),
    (r"\bexcavate", "excavate"),
    (r"while holding this|while this is in your hand", "while holding"),
    (r"bottom of your deck", "deck bottom"),
    (r"this game", "game history"),
]
_RELEVANT_RX = [(re.compile(rx), label) for rx, label in RELEVANT_PATTERNS]

# A random / discovered result taken from game history -> a hover pool would answer "what can I get?"
# The history list itself is the object: "a copy of a spell you've cast", "minions that died", ...
_POOL_RX = re.compile(
    r"\b(discover|cop(?:y|ies)|resurrect|recast|cast (?:a|all|each|copies|\d)|(?:get|add|summon|shuffle) "
    r"(?:a |an |\d |two |three )?(?:random )?(?:copy|copies|friendly|of))\b[^.]*?"
    r"(spells? you'?ve cast|spells? you cast|that died|you'?ve played|you played|you'?ve discarded|"
    r"you discarded|died this game)"
)
_COUNTER_RX = re.compile(
    r"for each|for every|improved by|if you'?ve|if \d+ |costs? \(\d+\) less|\(\d+\) left|@|times? this game|"
    r"while holding this"
)

_ID_LITERAL_RX = re.compile(r"[\"']([A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+)[\"']")
_PREFIXES = ("CORE_", "VAN_", "LEG_", "FB_")


def clean_text(text: Optional[str]) -> str:
    text = re.sub(r"<[^>]+>|\[x\]|[$#]", "", text or "").replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip().lower()


def relevant_mechanics(text: str) -> List[str]:
    """Labels of the tracked mechanics a (cleaned) card text mentions."""
    labels = [label for rx, label in _RELEVANT_RX if rx.search(text)]
    if len(labels) > 1 and "game history" in labels:
        labels.remove("game history")  # a more specific label already explains it
    return labels


def classify_kind(text: str) -> str:
    if _POOL_RX.search(text):
        return "POOL"
    if _COUNTER_RX.search(text):
        return "COUNTER"
    return "OTHER"


def base_id(cid: str) -> str:
    for p in _PREFIXES:
        if cid.startswith(p):
            return cid[len(p):]
    return cid


def source_id_literals(paths: Iterable[str]) -> Set[str]:
    """Every card-ID-like string literal in the given source files."""
    found: Set[str] = set()
    for path in paths:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                found.update(_ID_LITERAL_RX.findall(f.read()))
        except OSError:
            pass
    return found


def id_in_source(cid: str, literals: Set[str]) -> bool:
    for cand in {cid, base_id(cid)}:
        if cand in literals:
            return True
        # startswith("TIME_005") style checks also cover TIME_005t1, but not TIME_0050
        for lit in literals:
            if len(lit) >= 5 and cand.startswith(lit) and len(cand) > len(lit) and not cand[len(lit)].isdigit():
                return True
    return False


def _entry(c: Dict[str, Any], **extra) -> Dict[str, Any]:
    races = c.get("races") or ([c["race"]] if c.get("race") else [])
    e = {
        "card_id": c.get("id", ""), "name": c.get("name", ""), "cost": c.get("cost", 0),
        "type": c.get("type", ""), "school": c.get("spellSchool", ""), "races": races,
        "card_class": c.get("cardClass", ""), "attack": c.get("attack", 0), "health": c.get("health", 0),
        "text": c.get("text", ""), "mechanics": c.get("mechanics") or [],
        "has_deathrattle": "DEATHRATTLE" in (c.get("mechanics") or []),
        "started_in_deck": True, "count": 1,
    }
    e.update(extra)
    return e


def synthetic_state(cards: List[Dict[str, Any]]) -> Dict[str, Any]:
    """A mid-game state with something in every history list, so pool handlers have data to return."""
    spells = [c for c in cards if c.get("type") == "SPELL" and c.get("spellSchool")][:12]
    minions = [c for c in cards if c.get("type") == "MINION"]
    dr = [c for c in minions if "DEATHRATTLE" in (c.get("mechanics") or [])][:6]
    plain = minions[:12]
    side = {
        "spells_cast": [_entry(c, turn=3) for c in spells],
        "dead_minions": [_entry(c, turn=4) for c in dr + plain[:6]],
        "cards_played": [_entry(c, turn=2) for c in plain + spells[:4]],
        "cards_discarded": [_entry(c, turn=5) for c in plain[6:10]],
        "in_deck": [_entry(c) for c in plain + spells[:6]],
        "cards": [_entry(c) for c in plain + spells[:6]],
        "hand_cards": [_entry(c) for c in plain[:4] + spells[:2]],
        "starship": {"pieces": [_entry(c) for c in plain[:3]]},
    }
    return {"turn": 7, "player": side, "opponent": dict(side)}


def load_cards() -> List[Dict[str, Any]]:
    for name in ("cards.json", "cards_standard.json"):
        path = os.path.join(ROOT, "data", name)
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            cards = data if isinstance(data, list) else list(data.values())
            return [c for c in cards if c.get("collectible") and c.get("set") not in ("HERO_SKINS",)]
    sys.exit("No card database found in data/ (start Topstone once to download it).")


def meta_popularity(by_dbf: Dict[int, Dict[str, Any]]) -> Dict[str, Dict[str, int]]:
    """card_id -> {"games", "decks", "standard", "wild"} summed over every cached HSReplay meta file."""
    from src.cards.deckstrings import parse_deckstring
    pop: Dict[str, Dict[str, int]] = defaultdict(lambda: {"games": 0, "decks": 0, "standard": 0, "wild": 0})
    seen: Set[Tuple[str, str]] = set()
    for path in glob.glob(os.path.join(ROOT, "data", "live_meta_cache", "*.json")):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        for deck in (data.get("deckStats") or []) if isinstance(data, dict) else []:
            code = deck.get("decklist") or ""
            key = (code, str(deck.get("timePeriod", "")))
            if not code or key in seen:
                continue
            seen.add(key)
            try:
                parsed = parse_deckstring(code)
            except Exception:
                continue
            games = int(deck.get("totalGames") or 0)
            fmt = str(deck.get("format") or data.get("format") or "").lower()
            dbfs = dict(parsed.get("cards") or {})
            for sb in (parsed.get("sideboards") or {}).values():
                dbfs.update(sb)
            for dbf in dbfs:
                c = by_dbf.get(int(dbf))
                if c:
                    pop[c["id"]]["games"] += games
                    pop[c["id"]]["decks"] += 1
                    if fmt in ("standard", "wild"):
                        pop[c["id"]][fmt] += games
    return pop


def analyze(cards: List[Dict[str, Any]], popularity: Dict[str, Dict[str, int]],
            literals: Set[str]) -> List[Dict[str, Any]]:
    from src.engine.card_impact import CardImpactDetector
    from src.engine.game_state import GameState

    by_id = {c["id"]: c for c in cards}

    class _DB:
        def get_by_id(self, cid):
            return by_id.get(cid)

    from src.parsers.power_parser import PowerParser
    bottom_rx = PowerParser._PUT_ON_BOTTOM_RX
    reviewed = load_reviewed()

    detector = CardImpactDetector(_DB())
    state = synthetic_state(cards)
    counter_rx = [(k, re.compile(rx)) for k, (_tag, rx) in GameState.PLAYER_COUNTER_TAGS.items()]

    rows = []
    for c in cards:
        text = clean_text(c.get("text"))
        mechs = relevant_mechanics(text)
        if not mechs:
            continue
        covered_by: List[str] = []
        try:
            if detector.detect_impact(c["id"], state, True):
                covered_by.append("hover pool")
        except Exception as e:  # a crashing handler is a finding too
            covered_by.append(f"ERROR: {type(e).__name__}: {e}"[:120])
        counters = [k for k, rx in counter_rx if rx.search(text)]
        if counters:
            covered_by.append("counter: " + ", ".join(counters))
        if id_in_source(c["id"], literals):
            covered_by.append("special-cased in code")
        if bottom_rx.search(text) and "shuffle" not in text:
            covered_by.append("deck-bottom tracking")
        if "excavate" in mechs and not covered_by and not re.search(r"excavated (?:twice|\d+ times)", text):
            covered_by.append("excavate tier badge")  # the overlay already shows the Excavate tier
        note = reviewed.get(c["id"]) or reviewed.get(base_id(c["id"]))
        if note and not covered_by:
            covered_by.append("reviewed: " + note)
        p = popularity.get(c["id"]) or popularity.get(base_id(c["id"])) or {"games": 0, "decks": 0, "standard": 0, "wild": 0}
        rows.append({
            "id": c["id"], "name": c.get("name", ""), "set": c.get("set", ""), "class": c.get("cardClass", ""),
            "text": text, "mechanics": mechs, "kind": classify_kind(text),
            "covered_by": covered_by,
            "covered": any(not x.startswith("ERROR") for x in covered_by),
            "error": next((x for x in covered_by if x.startswith("ERROR")), ""),
            "games": p["games"], "decks": p["decks"], "standard": p["standard"], "wild": p["wild"],
        })
    return rows


REVIEWED_FILE = os.path.join(ROOT, "scripts", "coverage_reviewed.json")


def load_reviewed() -> Dict[str, str]:
    """card_id -> reason it needs no tracker support (hand-maintained)."""
    try:
        with open(REVIEWED_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return {k: str(v.get("reason", "") if isinstance(v, dict) else v) for k, v in data.items() if not k.startswith("_")}


def write_markdown(rows: List[Dict[str, Any]], scope: str, path: str, sort_format: str = "") -> None:
    kind_order = {"POOL": 0, "COUNTER": 1, "OTHER": 2}
    missing = sorted((r for r in rows if not r["covered"]),
                     key=lambda r: (kind_order[r["kind"]],
                                    *((-r["wild"], -r["standard"]) if sort_format == "wild" else (-r["standard"], -r["wild"])),
                                    r["set"], r["name"]))
    errors = [r for r in rows if r["error"]]
    covered = [r for r in rows if r["covered"]]
    total = len(rows)

    by_set: Dict[str, List[int]] = defaultdict(lambda: [0, 0])
    for r in rows:
        by_set[r["set"]][0] += 1
        by_set[r["set"]][1] += 1 if r["covered"] else 0

    def short(s: str, n: int = 110) -> str:
        s = s.replace("|", "/")
        return s if len(s) <= n else s[: n - 1] + "…"

    out = [
        f"# Topstone card coverage — {datetime.date.today().isoformat()}",
        "",
        f"Scope: **{scope}**. Cards whose text depends on game history / hidden counters: **{total}**. "
        f"Covered: **{len(covered)}** ({(len(covered) * 100 // total) if total else 0}%). "
        f"Missing: **{len(missing)}**. Handler errors: **{len(errors)}**.",
        "",
        "Heuristic report — verify each card in game before adding support. "
        "Standard / Wild = games played by cached HSReplay meta decks containing the card, per format.",
        "",
    ]
    if errors:
        out += ["## ⚠️ Handler errors (detect_impact raised)", "", "| Card | ID | Error |", "|---|---|---|"]
        out += [f"| {short(r['name'], 40)} | `{r['id']}` | {short(r['error'])} |" for r in errors]
        out.append("")
    for kind, title in (("POOL", "Missing hover pools (highest value)"),
                        ("COUNTER", "Missing counters"), ("OTHER", "Other mentions (low priority)")):
        part = [r for r in missing if r["kind"] == kind]
        if not part:
            continue
        out += [f"## {title} — {len(part)}", "", "| Standard | Wild | Card | ID | Set | Mechanic | Text |",
                "|---:|---:|---|---|---|---|---|"]
        out += [f"| {r['standard']} | {r['wild']} | {short(r['name'], 40)} | `{r['id']}` | {r['set']} | "
                f"{', '.join(r['mechanics'])} | {short(r['text'])} |" for r in part]
        out.append("")
    rev = sorted((r for r in rows if r["covered"] and r["covered_by"] and r["covered_by"][0].startswith("reviewed: ")),
                 key=lambda r: (-r["standard"], -r["wild"], r["name"]))
    if rev:
        out += [f"## Reviewed — no tracker work needed — {len(rev)}", "",
                "| Standard | Wild | Card | ID | Reason |", "|---:|---:|---|---|---|"]
        out += [f"| {r['standard']} | {r['wild']} | {short(r['name'], 40)} | `{r['id']}` | "
                f"{short(r['covered_by'][0][len('reviewed: '):], 140)} |" for r in rev]
        out.append("")
    out += ["## Coverage by set", "", "| Set | Relevant | Covered | % |", "|---|---:|---:|---:|"]
    for s, (n, ok) in sorted(by_set.items(), key=lambda kv: (kv[1][1] / kv[1][0], -kv[1][0])):
        out.append(f"| {s} | {n} | {ok} | {ok * 100 // n} |")
    out.append("")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(out))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--all", action="store_true", help="every collectible card, not only cards in cached meta decks")
    ap.add_argument("--format", choices=("standard", "wild"), default="",
                    help="only cards played in this format's cached meta (sorting follows it too)")
    ap.add_argument("--set", action="append", default=[], help="only this card set (repeatable), e.g. TIME_TRAVEL")
    ap.add_argument("--out", default="", help="Markdown output path")
    ap.add_argument("--json", default="", help="also write the rows as JSON to this path")
    args = ap.parse_args()

    cards = load_cards()
    by_dbf = {int(c["dbfId"]): c for c in cards if c.get("dbfId")}
    popularity = meta_popularity(by_dbf)

    if args.set:
        wanted = {s.upper() for s in args.set}
        cards = [c for c in cards if str(c.get("set", "")).upper() in wanted]
        scope = "sets " + ", ".join(sorted(wanted))
    elif args.all:
        scope = "all collectible cards"
    else:
        key = args.format or "games"
        cards = [c for c in cards if popularity.get(c["id"], {}).get(key)]
        scope = f"cards in cached {args.format.capitalize()} meta decks" if args.format else "cards in cached meta decks (Standard + Wild)"
        if not cards:
            print("No cached meta found (data/live_meta_cache); falling back to --all.")
            cards, scope = load_cards(), "all collectible cards"

    src_files = glob.glob(os.path.join(ROOT, "src", "**", "*.py"), recursive=True) + [os.path.join(ROOT, "main.py")]
    literals = source_id_literals(src_files)
    rows = analyze(cards, popularity, literals)

    out = args.out or os.path.join(ROOT, "community", "coverage", f"coverage_{datetime.date.today().isoformat()}{'_' + args.format if args.format else ''}.md")
    write_markdown(rows, scope, out, args.format)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, indent=1)

    missing = [r for r in rows if not r["covered"]]
    print(f"{len(rows)} relevant cards, {len(rows) - len(missing)} covered, {len(missing)} missing, "
          f"{sum(1 for r in rows if r['error'])} handler errors")
    print(f"Report: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
