import json
import os
import threading
import time
from typing import Dict, Any, List, Optional, Callable
import requests
from src.utils.i18n import get_ai_language_name, t
from src.utils.paths import get_config_path

try:
    from PySide6.QtCore import QObject, Signal
    class AIBrainSignals(QObject):
        advice_ready = Signal(dict)
        advice_error = Signal(str)
except Exception:
    class AIBrainSignals:
        def __init__(self):
            pass
        class _DummySignal:
            def emit(self, *args, **kwargs): pass
            def connect(self, *args, **kwargs): pass
        advice_ready = _DummySignal()
        advice_error = _DummySignal()

def get_config() -> Dict[str, Any]:
    config_path = get_config_path()
    if os.path.exists(config_path):
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}

SYSTEM_PROMPT = """You are a World-Championship Hearthstone Grandmaster AI coach (AlphaZero-level decision engine trained on top-streamer replays and tournament playbooks like PocketTrain, xBlyzes, Furyhunter).
Analyze the current board state and formulate the mathematically optimal Grandmaster play sequence for this turn.

PRO DECISION RULES (High-Legend Replay Logic):
1. LETHAL FIRST: Calculate exact maximum damage this turn (board attacks + charge/rush + direct damage spells + weapon attacks + hero power). If available damage >= opponent (Health + Armor), output lethal sequence immediately!
2. WIN-CONDITION FOCUS:
   - Aggro/Burn (e.g. Burn Mage, Pirate): Maximize face damage! Only trade if opponent minion poses a game-losing threat or would kill your damage engines.
   - Combo (e.g. Raza Demon Hunter, Quest): Protect engine pieces (Raza, Quest rewards). Draw combo pieces, manage hand size, maintain health.
   - Control/Value: Value-trading only. Never overextend into predicted opponent board clears.
   - Midrange/Tempo: Float zero mana! Spend mana cleanly and curve out minions.
3. SEQUENCING & PRO HABITS:
   - Always DRAW / GENERATE CARDS FIRST before attacking or spending remaining mana, because newly drawn cards may unlock a better line.
   - Attack with minions in optimal order (e.g., pop Divine Shield with weakest token first; trade lowest health minion).
   - If hero has an equipped weapon, use it to trade or push face damage.
4. REPUTABLE TARGETING:
   - Always specify exact minion or hero names for targets. Never use vague terms.

Output STRICTLY valid JSON with no markdown wrapping:
{{
  "evaluation": "ahead" | "even" | "behind" | "lethal",
  "strategy": "lethal" | "tempo" | "control" | "face" | "value",
  "lethal_found": true | false,
  "confidence": 95,
  "moves": [
    {{
      "step": 1,
      "action": "PLAY_CARD" | "ATTACK" | "HERO_POWER" | "END_TURN",
      "card_or_minion": "Exact Source Name",
      "target": "Exact Target Name or 'Opponent Hero' or 'none'",
      "detail": "Grandmaster tactical reason (concise, written in {lang_name})"
    }}
  ],
  "summary": "1-2 sentence Grandmaster turn summary and game plan written in {lang_name}."
}}
"""

