import re
import time
import threading
from typing import Dict, List, Any, Optional
from src.meta.archetypes import ArchetypePredictor
from src.meta.mulligan import MulliganAdvisor
from src.engine.stats_manager import StatsManager
from src.engine.quests import QuestsManager
from src.engine.turn_advisor import TurnPlayAdvisor
from src.utils.i18n import t
from src.utils.errlog import log_exception

def get_config() -> Dict[str, Any]:
    from src.utils.config_store import read_config
    return read_config()

class GameState:
    """
    Oyunun anlık durumunu, oyuncu ve rakip verilerini tutan thread-safe model.
    Firestone stili arketip tahmini (HSGuru verileriyle), Mulligan asistanı,
    akıllı tur oynama kombinasyonları, gerçek maç kazanma oranları ve görev takibi entegredir.
    """
    def __init__(self, card_db):
        self.card_db = card_db
        self.archetype_predictor = ArchetypePredictor(card_db)
        self.mulligan_advisor = MulliganAdvisor(card_db)
        self.turn_advisor = TurnPlayAdvisor(card_db)
        self.stats_mgr = StatsManager(card_db=card_db)
        self.quests_mgr = QuestsManager()
        from src.engine.collection_manager import CollectionManager
        from src.engine.feedback_manager import FeedbackManager
        from src.engine.replay_recorder import ReplayRecorder
        from src.engine.secret_tracker import SecretTracker
        from src.engine.telemetry import TelemetryManager
        from src.engine.threat_advisor import OpponentThreatAdvisor
        from src.meta.live_meta import LiveMetaClient
        self.collection_mgr = CollectionManager(card_db)
        self.feedback_mgr = FeedbackManager()
        self.secret_tracker = SecretTracker(card_db)
        self.live_meta_client = LiveMetaClient(card_db)
        self.threat_advisor = OpponentThreatAdvisor(card_db)
        self.replay_recorder = ReplayRecorder()
        self.telemetry_mgr = TelemetryManager()
        self.telemetry_mgr.flush_pending_async()
        self.last_replay_id: Optional[str] = None
        cfg = get_config()
        self.enable_archetype_prediction = cfg.get("overlay", {}).get("enable_archetype_prediction", False)
        self.deck_id: str = ""
        self.deck_signature: str = ""
        self.deck_cards_dict: Dict[int, int] = {}
        self.bulk_syncing: bool = False
        self.lock = threading.RLock()
        self.reset()
        self._listeners = []

    def reset(self):
        with self.lock:
            self.game_status = "WAITING"
            self.turn = 0
            self.turn_start_time = 0.0
            self.turn_timeout = 75
            self.active_player_id = 0
            self.friendly_id = 0
            self.opponent_id = 0
            
            self.friendly_name = "Player"
            self.opponent_name = "Opponent"
            self.friendly_hero = {"name": "Hero", "card_id": "", "class": "UNKNOWN"}
            self.opponent_hero = {"name": "Hero", "card_id": "", "class": "UNKNOWN"}
            
            self.entities: Dict[int, Dict[str, Any]] = {}
            
            self.deck_name = t("app.selected_deck")
            self.deckstring = ""
            self.deck_id = ""
            self.deck_signature = ""
            self.deck_cards_dict = {}
            self.initial_deck: Dict[str, int] = {}
            self.remaining_deck: Dict[str, int] = {}
            self.player_hand: List[Dict[str, Any]] = []
            self.player_hand_cards: List[Dict[str, Any]] = []
            self.player_other_cards: List[Dict[str, Any]] = []
            self.deck_created_cards: Dict[str, int] = {}
            self.player_graveyard: Dict[str, int] = {}
            self.friendly_dead_minions: List[Dict[str, Any]] = []
            self.friendly_spells_cast: List[Dict[str, Any]] = []
            self.friendly_cards_played: List[Dict[str, Any]] = []
            self.friendly_cards_discarded: List[Dict[str, Any]] = []
            self.opponent_dead_minions: List[Dict[str, Any]] = []
            self.opponent_spells_cast: List[Dict[str, Any]] = []
            
            self.mulligan_active = False
            self.mulligan_cards: List[str] = []
            self.mulligan_offered_cards: List[str] = []
            self.mulligan_kept_cards: List[str] = []
            self.has_coin = False
            self.discover_active = False
            self.discover_cards: List[str] = []
            self.discover_advice: List[Dict[str, Any]] = []
            self.discover_start_time: float = 0.0
            self.screen_mode = "TOURNAMENT"
            self.prev_screen_mode = ""
            self.game_mode = "TOURNAMENT"
            self.game_type = "GT_RANKED"
            self.game_format = "STANDARD"
            self.is_brawl = False
            self.is_duos = False
            self.brawl_scenario_id = 0
            self.brawl_extra_players = False
            self.brawl_desync_strikes = 0
            self.brawl_downgraded = False
            self.is_dynamic_deck = False
            self.dynamic_drawn_cards: Dict[str, int] = {}
            
            # Anlık Kullanılabilir Mana ve Yetkili Deste Sayacı
            self.mana_resources = 1
            self.mana_resources_used = 0
            self.mana_temp_resources = 0
            self.available_mana = 1
            self.friendly_deck_count: Optional[int] = None
            self.friendly_hand_count: Optional[int] = None
            
            self.opponent_hand_count = 0
            self.opponent_deck_count = 30
            self.opponent_hand_cards: List[Dict[str, Any]] = []
            self.opponent_played_cards: Dict[str, int] = {}
            self.player_tags: Dict[bool, Dict[str, int]] = {True: {}, False: {}}
            self.deck_bottom: Dict[int, str] = {}  # friendly deck entity id -> card id known to be at the bottom
            self._counter_relevance_cache: Dict[Any, Any] = {}
            self._clear_history_extras()
            self.opponent_played_ids: List[str] = []
            self.opponent_start_of_game_cards: List[Dict[str, Any]] = []
            self.opponent_other_cards: List[Dict[str, Any]] = []
            self.opponent_deck_known_cards: Dict[int, Dict[str, Any]] = {}
            self.opponent_known_dark_gifts: Dict[int, Dict[str, Any]] = {}
            
            # Özel Mekanik Sayaçları (Counters)
            self.friendly_rafaams_played: List[str] = []
            self.opponent_rafaams_played: List[str] = []
            self.friendly_cthun_abilities: List[str] = []
            self.opponent_cthun_abilities: List[str] = []
            self.friendly_cthun_stats = {"attack": 6, "health": 6}
            self.opponent_cthun_stats = {"attack": 6, "health": 6}
            self.friendly_shattered_cthun_pieces: List[str] = []
            self.opponent_shattered_cthun_pieces: List[str] = []
            self.friendly_excavate_tier = 0
            self.opponent_excavate_tier = 0
            self.friendly_companions = self._new_companion_state()
            self.opponent_companions = self._new_companion_state()
            self.friendly_starship_pieces: List[Dict[str, Any]] = []
            self.opponent_starship_pieces: List[Dict[str, Any]] = []
            self.friendly_overdrawn_cards: List[str] = []
            self.opponent_overdrawn_cards: List[str] = []
            self.opponent_overdrawn_queue: List[str] = []
            self.has_godfrey = False
            self.opponent_has_godfrey = False
            self.friendly_godfrey_returned = 0
            self.opponent_godfrey_returned = 0
            
            self.prediction: Dict[str, Any] = {
                "predicted_name": "Analyzing..." if self.enable_archetype_prediction else None,
                "match_rate": 0,
                "likely_unplayed": [],
                "all_matches": [],
                "active": self.enable_archetype_prediction
            }

    def reset_for_new_game(self):
        """Yeni maç başladığında desteyi silmez, kalan kartları başlangıç destesiyle yeniler."""
        with self.lock:
            self.game_status = "IN_GAME"
            self.turn = 0
            self.turn_start_time = 0.0
            self.turn_timeout = 75
            self.active_player_id = 0
            self.friendly_id = 0
            self.opponent_id = 0
            self.opponent_name = "Opponent"
            self.current_game_seed: str = ""
            self.opponent_hero = {"name": "Hero", "card_id": "", "class": "UNKNOWN"}
            self.entities.clear()
            
            # Başlangıç destesi varsa kalan kartları başlangıç kopyasına eşitle
            if getattr(self, "is_brawl", False) or getattr(self, "game_mode", "") == "TAVERN_BRAWL":
                self.deck_name = "Tavern Brawl"
                self.deck_id = "TAVERN_BRAWL"
                self.game_format = "BRAWL"
                self.is_brawl = True
                self.is_dynamic_deck = True
                self.initial_deck.clear()
                self.remaining_deck.clear()
                self.deck_created_cards.clear()
                self.dynamic_drawn_cards.clear()
            elif getattr(self, "game_mode", "") == "BATTLEGROUNDS":
                self.deck_name = "Battlegrounds"
                self.deck_id = "BATTLEGROUNDS"
                self.game_format = "BATTLEGROUNDS"
                self.initial_deck.clear()
                self.remaining_deck.clear()
                self.dynamic_drawn_cards.clear()
            else:
                self.remaining_deck = dict(self.initial_deck)
                self.dynamic_drawn_cards.clear()
            self.friendly_deck_count = None
            self.friendly_hand_count = None
            
            self.player_hand.clear()
            self.player_hand_cards.clear()
            self.player_other_cards.clear()
            self.deck_created_cards.clear()
            self.player_graveyard.clear()
            self.friendly_dead_minions.clear()
            self.friendly_spells_cast.clear()
            self.friendly_cards_played.clear()
            self.friendly_cards_discarded.clear()
            self.opponent_dead_minions.clear()
            self.opponent_spells_cast.clear()
            if hasattr(self, "quests_mgr"):
                self.quests_mgr.quests = self.quests_mgr._load()
            
            self.mulligan_active = True
            self.mulligan_cards.clear()
            self.has_coin = False
            self.discover_active = False
            self.discover_cards.clear()
            self.discover_advice.clear()
            
            self.opponent_hand_count = 0
            self.opponent_deck_count = 30
            self.opponent_hand_cards.clear()
            self.opponent_played_cards.clear()
            self.player_tags = {True: {}, False: {}}
            self._clear_history_extras()
            self.deck_bottom = {}
            self.opponent_played_ids.clear()
            self.opponent_start_of_game_cards.clear()
            self.opponent_other_cards.clear()
            self.opponent_deck_known_cards.clear()
            self.opponent_known_dark_gifts.clear()
            
            # Özel sayaçları sıfırla
            self.friendly_rafaams_played.clear()
            self.opponent_rafaams_played.clear()
            self.friendly_cthun_abilities.clear()
            self.opponent_cthun_abilities.clear()
            self.friendly_cthun_stats = {"attack": 6, "health": 6}
            self.opponent_cthun_stats = {"attack": 6, "health": 6}
            self.friendly_shattered_cthun_pieces.clear()
            self.opponent_shattered_cthun_pieces.clear()
            self.friendly_excavate_tier = 0
            self.opponent_excavate_tier = 0
            self.friendly_companions = self._new_companion_state()
            self.opponent_companions = self._new_companion_state()
            self.brawl_extra_players = False
            self.brawl_desync_strikes = 0
            self.brawl_downgraded = False
            self.friendly_starship_pieces.clear()
            self.opponent_starship_pieces.clear()
            self.friendly_overdrawn_cards.clear()
            self.opponent_overdrawn_cards.clear()
            self.opponent_overdrawn_queue.clear()
            self.has_godfrey = False
            self.opponent_has_godfrey = False
            self.friendly_godfrey_returned = 0
            self.opponent_godfrey_returned = 0
            
            self.prediction = {
                "predicted_name": "Tespit Ediliyor..." if self.enable_archetype_prediction else None,
                "match_rate": 0,
                "likely_unplayed": [],
                "all_matches": [],
                "active": self.enable_archetype_prediction
            }
        self.notify()

    def reset_deck_on_match_end(self):
        """Maç bittiğinde desteyi anında ilk tam haline (30/30) getirir ve ara el durumlarını temizler."""
        with self.lock:
            self.game_status = "MATCH_OVER"
            self.friendly_deck_count = None
            self.friendly_hand_count = None
            self.mulligan_active = False
            self.discover_active = False
            self.discover_cards.clear()
            self.discover_advice.clear()
            self.remaining_deck = dict(self.initial_deck)
            self.player_hand.clear()
            self.player_hand_cards.clear()
            self.player_other_cards.clear()
            self.deck_created_cards.clear()
            self.player_graveyard.clear()
            self.friendly_dead_minions.clear()
            self.friendly_spells_cast.clear()
            self.friendly_cards_played.clear()
            self.friendly_cards_discarded.clear()
            self.opponent_dead_minions.clear()
            self.opponent_spells_cast.clear()
            if hasattr(self, "quests_mgr"):
                self.quests_mgr.quests = self.quests_mgr._load()
            self.opponent_played_cards.clear()
            self.player_tags = {True: {}, False: {}}
            self._clear_history_extras()
            self.deck_bottom = {}
            self.opponent_played_ids.clear()
            self.opponent_start_of_game_cards.clear()
            self.opponent_other_cards.clear()
            self.opponent_deck_known_cards.clear()
            self.opponent_known_dark_gifts.clear()
            self.opponent_hand_cards.clear()
            self.opponent_hand_count = 0
            self.friendly_excavate_tier = 0
            self.opponent_excavate_tier = 0
        self.notify()

    def reset_for_menu(self):
        """Deste seçimi veya ana menü ekranına dönüldüğünde çağrılır; desteyi tam ve temiz tutar."""
        with self.lock:
            self.game_status = "WAITING"
            self.friendly_deck_count = None
            self.friendly_hand_count = None
            self.turn = 0
            self.turn_start_time = 0.0
            self.mulligan_active = False
            self.mulligan_cards.clear()
            self.mulligan_offered_cards.clear()
            self.mulligan_kept_cards.clear()
            self.has_coin = False
            self.discover_active = False
            self.discover_cards.clear()
            self.discover_advice.clear()
            self.remaining_deck = dict(self.initial_deck)
            self.player_hand.clear()
            self.player_hand_cards.clear()
            self.player_other_cards.clear()
            self.deck_created_cards.clear()
            self.player_graveyard.clear()
            self.friendly_dead_minions.clear()
            self.friendly_spells_cast.clear()
            self.friendly_cards_played.clear()
            self.friendly_cards_discarded.clear()
            self.opponent_dead_minions.clear()
            self.opponent_spells_cast.clear()
            if hasattr(self, "quests_mgr"):
                self.quests_mgr.quests = self.quests_mgr._load()
            self.opponent_played_cards.clear()
            self.player_tags = {True: {}, False: {}}
            self._clear_history_extras()
            self.deck_bottom = {}
            self.opponent_played_ids.clear()
            self.opponent_start_of_game_cards.clear()
            self.opponent_other_cards.clear()
            self.opponent_deck_known_cards.clear()
            self.opponent_known_dark_gifts.clear()
            self.opponent_hand_cards.clear()
            self.opponent_hand_count = 0
            self.prediction = {
                "predicted_name": "Bekleniyor..." if self.enable_archetype_prediction else None,
                "match_rate": 0,
                "likely_unplayed": [],
                "all_matches": [],
                "active": self.enable_archetype_prediction
            }
        self.notify()

    def update_mana(self, resources: Optional[int] = None, used: Optional[int] = None, temp: Optional[int] = None):
        """Hearthstone Power.log'dan gelen gerçek mana kristallerini günceller."""
        with self.lock:
            if resources is not None:
                self.mana_resources = max(0, resources)
            if used is not None:
                self.mana_resources_used = max(0, used)
            if temp is not None:
                self.mana_temp_resources = max(0, temp)
            self.available_mana = max(0, (self.mana_resources + self.mana_temp_resources) - self.mana_resources_used)
        self.notify()

    def record_friendly_card_played_mana(self, cost: int):
        """Kart elden oynandığında harcanan manayı anında düşer (Discover ekranında 0 mana hatasını engeller)."""
        with self.lock:
            if cost > 0:
                self.mana_resources_used = min(self.mana_resources + self.mana_temp_resources, self.mana_resources_used + cost)
                self.available_mana = max(0, (self.mana_resources + self.mana_temp_resources) - self.mana_resources_used)
                if hasattr(self, "quests_mgr") and self.quests_mgr:
                    self.quests_mgr.on_mana_spent(cost)
        self.notify()

    def set_physical_deck_count(self, count: int):
        """Oyun motorunun zone=DECK varlık sayımından gelen kesin deste büyüklüğünü ayarlar."""
        with self.lock:
            self.friendly_deck_count = max(0, count)
            if self.friendly_deck_count == 0 and self.game_status == "IN_GAME":
                for cid in self.remaining_deck:
                    self.remaining_deck[cid] = 0
                self.deck_created_cards.clear()
        self.notify()

    def record_fatigue(self, is_friendly: bool = True):
        """Yorgunluk (Fatigue) hasarı alındığında destenin tükendiğini kesinleştirir."""
        with self.lock:
            if is_friendly:
                self.friendly_deck_count = 0
                for cid in self.remaining_deck:
                    self.remaining_deck[cid] = 0
                self.deck_created_cards.clear()
            else:
                self.opponent_deck_count = 0
        self.notify()

    def _count_other_class_added(self, entity_id: int, card_id: str) -> None:
        """Count a non-Rogue class card entering our hand, once per entity (lock held by caller)."""
        if not entity_id or not card_id or int(entity_id) in self._counted_non_rogue_eids:
            return
        if self.game_status == "MATCH_OVER":
            return
        if self.mulligan_active:
            # The starting hand is not "added"; remember it so it is never counted afterwards.
            self._counted_non_rogue_eids.add(int(entity_id))
            return
        self._counted_non_rogue_eids.add(int(entity_id))
        cinfo = self.card_db.get_by_id(card_id) if self.card_db else None
        if cinfo and self._is_non_rogue_class_card(cinfo):
            side = self.player_tags.setdefault(True, {})
            side["TOPSTONE_OTHER_CLASS_ADDED"] = int(side.get("TOPSTONE_OTHER_CLASS_ADDED", 0) or 0) + 1

    def update_entity_card(self, entity_id: int, card_id: str = "", card_name: str = ""):
        """Kart kimliği veya adı sonradan açığa çıktığında el ve mezarlık listelerini anında günceller."""
        with self.lock:
            if card_id and any(c.get("entity_id") == entity_id for c in self.player_hand_cards):
                self._count_other_class_added(entity_id, card_id)
            for c in self.player_hand_cards:
                if c.get("entity_id") == entity_id:
                    if card_id and not c.get("card_id"):
                        c["card_id"] = card_id
                    if card_name and not c.get("name"):
                        c["name"] = card_name
            for c in self.player_other_cards:
                if c.get("entity_id") == entity_id:
                    if card_id and not c.get("card_id"):
                        c["card_id"] = card_id
                    if card_name and not c.get("name"):
                        c["name"] = card_name
        self.notify()

    def set_discover_choices(self, card_ids: List[str], source_cid: str = "", context: Optional[Dict[str, Any]] = None):
        """Discover (Keşfet) aşamasında çıkan kartları kaydeder ve gerçek kullanılabilir manaya göre analiz eder."""
        with self.lock:
            self.discover_cards = list(card_ids)
            self.discover_active = len(card_ids) > 0
            self.discover_start_time = time.time() if self.discover_active else 0.0
            if self.discover_active:
                try:
                    from src.engine.discover_advisor import DiscoverAdvisor
                    advisor = DiscoverAdvisor(self.card_db)
                    deck = self.initial_deck if self.initial_deck else self.remaining_deck
                    eff_ctx = dict(context) if context else {}
                    if "cthun_abilities" not in eff_ctx:
                        eff_ctx["cthun_abilities"] = list(self.friendly_cthun_abilities)
                    self.discover_advice = advisor.evaluate_choices(
                        card_ids, 
                        deck, 
                        self.turn, 
                        self.friendly_hero.get("class", ""),
                        available_mana=self.available_mana,
                        context=eff_ctx
                    )
                except Exception as e:
                    print(f"[Discover] Analiz hatası: {e}")
                    import traceback
                    traceback.print_exc()
                    self.discover_advice = []
            else:
                self.discover_advice = []
        self.notify()

    def clear_discover_choices(self):
        """Discover seçimi tamamlandığında veya kapandığında paneli kapatır."""
        with self.lock:
            self.discover_active = False
            self.discover_cards.clear()
            self.discover_advice.clear()
            self.discover_start_time = 0.0
        self.notify()

    def _find_matching_deck_cid(self, card_id: str, target_dict: Optional[Dict[str, int]] = None) -> Optional[str]:
        """Kart kimliğini (Core, Vanilla, Wonders, Forged ve isim varyasyonları dahil) destedeki kimlikle eşleştirir."""
        if not card_id:
            return None
        deck = target_dict if target_dict is not None else self.remaining_deck
        # 1. Doğrudan eşleşme
        if card_id in deck:
            return card_id
            
        # 2. Ön ek varyasyonları (CORE_, VAN_, WON_, TB_Champs_)
        prefixes = ["CORE_", "VAN_", "WON_", "TB_Champs_"]
        raw_id = card_id
        for pfx in prefixes:
            if card_id.startswith(pfx):
                raw_id = card_id[len(pfx):]
                break

        if raw_id in deck:
            return raw_id
            
        for pfx in prefixes:
            if (pfx + raw_id) in deck:
                return pfx + raw_id

        # 3. Forged ve Token Eklerini Temizleme (_t, t1, e1 vb.)
        import re
        stripped_id = re.sub(r'(_t\d*|t\d*|_e\d*|e\d*)$', '', card_id)
        if stripped_id and stripped_id != card_id:
            if stripped_id in deck:
                return stripped_id
            for pfx in prefixes:
                alt = pfx + stripped_id
                if alt in deck:
                    return alt

        # 4. İsim bazlı eşleştirme fallback'i (Her türlü reprint, promo, core ve vanilla varyasyonunu %100 çözer)
        if self.card_db:
            cinfo = self.card_db.get_by_id(card_id)
            if cinfo and cinfo.get("name"):
                target_name = cinfo.get("name", "").strip().lower()
                for dcid in deck.keys():
                    dinfo = self.card_db.get_by_id(dcid)
                    if dinfo and dinfo.get("name", "").strip().lower() == target_name:
                        return dcid

        return None

    def card_returned_to_deck(self, card_id: str, is_created: bool = False, entity_id: int = 0,
                              to_bottom: bool = False):
        """Mulligan sırasında veya Tradeable/Shuffle ile kart desteye geri döndüğünde kalan sayıyı artırır."""
        if not card_id:
            return
        with self.lock:
            if to_bottom and entity_id and card_id:
                self.deck_bottom[int(entity_id)] = card_id
            elif not self.mulligan_active:
                self.deck_bottom = {}
            matched = self._find_matching_deck_cid(card_id)
            if matched and not is_created:
                max_count = self.initial_deck.get(matched, 0)
                current_count = self.remaining_deck.get(matched, 0)
                if current_count < max_count:
                    self.remaining_deck[matched] = current_count + 1
                    self.notify()
                return
            # Orijinal destede olmayan (Discover/Created Tradeable, Typhoon vb.) ise deck_created_cards'a ekle
            if not self.mulligan_active and self.turn > 0:
                self.deck_created_cards[card_id] = self.deck_created_cards.get(card_id, 0) + 1
        self.notify()

    def record_opponent_start_of_game(self, card_id: str, card_name: str = ""):
        """Rakibin destesinde yer alan ve oyun başında tetiklenen Start of Game kartını kaydeder (Renathal, Baku, Genn vb.)."""
        if card_name and ("UNKNOWN ENTITY" in card_name.upper() or "cardType=" in card_name):
            card_name = ""
        with self.lock:
            if not card_id and not card_name:
                return
            for sc in self.opponent_start_of_game_cards:
                if (card_id and sc.get("card_id") == card_id) or (card_name and sc.get("name") == card_name):
                    return
            cinfo = self.card_db.get_by_id(card_id) if (card_id and self.card_db) else None
            name = cinfo.get("name", card_name) if cinfo else card_name
            cost = cinfo.get("cost", 0) if cinfo else 0
            rarity = cinfo.get("rarity", "LEGENDARY") if cinfo else "LEGENDARY"
            self.opponent_start_of_game_cards.append({
                "card_id": card_id,
                "name": name or "Start of Game",
                "cost": cost,
                "count": 1,
                "rarity": rarity,
                "is_start_of_game": True,
                "is_created": False
            })
        self.notify()

    def record_opponent_deck_card(self, entity_id: int, card_id: str, creator_name: str = ""):
        """Rakibin destesine eklenen veya destesinde bilinen kartları (Sun's Reckoning, Bomba, Veba vb.) kaydeder."""
        with self.lock:
            if not card_id or not entity_id:
                return
            cinfo = self.card_db.get_by_id(card_id) if self.card_db else None
            name = cinfo.get("name", card_id) if cinfo else card_id
            cost = cinfo.get("cost", 0) if cinfo else 0
            rarity = cinfo.get("rarity", "COMMON") if cinfo else "COMMON"
            self.opponent_deck_known_cards[entity_id] = {
                "entity_id": entity_id,
                "card_id": card_id,
                "name": name,
                "cost": cost,
                "rarity": rarity,
                "creator_name": creator_name
            }
        self.notify()

    def remove_opponent_deck_card(self, entity_id: int):
        """Kart desteden ayrıldığında (ele çekildiğinde veya oynandığında) listeden çıkarır."""
        with self.lock:
            if entity_id in self.opponent_deck_known_cards:
                del self.opponent_deck_known_cards[entity_id]
        self.notify()

    def record_opponent_dark_gift(self, entity_id: int, card_id: str, name: str = "", target_eid: Optional[int] = None):
        """Rakibin seçtiği Dark Gift (Nightmare Lord Xavius vb.) kartını kaydeder."""
        with self.lock:
            if not card_id:
                return
            # Enchantment ID'lerini (örn. EDR_100t5e, EDR_100t5e5) ana Dark Gift spell ID'sine (EDR_100t5) indirge
            norm_cid = card_id
            m_dg = re.match(r'^(EDR_100t\d*)e\d*$', card_id)
            if m_dg:
                norm_cid = m_dg.group(1)
            cinfo = self.card_db.get_by_id(norm_cid) if self.card_db else None
            # Aynı Dark Gift seçeneğinin internal enchantment kopyalarını (250 + 252 + 256) aynı turda çoğaltma
            cur_turn = getattr(self, "turn", 0)
            for ex_eid, ex in list(self.opponent_known_dark_gifts.items()):
                if ex.get("card_id") == norm_cid and (
                    ex_eid == entity_id
                    or (target_eid and ex.get("target_eid") == target_eid)
                    or (abs(cur_turn - ex.get("turn", cur_turn)) <= 0 and (ex.get("raw_is_spell") or card_id != norm_cid))
                ):
                    if target_eid and not ex.get("target_eid"):
                        ex["target_eid"] = target_eid
                    if target_eid:
                        for hc in self.opponent_hand_cards:
                            if hc.get("entity_id") == target_eid:
                                hc["dark_gift_name"] = ex.get("name", norm_cid)
                                hc["dark_gift_cid"] = norm_cid
                    return
            g_name = cinfo.get("name", name or norm_cid) if cinfo else (name or norm_cid)
            g_cost = cinfo.get("cost", 0) if cinfo else 0
            g_rarity = cinfo.get("rarity", "EPIC") if cinfo else "EPIC"
            g_text = cinfo.get("text", "") if cinfo else ""
            self.opponent_known_dark_gifts[entity_id] = {
                "entity_id": entity_id,
                "card_id": norm_cid,
                "name": g_name,
                "cost": g_cost,
                "rarity": g_rarity,
                "text": g_text,
                "target_eid": target_eid,
                "turn": cur_turn,
                "raw_is_spell": (card_id == norm_cid),
            }
            if target_eid:
                for hc in self.opponent_hand_cards:
                    if hc.get("entity_id") == target_eid:
                        hc["dark_gift_name"] = g_name
                        hc["dark_gift_cid"] = norm_cid
        self.notify()

    def _resolve_creator_cid(self, creator_cid: str = "", creator_name: str = "") -> str:
        cid = creator_cid or ""
        if cid and self.card_db:
            cinfo = self.card_db.get_by_id(cid)
            if cinfo and (cinfo.get("type") or "").upper() == "ENCHANTMENT":
                stripped = re.sub(r'e\d*$', '', cid)
                if stripped and stripped != cid:
                    parent = self.card_db.get_by_id(stripped)
                    if parent and (parent.get("type") or "").upper() != "ENCHANTMENT":
                        return parent["id"]
                pname = cinfo.get("name") or creator_name
                if pname:
                    by_name = self.card_db.get_by_name(pname)
                    if by_name and by_name.get("id") and (by_name.get("type") or "").upper() != "ENCHANTMENT":
                        return by_name["id"]
            elif cinfo:
                return cid
        if creator_name and self.card_db:
            c = self.card_db.get_by_name(creator_name)
            if c and c.get("id"):
                return c["id"]
        return cid

    _EXPLICIT_CREATED_CARD_MAP: Dict[str, tuple] = {
        "JAIL_312": ("CORE_EX1_277", False),      # Contraband Wands -> Arcane Missiles
        "CORE_DRG_107": ("CORE_EX1_277", False),  # Violet Spellwing -> Arcane Missiles
        "DRG_107": ("CORE_EX1_277", False),
        "CORE_SW_108": ("SW_108t", False),        # First Flame -> Second Flame
        "SW_108": ("SW_108t", False),
        "JAIL_720": ("GAME_005", True),           # Lotus Bookie -> The Coin
        "CATA_200": ("GAME_005", True),           # Agent of the Old Ones -> The Coin
        "END_025": ("END_025", False),            # Eternal Firebolt -> Eternal Firebolt
        "CATA_585": ("CATA_585", False),          # Torch -> Torch
        "FIR_919": ("FIR_919", False),            # Everburning Phoenix -> Everburning Phoenix
        "CATA_561": ("CATA_561t", False),         # Ritual of Power -> Breezling
        "BE_802": ("BE_802t", False),             # Deathblossom -> Carnivorous Plant
        "CATA_464": ("CATA_464t", False),         # Blackwing Experiment -> Dragon Breath
        "WW_331": ("WW_331t", False),             # Miracle Salesman -> Snake Oil
        "VAC_955": ("VAC_955t", False),           # Gorgonzormu -> Delicious Cheese
        "UNG_809": ("UNG_809t1", False),          # Fire Fly -> Flame Elemental
        "UNG_018": ("UNG_809t1", False),          # Flame Geyser -> Flame Elemental
        "EX1_014": ("EX1_014t", False),           # King Mukla -> Bananas
        "CORE_EX1_014": ("EX1_014t", False),
        "CAP_107": ("CAP_107t", False),           # Cannonmaster -> Cannoneer
        "TLC_902": ("TLC_630t", False),           # Infestation -> Gorishi Stinger
        "TLC_817t": ("TLC_817t3", False),         # Cleanse the Shadow -> Sol'etos, Life's Breath
        "TLC_817t2": ("TLC_817t4", False),        # Corrupt the Light -> Sol'etos, Death's Touch
        "TLC_817t3": ("TLC_817t5", False),        # Sol'etos, Life's Breath (combine) -> Sol'etos, Cycle's Rebirth
        "TLC_817t4": ("TLC_817t5", False),        # Sol'etos, Death's Touch (combine) -> Sol'etos, Cycle's Rebirth
        "END_017": ("END_017t", False),           # Battle at the End Time -> Tick and Tock
        "TLC_229": ("TLC_229t14", False),         # Spirit of the Mountain -> Ashalon, Ridge Guardian
        "TLC_239": ("TLC_239t", False),           # Restore the Wild -> The Everbloom
        "TLC_433": ("TLC_433t", False),           # Reanimate the Terror -> Tyrax, Bone Terror
        "TLC_446": ("TLC_446t", False),           # Escape the Underfel -> Underfel Rift
        "TLC_460": ("TLC_460t", False),           # The Forbidden Sequence -> The Origin Stone
        "TLC_513": ("TLC_513t", False),           # Lie in Wait -> Master Dusk
        "TLC_602": ("TLC_602t", False),           # Enter the Lost City -> Latorvius, Gaze of the City
        "TLC_631": ("TLC_631t", False),           # Unleash the Colossus -> Gorishi Colossus
        "TLC_830": ("TLC_830t", False),           # The Food Chain -> Shokk, Jungle Tyrant
    }

    _NON_DETERMINISTIC_TERMS = (
        "discover", "assemble", "dark gift", "from another class",
        "from the past", "from your opponent", "from their", "copy of a",
        "duplicate all", "choose a playable", "choose a minion", "choose a spell",
        "choose one", "overdrawn cards", "a spell that costs", "a minion that costs",
        "a secret", "a weapon", "a beast", "a dragon", "a demon", "a mech",
        "a murloc", "a pirate", "an elemental", "a naga", "an undead", "a totem",
        "any class", "your class", "outcast card", "frost rune", "legendary",
    )

    @classmethod
    def _is_random_card_generator(cls, lower_text: str) -> bool:
        """True only when the card generates a RANDOM card (not when a deterministic token deals random damage)."""
        if re.search(
            r"\b(?:get|add|give(?:\s+your\s+opponent|\s+each\s+player|\s+both\s+players)?|gain)\s+"
            r"(?:a|an|two|three|\d+)?\s*(?:temporary\s+|extra\s+)?random\b",
            lower_text,
        ):
            return True
        if re.search(r"\brandom\s+(?:card|spell|minion|weapon|secret|location|hero|beast|dragon|mech|pirate|demon|murloc|elemental|naga|undead|totem|legendary|class|temporary|dark\s+gift)\b", lower_text):
            return True
        return False

    def _find_constructed_card_by_name(self, cand_name: str, creator_info: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        """Finds a constructed playable card/token by exact name, excluding Battlegrounds/Mercenaries/Tavern Brawl IDs."""
        if not self.card_db or not cand_name:
            return None
        names_to_try = [cand_name.lower()]
        if cand_name.lower().endswith("s") and len(cand_name) > 3:
            names_to_try.append(cand_name[:-1].lower())
        creator_set = str((creator_info or {}).get("set") or "").upper()
        creator_id = str((creator_info or {}).get("id") or "")
        creator_base = creator_id[5:] if creator_id.startswith("CORE_") else creator_id
        best = None
        best_rank = -1
        for cid, c in (getattr(self.card_db, "cards_by_id", {}) or {}).items():
            if not c or c.get("type") not in ("MINION", "SPELL", "WEAPON", "LOCATION", "HERO"):
                continue
            cset = str(c.get("set") or "").upper()
            if cset in ("BATTLEGROUNDS", "MERCENARIES", "TB", "TAVERNS_OF_TIME", "HERO_SKINS"):
                continue
            if cid.startswith(("BG", "BGS_", "TB_", "LETL_", "MERC_", "THD_", "RLK_Prologue", "BOM_", "Story_")):
                continue
            nm = str(c.get("name") or "").lower()
            if nm not in names_to_try:
                continue
            rank = 0
            if creator_base and cid.startswith(creator_base):
                rank += 100
            if creator_set and cset == creator_set:
                rank += 40
            if c.get("collectible"):
                rank += 10
            if not cid.startswith("VAN_"):
                rank += 5
            if c.get("cost") is not None:
                rank += 2
            if rank > best_rank:
                best_rank = rank
                best = c
        return best

    def resolve_deterministic_created_card(self, creator_cid: str = "", creator_name: str = "") -> tuple:
        """
        Infers the exact (card_id, is_coin) when a creator card deterministically adds a known
        card to hand (e.g. Contraband Wands -> Arcane Missiles, First Flame -> Second Flame,
        Lotus Bookie -> The Coin, Eternal Firebolt -> Eternal Firebolt, Miniaturize -> Mini).
        Returns ("", False) for random/discover/variable generators.
        """
        cache = getattr(self, "_det_created_cache", None)
        if cache is None:
            cache = {}
            self._det_created_cache = cache
        key = (creator_cid or "", creator_name or "")
        if key in cache:
            return cache[key]

        result = ("", False)
        if self.card_db and (creator_cid or creator_name):
            cinfo = self.card_db.get_by_id(creator_cid) if creator_cid else None
            if not cinfo and creator_name:
                cinfo = self.card_db.get_by_name(creator_name)
            cid = (cinfo.get("id") if cinfo else "") or creator_cid or ""
            base = cid[5:] if cid.startswith("CORE_") else cid

            if cid in self._EXPLICIT_CREATED_CARD_MAP:
                result = self._EXPLICIT_CREATED_CARD_MAP[cid]
            elif base in self._EXPLICIT_CREATED_CARD_MAP:
                result = self._EXPLICIT_CREATED_CARD_MAP[base]
            elif cinfo:
                raw_text = (cinfo.get("text") or "").replace("\xa0", " ")
                clean_text = re.sub(r"<[^>]+>", "", raw_text)
                clean_text = re.sub(r"\s+", " ", clean_text).strip()
                lower = clean_text.lower()
                if lower:
                    # 1. Deterministic Coin creators
                    if (
                        not self._is_random_card_generator(lower)
                        and "discover" not in lower
                        and (
                            re.search(r"\b(?:get|add|gain|give .*?|transform .*? into)\s+(?:a|an|two|three|\d+)?\s*(?:lucky\s+)?coins?\b", lower)
                            or re.search(r"\bfill\b.*?\bwith\s+(?:lucky\s+)?coins?\b", lower)
                        )
                    ):
                        result = ("GAME_005", True)
                    elif (
                        not self._is_random_card_generator(lower)
                        and not any(term in lower for term in self._NON_DETERMINISTIC_TERMS)
                    ):
                        # 2. Self-return / self-copy creators
                        cname = (cinfo.get("name") or "").strip()
                        last_word = cname.split()[-1].lower() if cname else ""
                        if (
                            re.search(r"\breturn this to (?:your |their )?hand\b", lower)
                            or "add a copy of this to your hand" in lower
                            or (len(last_word) >= 4 and (f"get another {last_word}" in lower or f"get another {cname.lower()}" in lower))
                        ):
                            result = (cid, False)
                        else:
                            # 3. Explicitly named card in text (handles "1-Cost", "1/1", etc. before token name)
                            mod_prefix = r"(?:(?:\d+-Cost|\d+/\d+|[a-z]+)\s+){0,2}"
                            for pat in (
                                r"(?:[Aa]dd|[Gg]et|[Gg]ive)\s+(?:your opponent\s+|each player\s+|both players\s+)?(?:an?|two|three|\d+)?\s*'([^']{3,35})'",
                                rf"\b[Gg]et\s+(?:an?|two|three|\d+)\s+{mod_prefix}([A-Z][A-Za-z'\-]+(?:\s+[A-Z][A-Za-z'\-]+){{0,3}})(?:\.|,|!|\s+that\b|\s+with\b|\s+to\b|\s+spells?\b|\s+cards?\b|$)",
                                rf"\b[Aa]dd\s+(?:an?|two|three|\d+)\s+{mod_prefix}([A-Z][A-Za-z'\-]+(?:\s+[A-Z][A-Za-z'\-]+){{0,3}})\s+to\s+(?:your|their|each player's|your opponent's)\s+hand\b",
                                rf"\b[Gg]ive\s+(?:your opponent|each player|both players)\s+(?:an?|two|three|\d+)\s+{mod_prefix}([A-Z][A-Za-z'\-]+(?:\s+[A-Z][A-Za-z'\-]+){{0,3}})(?:\.|,|!|\s+that\b|\s+with\b|$)",
                            ):
                                m = re.search(pat, clean_text)
                                if m:
                                    cand = m.group(1).strip()
                                    target = self._find_constructed_card_by_name(cand, cinfo)
                                    if target and target.get("id"):
                                        result = (target["id"], "COIN" in target["id"].upper())
                                        break
                            # 4. Exact child token in CardDatabase (Miniaturize, Gigantify, fixed hand token)
                            if not result[0]:
                                adds_to_hand = bool(
                                    re.search(r"\b(?:miniaturize|gigantify|twinspell)\b", lower)
                                    or re.search(r"\b(?:get|add .*? to .*? hand|give (?:your opponent|each player|both players))\b", lower)
                                )
                                if adds_to_hand:
                                    exact_map = getattr(self.card_db, "cards_by_id", {}) or {}
                                    # Check if this creator has MULTIPLE distinct playable child tokens (e.g. Shaladrassil EDR_846t1..t5).
                                    # Only infer a deterministic child card when there is a SINGLE unambiguous token!
                                    multi_tokens = [
                                        exact_map.get(base + s)
                                        for s in ("t2", "t3", "t4", "t5")
                                        if exact_map.get(base + s)
                                        and exact_map.get(base + s).get("type") in ("MINION", "SPELL", "WEAPON", "LOCATION", "HERO")
                                    ]
                                    if not multi_tokens:
                                        for suf in ("t", "t1", "m", "g"):
                                            child = exact_map.get(base + suf)
                                            if child and child.get("type") in ("MINION", "SPELL", "WEAPON", "LOCATION", "HERO"):
                                                result = (child["id"], False)
                                                break
        cache[key] = result
        return result

    def _ensure_shatter_index(self):
        if getattr(self, "_shatter_index_built", False):
            return
        self._shatter_index_built = True
        self._shatter_sibling_map: Dict[str, str] = {}
        self._shatter_half_to_base: Dict[str, str] = {}
        self._shatter_base_cards: List[Dict[str, Any]] = []
        if not self.card_db:
            return
        # Group non-collectible "Shattered" half tokens by their base card prefix (e.g. CATA_134t + CATA_134t2 -> CATA_134)
        halves_by_base: Dict[str, List[str]] = {}
        for cid, c in (getattr(self.card_db, "cards_by_id", {}) or {}).items():
            if not c:
                continue
            txt = (c.get("text") or "").lower()
            if c.get("collectible"):
                mechs = [str(m).upper() for m in (c.get("mechanics") or [])]
                if ("SHATTER" in mechs or "<b>shatter</b>" in txt) and "get a random" not in txt and "whenever you" not in txt:
                    self._shatter_base_cards.append({
                        "card_id": cid,
                        "name": c.get("name", cid),
                        "cost": int(c.get("cost", 0) or 0),
                        "class": str(c.get("cardClass") or "").upper(),
                    })
            elif "<b>shattered</b>" in txt or "shattered" in txt:
                m_base = re.match(r'^([A-Za-z0-9]+_\d+)t\d*$', cid)
                if m_base:
                    base_id = m_base.group(1)
                    halves_by_base.setdefault(base_id, []).append(cid)
        for base_id, h_list in halves_by_base.items():
            h_sorted = sorted(set(h_list))
            for h_cid in h_sorted:
                self._shatter_half_to_base[h_cid] = base_id
            if len(h_sorted) == 2:
                self._shatter_sibling_map[h_sorted[0]] = h_sorted[1]
                self._shatter_sibling_map[h_sorted[1]] = h_sorted[0]
        self._shatter_base_cards.sort(key=lambda x: (x["cost"], x["name"]))

    def get_shatter_sibling_cid(self, card_id: str) -> str:
        """Given one half of a Shatter card (e.g. CATA_134t), returns the other half (CATA_134t2)."""
        if not card_id:
            return ""
        self._ensure_shatter_index()
        return self._shatter_sibling_map.get(card_id, "")

    def get_shatter_base_cid(self, card_id: str) -> str:
        """Given a Shattered half token (e.g. CATA_479t2), returns the combined base card ID (CATA_479)."""
        if not card_id:
            return ""
        self._ensure_shatter_index()
        return self._shatter_half_to_base.get(card_id, "")

    def get_shatter_pool(self, opp_class: str = "") -> List[Dict[str, Any]]:
        """Returns possible Shatter cards with probability % for an unrevealed opponent Shattered half."""
        self._ensure_shatter_index()
        cls_u = str(opp_class or self.opponent_hero.get("class") or "").upper()
        class_matches = [c for c in self._shatter_base_cards if c["class"] == cls_u]
        pool = class_matches if class_matches else list(self._shatter_base_cards)
        n = max(1, len(pool))
        pct = round(100.0 / n, 1)
        return [{**c, "count": 1, "prob": pct} for c in pool]

    def reveal_opponent_shatter_sibling(self, sibling_eid: int, sibling_cid: str, is_combined: bool = False) -> bool:
        """Reveals a Shattered half (or re-combined base Shatter card) in the opponent's hand."""
        if not sibling_eid or not sibling_cid:
            return False
        updated = False
        with self.lock:
            cinfo = self.card_db.get_by_id(sibling_cid) if self.card_db else None
            name = cinfo.get("name", sibling_cid) if cinfo else sibling_cid
            cost = int(cinfo.get("cost", 0) or 0) if cinfo else 0
            for c in self.opponent_hand_cards:
                if c.get("entity_id") == sibling_eid:
                    c["card_id"] = sibling_cid
                    c["name"] = name
                    c["cost"] = cost
                    c["is_shattered"] = True
                    if is_combined:
                        c["is_shatter_combined"] = True
                    updated = True
                    break
        if updated:
            self.notify()
        return updated

    def opponent_card_added_to_hand(self, entity_id: int, turn: int, is_created: bool = False, is_coin: bool = False, card_id: str = "", creator_name: str = "", is_overdrawn: bool = False, creator_cid: str = "", is_shattered: bool = False, shatter_group_id: int = 0):
        """Rakibin eline kart geldiğinde (çekildiğinde veya oluşturulduğunda) takip eder (Firestone)."""
        with self.lock:
            eff_creator_cid = self._resolve_creator_cid(creator_cid, creator_name)
            sog_cids = {sc.get("card_id") for sc in self.opponent_start_of_game_cards if sc.get("card_id")}
            is_sog_native = bool(card_id and card_id in sog_cids) and not creator_name and not eff_creator_cid
            if is_sog_native:
                is_created = False
            if not card_id and not is_coin and is_created and (eff_creator_cid or creator_name):
                inferred_cid, inferred_coin = self.resolve_deterministic_created_card(eff_creator_cid, creator_name)
                if inferred_cid:
                    card_id = inferred_cid
                    if inferred_coin:
                        is_coin = True
            cinfo = self.card_db.get_by_id(card_id) if (card_id and self.card_db) else None
            name = cinfo.get("name", "") if cinfo else ""
            cost = cinfo.get("cost", 0) if cinfo else 0
            if is_overdrawn:
                cost = max(0, cost - 1)
            for c in self.opponent_hand_cards:
                if c["entity_id"] == entity_id:
                    if is_coin:
                        c["is_coin"] = True
                        c["label"] = "Coin"
                        c["card_id"] = c.get("card_id") or "GAME_005"
                        c["name"] = "The Coin"
                        c["cost"] = 0
                    elif card_id:
                        c["card_id"] = card_id
                        if name:
                            c["name"] = name
                        if cost is not None:
                            c["cost"] = cost
                    if is_overdrawn:
                        c["is_overdrawn"] = True
                        c["label"] = "OD"
                    if is_sog_native:
                        c["is_created"] = False
                        c["label"] = (c.get("label") or "").rstrip("*")
                    if creator_name and not c.get("creator_name"):
                        c["creator_name"] = creator_name
                    if eff_creator_cid and not c.get("creator_cid"):
                        c["creator_cid"] = eff_creator_cid
                    if is_shattered:
                        c["is_shattered"] = True
                    if shatter_group_id:
                        c["shatter_group_id"] = shatter_group_id
                    return
            label = "Coin" if is_coin else ("OD" if is_overdrawn else ("M" if turn == 0 else f"T{turn}"))
            if is_created and not is_coin and not is_overdrawn:
                label += "*"
            if is_coin:
                card_id = card_id or "GAME_005"
                name = "The Coin"
                cost = 0
            self.opponent_hand_cards.append({
                "entity_id": entity_id,
                "turn": turn,
                "is_mulligan": turn == 0 and not is_coin,
                "is_created": is_created,
                "is_coin": is_coin,
                "is_overdrawn": is_overdrawn,
                "card_id": card_id,
                "name": name,
                "cost": cost,
                "label": label,
                "creator_name": creator_name,
                "creator_cid": eff_creator_cid,
                "is_shattered": is_shattered,
                "shatter_group_id": shatter_group_id,
            })
            self.opponent_hand_count = len(self.opponent_hand_cards)
        self.notify()

    def opponent_card_removed_from_hand(self, entity_id: int):
        """Rakip elindeki kartı oynadığında veya attığında elinden çıkarır."""
        with self.lock:
            self.opponent_hand_cards = [c for c in self.opponent_hand_cards if c["entity_id"] != entity_id]
            self.opponent_hand_count = len(self.opponent_hand_cards)
        self.notify()

    def sync_opponent_hand(self, hand_eids: set, turn: int, coin_eid: Optional[int] = None, entities_dict: Optional[Dict[int, Any]] = None):
        """Rakibin elindeki kartları canlı olarak yalnız zone=HAND olan gerçek kartlarla senkronize eder (Firestone)."""
        with self.lock:
            new_list = [c for c in self.opponent_hand_cards if c["entity_id"] in hand_eids]
            existing_eids = {c["entity_id"] for c in new_list}
            sog_cids = {sc.get("card_id") for sc in self.opponent_start_of_game_cards if sc.get("card_id")}
            for eid in hand_eids:
                ent_data = entities_dict.get(eid, {}) if entities_dict else {}
                pos = ent_data.get("zone_position", 999)
                cid = ent_data.get("card_id", "")
                name = ent_data.get("name", "")
                creator_name = ent_data.get("creator_name", "")
                creator_cid = self._resolve_creator_cid(ent_data.get("creator_cid", ""), creator_name)
                dark_gift_name = ent_data.get("dark_gift_name", "")
                dark_gift_cid = ent_data.get("dark_gift_cid", "")
                if eid in self.opponent_deck_known_cards:
                    del self.opponent_deck_known_cards[eid]
                is_c = (coin_eid is not None and eid == coin_eid) or ("COIN" in (cid or "").upper()) or name == "The Coin"
                is_sog_native = (bool(cid and cid in sog_cids) or bool(ent_data.get("is_start_of_game"))) and not creator_name and not creator_cid
                is_created = False if is_sog_native else (ent_data.get("is_created", False) or bool(creator_name) or bool(creator_cid))
                if not cid and not is_c and is_created and (creator_cid or creator_name):
                    inferred_cid, inferred_coin = self.resolve_deterministic_created_card(creator_cid, creator_name)
                    if inferred_cid:
                        cid = inferred_cid
                        if inferred_coin:
                            is_c = True
                is_overdrawn = ent_data.get("is_overdrawn", False)
                is_shattered = bool(ent_data.get("is_shattered", False))
                is_shatter_combined = bool(ent_data.get("is_shatter_combined", False))
                shatter_group_id = int(ent_data.get("shatter_group_id", 0) or 0)
                if is_c:
                    cid = cid or "GAME_005"
                    name = "The Coin"
                    cost = 0
                else:
                    cinfo = self.card_db.get_by_id(cid) if (cid and self.card_db) else None
                    base_cost = cinfo.get("cost", 0) if cinfo else ent_data.get("cost", 0)
                    cost = ent_data.get("cost", max(0, int(base_cost or 0) - 1)) if is_overdrawn else base_cost
                    if cinfo and not name:
                        name = cinfo.get("name", "")

                label = "Coin" if is_c else ("OD" if is_overdrawn else ("M" if turn == 0 else f"T{turn}"))
                if is_created and not is_c and not is_overdrawn and not label.endswith("*"):
                    label += "*"

                if eid not in existing_eids:
                    new_list.append({
                        "entity_id": eid,
                        "turn": turn,
                        "is_mulligan": turn == 0 and not is_c,
                        "is_created": is_created,
                        "is_coin": is_c,
                        "is_overdrawn": is_overdrawn,
                        "card_id": cid,
                        "name": name,
                        "cost": cost,
                        "pos": pos,
                        "label": label,
                        "creator_name": creator_name,
                        "creator_cid": creator_cid,
                        "dark_gift_name": dark_gift_name,
                        "dark_gift_cid": dark_gift_cid,
                        "is_shattered": is_shattered,
                        "is_shatter_combined": is_shatter_combined,
                        "shatter_group_id": shatter_group_id,
                    })
                else:
                    for c in new_list:
                        if c["entity_id"] == eid:
                            if pos < 999:
                                c["pos"] = pos
                            if is_shattered:
                                c["is_shattered"] = True
                            if is_shatter_combined:
                                c["is_shatter_combined"] = True
                            if shatter_group_id:
                                c["shatter_group_id"] = shatter_group_id
                            if cid:
                                c["card_id"] = cid
                            if name:
                                c["name"] = name
                            if is_overdrawn or ent_data.get("is_overdrawn"):
                                c["is_overdrawn"] = True
                                c["label"] = "OD"
                            if cost is not None and (cost > 0 or not c.get("cost")):
                                c["cost"] = cost
                            if creator_name and not c.get("creator_name"):
                                c["creator_name"] = creator_name
                            if creator_cid and not c.get("creator_cid"):
                                c["creator_cid"] = creator_cid
                            elif not c.get("creator_cid") and c.get("creator_name"):
                                c["creator_cid"] = self._resolve_creator_cid("", c.get("creator_name", ""))
                            if dark_gift_name and not c.get("dark_gift_name"):
                                c["dark_gift_name"] = dark_gift_name
                            if dark_gift_cid and not c.get("dark_gift_cid"):
                                c["dark_gift_cid"] = dark_gift_cid
                            if is_c:
                                c["is_coin"] = True
                                c["label"] = "Coin"
                                c["card_id"] = c.get("card_id") or "GAME_005"
                                c["name"] = "The Coin"
                                c["cost"] = 0
                            elif is_sog_native:
                                c["is_created"] = False
                                c["label"] = (c.get("label") or "").rstrip("*")
                            elif is_created and not c.get("is_created"):
                                c["is_created"] = True
                                if not c["label"].endswith("*"):
                                    c["label"] += "*"

            if coin_eid is not None:
                for c in new_list:
                    if c["entity_id"] == coin_eid:
                        c["is_coin"] = True
                        c["label"] = "Coin"
                        c["card_id"] = c.get("card_id") or "GAME_005"
                        c["name"] = "The Coin"
                        c["cost"] = 0

            # Hearthstone el sıralamasına (zone_position) göre sırala (Soldan sağa tam dizilim)
            new_list.sort(key=lambda x: (x.get("pos", 999), x.get("entity_id", 0)))
            self.opponent_hand_cards = new_list
            self.opponent_hand_count = len(self.opponent_hand_cards)
        self.notify()

    def record_friendly_minion_died(self, entity_id: int, card_id: str, turn: int = 0):
        """Ölen dost minyonu kaydeder (Firestone Reborn/Resurrect/Graveyard havuzu)."""
        with self.lock:
            if not card_id or (card_id.startswith("HERO_") or "HERO_SKINS" in card_id):
                return
            cinfo = self.card_db.get_by_id(card_id) if self.card_db else None
            if not cinfo or cinfo.get("type") != "MINION":
                return
            name = cinfo.get("name", card_id)
            cost = cinfo.get("cost", 0)
            race = (cinfo.get("race") or "").upper()
            races = [r.upper() for r in (cinfo.get("races") or [])]
            if race and race not in races:
                races.append(race)
            mechanics = [m.lower() for m in (cinfo.get("mechanics") or [])]
            text = (cinfo.get("text") or "").lower()
            
            atk = cinfo.get("attack", 0)
            hp = cinfo.get("health", 0)
            is_starship_piece = "starship piece" in text or "starship piece" in mechanics or card_id.startswith("GDB_100t") or card_id in (
                "GDB_100", "GDB_101", "GDB_103", "GDB_104", "GDB_105", "GDB_106", "GDB_107", "GDB_108", "GDB_109", "GDB_110", "GDB_111", "GDB_112", "GDB_466",
                "SC_403a", "SC_403b", "SC_403c", "SC_403d", "SC_403f", "SC_405", "SC_406", "SC_409"
            )
            
            has_reborn = "reborn" in mechanics or "reborn" in text
            has_deathrattle = "deathrattle" in mechanics or "deathrattle" in text
            has_taunt = "taunt" in mechanics or "taunt" in text
            
            dead_data = {
                "entity_id": entity_id,
                "card_id": card_id,
                "name": name,
                "cost": cost,
                "attack": atk,
                "health": hp,
                "race": race,
                "races": races,
                "mechanics": mechanics,
                "text": text,
                "has_reborn": has_reborn,
                "has_deathrattle": has_deathrattle,
                "has_taunt": has_taunt,
                "is_starship_piece": is_starship_piece,
                "turn": turn
            }
            self.friendly_dead_minions.append(dead_data)
            
            if is_starship_piece:
                self.friendly_starship_pieces.append(dead_data)
        self.notify()

    def record_opponent_minion_died(self, entity_id: int, card_id: str, turn: int = 0):
        """Ölen rakip minyonu kaydeder (Firestone Reborn/Resurrect/Deathrattle/Graveyard havuzu)."""
        with self.lock:
            if not card_id or (card_id.startswith("HERO_") or "HERO_SKINS" in card_id):
                return
            cinfo = self.card_db.get_by_id(card_id) if self.card_db else None
            if not cinfo or cinfo.get("type") != "MINION":
                return
            name = cinfo.get("name", card_id)
            cost = cinfo.get("cost", 0)
            race = (cinfo.get("race") or "").upper()
            races = [r.upper() for r in (cinfo.get("races") or [])]
            if race and race not in races:
                races.append(race)
            mechanics = [m.lower() for m in (cinfo.get("mechanics") or [])]
            text = (cinfo.get("text") or "").lower()
            
            atk = cinfo.get("attack", 0)
            hp = cinfo.get("health", 0)
            is_starship_piece = "starship piece" in text or "starship piece" in mechanics or card_id.startswith("GDB_100t") or card_id in (
                "GDB_100", "GDB_101", "GDB_103", "GDB_104", "GDB_105", "GDB_106", "GDB_107", "GDB_108", "GDB_109", "GDB_110", "GDB_111", "GDB_112", "GDB_466",
                "SC_403a", "SC_403b", "SC_403c", "SC_403d", "SC_403f", "SC_405", "SC_406", "SC_409"
            )
            
            has_reborn = "reborn" in mechanics or "reborn" in text
            has_deathrattle = "deathrattle" in mechanics or "deathrattle" in text
            has_taunt = "taunt" in mechanics or "taunt" in text
            
            dead_data = {
                "entity_id": entity_id,
                "card_id": card_id,
                "name": name,
                "cost": cost,
                "attack": atk,
                "health": hp,
                "race": race,
                "races": races,
                "mechanics": mechanics,
                "text": text,
                "has_reborn": has_reborn,
                "has_deathrattle": has_deathrattle,
                "has_taunt": has_taunt,
                "is_starship_piece": is_starship_piece,
                "turn": turn
            }
            self.opponent_dead_minions.append(dead_data)
            
            if is_starship_piece:
                self.opponent_starship_pieces.append(dead_data)
        self.notify()

    def record_starship_piece(self, entity_id: int, card_id: str, is_friendly: bool = True):
        """Ölen bir Starship parçasını oyuncu veya rakip uzay gemisine ekler."""
        with self.lock:
            if not card_id:
                return
            cinfo = self.card_db.get_by_id(card_id) if self.card_db else None
            name = cinfo.get("name", card_id) if cinfo else card_id
            atk = cinfo.get("attack", 0) if cinfo else 0
            hp = cinfo.get("health", 0) if cinfo else 0
            cost = cinfo.get("cost", 0) if cinfo else 0
            text = (cinfo.get("text", "") or "").lower() if cinfo else ""
            mechanics = [m.lower() for m in (cinfo.get("mechanics") or [])] if cinfo else []
            piece = {
                "entity_id": entity_id,
                "card_id": card_id,
                "name": name,
                "cost": cost,
                "attack": atk,
                "health": hp,
                "text": text,
                "mechanics": mechanics
            }
            target = self.friendly_starship_pieces if is_friendly else self.opponent_starship_pieces
            target.append(piece)
        self.notify()

    def record_rafaam_played(self, card_id: str, is_friendly: bool = True):
        """Oynanan Rafaam kartını (TIME_005 veya TIME_005t1-t9) kaydeder."""
        cid = (card_id or "").strip()
        cid_lower = cid.lower()
        if cid_lower.startswith("time_005t"):
            cid = "TIME_005t" + cid[9:].lower()
        elif cid_lower == "time_005":
            cid = "TIME_005"
        
        valid_rafaams = {
            "TIME_005", "TIME_005t1", "TIME_005t2", "TIME_005t3", "TIME_005t4",
            "TIME_005t5", "TIME_005t6", "TIME_005t7", "TIME_005t8", "TIME_005t9"
        }
        if cid not in valid_rafaams:
            return
            
        with self.lock:
            target = self.friendly_rafaams_played if is_friendly else self.opponent_rafaams_played
            if cid not in target:
                target.append(cid)
        self.notify()

    def record_cthun_ability(self, card_id: str, is_friendly: bool = True):
        """BE_013 C'Thun yeteneğini (Wrath, Domain, Glare, Servants) kanonik isimle kaydeder."""
        canonical_map = {
            "be_013t1": "Wrath of C'Thun",
            "be_013t2": "Domain of C'Thun",
            "be_013t3": "Glare of C'Thun",
            "be_013t6": "Glare of C'Thun",
            "be_013t4": "Servants of C'Thun"
        }
        cid_lower = (card_id or "").strip().lower()
        if cid_lower not in canonical_map:
            return
        ability_name = canonical_map[cid_lower]
        with self.lock:
            target = self.friendly_cthun_abilities if is_friendly else self.opponent_cthun_abilities
            if ability_name not in target:
                target.append(ability_name)
        self.notify()

    def update_cthun_stats(self, attack: Optional[int] = None, health: Optional[int] = None, is_friendly: bool = True):
        """Klasik C'Thun saldırı/can değerini günceller."""
        with self.lock:
            target = self.friendly_cthun_stats if is_friendly else self.opponent_cthun_stats
            if attack is not None:
                target["attack"] = attack
            if health is not None:
                target["health"] = health
        self.notify()

    def record_shattered_cthun_piece(self, card_id: str, is_friendly: bool = True):
        """DMF_254 C'Thun the Shattered parçasını kaydeder (Eye, Heart, Body, Maw)."""
        cid_lower = (card_id or "").strip().lower()
        valid_shattered = {"dmf_254t3", "dmf_254t4", "dmf_254t5", "dmf_254t7"}
        if cid_lower not in valid_shattered:
            return
        with self.lock:
            target = self.friendly_shattered_cthun_pieces if is_friendly else self.opponent_shattered_cthun_pieces
            if cid_lower not in target:
                target.append(cid_lower)
        self.notify()

    def update_excavate_tier(self, tier: int, is_friendly: bool = True):
        """Excavate kademesini günceller (1-4)."""
        with self.lock:
            prev = self.friendly_excavate_tier if is_friendly else self.opponent_excavate_tier
            new = max(0, min(4, tier))
            if is_friendly:
                self.friendly_excavate_tier = new
            else:
                self.opponent_excavate_tier = new
            if new > 0 and new != prev:
                side = self.player_tags.setdefault(bool(is_friendly), {})
                side["TOPSTONE_EXCAVATES"] = int(side.get("TOPSTONE_EXCAVATES", 0) or 0) + 1
        self.notify()

    # --- Animal Companion (Hunter) ---
    DEFAULT_COMPANIONS = ("NEW1_034", "NEW1_033", "NEW1_032")  # Huffer, Leokk, Misha
    COMPANION_REPLACERS = {"MEND_300": 1, "MEND_303": 1, "MEND_307": 2}  # Tame Pet, Migrating Elekk, Roam Free
    COMPANION_SUMMONERS = {
        "NEW1_031", "CORE_NEW1_031", "VAN_NEW1_031", "OG_211", "CORE_OG_211", "MEND_301", "TOY_353",
        "LOOT_217", "EDR_853", "DMF_123", "AV_113p", "AV_113t8", "Story_03_Rexxar", "MEND_307",
    }
    COMPANION_RELATED = set(COMPANION_REPLACERS) | COMPANION_SUMMONERS | {"MEND_304"}

    @staticmethod
    def _new_companion_state() -> Dict[str, Any]:
        return {"pool": [], "cost_bonus": 0, "replaced": 0, "summoned": [], "used": False}

    def record_companion_replace(self, source_cid: str, created_cids: List[str], is_friendly: bool = True):
        """Tame Pet / Migrating Elekk / Roam Free: gelecekteki Animal Companion havuzunu değiştirir."""
        bonus = self.COMPANION_REPLACERS.get(source_cid, 0)
        if not bonus:
            return
        with self.lock:
            st = self.friendly_companions if is_friendly else self.opponent_companions
            st["cost_bonus"] += bonus
            st["replaced"] += 1
            st["used"] = True
            uniq: List[str] = []
            for c in created_cids or []:
                if c and c not in uniq:
                    uniq.append(c)
            # Yeni havuz loglarda 3 minyon olarak görünürse kesin bilgi; yoksa sadece maliyet artışını gösteririz.
            st["pool"] = uniq[:3] if len(uniq) >= 3 else []
        self.notify()

    def record_companion_summon(self, source_cid: str, summoned_cids: List[str], is_friendly: bool = True):
        """Animal Companion çağıran kartlardan çıkan minyonları kaydeder."""
        if not summoned_cids:
            return
        with self.lock:
            st = self.friendly_companions if is_friendly else self.opponent_companions
            st["used"] = True
            for c in summoned_cids:
                if c and c not in st["summoned"]:
                    st["summoned"].append(c)
            st["summoned"] = st["summoned"][-6:]
        self.notify()

    def _clear_history_extras(self):
        """Reset the per-game history used by the extra counters / hover pools."""
        self._history_seq = 0
        self.friendly_summoned: List[Dict[str, Any]] = []
        self._seen_summoned_eids: set = set()
        self._seen_plague_eids: set = set()
        self._counted_non_rogue_eids: set = set()
        self._seen_overdrawn_eids: set = set()

    _NON_ROGUE = frozenset({"DEATHKNIGHT", "DEMONHUNTER", "DRUID", "HUNTER", "MAGE", "PALADIN",
                            "PRIEST", "SHAMAN", "WARLOCK", "WARRIOR"})

    @staticmethod
    def _base_cid(card_id: str) -> str:
        cid = str(card_id or "")
        for pfx in ("CORE_", "VAN_", "LEG_", "FB_"):
            if cid.startswith(pfx):
                return cid[len(pfx):]
        return cid

    @classmethod
    def _is_treant(cls, card_id: str, name: str, collectible: bool = False) -> bool:
        return (name == "Treant" and not collectible) or cls._base_cid(card_id) in ("SCH_612t", "UNG_111t1")

    @classmethod
    def _is_protoss(cls, card_id: str) -> bool:
        return cls._base_cid(card_id).startswith("SC_7")

    @classmethod
    def _is_non_rogue_class_card(cls, cinfo: dict) -> bool:
        if not cinfo:
            return False
        if cinfo.get("classes"):
            classes = {str(c).upper() for c in cinfo["classes"]}
            return ("ROGUE" not in classes) and bool(classes & cls._NON_ROGUE)
        return str(cinfo.get("cardClass") or "").upper() in cls._NON_ROGUE

    def add_player_counter(self, is_friendly: bool, tag: str, delta: int = 1) -> None:
        with self.lock:
            side = self.player_tags.setdefault(bool(is_friendly), {})
            side[tag] = int(side.get(tag, 0) or 0) + int(delta)
        self.notify()

    def record_friendly_summon(self, entity_id: int, card_id: str) -> None:
        """A minion entered our board (any way: played, summoned, transformed in)."""
        with self.lock:
            if not entity_id or not card_id or int(entity_id) in self._seen_summoned_eids:
                return
            self._seen_summoned_eids.add(int(entity_id))
            info = (self.card_db.get_by_id(card_id) if self.card_db else None) or {}
            races = [r.upper() for r in (info.get("races") or [])]
            if info.get("race") and str(info.get("race")).upper() not in races:
                races.append(str(info.get("race")).upper())
            self.friendly_summoned.append({
                "entity_id": int(entity_id), "card_id": card_id,
                "name": info.get("name", card_id), "races": races,
                "collectible": bool(info.get("collectible")),
            })
        self.notify()

    def forget_friendly_summon(self, entity_id: int) -> None:
        """A minion left the board for the hand/deck (bounce): it counts as summoned again when it returns."""
        with self.lock:
            self._seen_summoned_eids.discard(int(entity_id or 0))

    # Player-level counters Hearthstone itself keeps (Power.log player TAG_CHANGEs).
    # key -> (tag, regex on card text that makes the counter worth showing)
    PLAYER_COUNTER_TAGS = {
        "corpses": ("CORPSES", r"corpse"),
        # Only cards that scale with the game's total spell count (Arcane Giant, Umbral Owl, Yogg, "cast 5 spells this game").
        # Not "the next spell you cast" (Preparation) nor pools like Rewind (shown on hover), nor per-school/turn counts.
        "spells_cast": ("NUM_SPELLS_PLAYED_THIS_GAME", r"(?:for each|for every|improved by|number of) spells? you'?ve cast this game|\b(?:cast|played) \d+ (?:or more )?spells? this game"),
        "minions_died": ("NUM_FRIENDLY_MINIONS_THAT_DIED_THIS_GAME", r"(?:friendly )?minions? (?:that |have |has )?died this game"),
        "herald": ("HERALD_COLOSSAL_AMOUNT", r"\bherald"),
        "armor_gained": ("ARMOR_GAINED_THIS_GAME", r"armor (?:you'?ve )?gained this game|gained armor this game|armor you'?ve gained|gained \d+ (?:or more )?armor this game"),
        "healed": ("AMOUNT_HEALED_THIS_GAME", r"(?:restored|healed) this game|health restored this game|healing you'?ve done|restored \d+ (?:or more )?health this game"),
        # Not Hearthstone tags: Topstone counts these itself (record_attack / derived below) and stores them
        # in player_tags under its own names so they flow through the same pack.
        "attacks": ("TOPSTONE_ATTACKS", r"friendly character attacked this game|characters? (?:have |has )?attacked this game"),
        "hero_attacks": ("TOPSTONE_HERO_ATTACKS", r"hero attacks this game|your hero (?:has )?attacked this game"),
        "played_created": ("TOPSTONE_PLAYED_CREATED", r"for each card you(?:'?ve)? played this game that didn'?t start in your deck"),
        "ysondre_deaths": ("TOPSTONE_YSONDRE_DEATHS", r"time ysondre has died"),
        "paladin_played": ("TOPSTONE_PALADIN_PLAYED", r"for each paladin card you'?ve played this game"),
        "spell_schools": ("TOPSTONE_SPELL_SCHOOLS", r"spell schools? you(?:'?ve| have) cast this game"),
        "holy_spells": ("TOPSTONE_HOLY_SPELLS", r"for each holy spells? you'?ve cast this game"),
        "fel_spells": ("TOPSTONE_FEL_SPELLS", r"for each fel spells? you'?ve cast this game"),
        "protoss_spells": ("TOPSTONE_PROTOSS_SPELLS", r"protoss spells? you(?:'?ve)? cast this game"),
        "protoss_discount": ("TOPSTONE_PROTOSS_DISCOUNT", r"your protoss minions cost \(\d+\) less this game"),
        "libram_discount": ("TOPSTONE_LIBRAM_DISCOUNT", r"reduce the cost of your librams"),
        "discarded": ("TOPSTONE_DISCARDED", r"(?:for each|if you'?ve discarded a) card(?: you'?ve discarded)? this game"),
        "hp_damage": ("NUM_HERO_POWER_DAMAGE_THIS_GAME", r"damage with your hero power this game|your hero power dealt \d+ damage this game"),
        "secrets_played": ("TOPSTONE_SECRETS_PLAYED", r"secrets? you'?ve played this game"),
        "secrets_triggered": ("TOPSTONE_SECRETS_TRIGGERED", r"secrets? that (?:has |have )?triggered this game"),
        "other_class_added": ("TOPSTONE_OTHER_CLASS_ADDED", r"non-rogue class cards? added to your hand this game"),
        "spell_mana": ("TOPSTONE_SPELL_MANA", r"mana you'?ve spent on spells this game"),
        "cards_drawn": ("TOPSTONE_CARDS_DRAWN", r"for each card you'?ve drawn this game"),
        "totems_summoned": ("TOPSTONE_TOTEMS", r"totems? you'?ve summoned this game"),
        "dragons_played": ("TOPSTONE_DRAGONS_PLAYED", r"\bplayed \d+ other dragons this game"),
        "dragons_summoned": ("TOPSTONE_DRAGONS_SUMMONED", r"dragons? you'?ve summoned this game"),
        "one_cost_played": ("TOPSTONE_ONE_COST_PLAYED", r"1-cost cards? you'?ve played this game"),
        "outcast_played": ("TOPSTONE_OUTCAST_PLAYED", r"outcast cards? you'?ve played this game"),
        "treants_summoned": ("TOPSTONE_TREANTS_SUMMONED", r"treants? you'?ve summoned this game"),
        "treants_died": ("TOPSTONE_TREANTS_DIED", r"friendly treants? that died this game"),
        "automatons": ("TOPSTONE_AUTOMATONS", r"astral automatons? you'?ve summoned this game"),
        "plagues_shuffled": ("TOPSTONE_PLAGUES", r"plagues? shuffled into the enemy deck this game"),
        "discovered": ("TOPSTONE_DISCOVERED", r"cards? you(?:'?ve)? discovered this game"),
        "self_damage": ("TOPSTONE_SELF_DAMAGE", r"(?:damage you'?ve taken|taken \d+ damage) on your turns?"),
        "elwynn_boars": ("TOPSTONE_ELWYNN_BOARS", r"elwynn boars? die"),
        "excavates": ("TOPSTONE_EXCAVATES", r"excavated (?:twice|\d+ times)"),
    }
    YSONDRE_IDS = frozenset({"EDR_465", "CORE_EDR_465"})
    PLAYER_COUNTER_TAG_NAMES = frozenset(v[0] for v in PLAYER_COUNTER_TAGS.values())

    def record_attack(self, is_friendly: bool, is_hero: bool) -> None:
        """One attack declared (ATTACKING=1). Muradin's Last Stand counts every friendly character,
        Infest the Scullery / Kurtrus only the hero."""
        with self.lock:
            side = self.player_tags.setdefault(bool(is_friendly), {})
            side["TOPSTONE_ATTACKS"] = int(side.get("TOPSTONE_ATTACKS", 0) or 0) + 1
            if is_hero:
                side["TOPSTONE_HERO_ATTACKS"] = int(side.get("TOPSTONE_HERO_ATTACKS", 0) or 0) + 1
        self.notify()

    def _derived_counter_tags(self, is_friendly: bool) -> Dict[str, int]:
        """Counters computed from Topstone's own game history lists."""
        out: Dict[str, int] = {}
        if is_friendly:
            out["TOPSTONE_PLAYED_CREATED"] = sum(1 for p in self.friendly_cards_played if not p.get("started_in_deck"))
        dead = self.friendly_dead_minions if is_friendly else self.opponent_dead_minions
        out["TOPSTONE_YSONDRE_DEATHS"] = sum(1 for m in dead if m.get("card_id") in self.YSONDRE_IDS)
        if not is_friendly:
            return out
        bc = self._base_cid
        played = self.friendly_cards_played
        spells = self.friendly_spells_cast
        ftags = self.player_tags.get(True) or {}
        out["TOPSTONE_PALADIN_PLAYED"] = sum(
            1 for p in played if p.get("card_class") == "PALADIN" or "PALADIN" in (p.get("classes") or ()))
        out["TOPSTONE_SPELL_SCHOOLS"] = len({s["school"] for s in spells if s.get("school")})
        out["TOPSTONE_HOLY_SPELLS"] = sum(1 for s in spells if s.get("school") == "HOLY")
        out["TOPSTONE_FEL_SPELLS"] = sum(1 for s in spells if s.get("school") == "FEL")
        out["TOPSTONE_PROTOSS_SPELLS"] = sum(1 for s in spells if self._is_protoss(s.get("card_id", "")))
        out["TOPSTONE_PROTOSS_DISCOUNT"] = (
            2 * sum(1 for p in played if bc(p.get("card_id")) == "SC_754")
            + sum(1 for m in dead if bc(m.get("card_id")) == "SC_764")
            + int(ftags.get("TOPSTONE_PROTOSS_CANNON", 0) or 0))
        lib = {"BT_020": 1, "BT_026": 2, "GDB_721": 1, "GDB_726": 1}
        out["TOPSTONE_LIBRAM_DISCOUNT"] = (
            sum(lib.get(bc(p.get("card_id")), 0) for p in played)
            + sum(1 for m in dead if bc(m.get("card_id")) == "GDB_721")
            + int(ftags.get("TOPSTONE_LIBRAM_WEAPON_DR", 0) or 0))
        out["TOPSTONE_DISCARDED"] = len(self.friendly_cards_discarded)
        out["TOPSTONE_SECRETS_PLAYED"] = sum(1 for p in played if "secret" in (p.get("mechanics") or ()))
        out["TOPSTONE_TOTEMS"] = sum(
            1 for m in self.friendly_summoned if "TOTEM" in m.get("races", ()) or "ALL" in m.get("races", ()))
        out["TOPSTONE_DRAGONS_PLAYED"] = sum(
            1 for p in played if p.get("type") == "MINION" and bc(p.get("card_id")) != "ONY_005"
            and ("DRAGON" in (p.get("races") or ()) or "ALL" in (p.get("races") or ())))
        out["TOPSTONE_DRAGONS_SUMMONED"] = sum(
            1 for m in self.friendly_summoned if "DRAGON" in m.get("races", ()) or "ALL" in m.get("races", ()))
        out["TOPSTONE_ONE_COST_PLAYED"] = sum(
            1 for p in played
            if (p.get("played_cost") if p.get("played_cost") is not None else p.get("cost", -1)) == 1)
        out["TOPSTONE_OUTCAST_PLAYED"] = sum(1 for p in played if "outcast" in (p.get("mechanics") or ()))
        out["TOPSTONE_TREANTS_SUMMONED"] = sum(
            1 for m in self.friendly_summoned if self._is_treant(m.get("card_id", ""), m.get("name", ""), m.get("collectible", False)))
        out["TOPSTONE_TREANTS_DIED"] = sum(
            1 for m in dead if self._is_treant(m.get("card_id", ""), m.get("name", "")))
        out["TOPSTONE_AUTOMATONS"] = sum(1 for m in self.friendly_summoned if bc(m.get("card_id")) == "TTN_401")
        out["TOPSTONE_ELWYNN_BOARS"] = sum(1 for m in dead if bc(m.get("card_id")) == "SW_075")
        return out

    def mark_deck_bottom(self, items) -> None:
        """Cards put on the bottom of our deck (Waveshaping: the options not picked)."""
        with self.lock:
            for eid, cid in items:
                if eid and cid:
                    self.deck_bottom[int(eid)] = cid
        self.notify()

    def deck_bottom_entity_left(self, eid: int) -> None:
        with self.lock:
            if self.deck_bottom.pop(int(eid), None) is None:
                return
        self.notify()

    def set_player_tag(self, is_friendly: bool, tag: str, value: int) -> None:
        with self.lock:
            side = self.player_tags.setdefault(bool(is_friendly), {})
            if side.get(tag) == value:
                return
            side[tag] = value
        self.notify()

    def _player_counter_pack(self, is_friendly: bool) -> Optional[Dict[str, int]]:
        """Values of the player counters whose mechanic appears on a card this side owns."""
        tags = dict(self.player_tags.get(bool(is_friendly)) or {})
        tags.update({k: v for k, v in self._derived_counter_tags(is_friendly).items() if v})
        if not tags or not self.card_db:
            return None
        if is_friendly:
            ids = set((self.initial_deck or {}).keys()) | {c.get("card_id") for c in (self.player_other_cards or []) if c.get("card_id")}
        else:
            ids = set((self.opponent_played_cards or {}).keys())
        ids.discard("")
        ids.discard(None)
        cache_key = (bool(is_friendly), frozenset(ids))
        rel = self._counter_relevance_cache.get(cache_key)
        if rel is None:
            texts = []
            for cid in ids:
                info = self.card_db.get_by_id(cid)
                if info:
                    texts.append(re.sub(r"\s+", " ", re.sub(r"<[^>]+>|\[x\]|[$#]", "", str(info.get("text") or "")).replace("\xa0", " ")).strip().lower())
            blob = " | ".join(texts)
            rel = frozenset(k for k, (_tag, rx) in self.PLAYER_COUNTER_TAGS.items() if re.search(rx, blob))
            if len(self._counter_relevance_cache) > 64:
                self._counter_relevance_cache.clear()
            self._counter_relevance_cache[cache_key] = rel
        out = {}
        for key, (tag, _rx) in self.PLAYER_COUNTER_TAGS.items():
            val = int(tags.get(tag, 0) or 0)
            if key in rel and val > 0:
                out[key] = val
        return out or None

    def _companion_counter(self, is_friendly: bool) -> Optional[Dict[str, Any]]:
        st = self.friendly_companions if is_friendly else self.opponent_companions
        relevant = st.get("used")
        if is_friendly and not relevant:
            relevant = any(c in self.COMPANION_RELATED for c in (self.initial_deck or {}))
        if not relevant:
            return None
        if st["pool"]:
            pool, known = list(st["pool"]), True
        elif st["replaced"] == 0:
            pool, known = list(self.DEFAULT_COMPANIONS), True
        else:
            pool, known = [], False

        def _name(cid: str) -> str:
            info = self.card_db.get_by_id(cid) if self.card_db else None
            return (info.get("name") if info else "") or cid

        return {
            "pool": pool,
            "pool_names": [_name(c) for c in pool],
            "known": known,
            "cost_bonus": st["cost_bonus"],
            "replaced": st["replaced"],
            "summoned_names": [_name(c) for c in st["summoned"]],
        }

    def note_godfrey_return(self, is_friendly: bool):
        """Godfrey the Betrayer: an overdrawn card came back to hand (it was not burned)."""
        with self.lock:
            if is_friendly:
                self.friendly_godfrey_returned += 1
            else:
                self.opponent_godfrey_returned += 1

    def record_overdrawn_card(self, card_id: str, is_friendly: bool = False, name: str = "",
                              subtract_deck: bool = True, entity_id: int = 0):
        """El doluyken desteden çekilip yakılan veya desteden direkt mezara giden (Overdrawn/Milled) kartı kaydeder."""
        with self.lock:
            if is_friendly and entity_id:
                if entity_id in self._seen_overdrawn_eids:
                    return
                self._seen_overdrawn_eids.add(entity_id)
            cinfo = self.card_db.get_by_id(card_id) if self.card_db else None
            cname = name or (cinfo.get("name", card_id) if cinfo else card_id)
            cost = cinfo.get("cost", 0) if cinfo else 0
            if is_friendly:
                self.friendly_overdrawn_cards.append(card_id)
                if subtract_deck:
                    # Desteden düşür (yalnızca _mark_card_drawn daha önce düşürmediyse)
                    matched = self._find_matching_deck_cid(card_id)
                    if matched and self.remaining_deck.get(matched, 0) > 0:
                        self.remaining_deck[matched] -= 1
                    else:
                        matched_cr = self._find_matching_deck_cid(card_id, target_dict=self.deck_created_cards)
                        if matched_cr and self.deck_created_cards.get(matched_cr, 0) > 0:
                            self.deck_created_cards[matched_cr] -= 1
                            if self.deck_created_cards[matched_cr] <= 0:
                                del self.deck_created_cards[matched_cr]
            else:
                self.opponent_overdrawn_cards.append(card_id)
                self.opponent_overdrawn_queue.append(card_id)
                # Rakip OTHER listesine yakılan kart olarak ekle
                found = False
                for it in self.opponent_other_cards:
                    if it.get("card_id") == card_id and "Overdrawn" in it.get("source", ""):
                        it["count"] = it.get("count", 1) + 1
                        found = True
                        break
                if not found:
                    self.opponent_other_cards.append({
                        "card_id": card_id,
                        "name": cname,
                        "cost": cost,
                        "count": 1,
                        "source": t("opponent.overdrawn_burned")
                    })
        self.notify()

    def record_friendly_card_discarded(self, entity_id: int, card_id: str, turn: int = 0):
        """Friendly card discarded from hand (Cho'gall / Soulwarden / Cruel Dinomancer pools)."""
        with self.lock:
            if not card_id or any(d.get("entity_id") == entity_id for d in self.friendly_cards_discarded):
                return
            cinfo = self.card_db.get_by_id(card_id) if self.card_db else None
            if not cinfo:
                return
            self.friendly_cards_discarded.append({
                "entity_id": entity_id,
                "card_id": card_id,
                "name": cinfo.get("name", card_id),
                "cost": cinfo.get("cost", 0),
                "type": cinfo.get("type", ""),
                "turn": turn,
            })
        self.notify()

    def record_friendly_card_played(self, entity_id: int, card_id: str, turn: int = 0, created: Optional[bool] = None,
                                    played_cost: Optional[int] = None):
        """Every card the friendly player played this game (Shudderwock / Archimonde / Ra-den / Tess pools)."""
        with self.lock:
            if not card_id or any(p.get("entity_id") == entity_id for p in self.friendly_cards_played):
                return
            cinfo = self.card_db.get_by_id(card_id) if self.card_db else None
            if not cinfo or cinfo.get("type") not in ("MINION", "SPELL", "WEAPON", "LOCATION", "HERO"):
                return
            # A card "started in your deck" while its copies don't exceed the deck list
            same = sum(1 for p in self.friendly_cards_played if p.get("card_id") == card_id and p.get("started_in_deck"))
            started = same < int(self.initial_deck.get(card_id, 0) or 0)
            if created is True:
                started = False
            races = [r.upper() for r in (cinfo.get("races") or [])]
            if cinfo.get("race") and str(cinfo.get("race")).upper() not in races:
                races.append(str(cinfo.get("race")).upper())
            text = (cinfo.get("text") or "").lower()
            self._history_seq += 1
            self.friendly_cards_played.append({
                "seq": self._history_seq,
                "classes": [str(c).upper() for c in (cinfo.get("classes") or [])],
                "entity_id": entity_id,
                "card_id": card_id,
                "name": cinfo.get("name", card_id),
                "cost": cinfo.get("cost", 0),
                "played_cost": played_cost,
                "type": cinfo.get("type", ""),
                "card_class": str(cinfo.get("cardClass") or "").upper(),
                "races": races,
                "mechanics": [m.lower() for m in (cinfo.get("mechanics") or [])],
                "has_deathrattle": "deathrattle" in text,
                "attack": cinfo.get("attack", 0),
                "health": cinfo.get("health", 0),
                "started_in_deck": started,
                "turn": turn,
            })
            for sp in reversed(self.friendly_spells_cast):
                if sp.get("entity_id") == entity_id:
                    sp["started_in_deck"] = started
                    break

    def record_friendly_spell_cast(self, entity_id: int, card_id: str, turn: int = 0,
                                   target_friendly: Optional[bool] = None):
        """Dost oyuncu tarafından oynanan büyüleri kaydeder (Rommath/Yogg/Spell havuzu)."""
        with self.lock:
            if not card_id:
                return
            if entity_id and any(s.get("entity_id") == entity_id for s in self.friendly_spells_cast):
                return
            cinfo = self.card_db.get_by_id(card_id) if self.card_db else None
            if not cinfo or cinfo.get("type") != "SPELL":
                return
            name = cinfo.get("name", card_id)
            cost = cinfo.get("cost", 0)
            school = (cinfo.get("spellSchool") or "").upper()
            self._history_seq += 1
            self.friendly_spells_cast.append({
                "seq": self._history_seq,
                "target_friendly": bool(target_friendly),
                "entity_id": entity_id,
                "card_id": card_id,
                "name": name,
                "cost": cost,
                "school": school,
                "turn": turn
            })
        self.notify()

    def record_opponent_spell_cast(self, entity_id: int, card_id: str, turn: int = 0):
        """Rakip tarafından oynanan büyüleri kaydeder."""
        with self.lock:
            if not card_id:
                return
            cinfo = self.card_db.get_by_id(card_id) if self.card_db else None
            if not cinfo or cinfo.get("type") != "SPELL":
                return
            name = cinfo.get("name", card_id)
            cost = cinfo.get("cost", 0)
            school = (cinfo.get("spellSchool") or "").upper()
            self.opponent_spells_cast.append({
                "entity_id": entity_id,
                "card_id": card_id,
                "name": name,
                "cost": cost,
                "school": school,
                "turn": turn
            })
        self.notify()

    def friendly_card_added_to_hand(self, entity_id: int, card_id: str, is_created: bool = False):
        """Oyuncunun eline kart geldiğinde takip eder (Firestone In Hand)."""
        with self.lock:
            # Hero entity'leri, portreler ve Hero Power'lar ASLA el kartı sayılamaz
            if card_id and (card_id.startswith("HERO_") or "HERO_SKINS" in card_id):
                return
            if card_id:
                cinfo = self.card_db.get_by_id(card_id) if self.card_db else None
                if cinfo and (cinfo.get("type") in ("HERO_POWER", "ENCHANTMENT") or cinfo.get("set") == "HERO_SKINS"):
                    return
            for c in self.player_hand_cards:
                if c["entity_id"] == entity_id:
                    if card_id and not c.get("card_id"):
                        c["card_id"] = card_id
                    if is_created:
                        c["is_created"] = True
                    self._count_other_class_added(entity_id, card_id)
                    return
            self._count_other_class_added(entity_id, card_id)
            self.player_hand_cards.append({
                "entity_id": entity_id,
                "card_id": card_id or "",
                "is_created": is_created,
                "turn": self.turn
            })
            self.player_hand = list(self.player_hand_cards)
        self.notify()

    def sync_friendly_hand(self, valid_hand_eids: set, entities_dict: Optional[Dict[int, Any]] = None):
        """Oyuncunun elindeki kartları canlı olarak yalnız zone=HAND olan gerçek entity'lerle senkronize eder."""
        with self.lock:
            # 1. Artık el bölgesinde olmayan hayalet veya oynanmış entity'leri kesin olarak temizle
            surviving = [c for c in self.player_hand_cards if c.get("entity_id") in valid_hand_eids]
            
            # 2. Var olan entity'lerin eksik card_id / name bilgilerini entities_dict'ten tamamla
            existing_eids = set()
            for c in surviving:
                eid = c.get("entity_id")
                existing_eids.add(eid)
                if entities_dict and eid in entities_dict:
                    ent_data = entities_dict[eid]
                    if not c.get("card_id") and ent_data.get("card_id"):
                        c["card_id"] = ent_data.get("card_id")
                        self._count_other_class_added(eid, c["card_id"])
                    if not c.get("name") and ent_data.get("name"):
                        c["name"] = ent_data.get("name")
                    
                    cid_curr = c.get("card_id", "")
                    c["pos"] = int(ent_data.get("zone_position", 0) or 0)
                    is_in_deck = bool(cid_curr and self.initial_deck and (
                        cid_curr in self.initial_deck or 
                        ("CORE_" + cid_curr) in self.initial_deck or 
                        cid_curr.replace("CORE_", "") in self.initial_deck
                    ))
                    if "COIN" in (cid_curr or "").upper() or ent_data.get("name") == "The Coin":
                        c["name"] = "The Coin"
                        c["is_created"] = True
                    elif ent_data.get("was_discover") or ent_data.get("is_created"):
                        c["is_created"] = True
                    elif is_in_deck:
                        c["is_created"] = False
            
            # 3. El bölgesinde olup listede henüz yer almayan varlıkları ekle
            if entities_dict:
                for eid in valid_hand_eids:
                    if eid not in existing_eids:
                        ent_data = entities_dict.get(eid, {})
                        cid = ent_data.get("card_id", "")
                        # Kahraman portreleri, skin'leri ve Hero Power'lar ASLA el listesine giremez
                        if cid and (cid.startswith("HERO_") or "HERO_SKINS" in cid):
                            continue
                        cinfo = self.card_db.get_by_id(cid) if (cid and self.card_db) else None
                        if cinfo and (cinfo.get("type") in ("HERO_POWER", "ENCHANTMENT") or cinfo.get("set") == "HERO_SKINS"):
                            continue
                        name = ent_data.get("name", "")
                        if not name and cid:
                            cinfo = self.card_db.get_by_id(cid)
                            if cinfo:
                                name = cinfo.get("name", "")
                        is_coin = "COIN" in (cid or "").upper() or name == "The Coin"
                        is_in_deck = bool(cid and self.initial_deck and (
                            cid in self.initial_deck or 
                            ("CORE_" + cid) in self.initial_deck or 
                            cid.replace("CORE_", "") in self.initial_deck
                        ))
                        if is_coin:
                            name = "The Coin"
                            cid = cid or "GAME_005"
                            is_cr = True
                        elif ent_data.get("was_discover") or ent_data.get("is_created"):
                            is_cr = True
                        elif is_in_deck:
                            is_cr = False
                        else:
                            is_cr = False
                        surviving.append({
                            "entity_id": eid,
                            "card_id": cid,
                            "name": name,
                            "is_created": is_cr,
                            "turn": self.turn,
                            "pos": int(ent_data.get("zone_position", 0) or 0)
                        })
            
            surviving.sort(key=lambda x: (x.get("pos", 999), x.get("entity_id", 0)))
            self.player_hand_cards = surviving
            self.player_hand = list(self.player_hand_cards)
            self.friendly_hand_count = len(self.player_hand_cards)
        self.notify()

    def set_screen_mode(self, mode: str, prev_mode: Optional[str] = None):
        """Hearthstone'un güncel ekran modunu günceller (HUB, TOURNAMENT, GAMEPLAY vb.)."""
        with self.lock:
            old_mode = self.screen_mode
            self.screen_mode = mode
            if prev_mode:
                self.prev_screen_mode = prev_mode
            # Just visiting the Tavern Brawl / Battlegrounds screen must not wipe the selected deck.
            # The real mode is set when a game starts: Power.log GameType -> set_game_type(), and
            # CREATE_GAME / "Finding Game With Hero" still look at screen_mode for early detection.

            if mode in ("TOURNAMENT", "HUB", "COLLECTIONMANAGER", "DRAFT", "TAVERN_BRAWL", "BACON") and self.game_status in ("IN_GAME", "MATCH_OVER"):
                self.game_status = "WAITING"
                self.friendly_deck_count = None
                self.friendly_hand_count = None
                if mode == "TOURNAMENT" and not self._in_special_mode():
                    self.game_mode = "TOURNAMENT"
                    self.is_dynamic_deck = False
                self.remaining_deck = dict(self.initial_deck)
                self.player_hand.clear()
                self.player_hand_cards.clear()
                self.player_other_cards.clear()
                self.deck_created_cards.clear()
                self.player_graveyard.clear()
                self.mulligan_active = False
                self.mulligan_cards.clear()
                self.has_coin = False
                self.discover_active = False
                self.discover_cards.clear()
                self.discover_advice.clear()
                self.opponent_played_cards.clear()
                self.player_tags = {True: {}, False: {}}
                self._clear_history_extras()
                self.deck_bottom = {}
                self.opponent_played_ids.clear()
                self.opponent_hand_cards.clear()
                self.opponent_hand_count = 0

            # Leaving Tavern Brawl / Battlegrounds for a normal screen (menu, collection, play):
            # drop the special mode and bring back the constructed deck that was active before.
            if mode in self.SPECIAL_MODE_EXIT_SCREENS and self.game_status != "IN_GAME":
                self._exit_special_mode()
        self.notify()

    SPECIAL_MODE_EXIT_SCREENS = ("HUB", "TOURNAMENT", "COLLECTIONMANAGER", "DRAFT", "ADVENTURE", "FRIENDLY")
    _STASH_FIELDS = ("deck_name", "deck_id", "deck_signature", "deckstring", "deck_cards_dict",
                     "initial_deck", "is_dynamic_deck", "game_format", "game_mode")

    def _in_special_mode(self) -> bool:
        return bool(getattr(self, "is_brawl", False)) or getattr(self, "game_mode", "") in ("TAVERN_BRAWL", "BATTLEGROUNDS")

    def _stash_constructed_deck(self):
        """Tavern Brawl / BG moduna ilk girişte normal desteyi saklar (çıkışta geri yüklemek için)."""
        if self._in_special_mode():
            return
        import copy
        self._constructed_stash = {f: copy.deepcopy(getattr(self, f, None)) for f in self._STASH_FIELDS}

    def _exit_special_mode(self):
        if not self._in_special_mode():
            return
        stash = getattr(self, "_constructed_stash", None) or {}
        self.is_brawl = False
        self.is_duos = False
        self.brawl_scenario_id = 0
        self.brawl_extra_players = False
        self.brawl_desync_strikes = 0
        self.brawl_downgraded = False
        self.deck_created_cards.clear()
        self.dynamic_drawn_cards.clear()
        if stash:
            for f, v in stash.items():
                setattr(self, f, v)
            if self.game_mode in ("TAVERN_BRAWL", "BATTLEGROUNDS"):
                self.game_mode = "TOURNAMENT"
        else:
            self.deck_name = ""
            self.deck_id = ""
            self.deck_signature = ""
            self.deckstring = ""
            self.deck_cards_dict = {}
            self.initial_deck = {}
            self.is_dynamic_deck = False
            self.game_mode = "TOURNAMENT"
            self.game_format = "STANDARD"
        self.initial_deck = dict(self.initial_deck or {})
        self.remaining_deck = dict(self.initial_deck)
        self._constructed_stash = None

    def set_brawl_mode(self, brawl_deck_name: Optional[str] = None):
        """Tavern Brawl moduna geçildiğinde desteyi Tavern Brawl olarak ayarlar."""
        with self.lock:
            self._stash_constructed_deck()
            self.game_mode = "TAVERN_BRAWL"
            self.game_format = "BRAWL"
            self.is_brawl = True
            self.friendly_excavate_tier = 0
            self.opponent_excavate_tier = 0
            b_name = brawl_deck_name or "Tavern Brawl"
            self.deck_name = b_name
            self.deck_id = "TAVERN_BRAWL"
            self.deck_signature = "TAVERN_BRAWL"
            if not brawl_deck_name:
                self.is_dynamic_deck = True
                self.initial_deck.clear()
                self.remaining_deck.clear()
                self.deck_created_cards.clear()
                self.dynamic_drawn_cards.clear()
        self.notify()

    def set_battlegrounds_mode(self):
        """Battlegrounds moduna geçildiğinde durumu ayarlar."""
        with self.lock:
            self._stash_constructed_deck()
            self.game_mode = "BATTLEGROUNDS"
            self.game_format = "BATTLEGROUNDS"
            self.deck_name = "Battlegrounds"
            self.deck_id = "BATTLEGROUNDS"
            self.is_brawl = False
            self.is_dynamic_deck = False
            self.friendly_excavate_tier = 0
            self.opponent_excavate_tier = 0
            self.initial_deck.clear()
            self.remaining_deck.clear()
            self.deck_created_cards.clear()
            self.dynamic_drawn_cards.clear()
        self.notify()

    def set_hero_queued_mode(self):
        """Decks.log'da 'Finding Game With Hero:' görüldüğünde çağrılır."""
        with self.lock:
            if self.screen_mode in ("TAVERN_BRAWL", "GAMEPLAY") or getattr(self, "prev_screen_mode", "") == "TAVERN_BRAWL":
                self.set_brawl_mode()
            elif self.screen_mode in ("BACON", "BATTLEGROUNDS") or getattr(self, "prev_screen_mode", "") == "BACON":
                self.set_battlegrounds_mode()
            else:
                self.is_dynamic_deck = True
                self.deck_name = t("app.custom_mode")
                self.deck_id = "HERO_MODE"
                self.initial_deck.clear()
                self.remaining_deck.clear()
        self.notify()

    def set_game_type(self, gt: str):
        """Power.log'dan GameType tespit edildiğinde çağrılır."""
        with self.lock:
            self.game_type = gt
            self.is_duos = "DUOS" in gt and "BATTLEGROUNDS" not in gt
            if gt in ("GT_TAVERNBRAWL", "GT_TB_1P_VS_AI", "GT_TB_2P_CO_OP", "GT_FSG_BRAWL_VS_FRIEND", "GT_FSG_BRAWL", "GT_FSG_BRAWL_1P_VS_AI", "GT_FSG_BRAWL_2P_CO_OP"):
                self.set_brawl_mode()
            elif gt in ("GT_BATTLEGROUNDS", "GT_BATTLEGROUNDS_FRIENDLY", "GT_BATTLEGROUNDS_DUO"):
                self.set_battlegrounds_mode()
            elif "BATTLEGROUNDS" not in gt and ("DUOS" in gt or "BRAWL" in gt or gt.startswith("GT_TB_")):
                # Hearthstone Duos (2v2) ve diğer Brawl varyantları: meta/ranked istatistiğine girmesin
                self.set_brawl_mode()
            elif gt == "GT_ARENA":
                self.game_mode = "ARENA"
                self.game_format = "ARENA"
                self.is_brawl = False
            elif gt == "GT_RANKED":
                self.game_mode = "RANKED"
                self.is_brawl = False
            elif gt == "GT_CASUAL":
                self.game_mode = "CASUAL"
                self.is_brawl = False
        self.notify()

    # --- Tavern Brawl support levels ---
    BRAWL_VS_AI_TYPES = {"GT_TB_1P_VS_AI", "GT_FSG_BRAWL_1P_VS_AI", "GT_VS_AI"}
    BRAWL_COOP_TYPES = {"GT_TB_2P_CO_OP", "GT_FSG_BRAWL_2P_CO_OP"}

    def get_brawl_support(self, mode: str = "auto") -> Optional[Dict[str, Any]]:
        """FULL / PARTIAL / OFF for the current Tavern Brawl, None outside Brawl.
        mode: user setting 'auto' | 'always' | 'off'."""
        if not getattr(self, "is_brawl", False):
            return None
        gt = getattr(self, "game_type", "") or ""
        level, reason = "FULL", "ok"
        if mode == "off":
            level, reason = "OFF", "user_off"
        elif mode == "always":
            level, reason = "FULL", "user_always"
        elif gt in self.BRAWL_VS_AI_TYPES:
            level, reason = "OFF", "vs_ai"
        elif gt in self.BRAWL_COOP_TYPES:
            level, reason = "OFF", "coop"
        elif self.brawl_extra_players and not getattr(self, "is_duos", False):
            level, reason = "OFF", "multi"
        elif getattr(self, "is_duos", False):
            level, reason = "PARTIAL", "duos"
        elif self.is_dynamic_deck or sum((self.initial_deck or {}).values()) < 10:
            level, reason = "PARTIAL", "unknown_deck"
        if level == "FULL" and self.brawl_downgraded and mode != "always":
            level, reason = "PARTIAL", "desync"
        return {"level": level, "reason": reason, "scenario_id": int(self.brawl_scenario_id or 0), "game_type": gt}

    def note_brawl_deck_sync(self, in_sync: bool) -> None:
        """Called by the inspector: repeated deck desync in a Brawl drops it to PARTIAL for this game."""
        if not getattr(self, "is_brawl", False):
            return
        with self.lock:
            self.brawl_desync_strikes = 0 if in_sync else self.brawl_desync_strikes + 1
            if self.brawl_desync_strikes >= 3 and not self.brawl_downgraded:
                self.brawl_downgraded = True
        self.notify()

    def _is_trackable_other_card(self, card_id: str) -> bool:
        """Filters out non-card entities (Enchantments, Hero Powers, UI buttons) from OTHER lists."""
        if not card_id or not self.card_db:
            return bool(card_id)
        cinfo = self.card_db.get_by_id(card_id)
        if not cinfo:
            return True
        ctype = (cinfo.get("type") or "").upper()
        return ctype not in ("ENCHANTMENT", "HERO_POWER", "GAME_MODE_BUTTON", "MOVE_MINION_HOVER_TARGET", "INVALID")

    def friendly_card_removed_from_hand(self, entity_id: int, new_zone: str, card_id: str = ""):
        """Oyuncu elindeki kartı oynadığında/attığında elden çıkarıp Other/Graveyard'a aktarır."""
        with self.lock:
            removed = None
            remaining = []
            for c in self.player_hand_cards:
                if c["entity_id"] == entity_id:
                    removed = c
                else:
                    remaining.append(c)
            self.player_hand_cards = remaining
            self.player_hand = list(self.player_hand_cards)
            # A card that leaves the hand may be added again later (bounce): allow it to be recounted.
            try:
                self._counted_non_rogue_eids.discard(int(entity_id))
            except (TypeError, ValueError):
                pass

            cid = card_id or (removed.get("card_id", "") if removed else "")
            if cid and new_zone in ("PLAY", "GRAVEYARD", "SECRET") and self._is_trackable_other_card(cid):
                if not any(oc["entity_id"] == entity_id for oc in self.player_other_cards):
                    self.player_other_cards.append({
                        "entity_id": entity_id,
                        "card_id": cid,
                        "is_created": removed.get("is_created", False) if removed else False,
                        "zone": new_zone
                    })
        self.notify()

    def friendly_card_played_directly(self, entity_id: int, card_id: str, new_zone: str):
        """Desteden veya doğrudan sahaya oynanan/çağrılan kartları Other listesine ekler."""
        with self.lock:
            if card_id and new_zone in ("PLAY", "GRAVEYARD", "SECRET") and self._is_trackable_other_card(card_id):
                if not any(oc["entity_id"] == entity_id for oc in self.player_other_cards):
                    self.player_other_cards.append({
                        "entity_id": entity_id,
                        "card_id": card_id,
                        "is_created": False,
                        "zone": new_zone
                    })
        self.notify()

    def friendly_card_shuffled_to_deck(self, entity_id: int, card_id: str, is_created: bool = True,
                                       to_bottom: bool = False):
        """Dışarıdan veya efektlerle desteye kart eklendiğinde (Azalina, Bombs vb.) takip eder.
        to_bottom: the source put it on the bottom (Imp Gang Stooge, Meadowstrider) instead of shuffling."""
        with self.lock:
            if to_bottom and entity_id and card_id:
                self.deck_bottom[int(entity_id)] = card_id
            else:
                # A card shuffled in can land below the known bottom cards: they are no longer surely last
                self.deck_bottom = {}
            if card_id:
                self.deck_created_cards[card_id] = self.deck_created_cards.get(card_id, 0) + 1
        self.notify()

    def add_mulligan_card(self, card_id: str):
        """Mulligan aşamasında oyuncuya sunulan başlangıç kartlarını ekler (Kopyalar dahil)."""
        max_allowed = 4 if self.has_coin else 3
        with self.lock:
            if card_id and len(self.mulligan_cards) < max_allowed:
                self.mulligan_cards.append(card_id)
        self.notify()

    def set_mulligan_card_at(self, idx: int, card_id: str):
        """Mulligan kartını ekrandaki tam slot sırasına (0..3) göre yerleştirir veya günceller."""
        max_allowed = 4 if self.has_coin else 3
        with self.lock:
            if 0 <= idx < max_allowed:
                while len(self.mulligan_cards) <= idx:
                    self.mulligan_cards.append("")
                self.mulligan_cards[idx] = card_id
        self.notify()

    def add_listener(self, callback):
        self._listeners.append(callback)

    def notify(self):
        if getattr(self, "bulk_syncing", False):
            return
        for cb in list(self._listeners):
            try:
                cb()
            except Exception as e:
                from src.utils.errlog import log_exception
                log_exception("GameState listener", e)

    def set_deck(self, deck_name: str, cards_dict: Dict[int, int], deckstring: str = "", deck_id: str = ""):
        """Deste seçildiğinde veya tespit edildiğinde desteyi ayarlar."""
        with self.lock:
            self.deck_name = deck_name
            self.deckstring = deckstring
            if deck_id:
                self.deck_id = str(deck_id)
            self.deck_cards_dict = dict(cards_dict) if cards_dict else {}
            try:
                from src.engine.stats_manager import compute_deck_signature
                self.deck_signature = compute_deck_signature(self.deck_cards_dict, self.card_db)
            except Exception:
                self.deck_signature = ""
                
            if hasattr(self, "stats_mgr") and self.stats_mgr and self.deck_signature:
                self.stats_mgr.register_deck_alias(self.deck_signature, deck_name, self.deck_id)

            self.initial_deck.clear()
            self.remaining_deck.clear()
            
            for dbf_id, count in cards_dict.items():
                card = self.card_db.get_by_dbfid(dbf_id)
                cid = card.get("id") if card else str(dbf_id)
                self.initial_deck[cid] = count
                self.remaining_deck[cid] = count

            if self.initial_deck and hasattr(self, "collection_mgr") and self.collection_mgr:
                try:
                    self.collection_mgr.mark_cards_owned(dict(self.initial_deck))
                except Exception as _e:
                    log_exception("game_state.set_deck", _e)

            if self.game_status != "IN_GAME":
                self.friendly_deck_count = None
                self.friendly_hand_count = None
                self.player_other_cards.clear()
                self.player_graveyard.clear()
                self.friendly_dead_minions.clear()
                self.friendly_spells_cast.clear()
                self._clear_history_extras()
                self.friendly_cards_played.clear()
                self.friendly_cards_discarded.clear()
                self.opponent_dead_minions.clear()
                self.opponent_spells_cast.clear()

            if self.initial_deck and hasattr(self, "mulligan_advisor") and self.mulligan_advisor:
                if hasattr(self.mulligan_advisor, "set_active_deck"):
                    self.mulligan_advisor.set_active_deck(self.deck_signature or self.deck_name)
                if hasattr(self.mulligan_advisor, "sync_live_mulligan_async"):
                    self.mulligan_advisor.sync_live_mulligan_async(
                    dict(self.initial_deck),
                    game_format=self.game_format,
                    deckstring=self.deckstring,
                    on_ready=self.notify,
                )
                self.deck_created_cards.clear()
                self.player_hand.clear()
                self.player_hand_cards.clear()
                self.opponent_played_cards.clear()
                self.player_tags = {True: {}, False: {}}
                self._clear_history_extras()
                self.deck_bottom = {}
                self.opponent_played_ids.clear()
                self.opponent_hand_cards.clear()
                self.opponent_hand_count = 0
                if not getattr(self, "discover_active", False):
                    self.discover_active = False
                    self.discover_advice.clear()

        try:
            from src.cards.image_cache import CardImageManager
            CardImageManager.get_instance().preload_cards(list(self.initial_deck.keys()))
        except Exception:
            pass

        self.notify()

    def record_match_result(self, result: str, replay_board: Optional[Dict[str, Any]] = None):
        """Maç bittiğinde sonucu istatistiklere işler, replay kaydeder ve görevleri günceller."""
        with self.lock:
            f_cls = self.friendly_hero.get("class", "PRIEST")
            o_cls = self.opponent_hero.get("class", "WARRIOR")
            opp_arch = (self.prediction or {}).get("archetype", "") if isinstance(self.prediction, dict) else ""
            opp_key_cards: List[str] = []
            for cid in list(self.opponent_played_cards.keys()):
                if not cid or cid == "GAME_005" or "COIN" in cid.upper():
                    continue
                ci = self.card_db.get_by_id(cid) if self.card_db else None
                cname = ci.get("name", "") if ci else ""
                if cname and cname not in opp_key_cards:
                    opp_key_cards.append(cname)
                if len(opp_key_cards) >= 4:
                    break
            _bf_ts = getattr(self, "_backfill_timestamp", None)
            _bf_dur = getattr(self, "_backfill_duration_sec", None)
            _is_bf = bool(getattr(self, "_is_backfill", False))
            self.stats_mgr.record_match(
                self.deck_name, 
                f_cls, 
                o_cls, 
                result,
                deck_signature=getattr(self, "deck_signature", ""),
                deck_id=getattr(self, "deck_id", ""),
                cards=getattr(self, "deck_cards_dict", {}),
                game_mode=getattr(self, "game_mode", "TOURNAMENT"),
                opponent_name=self.opponent_name,
                opponent_archetype=opp_arch,
                opponent_key_cards=opp_key_cards,
                game_seed=getattr(self, "current_game_seed", ""),
                play_order="COIN" if getattr(self, "has_coin", False) else "FIRST",
                brawl_scenario=int(getattr(self, "brawl_scenario_id", 0) or 0) if getattr(self, "is_brawl", False) else 0,
                timestamp=_bf_ts,
            )
            try:
                if hasattr(self, "mulligan_advisor") and self.mulligan_advisor and self.mulligan_offered_cards:
                    self.mulligan_advisor.record_match_mulligan(
                        self.deck_signature or self.deck_name,
                        self.mulligan_offered_cards,
                        self.mulligan_kept_cards,
                        is_win=(result.upper() in ("WON", "WIN")),
                        opp_class=o_cls,
                    )
            except Exception as _e:
                log_exception("game_state.record_match_result", _e)
            try:
                if hasattr(self, "secret_tracker") and self.secret_tracker:
                    self.secret_tracker.reset()
                if hasattr(self, "replay_recorder") and self.replay_recorder:
                    self.last_replay_id = self.replay_recorder.finalize_match(
                        result,
                        state=self,
                        board_snapshot=replay_board,
                        created_at_ts=_bf_ts,
                        duration_sec_override=_bf_dur,
                    )
            except Exception as _e:
                log_exception("game_state.record_match_result", _e)
            if not _is_bf:
                try:
                    if hasattr(self, "telemetry_mgr") and self.telemetry_mgr:
                        self.telemetry_mgr.enqueue_match(self, result)
                except Exception as _e:
                    log_exception("game_state.record_match_result", _e)
                is_win = (result.upper() in ("WON", "WIN"))
                is_ranked = (getattr(self, "game_mode", "") == "RANKED" or self.game_format != "CASUAL")
                if hasattr(self, "quests_mgr") and self.quests_mgr:
                    self.quests_mgr.on_game_completed(f_cls, is_win, is_ranked)
        self.notify()

    def card_drawn_by_friendly(self, card_id: str):
        """Oyuncu kendi destesinden kart çektiğinde destedeki sayıyı azaltır veya dinamik desteye ekler."""
        with self.lock:
            if getattr(self, "is_dynamic_deck", False) and not self.initial_deck:
                if card_id and not card_id.startswith("HERO_") and "COIN" not in card_id.upper():
                    self.dynamic_drawn_cards[card_id] = self.dynamic_drawn_cards.get(card_id, 0) + 1
            else:
                matched = self._find_matching_deck_cid(card_id)
                if matched and self.remaining_deck.get(matched, 0) > 0:
                    self.remaining_deck[matched] -= 1
                else:
                    matched_cr = self._find_matching_deck_cid(card_id, target_dict=self.deck_created_cards)
                    if matched_cr and self.deck_created_cards.get(matched_cr, 0) > 0:
                        self.deck_created_cards[matched_cr] -= 1
                        if self.deck_created_cards[matched_cr] <= 0:
                            del self.deck_created_cards[matched_cr]
        self.notify()

    def card_played_by_opponent(self, card_id: str):
        """Rakip kart oynadığında oynananlar listesine ekler ve Arketip tahminini yeniler."""
        with self.lock:
            if card_id:
                self.opponent_played_cards[card_id] = self.opponent_played_cards.get(card_id, 0) + 1
                self.opponent_played_ids.append(card_id)
                
                opp_class = self.opponent_hero.get("class", "UNKNOWN")
                if self.enable_archetype_prediction and opp_class != "UNKNOWN":
                    self.prediction = self.archetype_predictor.predict(opp_class, self.opponent_played_ids, game_format=self.game_format)

        if not getattr(self, "bulk_syncing", False):
            try:
                from src.cards.image_cache import CardImageManager
                CardImageManager.get_instance().preload_cards([card_id])
            except Exception:
                pass

        self.notify()

    def update_opponent_hero(self, hero_data: Dict[str, Any]):
        with self.lock:
            self.opponent_hero = hero_data
            opp_class = hero_data.get("class", "UNKNOWN")
            if self.enable_archetype_prediction and opp_class != "UNKNOWN" and self.opponent_played_ids:
                self.prediction = self.archetype_predictor.predict(opp_class, self.opponent_played_ids, game_format=self.game_format)
        self.notify()

    def to_dict(self) -> Dict[str, Any]:
        with self.lock:
            physical_deck = self.friendly_deck_count if (self.friendly_deck_count is not None and self.game_status == "IN_GAME") else None
            total_remaining = sum(self.remaining_deck.values()) + sum(self.deck_created_cards.values())
            effective_deck_size = physical_deck if physical_deck is not None else max(0, total_remaining)
            
            # Eğer fiziksel deste 0 ise veya oyun içinde deste bittiyse (Fatigue)
            if (physical_deck is not None and physical_deck <= 0) or effective_deck_size <= 0:
                effective_deck_size = 0
                total_remaining = 0
            
            # Known bottom-of-deck cards are drawn last: odds come from the cards above them
            bottom_by_cid: Dict[str, int] = {}
            for _bcid in self.deck_bottom.values():
                bottom_by_cid[_bcid] = bottom_by_cid.get(_bcid, 0) + 1
            bottom_total = sum(bottom_by_cid.values())
            top_pool = effective_deck_size - bottom_total if 0 < bottom_total < effective_deck_size else 0

            def _draw_prob(cid: str, eff_cnt: int) -> float:
                if eff_cnt <= 0:
                    return 0.0
                if top_pool > 0:
                    above = max(0, eff_cnt - bottom_by_cid.get(cid, 0))
                    return min(100.0, round(above / top_pool * 100, 1))
                return min(100.0, max(0.0, round((eff_cnt / effective_deck_size * 100), 1)))

            # 1. In Deck: Destede kalan kartlar
            cards_view = []
            if getattr(self, "is_dynamic_deck", False) and not self.initial_deck:
                for cid, cnt in self.dynamic_drawn_cards.items():
                    cinfo = self.card_db.get_by_id(cid) if self.card_db else None
                    name = cinfo.get("name", cid) if cinfo else cid
                    cost = cinfo.get("cost", 0) if cinfo else 0
                    rarity = cinfo.get("rarity", "COMMON") if cinfo else "COMMON"
                    cset = cinfo.get("set", "") if cinfo else ""
                    cards_view.append({
                        "card_id": cid,
                        "name": name,
                        "cost": cost,
                        "count": cnt,
                        "initial_count": cnt,
                        "drawn_count": cnt,
                        "is_drawn": False,
                        "is_created": False,
                        "rarity": rarity,
                        "set": cset,
                        "probability": 0.0
                    })
            else:
                all_cids = list(self.initial_deck.keys()) if self.initial_deck else list(self.remaining_deck.keys())
                for cid in all_cids:
                    init_cnt = self.initial_deck.get(cid, 0)
                    rem_cnt = self.remaining_deck.get(cid, 0)
                    
                    if effective_deck_size <= 0:
                        eff_rem = 0
                        drawn_cnt = init_cnt
                        prob = 0.0
                    else:
                        eff_rem = min(rem_cnt, effective_deck_size)
                        drawn_cnt = max(0, init_cnt - eff_rem)
                        prob = _draw_prob(cid, eff_rem)
                    
                    cinfo = self.card_db.get_by_id(cid)
                    name = cinfo.get("name", cid) if cinfo else cid
                    cost = cinfo.get("cost", 0) if cinfo else 0
                    rarity = cinfo.get("rarity", "COMMON") if cinfo else "COMMON"
                    cset = cinfo.get("set", "") if cinfo else ""
                    
                    cards_view.append({
                        "card_id": cid,
                        "name": name,
                        "cost": cost,
                        "count": eff_rem,
                        "initial_count": init_cnt,
                        "drawn_count": drawn_cnt,
                        "is_drawn": eff_rem == 0,
                        "is_created": False,
                        "rarity": rarity,
                        "set": cset,
                        "probability": prob,
                        "bottom": min(bottom_by_cid.get(cid, 0), eff_rem) if effective_deck_size > 0 else 0,
                    })

            # Desteye sonradan eklenen kartlar (Created by Azalina Soulsever, Bombs vb.)
            if effective_deck_size > 0:
                for cid, cnt in self.deck_created_cards.items():
                    cinfo = self.card_db.get_by_id(cid)
                    name = cinfo.get("name", cid) if cinfo else cid
                    cost = cinfo.get("cost", 0) if cinfo else 0
                    rarity = cinfo.get("rarity", "COMMON") if cinfo else "COMMON"
                    eff_cnt = min(cnt, effective_deck_size)
                    cr_prob = _draw_prob(cid, eff_cnt)
                    cards_view.append({
                        "card_id": cid,
                        "name": name,
                        "cost": cost,
                        "count": eff_cnt,
                        "initial_count": cnt,
                        "drawn_count": 0,
                        "is_drawn": eff_cnt == 0,
                        "is_created": True,
                        "rarity": rarity,
                        "set": "",
                        "probability": cr_prob,
                        "bottom": min(bottom_by_cid.get(cid, 0), eff_cnt),
                    })
            cards_view.sort(key=lambda c: (c["cost"], c["name"]))

            # 2. In Hand: Oyuncunun elindeki kartlar (Firestone In Hand - Temiz ve Gruplu)
            hand_counts = {}
            for hc in self.player_hand_cards:
                cid = hc.get("card_id", "")
                cinfo = self.card_db.get_by_id(cid) if cid else {}
                name = cinfo.get("name") if cinfo else hc.get("name")
                
                # The Coin kontrolü
                if "COIN" in (cid or "").upper() or name == "The Coin":
                    name = "The Coin"
                    cid = cid or "GAME_005"
                    cost = 0
                    rarity = "COMMON"
                    is_created = True
                    key = (cid, name, cost, rarity, is_created)
                    hand_counts[key] = hand_counts.get(key, 0) + 1
                    continue

                # Henüz açığa çıkmamış geçici entity'ler (card_id ve name boş) el listesini kirletmesin
                if not cid and not name:
                    continue
                if not name:
                    name = cid if cid else "Created Card"
                cost = cinfo.get("cost", 0) if cinfo else 0
                rarity = cinfo.get("rarity", "COMMON") if cinfo else "COMMON"
                is_created = hc.get("is_created", False)
                key = (cid, name, cost, rarity, is_created)
                hand_counts[key] = hand_counts.get(key, 0) + 1

            hand_cards_view = []
            for (cid, name, cost, rarity, is_created), count in hand_counts.items():
                hand_cards_view.append({
                    "card_id": cid,
                    "name": name,
                    "cost": cost,
                    "count": count,
                    "rarity": rarity,
                    "is_created": is_created,
                })
            hand_cards_view.sort(key=lambda c: (c["cost"], c["name"]))

            # 3. Other / Graveyard: Oynanan veya mezarlıktaki kartlar (Firestone stili gruplu)
            other_counts = {}
            for oc in self.player_other_cards:
                cid = oc.get("card_id", "")
                if cid and not self._is_trackable_other_card(cid):
                    continue
                created = oc.get("is_created", False)
                name_hint = oc.get("name", "")
                key = (cid, created, name_hint)
                other_counts[key] = other_counts.get(key, 0) + 1

            other_cards_view = []
            for (cid, created, name_hint), count in other_counts.items():
                cinfo = self.card_db.get_by_id(cid) if cid else {}
                name = cinfo.get("name") if cinfo else name_hint
                if not name:
                    name = cid if cid else "Other Card"
                cost = cinfo.get("cost", 0) if cinfo else 0
                rarity = cinfo.get("rarity", "COMMON") if cinfo else "COMMON"
                other_cards_view.append({
                    "card_id": cid,
                    "name": name,
                    "cost": cost,
                    "count": count,
                    "rarity": rarity,
                    "is_created": created,
                })
            other_cards_view.sort(key=lambda c: (c["cost"], c["name"]))
            
            # Rakibin oynadığı kartlar
            opp_played = []
            for cid, count in self.opponent_played_cards.items():
                cinfo = self.card_db.get_by_id(cid) if self.card_db else None
                name = cinfo.get("name", cid) if cinfo else cid
                cost = cinfo.get("cost", 0) if cinfo else 0
                rarity = cinfo.get("rarity", "COMMON") if cinfo else "COMMON"
                opp_played.append({
                    "card_id": cid,
                    "name": name,
                    "cost": cost,
                    "count": count,
                    "rarity": rarity
                })
            opp_played.sort(key=lambda c: (c["cost"], c["name"]))

            # Rakibin Diğer / Start of Game / Eldeki Bilinen & Value Kartları (OTHER)
            opp_other = []
            sog_cids = {sc.get("card_id") for sc in self.opponent_start_of_game_cards if sc.get("card_id")}
            revealed_hand_cids = {
                hc.get("card_id")
                for hc in self.opponent_hand_cards
                if hc.get("card_id") and not hc.get("is_coin")
            }
            
            # 1. Start of Game Kartları (Prince Renathal, Genn, Baku, Malchezaar vb.)
            # Elde zaten açığa çıkmış bir Start of Game kartı varsa çift satır oluşturma (Loop #2 gösterecek).
            for sc in self.opponent_start_of_game_cards:
                sc_cid = sc.get("card_id")
                if sc_cid and sc_cid in revealed_hand_cids:
                    continue
                opp_other.append({
                    "card_id": sc_cid,
                    "name": sc.get("name"),
                    "cost": sc.get("cost", 0),
                    "count": 1,
                    "rarity": sc.get("rarity", "LEGENDARY"),
                    "is_created": False,
                    "is_start_of_game": True,
                    "is_hint": True,
                    "tag": "Start of Game"
                })
                
            # 2. Rakibin Elinde Açığa Çıkan / Bilinen / Value Kartları
            for hc in self.opponent_hand_cards:
                cid = hc.get("card_id", "")
                is_c = hc.get("is_coin", False)
                is_cr = hc.get("is_created", False)
                c_name = hc.get("name", "")
                c_cost = hc.get("cost", 0)
                cr_name = hc.get("creator_name", "")
                cr_cid = hc.get("creator_cid", "")
                is_sog_card = bool(cid and cid in sog_cids) and not cr_name and not cr_cid
                if is_sog_card:
                    is_cr = False
                gift_name = hc.get("dark_gift_name", "")
                turn_num = hc.get("turn", 0)
                
                if is_c:
                    opp_other.append({
                        "card_id": cid or "GAME_005",
                        "name": "The Coin",
                        "cost": 0,
                        "count": 1,
                        "rarity": "FREE",
                        "is_created": False,
                        "in_hand": True,
                        "tag": "Elde (The Coin)"
                    })
                elif cid:
                    cinfo = self.card_db.get_by_id(cid) if (cid and self.card_db) else None
                    name = cinfo.get("name", c_name) if cinfo else (c_name or cid)
                    cost = c_cost if hc.get("is_overdrawn") else (cinfo.get("cost", c_cost) if cinfo else c_cost)
                    rarity = cinfo.get("rarity", "COMMON") if cinfo else "COMMON"
                    disp_name = f"{name} [{gift_name}]" if gift_name else name
                    if cid.startswith("DMF_254t"):
                        tag_str = t("opponent.shattered_fragment")
                        disp_name = f"{name} (⚡ Shattered)"
                    elif cid == "BE_153t":
                        tag_str = "Sun's Reckoning (Final Reckoning)"
                    elif is_sog_card:
                        tag_str = f"{t('opponent.revealed_in_hand')} (Start of Game)"
                    else:
                        if gift_name:
                            tag_str = f"{t('opponent.revealed_in_hand')} ({gift_name})"
                        elif cr_name:
                            tag_str = f"{t('opponent.revealed_in_hand')} ({cr_name})"
                        else:
                            tag_str = t("opponent.revealed_in_hand")
                    opp_other.append({
                        "card_id": cid,
                        "name": disp_name,
                        "cost": cost,
                        "count": 1,
                        "rarity": rarity,
                        "is_created": is_cr,
                        "is_start_of_game": is_sog_card,
                        "in_hand": True,
                        "creator_name": cr_name,
                        "creator_cid": cr_cid,
                        "tag": tag_str
                    })
                # Unknown created cards in hand are rendered directly on that hand card's corner
                # in OpponentHandScreenOverlay with their creator card's thumbnail (not as a generic gift row in OTHER).

            # 3. Rakibin Destesinde Bilinen Kartlar (Sun's Reckoning -> Final Reckoning, Bombalar, Veba vb.)
            deck_card_counts: Dict[str, Dict[str, Any]] = {}
            for eid, dc in self.opponent_deck_known_cards.items():
                dc_cid = dc.get("card_id", "")
                if not dc_cid:
                    continue
                cr_name = dc.get("creator_name", "")
                if dc_cid in revealed_hand_cids:
                    continue
                if dc_cid in sog_cids and not cr_name:
                    continue
                if dc_cid not in deck_card_counts:
                    cinfo = self.card_db.get_by_id(dc_cid) if self.card_db else None
                    dc_name = cinfo.get("name", dc.get("name", dc_cid)) if cinfo else dc.get("name", dc_cid)
                    dc_cost = cinfo.get("cost", dc.get("cost", 0)) if cinfo else dc.get("cost", 0)
                    dc_rarity = cinfo.get("rarity", "COMMON") if cinfo else "COMMON"
                    cr_name = dc.get("creator_name", "")
                    if dc_cid.startswith("DMF_254t"):
                        d_tag = t("opponent.shattered_fragment")
                        dc_name = f"{dc_name} (⚡ Shattered)"
                    elif dc_cid == "BE_153t":
                        d_tag = "Sun's Reckoning (Final Reckoning)"
                    else:
                        d_tag = f"{t('opponent.in_deck_created')} ({cr_name})" if cr_name else t("opponent.in_deck_created")
                    deck_card_counts[dc_cid] = {
                        "card_id": dc_cid,
                        "name": dc_name,
                        "cost": dc_cost,
                        "count": 1,
                        "rarity": dc_rarity,
                        "is_created": True,
                        "in_deck": True,
                        "creator_name": cr_name,
                        "tag": d_tag
                    }
                else:
                    deck_card_counts[dc_cid]["count"] += 1

            for dc_data in deck_card_counts.values():
                opp_other.append(dc_data)

            # 4. Rakibin Seçtiği Özel Dark Gift Kartları (Harpy's Talons, Living Nightmare, Sleepwalker vb.)
            dark_gift_groups: Dict[str, Dict[str, Any]] = {}
            for eid, gc in self.opponent_known_dark_gifts.items():
                gc_cid = gc.get("card_id", "")
                if not gc_cid:
                    continue
                if gc_cid in dark_gift_groups:
                    dark_gift_groups[gc_cid]["count"] += 1
                    continue
                cinfo = self.card_db.get_by_id(gc_cid) if self.card_db else None
                gc_name = cinfo.get("name", gc.get("name", gc_cid)) if cinfo else gc.get("name", gc_cid)
                gc_cost = cinfo.get("cost", 0) if cinfo else 0
                gc_rarity = cinfo.get("rarity", "EPIC") if cinfo else "EPIC"
                gc_text = cinfo.get("text", "") if cinfo else ""
                clean_text = gc_text.replace("<b>", "").replace("</b>", "").replace("<i>", "").replace("</i>", "").replace("$", "")
                dark_gift_groups[gc_cid] = {
                    "card_id": gc_cid,
                    "name": gc_name,
                    "cost": gc_cost,
                    "count": 1,
                    "rarity": gc_rarity,
                    "is_created": True,
                    "is_dark_gift": True,
                    "tag": f"Dark Gift: {clean_text}" if clean_text else t("opponent.dark_gift_chosen")
                }
            for dg_row in dark_gift_groups.values():
                opp_other.append(dg_row)
                    
            opp_other.sort(key=lambda c: (c.get("cost", 0), c.get("name", "")))

            mull_advice = []
            mull_overview = []
            mull_meta: Dict[str, Any] = {}
            if self.mulligan_active:
                opp_cls = self.opponent_hero.get("class", "")
                deck_source = self.initial_deck if self.initial_deck else self.remaining_deck
                if deck_source and hasattr(self.mulligan_advisor, "sync_live_mulligan_async"):
                    self.mulligan_advisor.sync_live_mulligan_async(
                        dict(deck_source),
                        game_format=self.game_format,
                        deckstring=self.deckstring,
                        on_ready=self.notify,
                    )
                max_allowed = 4 if self.has_coin else 3
                for idx, cid in enumerate(self.mulligan_cards[:max_allowed]):
                    if cid:
                        adv = self.mulligan_advisor.evaluate_card(cid, opp_cls, has_coin=self.has_coin)
                        adv["slot_idx"] = idx
                        mull_advice.append(adv)
                if deck_source:
                    mull_overview = self.mulligan_advisor.get_deck_mulligan_overview(deck_source, opp_cls, has_coin=self.has_coin)
                if hasattr(self.mulligan_advisor, "get_live_meta_info"):
                    mull_meta = self.mulligan_advisor.get_live_meta_info(opp_cls)

            effective_deck_size = physical_deck if physical_deck is not None else total_remaining

            # Starship ve Özel Sayaç Hesaplamaları
            f_star_atk = sum(p.get("attack", 0) for p in self.friendly_starship_pieces)
            f_star_hp = sum(p.get("health", 0) for p in self.friendly_starship_pieces)
            f_star_armor = sum(4 for p in self.friendly_starship_pieces if "gain 4 armor" in p.get("text", "")) + sum(5 for p in self.friendly_starship_pieces if "gain 5 armor" in p.get("text", ""))
            
            o_star_atk = sum(p.get("attack", 0) for p in self.opponent_starship_pieces)
            o_star_hp = sum(p.get("health", 0) for p in self.opponent_starship_pieces)
            o_star_armor = sum(4 for p in self.opponent_starship_pieces if "gain 4 armor" in p.get("text", "")) + sum(5 for p in self.opponent_starship_pieces if "gain 5 armor" in p.get("text", ""))

            f_sub_rafaams = [c for c in self.friendly_rafaams_played if c.startswith("TIME_005t")]
            o_sub_rafaams = [c for c in self.opponent_rafaams_played if c.startswith("TIME_005t")]

            has_friendly_rafaam = bool(
                self.friendly_rafaams_played or 
                any("TIME_005" in c for c in (self.initial_deck or {})) or
                any(e.get("controller") == self.friendly_id and (e.get("card_id") == "TIME_005" or (e.get("card_id") or "").startswith("TIME_005t")) for e in self.entities.values())
            )
            has_opponent_rafaam = bool(
                self.opponent_rafaams_played or
                any(e.get("controller") == self.opponent_id and (e.get("card_id") == "TIME_005" or (e.get("card_id") or "").startswith("TIME_005t")) for e in self.entities.values())
            )

            has_friendly_cthun = bool(
                self.friendly_cthun_abilities or 
                any(c in (self.initial_deck or {}) for c in ("BE_013", "BE_014", "BE_726", "BE_778")) or 
                any(e.get("controller") == self.friendly_id and (e.get("card_id") in ("BE_013", "BE_014", "BE_726", "BE_778") or (e.get("card_id") or "").lower() in ("be_013t1", "be_013t2", "be_013t3", "be_013t4", "be_013t6")) for e in self.entities.values())
            )
            has_opponent_cthun = bool(
                self.opponent_cthun_abilities or 
                any(e.get("controller") == self.opponent_id and (e.get("card_id") in ("BE_013", "BE_014", "BE_726", "BE_778") or (e.get("card_id") or "").lower() in ("be_013t1", "be_013t2", "be_013t3", "be_013t4", "be_013t6")) for e in self.entities.values())
            )

            player_counters = {
                "rafaam": {
                    "played": len(f_sub_rafaams),
                    "total": 9,
                    "remaining": max(0, 9 - len(f_sub_rafaams)),
                    "ready": len(f_sub_rafaams) >= 9,
                    "played_ids": list(self.friendly_rafaams_played)
                } if has_friendly_rafaam else None,
                "cthun_empire": {
                    "count": len(self.friendly_cthun_abilities),
                    "total": 4,
                    "quadrupled": len(self.friendly_cthun_abilities) >= 4,
                    "abilities": list(self.friendly_cthun_abilities)
                } if has_friendly_cthun else None,
                "cthun_stats": self.friendly_cthun_stats if (self.friendly_cthun_stats["attack"] > 6 or self.friendly_cthun_stats["health"] > 6 or "OG_279" in (self.initial_deck or {})) else None,
                "cthun_shattered": {
                    "count": len(self.friendly_shattered_cthun_pieces),
                    "total": 4,
                    "pieces": list(self.friendly_shattered_cthun_pieces)
                } if (self.friendly_shattered_cthun_pieces or "DMF_254" in (self.initial_deck or {})) else None,
                "excavate": {"tier": self.friendly_excavate_tier} if self.friendly_excavate_tier > 0 else None,
                "companions": self._companion_counter(True),
                "pack": self._player_counter_pack(True),
                "starship": {
                    "count": len(self.friendly_starship_pieces),
                    "attack": f_star_atk,
                    "health": f_star_hp,
                    "armor": f_star_armor,
                    "pieces": list(self.friendly_starship_pieces)
                } if self.friendly_starship_pieces else None,
                "overdrawn": {
                    "count": len(self.friendly_overdrawn_cards),
                    "cards": list(self.friendly_overdrawn_cards),
                    "godfrey": bool(self.has_godfrey),
                    "returned": min(len(self.friendly_overdrawn_cards), self.friendly_godfrey_returned),
                } if self.friendly_overdrawn_cards else None
            }

            opponent_counters = {
                "rafaam": {
                    "played": len(o_sub_rafaams),
                    "total": 9,
                    "remaining": max(0, 9 - len(o_sub_rafaams)),
                    "ready": len(o_sub_rafaams) >= 9,
                    "played_ids": list(self.opponent_rafaams_played)
                } if has_opponent_rafaam else None,
                "cthun_empire": {
                    "count": len(self.opponent_cthun_abilities),
                    "total": 4,
                    "quadrupled": len(self.opponent_cthun_abilities) >= 4,
                    "abilities": list(self.opponent_cthun_abilities)
                } if has_opponent_cthun else None,
                "cthun_stats": self.opponent_cthun_stats if (self.opponent_cthun_stats["attack"] > 6 or self.opponent_cthun_stats["health"] > 6) else None,
                "cthun_shattered": {
                    "count": len(self.opponent_shattered_cthun_pieces),
                    "total": 4,
                    "pieces": list(self.opponent_shattered_cthun_pieces)
                } if self.opponent_shattered_cthun_pieces else None,
                "excavate": {"tier": self.opponent_excavate_tier} if self.opponent_excavate_tier > 0 else None,
                "companions": self._companion_counter(False),
                "pack": self._player_counter_pack(False),
                "starship": {
                    "count": len(self.opponent_starship_pieces),
                    "attack": o_star_atk,
                    "health": o_star_hp,
                    "armor": o_star_armor,
                    "pieces": list(self.opponent_starship_pieces)
                } if self.opponent_starship_pieces else None,
                "overdrawn": {
                    "count": len(self.opponent_overdrawn_cards),
                    "cards": list(self.opponent_overdrawn_cards),
                    "godfrey": bool(self.opponent_has_godfrey),
                    "returned": min(len(self.opponent_overdrawn_cards), self.opponent_godfrey_returned),
                } if self.opponent_overdrawn_cards else None
            }

            # 4. Turn Advisor (Kullanıcı talebiyle şimdilik devre dışı)
            turn_advice = {"active": False, "primary": None, "secondary": None}

            opp_next_mana = min(10, max(1, (self.mana_resources or self.turn or 0) + (0 if self.active_player_id == self.opponent_id else 1)))
            opp_threats = (
                self.threat_advisor.get_next_turn_threats(
                    self.opponent_hero.get("class", "UNKNOWN"),
                    opp_next_mana,
                    list(self.opponent_played_ids),
                    prediction=self.prediction,
                )
                if self.game_status == "IN_GAME" and hasattr(self, "threat_advisor") and self.threat_advisor
                else {"next_mana": opp_next_mana, "items": []}
            )

            return {
                "status": self.game_status,
                "screen_mode": self.screen_mode,
                "game_mode": getattr(self, "game_mode", "TOURNAMENT"),
                "game_type": getattr(self, "game_type", "GT_RANKED"),
                "game_format": self.game_format,
                "has_coin": self.has_coin,
                "turn": self.turn,
                "turn_start_time": self.turn_start_time,
                "turn_timeout": getattr(self, "turn_timeout", 75),
                "active_player": "friendly" if self.active_player_id == self.friendly_id else "opponent",
                "mulligan_active": self.mulligan_active,
                "mulligan_advice": mull_advice,
                "mulligan_overview": mull_overview,
                "mulligan_meta": mull_meta,
                "discover_active": self.discover_active,
                "discover_advice": self.discover_advice,
                "turn_advice": turn_advice,
                "available_mana": self.available_mana,
                "mana_resources": self.mana_resources,
                "mana_used": self.mana_resources_used,
                "player": {
                    "name": self.friendly_name,
                    "hero": self.friendly_hero,
                    "deck_name": self.deck_name,
                    "deckstring": self.deckstring,
                    "is_brawl": getattr(self, "is_brawl", False),
                    "is_dynamic_deck": getattr(self, "is_dynamic_deck", False),
                    "game_mode": getattr(self, "game_mode", "TOURNAMENT"),
                    "total_remaining": effective_deck_size,
                    "cards": cards_view,
                    "in_deck": cards_view,
                    "in_hand": hand_cards_view,
                    "hand_cards": list(self.player_hand_cards),
                    "other": other_cards_view,
                    "hand_size": len(self.player_hand_cards),
                    "deck_size": effective_deck_size,
                    "dead_minions": list(self.friendly_dead_minions),
                    "spells_cast": list(self.friendly_spells_cast),
                    "cards_played": list(self.friendly_cards_played),
                    "cards_discarded": list(self.friendly_cards_discarded),
                    "counters": player_counters,
                    "starship": player_counters.get("starship") or {},
                    "winrate_stats": self.stats_mgr.get_stats(
                        self.deck_name, 
                        self.opponent_hero.get("class", "PRIEST"),
                        deck_signature=getattr(self, "deck_signature", ""),
                        deck_id=getattr(self, "deck_id", ""),
                        cards=getattr(self, "deck_cards_dict", {})
                    )
                },
                "quests": self.quests_mgr.get_quests(include_completed=False),
                "opponent": {
                    "name": self.opponent_name,
                    "hero": self.opponent_hero,
                    "hand_size": len(self.opponent_hand_cards),
                    "hand_cards": list(self.opponent_hand_cards),
                    "deck_size": self.opponent_deck_count,
                    "dead_minions": list(self.opponent_dead_minions),
                    "spells_cast": list(self.opponent_spells_cast),
                    "played_cards": opp_played,
                    "other": opp_other,
                    "counters": opponent_counters,
                    "starship": opponent_counters.get("starship") or {},
                    "prediction": self.prediction,
                    "threats": opp_threats,
                    "rivalry": self.stats_mgr.get_opponent_rivalry(
                        self.opponent_name,
                        replay_recorder=getattr(self, "replay_recorder", None),
                    ) if hasattr(self, "stats_mgr") and self.stats_mgr else None,
                    "secrets": self.secret_tracker.get_view() if hasattr(self, "secret_tracker") and self.secret_tracker else {"active_count": 0, "remaining_count": 0, "classes": [], "candidates": []},
                }
            }
