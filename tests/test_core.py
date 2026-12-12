"""Core regression tests. Run from the project root:  python -m unittest discover -s tests -v"""
import base64
import functools
import hashlib
import http.client
import http.server
import json
import os
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


class AtomicIOTests(unittest.TestCase):
    def test_write_backup_and_corrupt_recovery(self):
        from src.utils.atomic_io import atomic_write_json, load_json_safe
        d = tempfile.mkdtemp()
        p = os.path.join(d, "match_stats.json")
        atomic_write_json(p, {"games": 1}, keep_backup=True)
        atomic_write_json(p, {"games": 2}, keep_backup=True)
        self.assertEqual(json.load(open(p)), {"games": 2})
        self.assertEqual(json.load(open(p + ".bak")), {"games": 1})
        with open(p, "w") as f:
            f.write('{"games": 3, "trunc')  # simulated crash mid-write
        self.assertEqual(load_json_safe(p, dict), {"games": 1})  # restored from .bak
        self.assertTrue(any(n.startswith("match_stats.json.corrupt-") for n in os.listdir(d)))

    def test_serialization_error_does_not_truncate(self):
        from src.utils.atomic_io import atomic_write_json
        p = os.path.join(tempfile.mkdtemp(), "x.json")
        atomic_write_json(p, {"ok": True})
        with self.assertRaises(TypeError):
            atomic_write_json(p, {"bad": object()})
        self.assertEqual(json.load(open(p)), {"ok": True})


class ConfigStoreTests(unittest.TestCase):
    def test_update_is_read_modify_write(self):
        from src.utils.config_store import read_config, update_config, write_config
        p = os.path.join(tempfile.mkdtemp(), "config.json")
        write_config({"overlay": {"opacity": 0.5}, "ai": {"api_key": "k"}}, p)
        update_config(lambda c: c.setdefault("telemetry", {}).update(enabled=False), p)
        cfg = read_config(p)
        self.assertEqual(cfg["ai"]["api_key"], "k")
        self.assertFalse(cfg["telemetry"]["enabled"])
        cfg["overlay"]["opacity"] = 0.9  # mutating the returned copy must not leak into the cache
        self.assertEqual(read_config(p)["overlay"]["opacity"], 0.5)


class WebServerSecurityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from src.server import web_server as ws

        class GS:
            def to_dict(self):
                return {}

            def notify(self):
                pass

        cls.ws = ws
        web = os.path.join(ROOT, "web")
        threading.Thread(
            target=ws.run_web_server,
            args=("127.0.0.1", 5960, GS(), ws.SSEManager(), web, lambda: [], lambda a, b: True),
            daemon=True,
        ).start()
        time.sleep(0.6)
        cls.port = ws.ACTIVE_WEB_PORT

    def req(self, method, path, headers=None, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        r.read()
        return r.status, dict(r.getheaders())

    def test_same_origin_allowed(self):
        own = f"http://127.0.0.1:{self.port}"
        self.assertEqual(self.req("POST", "/api/select_deck", {"Origin": own}, b"{}")[0], 200)
        self.assertEqual(self.req("GET", "/api/telemetry", {"Sec-Fetch-Site": "same-origin"})[0], 200)

    def test_cross_site_and_rebinding_refused(self):
        self.assertEqual(self.req("POST", "/api/select_deck", {"Origin": "https://evil.example", "Content-Type": "text/plain"}, b"{}")[0], 403)
        self.assertEqual(self.req("GET", "/api/telemetry", {"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.req("GET", "/api/telemetry", {"Host": f"evil.example:{self.port}"})[0], 403)
        self.assertEqual(self.req("OPTIONS", "/api/select_deck", {"Origin": "https://evil.example"})[0], 403)

    def test_no_cors_headers(self):
        _, headers = self.req("GET", "/api/telemetry")
        self.assertNotIn("Access-Control-Allow-Origin", headers)


class ReplayImportTests(unittest.TestCase):
    def test_untrusted_replay_is_sanitized_and_never_overwrites(self):
        from src.engine.replay_recorder import ReplayRecorder
        r = ReplayRecorder.__new__(ReplayRecorder)
        r.replays_dir = tempfile.mkdtemp()
        evil = {"id": "same", "frames": [{"turn": "<img src=x onerror=alert(1)>",
                "board": {"friendly_minions": [{"atk": "<svg onload=1>", "hp": 2}]}}]}
        first = r.import_replay(evil)
        second = r.import_replay(evil)
        self.assertNotEqual(first["id"], second["id"])
        data = json.load(open(os.path.join(r.replays_dir, first["id"] + ".json")))
        self.assertEqual(data["frames"][0]["turn"], 0)
        self.assertEqual(data["frames"][0]["board"]["friendly_minions"][0]["atk"], 0)


class FeedbackImageTests(unittest.TestCase):
    def test_only_real_images(self):
        from src.engine.feedback_manager import FeedbackManager
        fm = FeedbackManager.__new__(FeedbackManager)
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 16
        _, name, ctype = fm._decode_image(base64.b64encode(png).decode(), "..\\..\\evil.exe")
        self.assertEqual((name, ctype), ("evil.png", "image/png"))
        with self.assertRaises(ValueError):
            fm._decode_image(base64.b64encode(b"MZ\x90\x00").decode(), "a.png")


class TailerTests(unittest.TestCase):
    def test_partial_lines_are_joined(self):
        from src.parsers.tailer import LogTailer
        root = tempfile.mkdtemp()
        sess = os.path.join(root, "Hearthstone_2026_01_01")
        os.makedirs(sess)
        p = os.path.join(sess, "Power.log")
        open(p, "w").close()
        got = []
        t = LogTailer(root)

        def run():
            for b in t.tail_batches("Power.log", poll_interval=0.02, from_end=False):
                got.extend(b)

        threading.Thread(target=run, daemon=True).start()
        time.sleep(0.3)
        with open(p, "a") as f:
            f.write("A one\nB ha")
            f.flush()
            time.sleep(0.2)
            f.write("lf\nC three\n")
            f.flush()
        time.sleep(0.3)
        self.assertEqual(got, ["A one", "B half", "C three"])


class UpdaterTests(unittest.TestCase):
    def test_checksum_and_size_enforced(self):
        import src.utils.updater as U
        d = tempfile.mkdtemp()
        payload = b"MZfake" * 200
        name = "Topstone-Setup-v9.9.9.exe"
        open(os.path.join(d, name), "wb").write(payload)
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=d)
        handler.log_message = lambda *a: None
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        launched = []
        orig = U.subprocess.Popen
        U.subprocess.Popen = lambda cmd, **k: launched.append(cmd)
        try:
            def mk(size=len(payload), with_sums=True):
                u = U.AutoUpdater()
                u.download_url, u.asset_name, u.asset_size = f"{base}/{name}", name, size
                u.checksums_url = f"{base}/SHA256SUMS.txt" if with_sums else None
                return u

            def sums(h):
                open(os.path.join(d, "SHA256SUMS.txt"), "w").write(f"{h}  {name}\n")

            sums(hashlib.sha256(payload).hexdigest())
            self.assertTrue(mk().download_and_apply())
            sums("0" * 64)
            u = mk()
            self.assertFalse(u.download_and_apply())
            self.assertEqual(u.last_error, "verification_failed")
            sums(hashlib.sha256(payload).hexdigest())
            self.assertFalse(mk(size=5).download_and_apply())
            u = mk(with_sums=False)
            self.assertFalse(u.download_and_apply())
            self.assertEqual(u.last_error, "no_checksum")
            self.assertEqual(len(launched), 1)
        finally:
            U.subprocess.Popen = orig
            srv.shutdown()


class LogConfigTests(unittest.TestCase):
    def test_disabled_sections_are_repaired(self):
        from src.utils import paths
        d = tempfile.mkdtemp()
        old = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = d
        try:
            cfg_dir = os.path.join(d, "Blizzard", "Hearthstone")
            os.makedirs(cfg_dir)
            p = os.path.join(cfg_dir, "log.config")
            open(p, "w").write("[Power]\nLogLevel=1\nFilePrinting=false\n\n[Achievements]\nLogLevel=1\n")
            self.assertTrue(paths.ensure_hearthstone_log_config())
            text = open(p).read()
            self.assertIn("FilePrinting=true", text.split("[Achievements]")[0])
            self.assertIn("Verbose=true", text.split("[Achievements]")[0])
            self.assertIn("[Achievements]", text)
            self.assertFalse(paths.ensure_hearthstone_log_config())
        finally:
            if old is None:
                os.environ.pop("LOCALAPPDATA", None)
            else:
                os.environ["LOCALAPPDATA"] = old


class TelemetryFlushTests(unittest.TestCase):
    def test_no_duplicate_sends_and_partial_processing(self):
        from src.engine.telemetry import TelemetryManager
        d = tempfile.mkdtemp()
        tm = TelemetryManager(queue_file=os.path.join(d, "q.json"), config_path=os.path.join(d, "c.json"))
        tm._store["pending"] = [{"match_id": str(i)} for i in range(120)]
        calls = []

        def fake(_ep, batch):
            calls.append(len(batch))
            return 30 if len(calls) == 2 else len(batch)

        tm._post_batch = fake
        self.assertEqual(tm._flush_to_endpoint("https://x"), 80)
        self.assertEqual(calls, [50, 50])
        self.assertEqual(len(tm._store["pending"]), 40)

    def test_service_url_and_public_stats_cache(self):
        from src.engine.telemetry import TelemetryManager
        d = tempfile.mkdtemp()
        tm = TelemetryManager(queue_file=os.path.join(d, "q.json"), config_path=os.path.join(d, "c.json"))
        self.assertTrue(tm._service_url("/ping").endswith(".workers.dev/ping"))
        tm._public_stats = {"users_total": 3, "online_now": 1, "ok": True}
        tm._public_stats_at = time.time()
        self.assertEqual(tm.get_public_stats()["users_total"], 3)


class InspectorTests(unittest.TestCase):
    class _FakeState:
        def __init__(self):
            self.lock = threading.RLock()
            self.game_status = "WAITING"
            self.initial_deck = {}
            self.remaining_deck = {}
            self.deck_created_cards = {}
            self.mulligan_active = False
            self.friendly_deck_count = None
            self.notified = 0

        def to_dict(self):
            return {"status": self.game_status, "player": {"in_hand": [], "other": []}}

        def notify(self):
            self.notified += 1

    def _make(self):
        from src.engine.inspector import TopstoneInspector
        d = tempfile.mkdtemp()
        st = self._FakeState()
        ins = TopstoneInspector.__new__(TopstoneInspector)
        ins.game_state = st
        ins.doctor_log_file = os.path.join(d, "doctor.log")
        ins._last_doctor_lines = {}
        ins._st_cache = None
        ins.stats = {"auto_healed": 0, "deck_sync_pct": 100.0}
        return ins, st

    def test_no_heal_loop_without_fixed_deck(self):
        ins, st = self._make()  # Tavern Brawl / Battlegrounds: no initial deck
        for _ in range(3):
            ins._st_cache = None
            self.assertEqual(ins.inspect_deck_sync()["status"], "OK")
        self.assertEqual(ins.stats["auto_healed"], 0)
        self.assertFalse(os.path.exists(ins.doctor_log_file))

    def test_heal_restores_counts_without_changing_status(self):
        ins, st = self._make()
        st.initial_deck = {"A": 2, "B": 1}
        st.remaining_deck = {"A": 1, "B": 0}
        self.assertEqual(ins.inspect_deck_sync()["status"], "HEALED")
        self.assertEqual(st.remaining_deck, {"A": 2, "B": 1})
        self.assertEqual(st.game_status, "WAITING")
        ins._st_cache = None
        self.assertEqual(ins.inspect_deck_sync()["status"], "OK")

    def test_mulligan_is_not_reported_as_desync(self):
        ins, st = self._make()
        st.game_status = "IN_GAME"
        st.initial_deck = {"A": 30}
        st.remaining_deck = {"A": 0}
        st.friendly_deck_count = 26
        st.mulligan_active = True
        self.assertEqual(ins.inspect_deck_sync()["status"], "OK")
        st.mulligan_active = False
        ins._st_cache = None
        self.assertEqual(ins.inspect_deck_sync()["status"], "DESYNC")

    def test_doctor_log_suppresses_repeats(self):
        ins, _ = self._make()
        for _ in range(50):
            ins.doctor_log("X", "same")
        ins.doctor_log("X", "different")
        with open(ins.doctor_log_file, encoding="utf-8") as f:
            self.assertEqual(len(f.readlines()), 2)


class SynergyTutorTests(unittest.TestCase):
    def test_draw_secret_ignores_cards_that_only_mention_secrets(self):
        from src.engine.synergy import CardSynergyDetector
        cards = {
            "ULD_726": {"id": "ULD_726", "type": "SPELL", "text": "Draw a <b>Secret</b> from your deck. It costs (0)."},
            "JAIL_321": {"id": "JAIL_321", "type": "MINION", "mechanics": ["BATTLECRY"],
                         "text": "<b>Battlecry:</b> If you've cast a spell this turn, cast two random Mage <b>Secrets</b>."},
            "AT_002": {"id": "AT_002", "type": "SPELL", "mechanics": ["SECRET"], "text": "<b>Secret:</b> When a minion dies..."},
            "OLD_SEC": {"id": "OLD_SEC", "type": "SPELL", "text": "[x]<b>Secret:</b> Block fatal damage."},
        }

        class _DB:
            def get_by_id(self, cid):
                return cards.get(cid)

        det = CardSynergyDetector(_DB())
        got = det.find_synergies("ULD_726", ["JAIL_321", "AT_002", "OLD_SEC"], include_self_copy=False)
        self.assertEqual(got, {"AT_002", "OLD_SEC"})

    def test_generic_discover_is_not_a_deck_tutor(self):
        from src.engine.synergy import CardSynergyDetector
        cards = {
            "GEN": {"id": "GEN", "type": "SPELL", "text": "Discover two <b>Arcane</b> spells from the past."},
            "SHUF": {"id": "SHUF", "type": "SPELL", "text": "<b>Discover</b> a spell. Shuffle it into your deck."},
            "DECK": {"id": "DECK", "type": "SPELL", "text": "<b>Discover</b> a spell from your deck."},
            "ARC": {"id": "ARC", "type": "SPELL", "spellSchool": "ARCANE", "cost": 2, "name": "Arc", "text": "x"},
        }

        class _DB:
            def get_by_id(self, cid):
                return cards.get(cid)

        det = CardSynergyDetector(_DB())
        self.assertFalse(det.is_explicit_deck_tutor("GEN"))
        self.assertFalse(det.is_explicit_deck_tutor("SHUF"))
        self.assertTrue(det.is_explicit_deck_tutor("DECK"))
        deck = [{"card_id": "ARC", "name": "Arc", "cost": 2, "count": 1}]
        # A generic Discover does not touch the deck: no "related cards in deck" popup at all
        self.assertIsNone(det.build_discover_deck_impact("GEN", deck))
        self.assertTrue(det.build_discover_deck_impact("DECK", deck)["is_tutor"])


class AnimalCompanionTests(unittest.TestCase):
    CARDS = {
        "MEND_300": {"id": "MEND_300", "type": "SPELL", "name": "Tame Pet"},
        "MEND_303": {"id": "MEND_303", "type": "MINION", "name": "Migrating Elekk"},
        "NEW1_031": {"id": "NEW1_031", "type": "SPELL", "name": "Animal Companion"},
        "B1": {"id": "B1", "type": "MINION", "name": "Beast One"},
        "B2": {"id": "B2", "type": "MINION", "name": "Beast Two"},
        "B3": {"id": "B3", "type": "MINION", "name": "Beast Three"},
    }
    P = "D 10:00:00.0000000 GameState.DebugPrintPower() - "

    def _make(self):
        from src.engine.game_state import GameState
        from src.parsers.power_parser import PowerParser
        cards = self.CARDS

        class _DB:
            def get_by_id(self, cid):
                return cards.get(cid)

            def __getattr__(self, name):
                return lambda *a, **k: None

        gs = GameState(_DB())
        gs.friendly_id, gs.opponent_id = 1, 2
        return gs, PowerParser(gs, _DB())

    def _block(self, name, eid, cid, player, body):
        P = self.P
        return ([P + f"BLOCK_START BlockType=PLAY Entity=[entityName={name} id={eid} zone=HAND zonePos=1 cardId={cid} player={player}] EffectCardId=x EffectIndex=0 Target=0 SubOption=-1 "]
                + [P + x for x in body] + [P + "BLOCK_END"])

    def test_default_then_replaced_pool_and_summon(self):
        gs, parser = self._make()
        self.assertIsNone(gs._companion_counter(True))  # no Hunter companion cards -> hidden
        gs.initial_deck = {"NEW1_031": 2}
        self.assertEqual(gs._companion_counter(True)["pool"], ["NEW1_034", "NEW1_033", "NEW1_032"])
        lines = self._block("Tame Pet", 50, "MEND_300", 1, [
            "    FULL_ENTITY - Creating ID=60 CardID=B1", "    FULL_ENTITY - Creating ID=61 CardID=B2",
            "    FULL_ENTITY - Creating ID=62 CardID=B3"])
        lines += self._block("Animal Companion", 51, "NEW1_031", 1, [
            "    FULL_ENTITY - Creating ID=63 CardID=B2", "        tag=ZONE value=PLAY"])
        for ln in lines:
            parser.parse_line(ln)
        c = gs._companion_counter(True)
        self.assertEqual(c["pool"], ["B1", "B2", "B3"])
        self.assertEqual((c["cost_bonus"], c["replaced"]), (1, 1))
        self.assertEqual(c["summoned_names"], ["Beast Two"])

    def test_opponent_replace_without_visible_pool(self):
        gs, parser = self._make()
        self.assertIsNone(gs._companion_counter(False))
        for ln in self._block("Migrating Elekk", 70, "MEND_303", 2, []):
            parser.parse_line(ln)
        c = gs._companion_counter(False)
        self.assertFalse(c["known"])
        self.assertEqual(c["cost_bonus"], 1)


class DeckBottomTests(unittest.TestCase):
    def test_put_on_bottom_cards_are_drawn_last(self):
        from src.engine.game_state import GameState
        gs = GameState(None)
        gs.card_db = type("DB", (), {"get_by_id": lambda self, cid: {"name": cid, "cost": 1}})()
        gs.initial_deck = {"A": 2, "B": 1, "C": 1}
        gs.remaining_deck = dict(gs.initial_deck)
        gs.mark_deck_bottom([(10, "A"), (11, "B")])
        rows = {c["card_id"]: c for c in gs.to_dict()["player"]["in_deck"]}
        # 4 cards, 2 known at the bottom: the next draw is one of the other 2 (one A, one C)
        self.assertEqual(rows["A"]["probability"], 50.0)
        self.assertEqual(rows["B"]["probability"], 0.0)
        self.assertEqual(rows["C"]["probability"], 50.0)
        self.assertEqual((rows["A"]["bottom"], rows["B"]["bottom"]), (1, 1))
        gs.deck_bottom_entity_left(11)
        self.assertEqual({c["card_id"]: c["bottom"] for c in gs.to_dict()["player"]["in_deck"]}["B"], 0)


class CardsPlayedHistoryTests(unittest.TestCase):
    def test_started_in_deck_flag(self):
        from src.engine.game_state import GameState
        gs = GameState(None)
        gs.card_db = type("DB", (), {"get_by_id": lambda self, cid: {"name": cid, "cost": 1, "type": "MINION"}})()
        gs.initial_deck = {"A": 1}
        gs.record_friendly_card_played(1, "A")
        gs.record_friendly_card_played(1, "A")              # same entity twice: ignored
        gs.record_friendly_card_played(2, "A")              # 2nd copy of a 1-copy card: generated
        gs.record_friendly_card_played(3, "B")              # not in the list
        gs.record_friendly_card_played(4, "A", created=True)
        got = [(p["entity_id"], p["started_in_deck"]) for p in gs.to_dict()["player"]["cards_played"]]
        self.assertEqual(got, [(1, True), (2, False), (3, False), (4, False)])


class RenderSyncTests(unittest.TestCase):
    def test_changed_cards_lose_their_render(self):
        import tempfile
        from src.cards import render_sync
        server = {}  # url suffix -> Last-Modified timestamp
        render_sync._HEAD[0] = lambda url: next((v for k, v in server.items() if url.endswith(k)), None)
        self.addCleanup(lambda: render_sync._HEAD.__setitem__(0, render_sync._server_last_modified))
        sync = render_sync.sync_render_cache
        with tempfile.TemporaryDirectory() as tmp:
            rdir = os.path.join(tmp, "renders")
            os.makedirs(os.path.join(rdir, "enUS"))
            os.makedirs(os.path.join(rdir, "trTR"))

            def put(name, loc="enUS", mtime=1000.0):
                path = os.path.join(rdir, loc, name + ".png")
                with open(path, "wb") as f:
                    f.write(b"x" * 2000)
                os.utime(path, (mtime, mtime))
                return path

            # First run: no snapshot -> the server says which renders were republished after download
            old, fresh = put("OLD", mtime=500.0), put("NEW", mtime=500.0)
            server.update({"enUS/512x/OLD.png": 900.0, "enUS/512x/NEW.png": 100.0})
            cards = {"YOGG": {"cost": 9, "attack": 7, "health": 5, "text": "t"}, "OTHER": {"cost": 1}}
            r = sync(cards, "enUS", render_dir=rdir, state_dir=tmp, now=2000.0)
            self.assertTrue(r["first_run"])
            self.assertFalse(os.path.exists(old))
            self.assertTrue(os.path.exists(fresh))

            # Patch: Yogg 9 -> 10 mana -> its renders go in every locale folder, others stay
            yogg_en, yogg_tr, other = put("YOGG", mtime=3000.0), put("YOGG", "trTR", mtime=3000.0), put("OTHER", mtime=3000.0)
            core_copy = put("CORE_YOGG", mtime=3000.0)  # image cache variant copy of the same picture
            cards["YOGG"] = dict(cards["YOGG"], cost=10)
            r = sync(cards, "enUS", render_dir=rdir, state_dir=tmp, now=4000.0)
            self.assertEqual(r["changed"], ["YOGG"])
            self.assertFalse(os.path.exists(yogg_en) or os.path.exists(yogg_tr))
            self.assertFalse(os.path.exists(core_copy))  # or the stale picture gets copied back
            self.assertTrue(os.path.exists(other))

            # Re-downloaded before the server had the new picture -> dropped once the server republishes it
            yogg_en = put("YOGG", mtime=4100.0)
            server["enUS/512x/YOGG.png"] = 4050.0
            sync(cards, "enUS", render_dir=rdir, state_dir=tmp, now=4200.0)
            self.assertTrue(os.path.exists(yogg_en))   # server copy older than ours: keep
            server["enUS/512x/YOGG.png"] = 5000.0
            sync(cards, "enUS", render_dir=rdir, state_dir=tmp, now=6000.0)
            self.assertFalse(os.path.exists(yogg_en))  # server republished: refresh
            yogg_en = put("YOGG", mtime=1000.0)
            sync(cards, "enUS", render_dir=rdir, state_dir=tmp, now=4000.0 + 8 * 86400)
            self.assertTrue(os.path.exists(yogg_en))   # after a week it's no longer checked


class HiddenInOurDeckTests(unittest.TestCase):
    def test_king_llane_hidden_in_our_deck(self):
        from src.engine.game_state import GameState
        from src.parsers.power_parser import PowerParser
        cards = {"TIME_875t": {"id": "TIME_875t", "type": "MINION", "name": "King Llane", "cost": 3,
                               "text": "<b>Start of Game:</b> Hide from Garona in the enemy's deck."}}

        class _DB:
            cards_by_id = cards

            def get_by_id(self, cid):
                return cards.get(cid)

            def __getattr__(self, name):
                return lambda *a, **k: None

        gs = GameState(_DB())
        gs.friendly_id, gs.opponent_id = 1, 2
        parser = PowerParser(gs, _DB())
        P = "D 10:00:00.0000000 GameState.DebugPrintPower() - "
        src = "[entityName=UNKNOWN ENTITY [cardType=INVALID] id=62 zone=DECK zonePos=0 cardId= player=2]"
        for ln in [
            "FULL_ENTITY - Creating ID=62 CardID=", "    tag=ZONE value=DECK", "    tag=CONTROLLER value=2",
            "BLOCK_START BlockType=TRIGGER Entity=" + src + " EffectCardId=x EffectIndex=2 Target=0 SubOption=-1",
            "    SHOW_ENTITY - Updating Entity=" + src + " CardID=TIME_875t", "        tag=CONTROLLER value=2",
            "BLOCK_END",
            "BLOCK_START BlockType=TRIGGER Entity=" + src + " EffectCardId=x EffectIndex=0 Target=0 SubOption=-1",
            "    FULL_ENTITY - Creating ID=79 CardID=", "        tag=ZONE value=DECK", "        tag=CONTROLLER value=1",
            "BLOCK_END",
        ]:
            parser.parse_line(P + ln)
        self.assertEqual(gs.deck_created_cards, {"TIME_875t": 1})
        self.assertEqual(parser.entities[79]["card_id"], "TIME_875t")


class DiscardTrackingTests(unittest.TestCase):
    def test_discard_vs_played(self):
        from src.engine.game_state import GameState
        from src.parsers.power_parser import PowerParser
        cards = {"SP": {"id": "SP", "type": "SPELL", "name": "Soulfire", "cost": 1},
                 "M1": {"id": "M1", "type": "MINION", "name": "Imp", "cost": 1},
                 "S2": {"id": "S2", "type": "SPELL", "name": "Bolt", "cost": 1}}

        class _DB:
            def get_by_id(self, cid):
                return cards.get(cid)

            def __getattr__(self, name):
                return lambda *a, **k: None

        gs = GameState(_DB())
        gs.friendly_id, gs.opponent_id = 1, 2
        parser = PowerParser(gs, _DB())
        for eid, cid in ((10, "SP"), (11, "M1"), (12, "S2")):
            parser.entities[eid] = {"zone": "HAND", "card_id": cid, "controller": 1, "name": cards[cid]["name"]}
        P = "D 10:00:00.0000000 GameState.DebugPrintPower() - "
        ent = lambda eid, cid, z: f"[entityName={cards[cid]['name']} id={eid} zone={z} zonePos=1 cardId={cid} player=1]"
        for ln in [
            "BLOCK_START BlockType=PLAY Entity=" + ent(10, "SP", "HAND") + " EffectCardId=x EffectIndex=0 Target=0 SubOption=-1 ",
            "    TAG_CHANGE Entity=" + ent(10, "SP", "HAND") + " tag=ZONE value=GRAVEYARD ",
            "    BLOCK_START BlockType=POWER Entity=" + ent(10, "SP", "GRAVEYARD") + " EffectCardId=x EffectIndex=0 Target=0 SubOption=-1 ",
            "        TAG_CHANGE Entity=" + ent(11, "M1", "HAND") + " tag=ZONE value=GRAVEYARD ",
            "    BLOCK_END",
            "BLOCK_END",
            "BLOCK_START BlockType=PLAY Entity=" + ent(12, "S2", "HAND") + " EffectCardId=x EffectIndex=0 Target=0 SubOption=-1 ",
            "    TAG_CHANGE Entity=" + ent(12, "S2", "HAND") + " tag=ZONE value=GRAVEYARD ",
            "BLOCK_END",
        ]:
            parser.parse_line(P + ln)
        d = gs.to_dict()["player"]
        self.assertEqual([x["card_id"] for x in d["cards_discarded"]], ["M1"])
        self.assertEqual([x["card_id"] for x in d["cards_played"]], ["SP", "S2"])  # the discarded Imp is not "played"


class CurrentSetCardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from src.cards.fetcher import CardDatabase
        cls.db = CardDatabase(cache_file=os.path.join(ROOT, "data", "cards_all.json"))
        cls.db.load()
        if not cls.db.get_by_id("BE_703"):
            raise unittest.SkipTest("card cache without the current set")

    def test_plain_card_draw_is_not_a_tutor(self):
        from src.engine.synergy import CardSynergyDetector
        sd = CardSynergyDetector(self.db)
        for cid in ("BE_270", "BE_221", "BE_154", "BE_EVENT_103"):  # Icebelt Magi, Foresight, Humble Judgment, Treasure Fiend
            self.assertFalse(sd.is_explicit_deck_tutor(cid), cid)
        for cid in ("BE_250", "BE_728", "CORE_EDR_003", "BE_EVENT_101"):  # Discs ([x] line break), Zakajz, Falric, Arrival
            self.assertTrue(sd.is_explicit_deck_tutor(cid), cid)

    def test_drestagath_and_zerontu_targets(self):
        from src.engine.synergy import CardSynergyDetector
        sd = CardSynergyDetector(self.db)
        deck = ["BE_013", "BE_541", "CORE_EX1_096", "BE_009"]
        self.assertEqual(sd.find_synergies("BE_703", deck), {"BE_013", "BE_009"})
        got = sd.find_synergies("BE_790", ["CORE_EX1_096", "BE_013"])  # Loot Hoarder 2-attack: yes; C'Thun: no
        self.assertEqual(got, {"CORE_EX1_096"})

    def test_hand_random_pool_and_ysondre(self):
        from src.engine.card_impact import CardImpactDetector
        det = CardImpactDetector(self.db)
        st = {"player": {"hand_cards": [{"card_id": c} for c in ("BE_541", "CORE_EX1_096", "BE_223")],
                         "dead_minions": [], "spells_cast": [], "in_deck": []}}
        r = det.detect_impact("BE_541", st)  # Agent of N'Zoth: a *different* Deathrattle minion in hand
        self.assertEqual(r["type"], "HAND_RANDOM")
        self.assertEqual([c["card_id"] for c in r["cards"]], ["CORE_EX1_096"])
        self.assertEqual([c["card_id"] for c in det.detect_impact("BE_993", st)["cards"]], ["BE_223"])
        self.assertIsNone(det.detect_impact("EDR_465", st))  # Ysondre: no resurrect pool

    def test_rewind_shows_cast_spells_with_discover_odds(self):
        from src.engine.card_impact import CardImpactDetector
        det = CardImpactDetector(self.db)
        spells = [{"card_id": c, "name": c, "cost": 1} for c in ("ETC_532", "A", "A", "B", "C", "D")]
        r = det.detect_impact("ETC_532", {"player": {"spells_cast": spells, "dead_minions": []}})
        self.assertEqual(r["type"], "SPELLS_CAST")
        self.assertEqual(sorted(c["card_id"] for c in r["cards"]), ["A", "B", "C", "D"])  # "another": no Rewind
        self.assertTrue(all(c["prob"] == 75.0 for c in r["cards"]))  # 3 of 4 offered
        self.assertIsNone(det.detect_impact("GILA_907", {"player": {"spells_cast": spells}}))  # counter, no pool

    def test_game_history_pools(self):
        from src.engine.card_impact import CardImpactDetector
        det = CardImpactDetector(self.db)
        played = [{"card_id": "X1", "name": "X1", "cost": 4, "type": "MINION", "races": ["DEMON"], "started_in_deck": False},
                  {"card_id": "X2", "name": "X2", "cost": 4, "type": "MINION", "races": ["DEMON"], "started_in_deck": True}]
        dead = [{"card_id": "D1", "name": "D1", "cost": 2, "has_deathrattle": True}, {"card_id": "D2", "name": "D2", "cost": 2}]
        st = {"turn": 3, "player": {"cards_played": played, "dead_minions": dead, "spells_cast": []},
              "opponent": {"played_cards": [{"card_id": "O1", "name": "O1", "cost": 1, "count": 1}]}}
        ids = lambda cid: [c["card_id"] for c in det.detect_impact(cid, st)["cards"]]
        self.assertEqual(ids("GDB_128"), ["X1"])         # Archimonde: demons that didn't start in deck
        self.assertEqual(ids("CORE_ICC_098"), ["D1"])    # Tomb Lurker: deathrattle minions that died
        self.assertEqual(ids("ETC_074"), ["O1"])         # Mixtape: opponent's played cards
        self.assertIsNone(det.detect_impact("ETC_074", st, is_friendly=False))
        st["player"]["cards_discarded"] = [{"card_id": "M1", "name": "M1", "cost": 1, "type": "MINION"},
                                           {"card_id": "S1", "name": "S1", "cost": 1, "type": "SPELL"}]
        self.assertEqual(ids("UNG_830"), ["M1"])                 # Cruel Dinomancer: minions only
        self.assertEqual(sorted(ids("OG_121")), ["M1", "S1"])    # Cho'gall: every discarded card


class MetaArchetypeMergeTests(unittest.TestCase):
    @staticmethod
    def _deck(name, games, wins, ids, cls="MAGE"):
        cards = [{"card_id": c, "name": c, "count": 2, "cost": i, "rarity": "COMMON"} for i, c in enumerate(ids)]
        return {"name": name, "hero_class": cls, "format": "STANDARD", "total_games": games,
                "total_wins": wins, "winrate": round(wins * 100 / games, 1), "cards": cards}

    def test_near_identical_lists_merge(self):
        from src.meta.live_meta import LiveMetaClient
        base = [f"C{i}" for i in range(15)]
        a = self._deck("Spell Mage", 30, 18, base)
        b = self._deck("Spell Mage", 10, 4, base[:13] + ["X1", "X2"])
        c = self._deck("Spell Mage", 8, 4, [f"D{i}" for i in range(15)])
        d = self._deck("Spell Mage", 5, 3, base, cls="PRIEST")
        out = LiveMetaClient._merge_archetypes([b, c, a, d])
        mage = [x for x in out if x["hero_class"] == "MAGE"]
        self.assertEqual(len(mage), 2)
        top = max(mage, key=lambda x: x["total_games"])
        self.assertEqual((top["total_games"], top["total_wins"], top["variants"]), (40, 22, 2))
        self.assertEqual(top["winrate"], 55.0)
        other = [x for x in mage if x is not top][0]
        self.assertNotEqual(other["name"], top["name"])  # duplicate name disambiguated
        self.assertEqual(len([x for x in out if x["hero_class"] == "PRIEST"]), 1)


class DuosModeTests(unittest.TestCase):
    def test_duos_keeps_real_opponent_and_counts_as_brawl(self):
        from src.engine.game_state import GameState
        from src.parsers.power_parser import PowerParser

        class _DB:
            def get_by_id(self, cid):
                return None

            def __getattr__(self, name):
                return lambda *a, **k: None

        gs = GameState(_DB())
        parser = PowerParser(gs, _DB())
        G = "D 16:08:43.7408399 GameState.DebugPrintGame() - "
        P = "D 16:08:43.7408399 PowerTaskList.DebugPrintPower() -         "
        for ln in [G + "GameType=GT_HEARTHSTONE_DUOS_RANDOMS", G + "FormatType=FT_WILD",
                   G + "PlayerID=2, PlayerName=Me#1234", G + "PlayerID=4, PlayerName=UNKNOWN HUMAN PLAYER",
                   P + "Player EntityID=5 PlayerID=2 GameAccountId=[hi=1 lo=12345]"]:
            parser.parse_line(ln)
        self.assertEqual((gs.friendly_id, gs.opponent_id), (2, 4))  # teammate (1) must not become the opponent
        self.assertEqual(gs.game_mode, "TAVERN_BRAWL")
        self.assertNotEqual(gs.game_format, "WILD")

    def test_duos_local_player_can_be_pid3(self):
        from src.engine.game_state import GameState
        from src.parsers.power_parser import PowerParser

        class _DB:
            def get_by_id(self, cid):
                return None

            def __getattr__(self, name):
                return lambda *a, **k: None

        gs = GameState(_DB())
        parser = PowerParser(gs, _DB())
        G = "D 17:06:27.1917780 GameState.DebugPrintGame() - "
        for ln in [G + "GameType=GT_HEARTHSTONE_DUOS_RANDOMS",
                   G + "PlayerID=1, PlayerName=UNKNOWN HUMAN PLAYER", G + "PlayerID=3, PlayerName=Me#1234"]:
            parser.parse_line(ln)
        self.assertEqual((gs.friendly_id, gs.opponent_id), (3, 1))

    def test_opponent_choice_is_not_ours_when_we_are_player_1(self):
        from src.engine.game_state import GameState
        from src.parsers.power_parser import PowerParser

        class _DB:
            def get_by_id(self, cid):
                return None

            def __getattr__(self, name):
                return lambda *a, **k: None

        gs = GameState(_DB())
        parser = PowerParser(gs, _DB())
        G = "D 17:39:22.5948041 GameState.DebugPrintGame() - "
        C = "D 17:39:22.5948041 GameState.DebugPrintEntityChoices() - "
        for ln in [G + "PlayerID=1, PlayerName=Me#1234", G + "PlayerID=2, PlayerName=UNKNOWN HUMAN PLAYER",
                   C + "id=12 Player=Rival#2405 TaskList=378 ChoiceType=GENERAL CountMin=1 CountMax=1"]:
            parser.parse_line(ln)
        self.assertEqual(gs.friendly_id, 1)
        self.assertFalse(parser.in_discover_choices)  # "id=12" must not match friendly id 1
        parser.parse_line(C + "id=13 Player=Me#1234 TaskList=400 ChoiceType=GENERAL CountMin=1 CountMax=1")
        self.assertTrue(parser.in_discover_choices)
        parser.parse_line("D 17:39:30.0 GameState.DebugPrintEntitiesChosen() - id=13 Player=Me#1234 EntitiesCount=1")
        self.assertFalse(parser.in_discover_choices)

    def test_duos_result_uses_teams(self):
        from src.engine.game_state import GameState
        from src.parsers.power_parser import PowerParser

        class _DB:
            def get_by_id(self, cid):
                return None

            def __getattr__(self, name):
                return lambda *a, **k: None

        gs = GameState(_DB())
        parser = PowerParser(gs, _DB())
        results = []
        gs.record_match_result = lambda r, replay_board=None: results.append(r)
        gs.reset_deck_on_match_end = lambda *a, **k: None
        G = "D 16:08:43.7408399 GameState.DebugPrintGame() - "
        P = "D 16:09:00.0000000 GameState.DebugPrintPower() - "
        lines = [G + "GameType=GT_HEARTHSTONE_DUOS_RANDOMS",
                 G + "PlayerID=2, PlayerName=Me#1", G + "PlayerID=4, PlayerName=UNKNOWN HUMAN PLAYER"]
        for eid, ctrl in ((15, 1), (50, 3), (81, 2), (112, 4)):
            lines += [P + f"FULL_ENTITY - Creating ID={eid} CardID=", P + f"    tag=CONTROLLER value={ctrl}"]
        lines += [P + "TAG_CHANGE Entity=Mate#2 tag=2166 value=15", P + "TAG_CHANGE Entity=Foe#3 tag=2166 value=50",
                  P + "TAG_CHANGE Entity=Foe2#4 tag=2166 value=112",
                  P + "TAG_CHANGE Entity=Mate#2 tag=PLAYSTATE value=LOST",
                  P + "TAG_CHANGE Entity=Foe#3 tag=PLAYSTATE value=WON"]
        for ln in lines:
            parser.parse_line(ln)
        self.assertEqual(results, ["LOST"])  # teammate lost -> our team lost
        self.assertEqual(gs.opponent_name, "Foe2")


class ShareAndPackTests(unittest.TestCase):
    def test_share_payload_strips_names_and_seed(self):
        from src.engine.replay_recorder import ReplayRecorder
        d = tempfile.mkdtemp()
        rec = ReplayRecorder(d)
        data = {"id": "rpl_x", "game_seed": "123", "frames": [{"step": 0, "summary": "x"}],
                "player": {"name": "Me", "hero_class": "MAGE", "deckstring": "AAE"},
                "opponent": {"name": "Them#1", "hero_class": "ROGUE"}}
        with open(os.path.join(d, "rpl_x.json"), "w", encoding="utf-8") as f:
            json.dump(data, f)
        out = rec.build_share_payload("rpl_x")
        blob = json.dumps(out)
        self.assertNotIn("Them", blob)
        self.assertNotIn('"Me"', blob)
        self.assertNotIn("game_seed", out)
        self.assertEqual(out["player"]["hero_class"], "MAGE")

    def test_pack_advice_prefers_sets_with_missing_cards(self):
        from src.engine.pack_advisor import build_pack_advice
        cards = {}
        for setname in ("BE", "CATACLYSM"):
            for i in range(120):
                rar = ["COMMON", "RARE", "EPIC", "LEGENDARY"][i % 4]
                cid = f"{setname}_{i}"
                cards[cid] = {"id": cid, "set": setname, "rarity": rar, "collectible": True}

        class _DB:
            cards_by_id = cards

        owned = {cid: (1 if c["rarity"] == "LEGENDARY" else 2) for cid, c in cards.items() if c["set"] == "BE"}
        res = build_pack_advice(_DB(), lambda cid: owned.get(cid, 0), standard_only=True)
        self.assertEqual(res["rows"][0]["set"], "CATACLYSM")
        be = [r for r in res["rows"] if r["set"] == "BE"][0]
        self.assertEqual(be["expected_new_cards"], 0)
        self.assertLess(be["expected_value"], res["rows"][0]["expected_value"])


class GraveyardPoolTests(unittest.TestCase):
    def test_memoriam_manifest_only_highest_cost_undead(self):
        from src.engine.card_impact import CardImpactDetector
        cards = {"TIME_616": {"id": "TIME_616", "type": "SPELL",
                              "text": "Summon the highest Cost friendly Undead that died this game."}}

        class _DB:
            def get_by_id(self, cid):
                return cards.get(cid)

        dead = [
            {"card_id": "A", "name": "Arrow Retriever", "cost": 2, "races": ["BEAST"]},
            {"card_id": "T", "name": "Thal'ena", "cost": 4, "races": ["UNDEAD"]},
            {"card_id": "P", "name": "Pterrordax", "cost": 5, "races": ["UNDEAD", "BEAST"]},
            {"card_id": "P", "name": "Pterrordax", "cost": 5, "races": ["UNDEAD", "BEAST"]},
            {"card_id": "O", "name": "Onyxia's Wing", "cost": 1, "races": []},
        ]
        res = CardImpactDetector(_DB()).detect_impact("TIME_616", {"player": {"dead_minions": dead}})
        ids = [c["card_id"] for c in res["cards"]]
        self.assertEqual(ids, ["P"])


class BrawlSupportTests(unittest.TestCase):
    def _gs(self):
        from src.engine.game_state import GameState

        class _DB:
            def get_by_id(self, cid):
                return None

            def __getattr__(self, name):
                return lambda *a, **k: None

        return GameState(_DB())

    def test_leaving_brawl_restores_constructed_deck(self):
        gs = self._gs()
        gs.deck_name = "My Rogue"
        gs.deck_id = "42"
        gs.initial_deck = {"A": 2, "B": 1}
        gs.remaining_deck = {"A": 1}
        gs.game_mode = "RANKED"
        gs.set_screen_mode("TAVERN_BRAWL")
        gs.set_game_type("GT_HEARTHSTONE_DUOS_RANDOMS")
        self.assertTrue(gs.is_brawl)
        gs.initial_deck["INFESTATION"] = 1  # leftovers from the brawl game
        gs.game_status = "MATCH_OVER"
        gs.set_screen_mode("HUB")
        gs.set_screen_mode("COLLECTIONMANAGER")
        self.assertFalse(gs.is_brawl)
        self.assertFalse(gs.is_duos)
        self.assertIsNone(gs.get_brawl_support())
        self.assertEqual(gs.deck_name, "My Rogue")
        self.assertEqual(gs.deck_id, "42")
        self.assertEqual(gs.remaining_deck, {"A": 2, "B": 1})

    def test_brawl_kept_inside_brawl_screens(self):
        gs = self._gs()
        gs.set_game_type("GT_TAVERNBRAWL")
        gs.game_status = "MATCH_OVER"
        gs.set_screen_mode("TAVERN_BRAWL")
        self.assertTrue(gs.is_brawl)
        gs.game_status = "IN_GAME"
        gs.set_screen_mode("GAMEPLAY")
        self.assertTrue(gs.is_brawl)

    def test_godfrey_overdraw_is_not_burned(self):
        gs = self._gs()
        gs.record_overdrawn_card("X1", is_friendly=True)
        gs.record_overdrawn_card("X2", is_friendly=True)
        gs.has_godfrey = True
        gs.note_godfrey_return(True)
        od = gs.to_dict()["player"]["counters"]["overdrawn"]
        self.assertTrue(od["godfrey"])
        self.assertEqual((od["count"], od["returned"]), (2, 1))

    def test_levels(self):
        gs = self._gs()
        self.assertIsNone(gs.get_brawl_support())  # not a Brawl
        gs.set_game_type("GT_TAVERNBRAWL")
        self.assertEqual(gs.get_brawl_support()["level"], "PARTIAL")  # random / unknown deck
        gs.is_dynamic_deck = False
        gs.initial_deck = {"A": 2, "B": 28}
        self.assertEqual(gs.get_brawl_support()["level"], "FULL")
        gs.brawl_extra_players = True
        self.assertEqual(gs.get_brawl_support()["reason"], "multi")
        gs.brawl_extra_players = False
        for _ in range(3):
            gs.note_brawl_deck_sync(False)
        self.assertEqual(gs.get_brawl_support()["reason"], "desync")
        self.assertEqual(gs.get_brawl_support("always")["level"], "FULL")
        self.assertEqual(gs.get_brawl_support("off")["level"], "OFF")
        gs.set_game_type("GT_TB_1P_VS_AI")
        self.assertEqual(gs.get_brawl_support()["reason"], "vs_ai")
        gs.set_game_type("GT_HEARTHSTONE_DUOS_RANDOMS")
        self.assertEqual(gs.get_brawl_support()["reason"], "duos")


class GameResetTests(unittest.TestCase):
    def test_game_reset_does_not_inherit_open_block_creator(self):
        from src.engine.game_state import GameState
        from src.parsers.power_parser import PowerParser

        class _DB:
            def get_by_id(self, cid):
                return {"id": cid, "name": "Tentacle Lash", "type": "MINION"} if cid == "BE_771" else None

            def __getattr__(self, name):
                return lambda *a, **k: None

        gs = GameState(_DB())
        parser = PowerParser(gs, _DB())
        P = "D 17:01:49.1555578 GameState.DebugPrintPower() - "
        for ln in [
            P + "BLOCK_START BlockType=TRIGGER Entity=[entityName=Tentacle Lash id=18 zone=PLAY zonePos=0 cardId=BE_771 player=1] EffectCardId=x EffectIndex=0 Target=0 SubOption=-1 ",
            P + "BLOCK_START BlockType=GAME_RESET Entity=0 EffectCardId=x EffectIndex=0 Target=0 SubOption=-1 ",
            P + "    RESET_GAME",
            P + "    FULL_ENTITY - Creating ID=134 CardID=",
            P + "        tag=ZONE value=HAND",
            P + "        tag=CONTROLLER value=4",
            P + "BLOCK_END",
        ]:
            parser.parse_line(ln)
        self.assertFalse(parser.entities.get(134, {}).get("creator_cid"))


class RedditMonitorTests(unittest.TestCase):
    def test_classify_flatten_and_report(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
        import reddit_monitor as rm
        self.assertEqual(rm.classify("It crashes when I open stats"), "bug")
        self.assertEqual(rm.classify("Would be nice to have arena support"), "feature")
        self.assertEqual(rm.classify("Is this against Blizzard ToS?"), "concern")
        self.assertEqual(rm.classify("How do I move the overlay?"), "question")
        self.assertEqual(rm.classify("Looks great, thanks!"), "other")
        tree = [{"kind": "t1", "data": {"name": "t1_a", "author": "u1", "body": "bug here", "score": 3, "permalink": "/x",
                 "replies": {"data": {"children": [{"kind": "t1", "data": {"name": "t1_b", "author": "u2", "body": "me too?", "score": 1, "permalink": "/y", "replies": ""}},
                                                    {"kind": "more", "data": {}}]}}}}]
        flat = rm.flatten_comments(tree)
        self.assertEqual([c["id"] for c in flat], ["t1_a", "t1_b"])
        post = {"title": "T", "permalink": "https://r/x", "score": 5, "num_comments": 2}
        md = rm.build_report([{"post": post, "new_comments": flat}], [], 0)
        self.assertIn("Bug reports", md)
        self.assertIn("u/u2", md)


if __name__ == "__main__":
    unittest.main()