class HearthstoneAIBrain:
    """
    OpenRouter API üzerinden çalışan Grandmaster Hearthstone Karar Motoru.
    DeepSeek V3 / R1 ve GPT-4o altyapısıyla canlı tahta durumunu analiz edip
    en yüksek kazanma olasılığına sahip hamle dizilimini milisaniyeler içinde üretir.
    """
    def __init__(self, card_db=None):
        self.card_db = card_db
        self.signals = AIBrainSignals()
        self.last_advice: Optional[Dict[str, Any]] = None
        self.last_turn_advised: int = -1
        self.is_requesting: bool = False
        self.lock = threading.Lock()

    def build_board_payload(self, game_state, parser=None) -> Dict[str, Any]:
        """Oyunun canlı durumundan AI için optimize edilmiş durum vektörü üretir."""
        state = game_state.to_dict() if hasattr(game_state, "to_dict") else {}
        plr = state.get("player", {})
        opp = state.get("opponent", {})

        avail_mana = state.get("available_mana", 0)
        max_mana = state.get("mana_resources", state.get("turn", 1))
        if avail_mana <= 0 and max_mana > 0:
            avail_mana = max_mana

        # 1. Eldeki Kartlar
        hand_cards = []
        for c in plr.get("in_hand", []):
            cid = c.get("card_id", "")
            cinfo = self.card_db.get_by_id(cid) if (self.card_db and cid) else {}
            name = c.get("name", cinfo.get("name", "Unknown"))
            cost = c.get("cost", cinfo.get("cost", 0))
            ctype = cinfo.get("type", "SPELL")
            atk = cinfo.get("attack", 0)
            hp = cinfo.get("health", 0)
            text = cinfo.get("text", "")[:90] if cinfo.get("text") else ""

            if name == "The Coin" or "COIN" in (cid or "").upper():
                text = "Gain 1 Mana Crystal this turn only."
                cost = 0

            count = c.get("count", 1)
            for _ in range(max(1, count)):
                hand_cards.append({
                    "name": name,
                    "cost": cost,
                    "type": ctype,
                    "attack": atk,
                    "health": hp,
                    "text": text
                })

        p_class = plr.get("hero", {}).get("class", "DemonHunter")
        o_class = opp.get("hero", {}).get("class", "Unknown")

        # 2. Sahadaki Minyonlar, Silahlar ve Hero Power
        friendly_board = []
        opponent_board = []
        friendly_weapon = None
        opponent_weapon = None
        hp_cost = 1 if "DEMON" in p_class.upper() else 2
        hero_power_status = f"Available ({hp_cost} Mana)"

        if parser and hasattr(parser, "entities"):
            f_id = getattr(game_state, "friendly_id", 1) or 1
            o_id = getattr(game_state, "opponent_id", 2) or 2

            for eid, ent in parser.entities.items():
                if ent.get("zone") == "PLAY":
                    ctype = ent.get("card_type") or ent.get("cardtype") or ""
                    ctrl = ent.get("controller") or 0
                    cinfo = (self.card_db.get_by_id(ent.get("card_id")) or {}) if (ent.get("card_id") and self.card_db) else {}

                    # Minyon kontrolü
                    if ctype in ("MINION", 4, "4") or cinfo.get("type") == "MINION":
                        base_hp = int(ent.get("health") if ent.get("health") is not None else cinfo.get("health", 1) or 1)
                        dmg = int(ent.get("damage", 0) or 0)
                        cur_hp = max(1, base_hp - dmg)
                        atk = int(ent.get("atk") if ent.get("atk") is not None else (ent.get("attack") if ent.get("attack") is not None else cinfo.get("attack", 0)) or 0)
                        exhausted = ent.get("exhausted", "0") in ("1", 1, True, "True")
                        taunt = ent.get("taunt", "0") in ("1", 1, True, "True")
                        divine = ent.get("divine_shield", "0") in ("1", 1, True, "True")

                        minion_name = ent.get("name") or cinfo.get("name") or ent.get("card_id", "Minion")
                        minion_info = {
                            "name": minion_name,
                            "attack": atk,
                            "health": cur_hp,
                            "can_attack": not exhausted,
                            "taunt": taunt,
                            "divine_shield": divine
                        }
                        if ctrl == f_id:
                            friendly_board.append(minion_info)
                        elif ctrl == o_id:
                            opponent_board.append(minion_info)

                    # Silah (Weapon) kontrolü
                    elif ctype in ("WEAPON", 7, "7") or cinfo.get("type") == "WEAPON":
                        atk = int(ent.get("atk", ent.get("attack", 0)) or 0)
                        dur = max(1, int(ent.get("durability", 1) or 1) - int(ent.get("damage", 0) or 0))
                        w_info = {
                            "name": ent.get("name") or cinfo.get("name", "Equipped Weapon"),
                            "attack": atk,
                            "durability": dur
                        }
                        if ctrl == f_id:
                            friendly_weapon = w_info
                        elif ctrl == o_id:
                            opponent_weapon = w_info

                    # Hero Power kontrolü
                    elif ctype in ("HERO_POWER", 10, "10") or cinfo.get("type") == "HERO_POWER":
                        if ctrl == f_id:
                            exhausted = ent.get("exhausted", "0") in ("1", 1, True, "True")
                            cost = int(ent.get("cost", hp_cost) or hp_cost)
                            hero_power_status = "Already Used This Turn" if exhausted else f"Available ({cost} Mana)"

        opp_played_names = [c.get("name") for c in opp.get("played_cards", [])[:10]]

        # 3. Destedeki Kalan Kartlar ve Çekme İhtimalleri (EV Hesaplaması İçin)
        deck_cards = []
        for c in plr.get("in_deck", []):
            if not c.get("is_drawn", False) and c.get("count", 0) > 0:
                deck_cards.append({
                    "name": c.get("name"),
                    "cost": c.get("cost", 0),
                    "count": c.get("count", 1),
                    "draw_prob": f"{c.get('prob', 0)}%"
                })

        payload = {
            "turn": state.get("turn", 1),
            "mana_available": avail_mana,
            "mana_max": max_mana,
            "player": {
                "deck_name": plr.get("deck_name", "Top-Tier Standard Deck"),
                "hero_class": p_class,
                "health": plr.get("hero", {}).get("health", 30),
                "armor": plr.get("hero", {}).get("armor", 0),
                "weapon": friendly_weapon,
                "hero_power": hero_power_status,
                "hand": hand_cards,
                "board": friendly_board,
                "deck_remaining_count": plr.get("deck_size", len(deck_cards)),
                "deck_remaining_cards": deck_cards[:12]
            },
            "opponent": {
                "hero_class": o_class,
                "predicted_archetype": opp.get("predicted_archetype", "Standard Archetype"),
                "health": opp.get("hero", {}).get("health", 30),
                "armor": opp.get("hero", {}).get("armor", 0),
                "weapon": opponent_weapon,
                "hand_count": opp.get("hand_size", 0),
                "board": opponent_board,
                "recent_played_cards": opp_played_names
            }
        }
        return payload

    def request_advice_async(
        self,
        game_state,
        parser=None,
        use_thinking: bool = False,
        on_success: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_error: Optional[Callable[[str], None]] = None
    ):
        """Arka plan iş parçacığında OpenRouter'ı sorgular (PySide6 Signal ile arayüze aktarılır)."""
        if self.is_requesting:
            return

        def _worker():
            self.is_requesting = True
            try:
                cfg = get_config().get("ai", {})
                api_key = os.environ.get("OPENROUTER_API_KEY", "").strip() or cfg.get("api_key", "").strip()
                if not api_key:
                    err = t("ai.missing_key")
                    if self.signals:
                        self.signals.advice_error.emit(err)
                    if on_error:
                        on_error(err)
                    return

                model = cfg.get("thinking_model" if use_thinking else "primary_model", "deepseek/deepseek-chat")
                fallback_model = cfg.get("fallback_model", "openai/gpt-4o-mini")

                payload = self.build_board_payload(game_state, parser)

                headers = {
                    "Authorization": f"Bearer {api_key}",
                    "HTTP-Referer": "https://github.com/berkaymhc/Topstone",
                    "X-Title": "Topstone AI Brain",
                    "Content-Type": "application/json"
                }

                sys_prompt = SYSTEM_PROMPT.format(lang_name=get_ai_language_name())
                req_data = {
                    "model": model,
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": f"Current Board State:\n{json.dumps(payload, ensure_ascii=False)}"}
                    ],
                    "response_format": {"type": "json_object"},
                    "max_tokens": 800,
                    "temperature": 0.2
                }

                # 1. Öncelikli Model Denemesi
                resp = None
                try:
                    resp = requests.post("https://openrouter.ai/api/v1/chat/completions", headers=headers, json=req_data, timeout=12)
                except Exception:
                    pass

                # 2. Hata veya Timeout durumunda Fallback Model
                if not resp or resp.status_code != 200:
                    req_data["model"] = fallback_model
                    resp = requests.post("https://openrouter.ai/api/v1/chat/completions", headers=headers, json=req_data, timeout=12)

                if resp and resp.status_code == 200:
                    raw_content = resp.json().get("choices", [{}])[0].get("message", {}).get("content", "")
                    clean_json = raw_content.strip()
                    if clean_json.startswith("```json"):
                        clean_json = clean_json[7:]
                    if clean_json.endswith("```"):
                        clean_json = clean_json[:-3]
                    clean_json = clean_json.strip()

                    parsed = json.loads(clean_json)
                    parsed["model_used"] = req_data["model"]

                    # Moves normalizasyonu (string veya dict gelebilir)
                    raw_moves = parsed.get("moves", [])
                    norm_moves = []
                    if isinstance(raw_moves, list):
                        for idx, item in enumerate(raw_moves, 1):
                            if isinstance(item, dict):
                                src = item.get("card_or_minion") or item.get("card") or item.get("source") or item.get("name") or item.get("minion") or ""
                                item["card_or_minion"] = src
                                item["action"] = str(item.get("action") or "PLAY_CARD").upper()
                                norm_moves.append(item)
                            elif isinstance(item, str):
                                norm_moves.append({
                                    "step": idx,
                                    "action": "PLAY_CARD",
                                    "card_or_minion": item,
                                    "target": "none",
                                    "detail": ""
                                })
                    parsed["moves"] = norm_moves

                    with self.lock:
                        self.last_advice = parsed
                        self.last_turn_advised = payload.get("turn", 0)

                    if self.signals:
                        self.signals.advice_ready.emit(parsed)
                    if on_success:
                        on_success(parsed)
                else:
                    status = resp.status_code if resp else "Timeout"
                    err_msg = t("ai.api_error", code=status, detail="")
                    if self.signals:
                        self.signals.advice_error.emit(err_msg)
                    if on_error:
                        on_error(err_msg)

            except Exception as ex:
                err_msg = t("ai.engine_error", err=ex)
                if self.signals:
                    self.signals.advice_error.emit(err_msg)
                if on_error:
                    on_error(err_msg)
            finally:
                self.is_requesting = False

        t = threading.Thread(target=_worker, daemon=True)
        t.start()

    def advance_step(self, played_card_name: str = "", card_id: str = "") -> bool:
        """Kullanıcı önerilen hamleyi yaptığında kalan adımları (2->1, 3->2) anında kaydırır."""
        with self.lock:
            if not self.last_advice:
                return False
            moves = self.last_advice.get("moves", [])
            if not moves:
                return False

            first_move = moves[0]
            src = str(first_move.get("card_or_minion", "")).strip().lower()
            name_low = (played_card_name or "").strip().lower()
            cid_low = (card_id or "").strip().lower()

            matched = False
            if src and (src in name_low or name_low in src or (cid_low and src == cid_low)):
                matched = True

            if matched:
                remaining_moves = moves[1:]
                for idx, m in enumerate(remaining_moves, 1):
                    m["step"] = idx
                self.last_advice["moves"] = remaining_moves
                if self.signals:
                    self.signals.advice_ready.emit(self.last_advice)
                return True
        return False
