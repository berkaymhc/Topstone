import gzip
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional

from src.meta.live_meta import format_archetype_name
from src.utils.i18n import t
from src.utils.paths import get_writable_data_path

LIVE_ARCHETYPES_BASE_URL = "https://static.zerotoheroes.com/api/constructed/stats/archetypes"
LIVE_DECK_DETAILS_URL = (
    "https://fs66gthwj9.execute-api.us-west-2.amazonaws.com/prod/constructed-meta-deck"
    "?format={format}&rank={rank}&timePeriod={timePeriod}&deckId={deckId}"
)


def _norm_cid(cid: str) -> str:
    s = str(cid or "").strip()
    return s[5:] if s.startswith("CORE_") else s


class MulliganAdvisor:
    """
    Live Big-Data Mulligan Advisor powered by hourly ZeroToHeroes / Firestone community
    archetype & deck telemetry (real Kept%, Mulligan Winrate Impact +/-, per-matchup stats,
    and real sample game counts), with an automatic statistical fallback when offline or
    playing completely custom homebrew decks.
    """

    CACHE_TTL_SEC = 1800  # 30 minutes

    def __init__(self, card_db, cache_dir: Optional[str] = None):
        self.card_db = card_db
        self.cache_dir = cache_dir or get_writable_data_path("live_meta_cache", seed_from_bundle=False)
        os.makedirs(self.cache_dir, exist_ok=True)
        self._lock = threading.RLock()
        self._active_sig: str = ""
        self._in_flight_sig: str = ""
        self._live_bundle: Optional[Dict[str, Any]] = None
        self._overview_cache: Dict[str, Dict[str, Any]] = {}

        # Fallback win-condition priors (used ONLY when offline or card has <15 live games)
        self.win_condition_cards = {
            "aya, lotus kingpin": {"kept": 99.0, "impact": 10.37},
            "the kingslayers": {"kept": 86.9, "impact": 3.76},
            "time admiral hooktusk": {"kept": 45.2, "impact": 2.27},
            "agent of the old ones": {"kept": 45.2, "impact": 2.04},
            "nightmare lord xavius": {"kept": 45.2, "impact": 1.64},
            "lotus bookie": {"kept": 78.5, "impact": 1.52},
            "shadow of demise": {"kept": 23.3, "impact": 1.26},
            "first portal to argus": {"kept": 94.0, "impact": 5.40},
            "axe of cenarius": {"kept": 91.5, "impact": 4.80},
            "wild growth": {"kept": 92.0, "impact": 4.60},
            "innervate": {"kept": 74.0, "impact": 2.10},
            "raza the chained": {"kept": 96.0, "impact": 6.20},
            "odyn, prime designate": {"kept": 88.0, "impact": 5.10},
            "prince renathal": {"kept": 99.0, "impact": 4.50},
            "sif": {"kept": 92.0, "impact": 5.80},
            "wheel of death": {"kept": 85.0, "impact": 4.20},
        }

    def _fetch_json_cached(self, cache_name: str, url: str, timeout: int = 12) -> Optional[Dict[str, Any]]:
        now = time.time()
        cpath = os.path.join(self.cache_dir, f"{cache_name}.json")
        with self._lock:
            mem = self._overview_cache.get(cache_name)
            if mem and (now - mem.get("_fetched_at", 0)) < self.CACHE_TTL_SEC:
                return mem

        if os.path.exists(cpath):
            try:
                if (now - os.path.getmtime(cpath)) < self.CACHE_TTL_SEC:
                    with open(cpath, "r", encoding="utf-8") as f:
                        d = json.load(f)
                    if isinstance(d, dict):
                        d["_fetched_at"] = os.path.getmtime(cpath)
                        with self._lock:
                            self._overview_cache[cache_name] = d
                        return d
            except Exception:
                pass

        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "TopstoneTracker/1.4 (+https://github.com/berkaymhc/Topstone-Releases)"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            parsed = json.loads(raw.decode("utf-8"))
            if isinstance(parsed, dict):
                parsed["_fetched_at"] = now
                try:
                    tmp = cpath + ".tmp"
                    with open(tmp, "w", encoding="utf-8") as f:
                        json.dump(parsed, f, ensure_ascii=False, separators=(",", ":"))
                    os.replace(tmp, cpath)
                except Exception:
                    pass
                with self._lock:
                    self._overview_cache[cache_name] = parsed
                return parsed
        except Exception:
            pass

        if os.path.exists(cpath):
            try:
                with open(cpath, "r", encoding="utf-8") as f:
                    d = json.load(f)
                if isinstance(d, dict):
                    d["_fetched_at"] = os.path.getmtime(cpath)
                    return d
            except Exception:
                pass
        return None

    def _infer_deck_class(self, deck_cards: Dict[str, int]) -> str:
        counts: Dict[str, int] = {}
        for cid, cnt in (deck_cards or {}).items():
            cinfo = self._resolve_card(cid)
            if not cinfo:
                continue
            cls = str(cinfo.get("cardClass") or "").upper()
            if cls and cls != "NEUTRAL":
                counts[cls] = counts.get(cls, 0) + int(cnt or 1)
        if not counts:
            return ""
        return max(counts.items(), key=lambda x: x[1])[0]

    @staticmethod
    def _extract_card_metrics(cards_data: List[Dict[str, Any]], baseline_wr_pct: float) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        for item in cards_data or []:
            cid = item.get("cardId")
            if not cid:
                continue
            drawn_pre = int(item.get("drawnBeforeMulligan", 0) or 0)
            kept = int(item.get("keptInMulligan", 0) or 0)
            in_hand = int(item.get("inHandAfterMulligan", 0) or 0)
            in_hand_win = int(item.get("inHandAfterMulliganThenWin", 0) or 0)
            if drawn_pre < 15 or in_hand < 15:
                continue
            kept_pct = (kept / drawn_pre) * 100.0
            in_hand_wr = (in_hand_win / in_hand) * 100.0
            impact = in_hand_wr - baseline_wr_pct
            out[_norm_cid(cid)] = {
                "kept": max(1.0, min(99.9, round(kept_pct, 1))),
                "impact": round(impact, 2),
                "sample": drawn_pre,
            }
        return out

    def _build_bundle_from_stats(
        self,
        stats_obj: Dict[str, Any],
        fmt: str,
        rank: str,
        last_updated: str,
        source_kind: str,
    ) -> Optional[Dict[str, Any]]:
        total_games = int(stats_obj.get("totalGames", 0) or 0)
        if total_games < 50:
            return None
        total_wins = int(stats_obj.get("totalWins", 0) or 0)
        wr_raw = float(stats_obj.get("winrate", 0.0) or 0.0)
        base_wr = (wr_raw * 100.0) if (0 < wr_raw <= 1.0) else ((total_wins / total_games * 100.0) if total_games > 0 else 50.0)

        overall_cards = self._extract_card_metrics(stats_obj.get("cardsData") or [], base_wr)
        if not overall_cards:
            return None

        matchup_cards: Dict[str, Dict[str, Dict[str, Any]]] = {}
        matchup_meta: Dict[str, Dict[str, Any]] = {}
        for m in stats_obj.get("matchupInfo") or []:
            ocls = str(m.get("opponentClass") or "").upper()
            mgames = int(m.get("totalGames", 0) or 0)
            if not ocls or mgames < 40:
                continue
            mwr_raw = float(m.get("winrate", 0.0) or 0.0)
            mwr = (mwr_raw * 100.0) if (0 < mwr_raw <= 1.0) else ((int(m.get("wins", 0) or 0) / mgames) * 100.0)
            mcards = self._extract_card_metrics(m.get("cardsData") or [], mwr)
            if mcards:
                matchup_cards[ocls] = mcards
                matchup_meta[ocls] = {"games": mgames, "winrate": round(mwr, 1)}

        arch_name = format_archetype_name(stats_obj.get("archetypeName") or stats_obj.get("name") or "")
        return {
            "is_live": True,
            "source_kind": source_kind,
            "archetype_name": arch_name,
            "games": total_games,
            "winrate": round(base_wr, 1),
            "format": fmt.upper(),
            "rank": "Diamond+" if rank == "diamond" else rank.replace("-", " ").title(),
            "period": "Last patch",
            "last_updated": last_updated or str(stats_obj.get("lastUpdate") or ""),
            "overall_cards": overall_cards,
            "matchup_cards": matchup_cards,
            "matchup_meta": matchup_meta,
        }

    def sync_live_mulligan(
        self,
        deck_cards: Dict[str, int],
        game_format: str = "STANDARD",
        deckstring: str = "",
    ) -> Optional[Dict[str, Any]]:
        """Synchronously loads and matches live hourly Mulligan data for the player's current deck."""
        if not deck_cards:
            return None
        fmt = "wild" if str(game_format or "STANDARD").upper() == "WILD" else ("twist" if str(game_format or "").upper() == "TWIST" else "standard")
        norm_deck = {_norm_cid(c) for c in deck_cards.keys() if c}
        deck_cls = self._infer_deck_class(deck_cards)

        # 1. Try exact deckstring details first (fast exact match when playing a popular meta list)
        exact_bundle = None
        if deckstring:
            safe_id = urllib.parse.quote(deckstring.replace("/", "-"), safe="")
            det_url = LIVE_DECK_DETAILS_URL.format(format=fmt, rank="diamond", timePeriod="last-patch", deckId=safe_id)
            cache_key = f"mull_deck_{fmt}_{abs(hash(deckstring)) % 100000000}"
            det = self._fetch_json_cached(cache_key, det_url, timeout=8)
            if det and int(det.get("totalGames", 0) or 0) >= 100:
                exact_bundle = self._build_bundle_from_stats(det, fmt, "diamond", str(det.get("lastUpdate") or ""), "exact_deck")

        # 2. Match closest live archetype (covers custom tech cards + huge per-matchup sample sizes)
        arch_bundle = None
        for rank in ("diamond", "all"):
            ov_url = f"{LIVE_ARCHETYPES_BASE_URL}/{fmt}/{rank}/last-patch/overview-from-hourly.gz.json"
            ov = self._fetch_json_cached(f"mull_arch_ov_{fmt}_{rank}", ov_url, timeout=12)
            if not ov or not isinstance(ov.get("archetypeStats"), list):
                continue
            best_arch = None
            best_score = 0.0
            for a in ov["archetypeStats"]:
                acls = str(a.get("heroCardClass") or "").upper()
                if deck_cls and acls and acls != deck_cls:
                    continue
                core = {_norm_cid(c) for c in (a.get("coreCards") or []) if c}
                if not core:
                    continue
                overlap = len(norm_deck & core)
                ratio = overlap / max(1, len(core))
                games = int(a.get("totalGames", 0) or 0)
                if overlap >= 3 and ratio >= 0.25 and games >= 100:
                    score = overlap * 2.0 + ratio * 10.0 + min(3.0, games / 50000.0)
                    if score > best_score:
                        best_score = score
                        best_arch = a
            if best_arch and best_arch.get("id"):
                aid = best_arch["id"]
                adet_url = f"{LIVE_ARCHETYPES_BASE_URL}/{fmt}/{rank}/last-patch/archetype/{aid}.gz.json"
                adet = self._fetch_json_cached(f"mull_arch_{fmt}_{rank}_{aid}", adet_url, timeout=12)
                if adet:
                    arch_bundle = self._build_bundle_from_stats(
                        adet, fmt, rank, str(ov.get("lastUpdated") or ""), "archetype"
                    )
                if arch_bundle:
                    break

        # Merge exact deck + archetype (exact deck takes priority per card, archetype fills any tech cards)
        final_bundle = None
        if exact_bundle and arch_bundle:
            merged_overall = dict(arch_bundle["overall_cards"])
            merged_overall.update(exact_bundle["overall_cards"])
            merged_mu = {k: dict(v) for k, v in arch_bundle["matchup_cards"].items()}
            for oc, cmap in exact_bundle["matchup_cards"].items():
                merged_mu.setdefault(oc, {}).update(cmap)
            merged_mu_meta = dict(arch_bundle["matchup_meta"])
            merged_mu_meta.update(exact_bundle["matchup_meta"])
            final_bundle = dict(exact_bundle)
            final_bundle["overall_cards"] = merged_overall
            final_bundle["matchup_cards"] = merged_mu
            final_bundle["matchup_meta"] = merged_mu_meta
        else:
            final_bundle = exact_bundle or arch_bundle

        with self._lock:
            self._live_bundle = final_bundle
        return final_bundle

    def sync_live_mulligan_async(
        self,
        deck_cards: Dict[str, int],
        game_format: str = "STANDARD",
        deckstring: str = "",
        on_ready: Optional[Callable[[], None]] = None,
    ) -> bool:
        """Triggers non-blocking background Mulligan data sync whenever deck or format changes."""
        if not deck_cards:
            return False
        sig = f"{str(game_format).upper()}|{deckstring}|{sorted(deck_cards.keys())}"
        with self._lock:
            if sig == self._active_sig or sig == self._in_flight_sig:
                return False
            self._in_flight_sig = sig

        def _worker():
            try:
                self.sync_live_mulligan(deck_cards, game_format=game_format, deckstring=deckstring)
                with self._lock:
                    self._active_sig = sig
                if on_ready:
                    on_ready()
            except Exception:
                pass
            finally:
                with self._lock:
                    if self._in_flight_sig == sig:
                        self._in_flight_sig = ""

        threading.Thread(target=_worker, daemon=True).start()
        return True

    def get_live_meta_info(self, opp_class: str = "") -> Dict[str, Any]:
        """Returns real sample count, archetype name, winrate, and freshness for the Mulligan UI header."""
        with self._lock:
            b = self._live_bundle
        if not b or not b.get("is_live"):
            return {
                "is_live": False,
                "archetype_name": "",
                "games": 0,
                "winrate": 0.0,
                "format": "Standard",
                "rank": "Local Model",
                "period": "Offline / Custom",
                "last_updated": "",
                "using_matchup": False,
            }
        oc = str(opp_class or "").upper()
        mu_meta = (b.get("matchup_meta") or {}).get(oc)
        if mu_meta and mu_meta.get("games", 0) >= 40:
            return {
                "is_live": True,
                "archetype_name": b.get("archetype_name", ""),
                "games": int(mu_meta["games"]),
                "overall_games": int(b.get("games", 0)),
                "winrate": float(mu_meta["winrate"]),
                "format": b.get("format", "STANDARD").capitalize(),
                "rank": b.get("rank", "Diamond+"),
                "period": b.get("period", "Last patch"),
                "last_updated": b.get("last_updated", ""),
                "using_matchup": True,
            }
        return {
            "is_live": True,
            "archetype_name": b.get("archetype_name", ""),
            "games": int(b.get("games", 0)),
            "overall_games": int(b.get("games", 0)),
            "winrate": float(b.get("winrate", 50.0)),
            "format": b.get("format", "STANDARD").capitalize(),
            "rank": b.get("rank", "Diamond+"),
            "period": b.get("period", "Last patch"),
            "last_updated": b.get("last_updated", ""),
            "using_matchup": False,
        }

    def _resolve_card(self, card_id: str) -> Optional[Dict[str, Any]]:
        if not self.card_db or not card_id:
            return None
        c = self.card_db.get_by_id(card_id)
        if not c:
            if card_id.startswith("CORE_"):
                c = self.card_db.get_by_id(card_id[5:])
            else:
                c = self.card_db.get_by_id("CORE_" + card_id)
        return c

    def evaluate_card(self, card_id: str, opp_class: str = "", has_coin: bool = False) -> Dict[str, Any]:
        cinfo = self._resolve_card(card_id) or {}
        name = cinfo.get("name", card_id)
        clean_name = name.lower().strip()
        cost = cinfo.get("cost", 0) or 0
        ctype = cinfo.get("type", "UNKNOWN")
        text = (cinfo.get("text", "") or "").lower()
        clean_text = re.sub(r"<[^>]+>", "", text).strip()
        rarity = cinfo.get("rarity", "COMMON")

        # 1. Prioritize LIVE hourly community Mulligan Big Data (Matchup-specific -> Archetype/Deck overall)
        live_hit = None
        is_live_source = False
        ncid = _norm_cid(card_id)
        oc = str(opp_class or "").upper()
        with self._lock:
            b = self._live_bundle
            if b and b.get("is_live"):
                mu_map = (b.get("matchup_cards") or {}).get(oc)
                if mu_map and ncid in mu_map:
                    live_hit = mu_map[ncid]
                elif ncid in (b.get("overall_cards") or {}):
                    live_hit = b["overall_cards"][ncid]

        if live_hit:
            kept_pct = float(live_hit["kept"])
            impact = float(live_hit["impact"])
            is_live_source = True
        else:
            # 2. Offline / Custom Deck fallback model
            found_data = None
            for key, val in self.win_condition_cards.items():
                if key in clean_name or clean_name in key:
                    found_data = val
                    break

            if found_data:
                kept_pct = found_data["kept"]
                impact = found_data["impact"]
                if has_coin and ("combo" in clean_text or "preparation" in clean_name):
                    kept_pct = min(98.0, kept_pct + 12.0)
                    impact = impact + 0.8
            elif "quest" in clean_text:
                kept_pct = 99.5
                impact = 8.50
            elif cost == 0:
                if "mana" in clean_text or "coin" in clean_text or "portal" in clean_name:
                    kept_pct = 85.0
                    impact = 3.20
                else:
                    kept_pct = 32.0
                    impact = -0.70
            elif cost == 1:
                if ctype == "MINION" or "weapon" in clean_text or "draw" in clean_text:
                    kept_pct = 86.0
                    impact = 3.10
                else:
                    kept_pct = 65.0
                    impact = 1.40
            elif cost == 2:
                if ctype == "WEAPON" or "ramp" in clean_text or "coin" in clean_text:
                    kept_pct = 82.0
                    impact = 2.60
                elif ctype == "MINION":
                    kept_pct = 74.0
                    impact = 1.60
                elif "combo" in clean_text:
                    kept_pct = 38.0 if has_coin else 18.5
                    impact = 0.5 if has_coin else -1.80
                elif "damage to all" in clean_text:
                    kept_pct = 6.0
                    impact = -2.80
                else:
                    kept_pct = 48.0
                    impact = -0.40
            elif cost == 3:
                if has_coin:
                    kept_pct = 68.0
                    impact = 1.80
                elif ctype in ("WEAPON", "LOCATION") or "draw" in clean_text:
                    kept_pct = 54.0
                    impact = 0.60
                elif "destroy" in clean_text or "damage to all" in clean_text:
                    kept_pct = 14.0
                    impact = -2.10
                else:
                    kept_pct = 35.0
                    impact = -1.10
            elif cost == 4:
                if has_coin and (ctype == "WEAPON" or "ramp" in clean_text):
                    kept_pct = 58.0
                    impact = 1.20
                elif rarity == "LEGENDARY":
                    kept_pct = 36.0
                    impact = 0.40
                else:
                    kept_pct = 18.0
                    impact = -1.90
            else:
                if rarity == "LEGENDARY" and ("battlecry" in clean_text or "titan" in clean_text):
                    kept_pct = 16.0
                    impact = 0.20
                else:
                    kept_pct = max(2.5, 20.0 - (cost * 2.2))
                    impact = max(-4.5, -0.8 - (cost * 0.4))

        kept_pct = max(1.0, min(99.9, kept_pct))
        impact = round(impact, 2)

        kept_color = "#34d399" if kept_pct >= 50.0 else "#f87171"
        impact_color = "#34d399" if impact >= 0.0 else "#f87171"
        impact_str = f"+{impact:.2f}" if impact > 0 else (f"{impact:.2f}" if impact < 0 else "0.00")

        return {
            "card_id": card_id,
            "name": name,
            "cost": cost,
            "rarity": rarity,
            "kept_pct": round(kept_pct, 1),
            "kept_str": f"{kept_pct:.1f}%",
            "impact": impact,
            "impact_str": impact_str,
            "kept_color": kept_color,
            "impact_color": impact_color,
            "is_live": is_live_source,
            "keep_rate": round(kept_pct, 1),
            "status": "KEEP" if kept_pct >= 50.0 else "REPLACE",
            "color": kept_color,
            "reason": t("meta.high_priority") if kept_pct >= 70.0 else ("Situational" if kept_pct >= 40.0 else "Mulligan Away"),
        }

    def get_deck_mulligan_overview(self, deck_cards: Dict[str, int], opp_class: str = "", has_coin: bool = False) -> List[Dict[str, Any]]:
        """Evaluates every unique card in the deck and sorts by Mulligan Winrate Impact descending."""
        evaluated = []
        for cid in deck_cards.keys():
            data = self.evaluate_card(cid, opp_class=opp_class, has_coin=has_coin)
            evaluated.append(data)

        evaluated.sort(key=lambda x: (x["impact"], x["kept_pct"]), reverse=True)
        return evaluated
