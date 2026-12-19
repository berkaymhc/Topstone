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

    def test_anonymous_id_persisted_on_first_init(self):
        from src.engine.telemetry import TelemetryManager
        d = tempfile.mkdtemp()
        qf = os.path.join(d, "q.json")
        cf = os.path.join(d, "c.json")
        tm1 = TelemetryManager(queue_file=qf, config_path=cf)
        self.assertTrue(os.path.exists(qf))
        tm2 = TelemetryManager(queue_file=qf, config_path=cf)
        self.assertEqual(tm1.get_status()["anonymous_id"], tm2.get_status()["anonymous_id"])

    def test_dev_mode_telemetry_off_by_default(self):
        from unittest import mock
        from src.engine.telemetry import TelemetryManager
        d = tempfile.mkdtemp()
        qf = os.path.join(d, "q.json")
        cf = os.path.join(d, "c.json")
        tm = TelemetryManager(queue_file=qf, config_path=cf)
        with mock.patch("src.engine.telemetry.is_frozen", return_value=False):
            self.assertFalse(tm.is_enabled())
        with mock.patch("src.engine.telemetry.is_frozen", return_value=True):
            self.assertTrue(tm.is_enabled())
        tm.set_enabled(True)
        with mock.patch("src.engine.telemetry.is_frozen", return_value=False):
            self.assertTrue(tm.is_enabled())
        tm.set_enabled(False)
        with mock.patch("src.engine.telemetry.is_frozen", return_value=True):
            self.assertFalse(tm.is_enabled())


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


class StandardCounterTests(unittest.TestCase):
    """Counters added from the Standard coverage report (Muradin, Infest the Scullery, Techysaurus,
    Aessina, Ysondre) and created cards put on the bottom of the deck (Imp Gang Stooge)."""
    P = "D 10:00:00.0000000 GameState.DebugPrintPower() - "
    PTL = "D 10:00:00.0000000 PowerTaskList.DebugPrintPower() - "
    CARDS = {
        "CATA_568": {"id": "CATA_568", "type": "SPELL", "name": "Muradin's Last Stand", "cost": 6,
                     "text": "Draw 2 cards. Costs (1) less for each time a friendly character attacked this game."},
        "JAIL_200": {"id": "JAIL_200", "type": "SPELL", "name": "Infest the Scullery", "cost": 3,
                     "text": "Summon two random 2-Cost minions. <i>(Improved by your hero attacks this game.)</i>"},
        "DINO_409": {"id": "DINO_409", "type": "MINION", "name": "Techysaurus", "cost": 8,
                     "text": "<b>Taunt</b>. Costs (1) less for each card you played this game that didn't start in your deck."},
        "EDR_430": {"id": "EDR_430", "type": "MINION", "name": "Aessina", "cost": 9,
                    "text": "<b>Battlecry:</b> If 20 friendly minions have died this game, deal 20 damage."},
        "EDR_465": {"id": "EDR_465", "type": "MINION", "name": "Ysondre", "cost": 6,
                    "text": "<b>Taunt</b>. <b>Deathrattle:</b> Summon a random Dragon for each time Ysondre has died this game."},
        "JAIL_399": {"id": "JAIL_399", "type": "MINION", "name": "Imp Gang Stooge", "cost": 3,
                     "text": "<b>Taunt</b>. <b>Deathrattle:</b> Put two 8/8 Demons on the bottom of your deck."},
        "JAIL_399t": {"id": "JAIL_399t", "type": "MINION", "name": "Demon", "cost": 8, "text": ""},
        "SHUF": {"id": "SHUF", "type": "SPELL", "name": "Shuffler", "cost": 1, "text": "Shuffle a Bomb into your deck."},
        "BOMB": {"id": "BOMB", "type": "SPELL", "name": "Bomb", "cost": 5, "text": ""},
        "M1": {"id": "M1", "type": "MINION", "name": "Wisp", "cost": 0, "text": ""},
    }

    def _make(self):
        from src.engine.game_state import GameState
        from src.parsers.power_parser import PowerParser
        cards = self.CARDS

        class _DB:
            cards_by_id = cards

            def get_by_id(self, cid):
                return cards.get(cid)

            def __getattr__(self, name):
                return lambda *a, **k: None

        gs = GameState(_DB())
        gs.friendly_id, gs.opponent_id = 1, 2
        return gs, PowerParser(gs, _DB())

    def test_attacks_counted_once_and_hero_separately(self):
        gs, parser = self._make()
        parser.hero_entity_to_player[64] = 1
        gs.initial_deck = {"CATA_568": 1, "JAIL_200": 1}
        minion = "[entityName=Wisp id=20 zone=PLAY zonePos=1 cardId=M1 player=1]"
        hero = "[entityName=Hero id=64 zone=PLAY zonePos=0 cardId=HERO_01 player=1]"
        enemy = "[entityName=Wisp id=30 zone=PLAY zonePos=1 cardId=M1 player=2]"
        for pfx in (self.P, self.PTL):  # PowerTaskList repeats every attack: must not double count
            for e in (minion, hero, enemy):
                parser.parse_line(pfx + "TAG_CHANGE Entity=" + e + " tag=ATTACKING value=1 ")
                parser.parse_line(pfx + "TAG_CHANGE Entity=" + e + " tag=ATTACKING value=0 ")
        pack = gs.to_dict()["player"]["counters"]["pack"]
        self.assertEqual((pack.get("attacks"), pack.get("hero_attacks")), (2, 1))
        self.assertEqual(gs.player_tags[False].get("TOPSTONE_ATTACKS"), 1)

    def test_derived_counters_and_aessina(self):
        gs, _ = self._make()
        gs.initial_deck = {"DINO_409": 1, "EDR_430": 1, "EDR_465": 1}
        gs.record_friendly_card_played(1, "DINO_409")
        gs.record_friendly_card_played(2, "M1", created=True)
        gs.record_friendly_card_played(3, "M1", created=True)
        gs.friendly_dead_minions.append({"card_id": "EDR_465"})
        gs.set_player_tag(True, "NUM_FRIENDLY_MINIONS_THAT_DIED_THIS_GAME", 4)
        pack = gs.to_dict()["player"]["counters"]["pack"]
        self.assertEqual(pack.get("played_created"), 2)
        self.assertEqual(pack.get("ysondre_deaths"), 1)
        self.assertEqual(pack.get("minions_died"), 4)  # Aessina: "20 friendly minions have died"

    def test_put_on_bottom_vs_shuffle(self):
        gs, parser = self._make()
        P = self.P
        stooge = "[entityName=Imp Gang Stooge id=40 zone=GRAVEYARD zonePos=0 cardId=JAIL_399 player=1]"
        shuf = "[entityName=Shuffler id=41 zone=PLAY zonePos=0 cardId=SHUF player=1]"
        parser.entities[40] = {"id": 40, "card_id": "JAIL_399", "zone": "GRAVEYARD", "controller": 1}
        parser.entities[41] = {"id": 41, "card_id": "SHUF", "zone": "PLAY", "controller": 1}
        gs.turn = 5
        for ln in [
            "BLOCK_START BlockType=DEATHS Entity=" + stooge + " EffectCardId=x EffectIndex=0 Target=0 SubOption=-1",
            "    FULL_ENTITY - Creating ID=90 CardID=JAIL_399t", "        tag=CONTROLLER value=1", "        tag=ZONE value=SETASIDE",
            "    TAG_CHANGE Entity=[entityName=Demon id=90 zone=SETASIDE zonePos=0 cardId=JAIL_399t player=1] tag=ZONE value=DECK ",
            "BLOCK_END",
        ]:
            parser.parse_line(P + ln)
        self.assertEqual(gs.deck_bottom, {90: "JAIL_399t"})
        for ln in [
            "BLOCK_START BlockType=POWER Entity=" + shuf + " EffectCardId=x EffectIndex=0 Target=0 SubOption=-1",
            "    FULL_ENTITY - Creating ID=91 CardID=BOMB", "        tag=CONTROLLER value=1", "        tag=ZONE value=SETASIDE",
            "    TAG_CHANGE Entity=[entityName=Bomb id=91 zone=SETASIDE zonePos=0 cardId=BOMB player=1] tag=ZONE value=DECK ",
            "BLOCK_END",
        ]:
            parser.parse_line(P + ln)
        self.assertEqual(gs.deck_bottom, {})  # a shuffle can land below it: no longer surely last
        self.assertEqual(gs.deck_created_cards, {"JAIL_399t": 1, "BOMB": 1})


class CoverageReportTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        import coverage_report as cr
        self.cr = cr

    def test_relevance_and_kind(self):
        cr = self.cr
        t = cr.clean_text("Discover a copy of another spell you've cast this game.")
        self.assertEqual(cr.relevant_mechanics(t), ["spells cast"])
        self.assertEqual(cr.classify_kind(t), "POOL")
        t = cr.clean_text("Costs (1) less for each friendly minion that died this game.")
        self.assertIn("minions died", cr.relevant_mechanics(t))
        self.assertEqual(cr.classify_kind(t), "COUNTER")
        self.assertEqual(cr.relevant_mechanics(cr.clean_text("<b>Taunt</b>. Deal 3 damage.")), [])

    def test_id_in_source(self):
        cr = self.cr
        lits = {"TIME_005", "BE_153"}
        self.assertTrue(cr.id_in_source("TIME_005t1", lits))
        self.assertTrue(cr.id_in_source("CORE_BE_153", lits))
        self.assertFalse(cr.id_in_source("TIME_0050", lits))
        self.assertFalse(cr.id_in_source("TIME_006", lits))


class WildCounterTests(unittest.TestCase):
    CARDS = {
        "TR": {"id": "TR", "type": "MINION", "name": "Treant", "races": ["ALL"], "collectible": False},
        "SP": {"id": "SP", "type": "SPELL", "name": "Smite", "spellSchool": "HOLY", "cost": 1},
        "HERO_01": {"id": "HERO_01", "type": "HERO", "name": "Hero"},
        "FIRE": {"id": "FIRE", "type": "SPELL", "name": "Fireball", "cardClass": "MAGE", "cost": 4},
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

    def test_summons_treants_and_excavate_once(self):
        gs, parser = self._make()
        gs.card_db = parser.card_db
        for ln in ["FULL_ENTITY - Creating ID=60 CardID=TR",
                   "        tag=CONTROLLER value=1", "        tag=ZONE value=PLAY"]:
            parser.parse_line(self.P + ln)
        for ln in ["FULL_ENTITY - Creating ID=60 CardID=TR", "        tag=ZONE value=PLAY"]:
            parser.parse_line(self.P + ln)
        self.assertEqual(len(gs.friendly_summoned), 1)
        self.assertEqual(gs._derived_counter_tags(True)["TOPSTONE_TREANTS_SUMMONED"], 1)
        self.assertEqual(gs._derived_counter_tags(True)["TOPSTONE_TOTEMS"], 1)
        # the friendly player entity line (a GameEntity line is never ours)
        parser.friendly_tag = "Me#1234"
        tag = "TAG_CHANGE Entity=Me#1234 tag=CURRENT_EXCAVATE_TIER value=3"
        gs.update_excavate_tier(1, True)
        gs.update_excavate_tier(1, True)
        gs.update_excavate_tier(2, True)
        self.assertEqual(gs.player_tags[True]["TOPSTONE_EXCAVATES"], 2)
        parser.parse_line("D 10:00:00.0 PowerTaskList.DebugPrintPower() - " + tag)  # PTL repeats GS: ignored
        self.assertEqual(gs.player_tags[True]["TOPSTONE_EXCAVATES"], 2)
        parser.parse_line(self.P + tag)
        self.assertEqual(gs.player_tags[True]["TOPSTONE_EXCAVATES"], 3)

    def test_spell_history_and_bottom_return(self):
        gs, _ = self._make()
        gs.record_friendly_spell_cast(5, "SP", turn=2, target_friendly=True)
        gs.record_friendly_spell_cast(5, "SP", turn=2, target_friendly=True)  # same entity: deduped
        gs.record_friendly_spell_cast(6, "SP", turn=3)
        self.assertEqual([s["target_friendly"] for s in gs.friendly_spells_cast], [True, False])
        self.assertEqual(gs.friendly_spells_cast[1]["seq"], 2)
        d = gs._derived_counter_tags(True)
        self.assertEqual((d["TOPSTONE_HOLY_SPELLS"], d["TOPSTONE_SPELL_SCHOOLS"]), (2, 1))
        gs.card_returned_to_deck("SP", entity_id=9, to_bottom=True)
        self.assertEqual(gs.deck_bottom, {9: "SP"})
        gs.add_player_counter(True, "TOPSTONE_SELF_DAMAGE", 3)
        self.assertEqual(gs.player_tags[True]["TOPSTONE_SELF_DAMAGE"], 3)

    def test_other_class_added_counts_once(self):
        gs, _ = self._make()
        gs.friendly_card_added_to_hand(70, "FIRE")
        gs.update_entity_card(70, "FIRE")
        gs.friendly_card_added_to_hand(70, "FIRE")
        self.assertEqual(gs.player_tags[True]["TOPSTONE_OTHER_CLASS_ADDED"], 1)


# ---------------------------------------------------------------------------------------------
# Review-fix regression tests: Power.log counters (GS/PTL interleaving, reset blocks, hover pools)
# ---------------------------------------------------------------------------------------------
_REVIEW_CARDS = {
    "M1": {"id": "M1", "type": "MINION", "name": "Wisp", "cost": 1, "attack": 1, "health": 1, "text": ""},
    "M2": {"id": "M2", "type": "MINION", "name": "Enemy Wisp", "cost": 1, "attack": 1, "health": 1, "text": ""},
    "HERO_01": {"id": "HERO_01", "type": "HERO", "name": "Hero"},
    "LOC": {"id": "LOC", "type": "LOCATION", "name": "Place", "cost": 1},
    "HP": {"id": "HP", "type": "HERO_POWER", "name": "Power", "cost": 2},
    "FIRE": {"id": "FIRE", "type": "SPELL", "name": "Fireball", "cardClass": "MAGE", "cost": 4},
    "DISC": {"id": "DISC", "type": "MINION", "name": "Discoverer", "cost": 2, "mechanics": ["DISCOVER"],
             "text": "<b>Battlecry:</b> <b>Discover</b> a card."},
    "CHOOSE": {"id": "CHOOSE", "type": "MINION", "name": "Chooser", "cost": 2, "mechanics": ["CHOOSE_ONE"],
               "text": "<b>Choose One -</b> Draw a card; or gain 2 Armor."},
    "SC_753": {"id": "SC_753", "type": "SPELL", "name": "Photon Cannon", "cost": 2,
               "text": "Deal $3 damage.\nIf this kills a minion, your Protoss minions cost (1) less this game."},
    "SC_754": {"id": "SC_754", "type": "HERO", "name": "Artanis", "cost": 7, "cardClass": "NEUTRAL",
               "text": "[x]<b>Battlecry:</b> Summon two\n3/4 Zealots with <b>Charge</b>.\nYour Protoss minions cost\n(2) less this game."},
    "SC_764": {"id": "SC_764", "type": "MINION", "name": "Protoss Dude", "cost": 2, "cardClass": "PRIEST",
               "text": "<b>Lifesteal</b>. <b>Deathrattle:</b>\nYour Protoss minions cost (1) less this game."},
    "SC_700": {"id": "SC_700", "type": "SPELL", "name": "Protoss Spell", "cost": 1},
    "BT_020": {"id": "BT_020", "type": "MINION", "name": "Aldor Attendant", "cost": 1, "cardClass": "PALADIN",
               "text": "<b>Battlecry:</b> Reduce the Cost\xa0of your Librams by\xa0(1) this game."},
    "BT_026": {"id": "BT_026", "type": "MINION", "name": "Aldor Truthseeker", "cost": 5, "cardClass": "PALADIN",
               "text": "<b>Taunt</b>. <b>Battlecry:</b> Reduce the Cost of your Librams by (2) this game."},
    "GDB_721": {"id": "GDB_721", "type": "MINION", "name": "Libram Dude", "cost": 4, "cardClass": "PALADIN",
                "text": "<b>Divine Shield</b>. <b>Battlecry and Deathrattle:</b> Reduce the Cost of your Librams by (1) this game."},
    "GDB_726": {"id": "GDB_726", "type": "WEAPON", "name": "Starslicer", "cost": 3, "cardClass": "PALADIN",
                "text": "<b>Battlecry and Deathrattle:</b> Reduce the Cost of your Librams by (1)\nthis game."},
    "BT_334": {"id": "BT_334", "type": "MINION", "name": "Lady Liadrin", "cost": 7, "cardClass": "PALADIN",
               "text": "[x]<b>Battlecry:</b> Add a copy of\neach spell you cast on\nfriendly characters this\ngame to your hand."},
    "VAC_519": {"id": "VAC_519", "type": "MINION", "name": "Mistah Vistah", "cost": 5, "cardClass": "DRUID",
                "text": "[x]<b>Mage Tourist</b>\n<b>Battlecry:</b> In 3 turns, replay\nevery spell you've cast\n\xa0\xa0between now and then."},
    "TSC_908": {"id": "TSC_908", "type": "MINION", "name": "Sir Finley", "cost": 1, "cardClass": "NEUTRAL",
                "text": "[x]<b>Battlecry:</b> Swap your\nhand with the bottom of\nyour deck."},
    "TIME_730": {"id": "TIME_730", "type": "MINION", "name": "Kaldorei Cultivator", "cost": 2, "cardClass": "DRUID",
                 "mechanics": ["DISCOVER"],
                 "text": "[x]<b>Battlecry:</b> <b>Discover</b> 2 Beasts.\nPut them on the bottom of\nyour deck with +5/+5."},
    "BEAST": {"id": "BEAST", "type": "MINION", "name": "Beast", "cost": 3, "text": ""},
    "WW_387": {"id": "WW_387", "type": "MINION", "name": "Cost Reducer", "cost": 6,
               "text": "<b>Taunt</b>\nCosts (1) less for each\n1-Cost card you've played this game."},
    "PAL": {"id": "PAL", "type": "MINION", "name": "Paladin Guy", "cost": 2, "cardClass": "PALADIN"},
    "DUAL": {"id": "DUAL", "type": "MINION", "name": "Dual Guy", "cost": 2, "cardClass": "NEUTRAL", "classes": ["MAGE", "PALADIN"]},
    "FELSP": {"id": "FELSP", "type": "SPELL", "name": "Fel Spell", "cost": 1, "spellSchool": "FEL"},
    "SECRET": {"id": "SECRET", "type": "SPELL", "name": "A Secret", "cost": 1, "mechanics": ["SECRET"]},
    "OUTC": {"id": "OUTC", "type": "MINION", "name": "Outcaster", "cost": 2, "mechanics": ["OUTCAST"]},
    "DRAG": {"id": "DRAG", "type": "MINION", "name": "Dragon", "cost": 5, "races": ["DRAGON"]},
    "ONY_005": {"id": "ONY_005", "type": "MINION", "name": "Onyxia's Pal", "cost": 8, "races": ["DRAGON"]},
    "ALLMIN": {"id": "ALLMIN", "type": "MINION", "name": "Amalgam", "cost": 3, "races": ["ALL"]},
    "SCH_612t": {"id": "SCH_612t", "type": "MINION", "name": "Treant", "cost": 1},
    "TTN_401": {"id": "TTN_401", "type": "MINION", "name": "Astral Automaton", "cost": 1},
    "SW_075": {"id": "SW_075", "type": "MINION", "name": "Elwynn Boar", "cost": 1},
    "DISCARDME": {"id": "DISCARDME", "type": "MINION", "name": "Discardable", "cost": 1},
}

_REVIEW_TEXTS = {  # real card texts (data/cards_all.json) for the counter-regex regressions
    "BT_427": "Draw a card for each friendly minion that died this turn. <i>(0)</i>",
    "EX1_190": "<b>Battlecry:</b> Summon all friendly minions that died\xa0this turn.",
    "SW_065": "[x]<b>Battlecry:</b> <b>Discover</b> a\nspell that didn't start\nin your deck.",
    "DINO_409": "[x]<b>Taunt</b>. Costs (1) less for\neach card you played this\ngame that didn't start\nin your deck.",
    "DRG_109": "[x]Costs (1) less for each\ncard you've played this\ngame that didn't start\nin your deck.",
    "TTN_480": "[x]For each spell school\nyou have cast this game,\nsummon a 4/5 Vortex with\na random <b>Bonus Effect</b>. <i>(0)</i>",
    "VAC_945": "<b>Battlecry:</b> If you've taken\n8 damage on your turns, summon Ourobos.@\n<i>({0} left!)</i>@\n<i>(Ready!)</i>",
    "AV_145": "[x]<b>Battlecry:</b> If you have\ngained 15 or more Armor\nthis game, gain +3/+3\nand <b>Charge</b>.@ <i>({0} left!)</i>@ <i>(Ready!)</i>",
    "DAL_799": "<b>Rush</b>. <b>Battlecry:</b> If you've restored 5 Health this game, summon a copy of this.@ <i>({0} left!)</i>@ <i>(Ready!)</i>",
    "TRL_545": "[x]<b>Battlecry:</b> If you've restored\n10 Health this game, gain\n+4/+4 and <b>Taunt</b>.@ <i>({0} left!)</i>@ <i>(Ready!)</i>",
    "EDR_430": "<b>Battlecry:</b> If 20 friendly minions have died this game, deal 20 damage.",
}


class ReviewFixBase(unittest.TestCase):
    P = "D 10:00:00.0000000 GameState.DebugPrintPower() - "
    PTL = "D 10:00:00.0000000 PowerTaskList.DebugPrintPower() - "
    CH = "D 10:00:00.0000000 GameState.DebugPrintEntityChoices() - "
    SEND = "D 10:00:00.0000000 GameState.SendChoices() - "
    CHOSEN = "D 10:00:00.0000000 GameState.DebugPrintEntitiesChosen() - "
    ME = "Me#1234"
    OPP = "Opp#5678"

    def _make(self, cards=None):
        from src.engine.game_state import GameState
        from src.parsers.power_parser import PowerParser
        table = dict(_REVIEW_CARDS)
        table.update(cards or {})

        class _DB:
            cards_by_id = table

            def get_by_id(self, cid):
                return table.get(cid)

            def __getattr__(self, name):
                return lambda *a, **k: None

        gs = GameState(_DB())
        gs.friendly_id, gs.opponent_id = 1, 2
        gs.game_status = "IN_GAME"
        gs.mulligan_active = False
        gs.turn = 3
        gs.active_player_id = 1
        parser = PowerParser(gs, _DB())
        parser.friendly_tag = self.ME
        return gs, parser

    @staticmethod
    def ent(eid, cid, zone="PLAY", plr=1):
        return f"[entityName={cid} id={eid} zone={zone} zonePos=1 cardId={cid} player={plr}]"

    def feed(self, parser, lines, pfx=None):
        for ln in lines:
            parser.parse_line((pfx or self.P) + ln)

    def block(self, btype, entity, target="0", extra=""):
        return (f"BLOCK_START BlockType={btype} Entity={entity} EffectCardId=x EffectIndex=0 "
                f"Target={target} SubOption=-1 {extra}")

    def put(self, parser, eid, cid, zone, ctrl=1, ctype=None, **extra):
        info = _REVIEW_CARDS.get(cid) or {}
        parser.entities[eid] = dict({"id": eid, "card_id": cid, "zone": zone, "controller": ctrl,
                                     "card_type": ctype or info.get("type", ""), "name": info.get("name", cid)}, **extra)


class SelfDamageTests(ReviewFixBase):
    def test_gs_ptl_interleaving_and_armor(self):
        gs, parser = self._make()
        parser.hero_entity_to_player[64] = 1
        hero = self.ent(64, "HERO_01")

        def tag(pfx, name, v):
            parser.parse_line(pfx + f"TAG_CHANGE Entity={hero} tag={name} value={v} ")

        # PowerTaskList lags behind GameState: its stale values must never move ent["damage"] backwards
        for pfx, v in ((self.P, 5), (self.P, 10), (self.PTL, 5), (self.PTL, 10), (self.P, 12)):
            tag(pfx, "DAMAGE", v)
        self.assertEqual(gs.player_tags[True]["TOPSTONE_SELF_DAMAGE"], 12)
        self.assertEqual(parser.entities[64]["damage"], 12)

        # armor absorbed damage counts as damage taken (the first value only initialises the baseline)
        tag(self.P, "ARMOR", 5)
        tag(self.P, "ARMOR", 2)
        tag(self.PTL, "ARMOR", 2)
        self.assertEqual(gs.player_tags[True]["TOPSTONE_SELF_DAMAGE"], 15)
        tag(self.P, "ARMOR", 8)  # gaining armor is not damage
        self.assertEqual(gs.player_tags[True]["TOPSTONE_SELF_DAMAGE"], 15)

    def test_only_on_our_turn_and_not_in_reset_or_mulligan(self):
        gs, parser = self._make()
        parser.hero_entity_to_player[64] = 1
        hero = self.ent(64, "HERO_01")
        line = lambda name, v: self.P + f"TAG_CHANGE Entity={hero} tag={name} value={v} "
        parser.parse_line(line("ARMOR", 6))
        gs.active_player_id = 2  # opponent's turn: our damage/armor loss is not "on your turn"
        parser.parse_line(line("DAMAGE", 4))
        parser.parse_line(line("ARMOR", 1))
        self.assertEqual(gs.player_tags[True].get("TOPSTONE_SELF_DAMAGE", 0), 0)
        gs.active_player_id = 1
        gs.mulligan_active = True
        parser.parse_line(line("DAMAGE", 6))
        self.assertEqual(gs.player_tags[True].get("TOPSTONE_SELF_DAMAGE", 0), 0)
        gs.mulligan_active = False
        parser.parse_line(self.P + self.block("GAME_RESET", "0"))
        parser.parse_line(line("DAMAGE", 20))  # the state is only being re-sent
        parser.parse_line(line("ARMOR", 0))
        parser.parse_line(self.P + "BLOCK_END")
        self.assertEqual(gs.player_tags[True].get("TOPSTONE_SELF_DAMAGE", 0), 0)
        parser.parse_line(line("DAMAGE", 23))
        self.assertEqual(gs.player_tags[True]["TOPSTONE_SELF_DAMAGE"], 3)

    def test_enemy_hero_damage_is_not_ours(self):
        gs, parser = self._make()
        parser.hero_entity_to_player[65] = 2
        parser.parse_line(self.P + f"TAG_CHANGE Entity={self.ent(65, 'HERO_01', plr=2)} tag=DAMAGE value=7 ")
        self.assertEqual(gs.player_tags[True].get("TOPSTONE_SELF_DAMAGE", 0), 0)


class ExcavateTests(ReviewFixBase):
    def test_gs_ptl_dedup_and_wrap_counts_five(self):
        gs, parser = self._make()
        for v in (0, 1, 2, 3, 4, 0, 1):
            for pfx in (self.P, self.PTL):
                parser.parse_line(pfx + f"TAG_CHANGE Entity={self.ME} tag=CURRENT_EXCAVATE_TIER value={v}")
        self.assertEqual(gs.player_tags[True]["TOPSTONE_EXCAVATES"], 5)  # 1,2,3,4 and the new cycle's 1
        self.assertEqual(gs.friendly_excavate_tier, 1)

    def test_opponent_side_and_reset_block(self):
        gs, parser = self._make()
        parser.parse_line(self.P + f"TAG_CHANGE Entity={self.OPP} tag=CURRENT_EXCAVATE_TIER value=2")
        self.assertEqual(gs.opponent_excavate_tier, 2)
        self.assertEqual(gs.player_tags[False]["TOPSTONE_EXCAVATES"], 1)
        self.assertEqual(gs.player_tags.get(True, {}).get("TOPSTONE_EXCAVATES", 0), 0)
        parser.parse_line(self.P + self.block("GAME_RESET", "0"))
        parser.parse_line(self.P + f"TAG_CHANGE Entity={self.ME} tag=CURRENT_EXCAVATE_TIER value=3")
        parser.parse_line(self.P + "BLOCK_END")
        self.assertEqual(gs.player_tags.get(True, {}).get("TOPSTONE_EXCAVATES", 0), 0)

    def test_tiers_reset_between_games_and_modes(self):
        gs, _ = self._make()
        gs.update_excavate_tier(3, True)
        gs.update_excavate_tier(2, False)
        gs.reset_deck_on_match_end()
        self.assertEqual((gs.friendly_excavate_tier, gs.opponent_excavate_tier), (0, 0))
        gs.update_excavate_tier(3, True)
        gs.set_brawl_mode()
        self.assertEqual(gs.friendly_excavate_tier, 0)
        gs.update_excavate_tier(2, False)
        gs.set_battlegrounds_mode()
        self.assertEqual(gs.opponent_excavate_tier, 0)
        gs.update_excavate_tier(3, True)
        gs.reset_for_new_game()
        self.assertEqual(gs.friendly_excavate_tier, 0)


class PlagueTests(ReviewFixBase):
    PL = "TTN_450t"

    def _plagues(self, gs):
        return gs.player_tags[True].get("TOPSTONE_PLAGUES", 0)

    def test_full_entity_tag_change_and_hide_entity(self):
        gs, parser = self._make()
        # FULL_ENTITY: controller first, then zone / zone first, then controller
        self.feed(parser, ["FULL_ENTITY - Creating ID=80 CardID=" + self.PL,
                           "        tag=CONTROLLER value=2", "        tag=ZONE value=DECK"])
        self.assertEqual(self._plagues(gs), 1)
        self.feed(parser, ["FULL_ENTITY - Creating ID=81 CardID=" + self.PL,
                           "        tag=ZONE value=DECK", "        tag=CONTROLLER value=2"])
        self.assertEqual(self._plagues(gs), 2)
        # TAG_CHANGE: a plague moved into the opponent's deck
        self.feed(parser, ["TAG_CHANGE Entity=[entityName=Plague id=82 zone=SETASIDE zonePos=0 cardId=" + self.PL
                           + " player=2] tag=ZONE value=DECK "])
        self.assertEqual(self._plagues(gs), 3)
        # HIDE_ENTITY: a card of the opponent's hand goes back into the deck as a plague
        self.put(parser, 83, self.PL, "HAND", ctrl=2)
        self.feed(parser, ["HIDE_ENTITY - Entity=" + self.ent(83, self.PL, "HAND", 2) + " tag=ZONE value=DECK"])
        self.assertEqual(self._plagues(gs), 4)
        # the same plague again (and the PTL replay) is not counted twice
        self.feed(parser, ["TAG_CHANGE Entity=[entityName=Plague id=82 zone=DECK zonePos=0 cardId=" + self.PL
                           + " player=2] tag=ZONE value=DECK "])
        self.feed(parser, ["FULL_ENTITY - Creating ID=80 CardID=" + self.PL, "        tag=ZONE value=DECK"], self.PTL)
        self.assertEqual(self._plagues(gs), 4)

    def test_friendly_plagues_are_ignored(self):
        gs, parser = self._make()
        self.feed(parser, ["FULL_ENTITY - Creating ID=90 CardID=" + self.PL,
                           "        tag=CONTROLLER value=1", "        tag=ZONE value=DECK"])
        self.put(parser, 91, self.PL, "HAND", ctrl=1)
        self.feed(parser, ["HIDE_ENTITY - Entity=" + self.ent(91, self.PL, "HAND", 1) + " tag=ZONE value=DECK"])
        self.assertEqual(self._plagues(gs), 0)


class SecretsTriggeredTests(ReviewFixBase):
    def _count(self, gs):
        return gs.player_tags[True].get("TOPSTONE_SECRETS_TRIGGERED", 0)

    def test_trigger_keyword_secret_gs_only(self):
        gs, parser = self._make()
        sec = lambda eid, plr=1: self.ent(eid, "SECRET", "SECRET", plr)
        self.feed(parser, [self.block("TRIGGER", sec(100), extra="TriggerKeyword=SECRET"), "BLOCK_END"])
        self.assertEqual(self._count(gs), 1)
        self.feed(parser, [self.block("TRIGGER", sec(101), extra="TriggerKeyword=SECRET"), "BLOCK_END"], self.PTL)
        self.assertEqual(self._count(gs), 1)  # PowerTaskList only replays it
        self.feed(parser, [self.block("TRIGGER", sec(102), extra="TriggerKeyword=DEATHRATTLE"), "BLOCK_END",
                           self.block("DEATHS", sec(103)), "BLOCK_END",  # a secret that is merely destroyed
                           self.block("TRIGGER", sec(104, 2), extra="TriggerKeyword=SECRET"), "BLOCK_END"])  # opponent's
        self.assertEqual(self._count(gs), 1)
        self.feed(parser, [self.block("TRIGGER", sec(100), extra="TriggerKeyword=SECRET"), "BLOCK_END"])
        self.assertEqual(self._count(gs), 1)  # same secret entity: once

    def test_create_game_resets(self):
        gs, parser = self._make()
        sec = self.ent(100, "SECRET", "SECRET")
        self.feed(parser, [self.block("TRIGGER", sec, extra="TriggerKeyword=SECRET"), "BLOCK_END"])
        self.assertEqual(self._count(gs), 1)
        parser.parse_line("D 10:00:09.0000000 GameState.DebugPrintPower() - CREATE_GAME")
        self.assertEqual(parser.seen_triggered_secret_eids, set())
        self.assertEqual(self._count(gs), 0)
        gs.friendly_id, gs.opponent_id = 1, 2
        self.feed(parser, [self.block("TRIGGER", sec, extra="TriggerKeyword=SECRET"), "BLOCK_END"])
        self.assertEqual(self._count(gs), 1)


class DiscoveredTests(ReviewFixBase):
    def _choice(self, parser, cid, source_cid, player=None, kind="GENERAL", opts=((50, "M1"), (51, "M2"))):
        player = player or self.ME
        self.feed(parser, [f"id={cid} Player={player} TaskList=7 ChoiceType={kind} CountMin=1 CountMax=1"], self.CH)
        if source_cid:
            self.feed(parser, [f"  Source=[entityName=Src id=30 zone=PLAY zonePos=1 cardId={source_cid} player=1]"], self.CH)
        for i, (eid, c) in enumerate(opts):
            self.feed(parser, [f"  Entities[{i}]=[entityName={c} id={eid} zone=SETASIDE zonePos=0 cardId={c} player=1]"], self.CH)

    def _count(self, gs):
        return gs.player_tags[True].get("TOPSTONE_DISCOVERED", 0)

    def test_real_discover_counted_once_across_send_and_chosen(self):
        gs, parser = self._make()
        self._choice(parser, 5, "DISC")
        self.assertTrue(parser.in_discover_choices)
        self.feed(parser, ["id=5 ChoiceType=GENERAL"], self.SEND)
        self.feed(parser, ["id=5 Player=" + self.ME + " EntitiesCount=1"], self.CHOSEN)
        self.assertEqual(self._count(gs), 1)
        # a second resolution message of the same choice never counts again
        self.feed(parser, ["id=5 Player=" + self.ME + " EntitiesCount=1"], self.CHOSEN)
        self.assertEqual(self._count(gs), 1)

    def test_discover_option_flag_without_known_source(self):
        gs, parser = self._make()
        self.put(parser, 50, "M1", "SETASIDE", was_discover=True, is_created=True)
        self._choice(parser, 6, "")
        self.feed(parser, ["id=6 Player=" + self.ME + " EntitiesCount=1"], self.CHOSEN)
        self.assertEqual(self._count(gs), 1)

    def test_non_discover_general_choice_is_ignored(self):
        gs, parser = self._make()
        self._choice(parser, 7, "CHOOSE")
        self.feed(parser, ["id=7 ChoiceType=GENERAL"], self.SEND)
        self.feed(parser, ["id=7 Player=" + self.ME + " EntitiesCount=1"], self.CHOSEN)
        self.assertEqual(self._count(gs), 0)

    def test_opponent_choice_header_does_not_cancel_ours(self):
        gs, parser = self._make()
        self._choice(parser, 9, "DISC")
        self.feed(parser, [f"id=10 Player={self.OPP} TaskList=3 ChoiceType=GENERAL CountMin=1 CountMax=1"], self.CH)
        self.assertEqual(parser.current_choice_id, 9)
        self.assertTrue(parser.in_discover_choices)
        self.assertEqual(len(parser.current_discover_eids), 2)
        self.feed(parser, ["id=9 ChoiceType=GENERAL"], self.SEND)
        self.assertEqual(self._count(gs), 1)
        # with nothing of ours open, an opponent header just leaves things closed
        self.feed(parser, [f"id=11 Player={self.OPP} TaskList=3 ChoiceType=GENERAL CountMin=1 CountMax=1"], self.CH)
        self.assertFalse(parser.in_discover_choices)


class ProtossAndLibramTests(ReviewFixBase):
    def _cast_cannon(self, parser, target, died_eids, eid=110):
        self.put(parser, eid, "SC_753", "HAND")
        lines = [self.block("PLAY", self.ent(eid, "SC_753", "HAND"), target=target)]
        for d in died_eids:
            lines.append(f"    TAG_CHANGE Entity={self.ent(d, 'M2', 'PLAY', 2)} tag=ZONE value=GRAVEYARD ")
        lines.append("BLOCK_END")
        self.feed(parser, lines)

    def _cannon(self, gs):
        return gs.player_tags[True].get("TOPSTONE_PROTOSS_CANNON", 0)

    def test_photon_cannon_counts_only_its_kill(self):
        gs, parser = self._make()
        for eid in (20, 21):
            self.put(parser, eid, "M2", "PLAY", ctrl=2)
        self._cast_cannon(parser, self.ent(20, "M2", "PLAY", 2), [20])
        self.assertEqual(self._cannon(gs), 1)
        # aimed at the face: a minion dying to some other trigger is not "killed by this"
        self.put(parser, 65, "HERO_01", "PLAY", ctrl=2)
        self._cast_cannon(parser, self.ent(65, "HERO_01", "PLAY", 2), [21], eid=111)
        self.assertEqual(self._cannon(gs), 1)

    def test_photon_cannon_ignored_in_game_reset(self):
        gs, parser = self._make()
        self.put(parser, 20, "M2", "PLAY", ctrl=2)
        self.put(parser, 110, "SC_753", "HAND")
        self.feed(parser, [self.block("PLAY", self.ent(110, "SC_753", "HAND"), target=self.ent(20, "M2", "PLAY", 2)),
                           self.block("GAME_RESET", "0"),
                           f"    TAG_CHANGE Entity={self.ent(20, 'M2', 'PLAY', 2)} tag=ZONE value=GRAVEYARD ",
                           "BLOCK_END", "BLOCK_END"])
        self.assertEqual(self._cannon(gs), 0)

    def test_protoss_discount_sum(self):
        gs, parser = self._make()
        gs.record_friendly_card_played(1, "SC_754")  # Artanis: (2)
        gs.record_friendly_minion_died(2, "SC_764")  # deathrattle: (1)
        self.put(parser, 20, "M2", "PLAY", ctrl=2)
        self._cast_cannon(parser, self.ent(20, "M2", "PLAY", 2), [20])  # cannon kill: (1)
        self.assertEqual(gs._derived_counter_tags(True)["TOPSTONE_PROTOSS_DISCOUNT"], 4)

    def test_libram_discount_sum(self):
        gs, parser = self._make()
        for eid, cid in enumerate(("BT_020", "BT_026", "GDB_721", "GDB_726"), start=1):
            gs.record_friendly_card_played(eid, cid)        # 1 + 2 + 1 + 1
        gs.record_friendly_minion_died(3, "GDB_721")        # deathrattle: +1
        self.assertEqual(gs._derived_counter_tags(True)["TOPSTONE_LIBRAM_DISCOUNT"], 6)
        self.put(parser, 120, "GDB_726", "PLAY", ctype="WEAPON")  # Starslicer breaks: deathrattle +1
        self.feed(parser, [f"TAG_CHANGE Entity={self.ent(120, 'GDB_726', 'PLAY')} tag=ZONE value=GRAVEYARD "])
        self.assertEqual(gs._derived_counter_tags(True)["TOPSTONE_LIBRAM_DISCOUNT"], 7)
        # an enemy weapon is not ours
        self.put(parser, 121, "GDB_726", "PLAY", ctrl=2, ctype="WEAPON")
        self.feed(parser, [f"TAG_CHANGE Entity={self.ent(121, 'GDB_726', 'PLAY', 2)} tag=ZONE value=GRAVEYARD "])
        self.assertEqual(gs._derived_counter_tags(True)["TOPSTONE_LIBRAM_DISCOUNT"], 7)


class SpellManaAndDrawTests(ReviewFixBase):
    def _spent(self, v, pfx=None):
        return (pfx or self.P) + f"TAG_CHANGE Entity={self.ME} tag=NUM_RESOURCES_SPENT_THIS_GAME value={v}"

    def test_spell_mana_only_inside_friendly_spell_play_block(self):
        gs, parser = self._make()
        spell = self.ent(130, "FIRE", "HAND")
        self.feed(parser, [self.block("PLAY", spell)])
        parser.parse_line(self._spent(4))
        parser.parse_line(self._spent(4, self.PTL))          # PowerTaskList replay: ignored
        self.feed(parser, ["BLOCK_END"])
        self.assertEqual(gs.player_tags[True]["TOPSTONE_SPELL_MANA"], 4)
        self.feed(parser, [self.block("PLAY", self.ent(131, "M1", "HAND"))])  # minion: mana is not spell mana
        parser.parse_line(self._spent(6))
        self.feed(parser, ["BLOCK_END", self.block("POWER", self.ent(132, "HP", "PLAY"))])  # hero power
        parser.parse_line(self._spent(8))
        self.feed(parser, ["BLOCK_END"])
        parser.parse_line(self._spent(10))                  # outside any block
        self.assertEqual(gs.player_tags[True]["TOPSTONE_SPELL_MANA"], 4)
        self.feed(parser, [self.block("PLAY", spell)])
        parser.parse_line(self._spent(13))
        self.feed(parser, ["BLOCK_END"])
        self.assertEqual(gs.player_tags[True]["TOPSTONE_SPELL_MANA"], 7)

    def test_spell_mana_ignored_while_game_resets(self):
        gs, parser = self._make()
        # the game re-sends its state inside a GAME_RESET block, replaying a spell play as well
        self.feed(parser, [self.block("GAME_RESET", "0"), self.block("PLAY", self.ent(130, "FIRE", "HAND"))])
        parser.parse_line(self._spent(9))
        self.feed(parser, ["BLOCK_END", "BLOCK_END"])
        self.assertEqual(gs.player_tags[True].get("TOPSTONE_SPELL_MANA", 0), 0)

    def _drawn(self, v, pfx=None):
        return (pfx or self.P) + f"TAG_CHANGE Entity={self.ME} tag=NUM_CARDS_DRAWN_THIS_TURN value={v}"

    def _count(self, gs):
        return gs.player_tags[True].get("TOPSTONE_CARDS_DRAWN", 0)

    def test_cards_drawn_turns_mulligan_and_game_reset(self):
        gs, parser = self._make()
        for v in (1, 2):                                      # a two-card turn
            parser.parse_line(self._drawn(v))
        parser.parse_line(self._drawn(2, self.PTL))           # PTL replay
        self.assertEqual(self._count(gs), 2)
        gs.mulligan_active = True
        parser.parse_line(self._drawn(3))                     # the opening hand is not "drawn"
        gs.mulligan_active = False
        self.assertEqual(self._count(gs), 2)
        # new turn: the tag is not re-sent as 0 -> the baseline must restart anyway
        parser.parse_line(self.P + "TAG_CHANGE Entity=GameEntity tag=TURN value=4")
        parser.parse_line(self._drawn(1))
        self.assertEqual(self._count(gs), 3)
        parser.parse_line(self._drawn(0))                     # the game's own reset to 0
        parser.parse_line(self._drawn(1))
        self.assertEqual(self._count(gs), 4)
        # GAME_RESET re-sends old values: not new draws, and the baseline follows them
        self.feed(parser, [self.block("GAME_RESET", "0")])
        parser.parse_line(self._drawn(5))
        self.feed(parser, ["BLOCK_END"])
        self.assertEqual(self._count(gs), 4)
        parser.parse_line(self._drawn(6))
        self.assertEqual(self._count(gs), 5)


class HistoryPoolTests(ReviewFixBase):
    def _impact(self, cid, player):
        from src.engine.card_impact import CardImpactDetector
        gs, _ = self._make()
        return CardImpactDetector(gs.card_db).detect_impact(cid, {"turn": 5, "player": player})

    def test_lady_liadrin_pool(self):
        spells = [
            {"card_id": "FIRE", "name": "Fireball", "cost": 4, "target_friendly": True, "seq": 1, "turn": 1},
            {"card_id": "FELSP", "name": "Fel Spell", "cost": 1, "target_friendly": False, "seq": 2, "turn": 2},
            {"card_id": "SC_700", "name": "Protoss Spell", "cost": 1, "target_friendly": True, "seq": 3, "turn": 3},
        ]
        res = self._impact("BT_334", {"spells_cast": spells})
        self.assertEqual(res["type"], "HISTORY_POOL")
        self.assertEqual(sorted(c["card_id"] for c in res["cards"]), ["FIRE", "SC_700"])

    def test_liadrin_target_friendly_hook(self):
        gs, parser = self._make()
        cases = [  # (target entity string, expected target_friendly)
            (self.ent(20, "M1", "PLAY", 1), True),          # friendly minion
            (self.ent(64, "HERO_01", "PLAY", 1), True),     # friendly hero
            (self.ent(21, "M2", "PLAY", 2), False),         # enemy minion
            (self.ent(22, "LOC", "PLAY", 1), False),        # friendly Location
            (self.ent(23, "M1", "HAND", 1), False),         # card in our hand
            ("0", False),                                    # untargeted
        ]
        for i, (target, expected) in enumerate(cases):
            eid = 200 + i
            self.put(parser, eid, "FIRE", "HAND")
            spell = self.ent(eid, "FIRE", "HAND")
            self.feed(parser, [self.block("PLAY", spell, target=target),
                               f"    TAG_CHANGE Entity={spell} tag=ZONE value=GRAVEYARD ", "BLOCK_END"])
            cast = [s for s in gs.friendly_spells_cast if s["entity_id"] == eid]
            self.assertEqual(len(cast), 1)
            self.assertIs(cast[0]["target_friendly"], expected, target)

    def test_mistah_vistah_pool_window(self):
        from src.engine import card_impact
        res = self._impact("VAC_519", {"spells_cast": [], "cards_played": []})
        self.assertEqual(res["empty_msg"], card_impact.t("impact.mistah_not_played"))
        self.assertEqual(res["cards"], [])
        played = [{"card_id": "VAC_519", "seq": 5, "turn": 4}]
        sp = lambda cid, seq, turn: {"card_id": cid, "name": cid, "cost": 1, "seq": seq, "turn": turn}
        spells = [sp("A", 3, 4),    # cast before Mistah on the same turn
                  sp("B", 6, 4),    # after it, same turn
                  sp("C", 7, 9),    # turn 4 + 5: still inside the window
                  sp("D", 8, 10)]   # turn 4 + 6: Mistah already replayed at the start of that turn
        res = self._impact("VAC_519", {"spells_cast": spells, "cards_played": played})
        self.assertEqual(sorted(c["card_id"] for c in res["cards"]), ["B", "C"])


class DeckBottomAndCreatedTests(ReviewFixBase):
    def _in_hand(self, parser, gs, eid, cid="M1", created=False):
        self.put(parser, eid, cid, "HAND", is_created=created)
        gs.player_hand_cards.append({"entity_id": eid, "card_id": cid, "is_created": created})
        return self.ent(eid, cid, "HAND")

    def test_sir_finley_bottom_trade_clears_and_created_copy(self):
        gs, parser = self._make()
        gs.initial_deck = {"M1": 2}
        gs.remaining_deck = {"M1": 1}
        finley = self.ent(300, "TSC_908", "PLAY")
        card = self._in_hand(parser, gs, 301)
        self.feed(parser, [self.block("PLAY", finley), f"    TAG_CHANGE Entity={card} tag=ZONE value=DECK ", "BLOCK_END"])
        self.assertEqual(gs.deck_bottom, {301: "M1"})
        self.assertEqual(gs.remaining_deck["M1"], 2)
        # a normal Tradeable swap afterwards: the shuffle may land under it -> no longer surely last
        trade = self._in_hand(parser, gs, 302)
        self.feed(parser, [self.block("TRADE", trade), f"    TAG_CHANGE Entity={trade} tag=ZONE value=DECK ", "BLOCK_END"])
        self.assertEqual(gs.deck_bottom, {})
        # an entity that was created (generated copy of a deck card) goes to the created cards
        gs.remaining_deck = {"M1": 2}
        copy = self._in_hand(parser, gs, 303, created=True)
        self.feed(parser, [self.block("TRADE", copy), f"    TAG_CHANGE Entity={copy} tag=ZONE value=DECK ", "BLOCK_END"])
        self.assertEqual(gs.deck_created_cards, {"M1": 1})
        self.assertEqual(gs.remaining_deck["M1"], 2)

    def test_created_copy_of_deck_card_keeps_is_created_on_draw(self):
        gs, parser = self._make()
        gs.initial_deck = {"M1": 1}
        self.put(parser, 310, "M1", "DECK", is_created=True)   # a created copy sent to the deck earlier
        self.put(parser, 311, "M1", "DECK")                    # the real deck card
        for eid in (310, 311):
            self.feed(parser, [f"TAG_CHANGE Entity={self.ent(eid, 'M1', 'DECK')} tag=ZONE value=HAND "])
        flags = {c["entity_id"]: c["is_created"] for c in gs.player_hand_cards}
        self.assertEqual(flags, {310: True, 311: False})
        # same decision on the FULL_ENTITY tag-line path
        self.put(parser, 312, "M1", "DECK", is_created=True)
        self.feed(parser, ["FULL_ENTITY - Updating " + self.ent(312, "M1", "DECK") + " CardID=M1",
                           "        tag=CONTROLLER value=1", "        tag=ZONE value=HAND"])
        self.assertTrue({c["entity_id"]: c["is_created"] for c in gs.player_hand_cards}[312])

    def test_kaldorei_cultivator_bottom_after_choice(self):
        gs, parser = self._make()
        gs.initial_deck = {"M1": 1}
        parser.parse_line(self.CH + f"id=7 Player={self.ME} TaskList=3 ChoiceType=GENERAL CountMin=2 CountMax=2")
        parser.parse_line(self.CH + "  Source=[entityName=Kaldorei Cultivator id=30 zone=PLAY zonePos=1 cardId=TIME_730 player=1]")
        parser.parse_line(self.SEND + "id=7 ChoiceType=GENERAL")
        parser.parse_line(self.CHOSEN + f"id=7 Player={self.ME} EntitiesCount=2")
        self.assertEqual(parser._last_choice_source_cid, "TIME_730")
        self.assertEqual(parser.block_source_stack["GS"], [])
        for eid in (150, 151):
            self.put(parser, eid, "BEAST", "SETASIDE")
            self.feed(parser, [f"TAG_CHANGE Entity={self.ent(eid, 'BEAST', 'SETASIDE')} tag=ZONE value=DECK "])
        self.assertEqual(gs.deck_bottom, {150: "BEAST", 151: "BEAST"})
        # a later turn forgets the choice source: an unrelated empty-stack move is a shuffle again
        parser.parse_line(self.P + "TAG_CHANGE Entity=GameEntity tag=TURN value=4")
        self.assertEqual(parser._last_choice_source_cid, "")
        self.put(parser, 152, "BEAST", "SETASIDE")
        self.feed(parser, [f"TAG_CHANGE Entity={self.ent(152, 'BEAST', 'SETASIDE')} tag=ZONE value=DECK "])
        self.assertNotIn(152, gs.deck_bottom)

    def test_creator_cid_fallback(self):
        gs, parser = self._make()
        self.assertTrue(parser._source_puts_on_bottom(self.P + "x", {"creator_cid": "TIME_730"}))
        self.assertFalse(parser._source_puts_on_bottom(self.P + "x", {"creator_cid": "M1"}))
        self.assertFalse(parser._source_puts_on_bottom(self.P + "x"))


class PlayerCounterRegexTests(unittest.TestCase):
    @staticmethod
    def _matches(key, cid):
        import re
        from src.engine.game_state import GameState
        text = _REVIEW_TEXTS[cid]
        blob = re.sub(r"\s+", " ", re.sub(r"<[^>]+>|\[x\]|[$#]", "", text).replace("\xa0", " ")).strip().lower()
        return bool(re.search(GameState.PLAYER_COUNTER_TAGS[key][1], blob))

    def test_minions_died_ignores_this_turn_cards(self):
        for cid in ("BT_427", "EX1_190"):
            self.assertFalse(self._matches("minions_died", cid), cid)
        self.assertTrue(self._matches("minions_died", "EDR_430"))

    def test_played_created(self):
        self.assertFalse(self._matches("played_created", "SW_065"))  # "a spell that didn't start in your deck"
        for cid in ("DINO_409", "DRG_109"):
            self.assertTrue(self._matches("played_created", cid), cid)

    def test_newly_matched_cards(self):
        self.assertTrue(self._matches("spell_schools", "TTN_480"))
        self.assertTrue(self._matches("self_damage", "VAC_945"))
        self.assertTrue(self._matches("armor_gained", "AV_145"))
        for cid in ("DAL_799", "TRL_545"):
            self.assertTrue(self._matches("healed", cid), cid)

    def test_all_regexes_compile(self):
        import re
        from src.engine.game_state import GameState
        self.assertNotIn("corpses", GameState.PLAYER_COUNTER_TAGS)
        self.assertNotIn("CORPSES", GameState.PLAYER_COUNTER_TAG_NAMES)
        for _tag, rx in GameState.PLAYER_COUNTER_TAGS.values():
            re.compile(rx)


class OtherClassAddedTests(ReviewFixBase):
    def _count(self, gs):
        return gs.player_tags.get(True, {}).get("TOPSTONE_OTHER_CLASS_ADDED", 0)

    def test_mulligan_hand_is_not_counted(self):
        gs, _ = self._make()
        gs.mulligan_active = True
        gs.friendly_card_added_to_hand(70, "FIRE")
        gs.mulligan_active = False
        gs.update_entity_card(70, "FIRE")                 # revealed later: still the opening hand
        gs.friendly_card_added_to_hand(70, "FIRE")
        self.assertEqual(self._count(gs), 0)
        gs.friendly_card_added_to_hand(71, "FIRE")        # a card added during the game
        self.assertEqual(self._count(gs), 1)

    def test_bounced_card_is_recounted_once_per_entry(self):
        gs, _ = self._make()
        gs.friendly_card_added_to_hand(71, "FIRE")
        gs.friendly_card_added_to_hand(71, "FIRE")        # same entry again: once
        self.assertEqual(self._count(gs), 1)
        gs.friendly_card_removed_from_hand(71, "PLAY", "FIRE")
        gs.friendly_card_added_to_hand(71, "FIRE")        # back in hand (bounce/return)
        self.assertEqual(self._count(gs), 2)

    def test_blank_card_id_filled_in_by_hand_sync(self):
        gs, _ = self._make()
        gs.friendly_card_added_to_hand(72, "")
        self.assertEqual(self._count(gs), 0)
        gs.sync_friendly_hand({72}, {72: {"card_id": "FIRE", "zone_position": 1}})
        self.assertEqual(self._count(gs), 1)
        gs.sync_friendly_hand({72}, {72: {"card_id": "FIRE", "zone_position": 1}})
        self.assertEqual(self._count(gs), 1)

    def test_after_match_nothing_leaks(self):
        gs, parser = self._make()
        tag = "NUM_FRIENDLY_MINIONS_THAT_DIED_THIS_GAME"
        parser.parse_line(self.P + f"TAG_CHANGE Entity={self.ME} tag={tag} value=3")
        parser.parse_line(self.PTL + f"TAG_CHANGE Entity={self.ME} tag={tag} value=4")  # PTL lags/replays
        self.assertEqual(gs.player_tags[True][tag], 3)
        gs.reset_deck_on_match_end()
        self.assertEqual(gs.game_status, "MATCH_OVER")
        parser.parse_line(self.PTL + f"TAG_CHANGE Entity={self.ME} tag={tag} value=9")
        parser.parse_line(self.P + f"TAG_CHANGE Entity={self.ME} tag={tag} value=9")
        gs.friendly_card_added_to_hand(73, "FIRE")
        self.assertEqual(gs.player_tags[True].get(tag, 0), 0)
        self.assertEqual(self._count(gs), 0)


class DerivedCounterTests(ReviewFixBase):
    def _derived(self, gs):
        return gs._derived_counter_tags(True)

    def test_history_based_counters(self):
        gs, _ = self._make()
        play = gs.record_friendly_card_played
        play(1, "PAL")
        play(2, "DUAL")                                    # Mage/Paladin dual-class card
        play(3, "M1")
        gs.record_friendly_spell_cast(4, "FELSP")
        gs.record_friendly_spell_cast(5, "SC_700")
        play(6, "SECRET")
        play(7, "OUTC")
        d = self._derived(gs)
        self.assertEqual(d["TOPSTONE_PALADIN_PLAYED"], 2)
        self.assertEqual(d["TOPSTONE_FEL_SPELLS"], 1)
        self.assertEqual(d["TOPSTONE_PROTOSS_SPELLS"], 1)
        self.assertEqual(d["TOPSTONE_SECRETS_PLAYED"], 1)
        self.assertEqual(d["TOPSTONE_OUTCAST_PLAYED"], 1)

    def test_dragons_played(self):
        gs, _ = self._make()
        for eid, cid in enumerate(("DRAG", "ONY_005", "ALLMIN", "M1", "FIRE"), start=1):
            gs.record_friendly_card_played(eid, cid)
        self.assertEqual(self._derived(gs)["TOPSTONE_DRAGONS_PLAYED"], 2)  # Onyxia's own card and non-minions excluded

    def test_discarded(self):
        gs, _ = self._make()
        gs.record_friendly_card_discarded(1, "DISCARDME", turn=2)
        gs.record_friendly_card_discarded(1, "DISCARDME", turn=2)  # same entity: once
        gs.record_friendly_card_discarded(2, "M1", turn=3)
        self.assertEqual(self._derived(gs)["TOPSTONE_DISCARDED"], 2)

    def test_one_cost_uses_the_cost_it_was_played_at(self):
        gs, parser = self._make()
        gs.record_friendly_card_played(1, "WW_387", played_cost=1)     # base 6, discounted to 1
        gs.record_friendly_card_played(2, "M1", played_cost=0)         # base 1, played for 0
        gs.record_friendly_card_played(3, "M1")                        # unknown played cost: base cost 1
        gs.record_friendly_card_played(4, "BEAST", played_cost=3)
        self.assertEqual(gs.friendly_cards_played[0]["cost"], 6)
        self.assertEqual(gs.friendly_cards_played[0]["played_cost"], 1)
        self.assertEqual(self._derived(gs)["TOPSTONE_ONE_COST_PLAYED"], 2)
        # the parser passes the entity's current COST
        self.put(parser, 170, "WW_387", "HAND", cost=1)
        self.feed(parser, [self.block("PLAY", self.ent(170, "WW_387", "HAND")),
                           f"    TAG_CHANGE Entity={self.ent(170, 'WW_387', 'HAND')} tag=ZONE value=PLAY ", "BLOCK_END"])
        row = [p for p in gs.friendly_cards_played if p["entity_id"] == 170][0]
        self.assertEqual((row["cost"], row["played_cost"]), (6, 1))
        self.assertEqual(self._derived(gs)["TOPSTONE_ONE_COST_PLAYED"], 3)

    def test_died_and_summoned_counters(self):
        gs, _ = self._make()
        gs.friendly_dead_minions.append({"card_id": "SCH_612t", "name": "Treant"})
        gs.friendly_dead_minions.append({"card_id": "SW_075", "name": "Elwynn Boar"})
        gs.friendly_dead_minions.append({"card_id": "SW_075", "name": "Elwynn Boar"})
        gs.record_friendly_summon(10, "TTN_401")
        gs.record_friendly_summon(11, "TTN_401")
        gs.record_friendly_summon(11, "TTN_401")           # same entity: once
        d = self._derived(gs)
        self.assertEqual((d["TOPSTONE_TREANTS_DIED"], d["TOPSTONE_ELWYNN_BOARS"], d["TOPSTONE_AUTOMATONS"]), (1, 2, 2))

    def test_bounced_minion_is_summoned_again(self):
        gs, parser = self._make()
        self.feed(parser, ["FULL_ENTITY - Creating ID=160 CardID=SCH_612t",
                           "        tag=CONTROLLER value=1", "        tag=ZONE value=PLAY"])
        self.assertEqual(self._derived(gs)["TOPSTONE_TREANTS_SUMMONED"], 1)
        minion = lambda zone: self.ent(160, "SCH_612t", zone)
        self.feed(parser, [f"TAG_CHANGE Entity={minion('PLAY')} tag=ZONE value=HAND "])        # bounced to hand
        self.feed(parser, [f"TAG_CHANGE Entity={minion('HAND')} tag=ZONE value=PLAY "])        # replayed
        self.assertEqual(self._derived(gs)["TOPSTONE_TREANTS_SUMMONED"], 2)
        self.feed(parser, [f"TAG_CHANGE Entity={minion('PLAY')} tag=ZONE value=DECK "])        # shuffled away
        self.feed(parser, [f"TAG_CHANGE Entity={minion('DECK')} tag=ZONE value=PLAY "])
        self.assertEqual(self._derived(gs)["TOPSTONE_TREANTS_SUMMONED"], 3)
        # a minion that merely stays on the board is not counted again
        self.feed(parser, [f"TAG_CHANGE Entity={minion('PLAY')} tag=ATK value=3 "])
        self.assertEqual(self._derived(gs)["TOPSTONE_TREANTS_SUMMONED"], 3)

    def test_ptl_show_entity_does_not_readd_cast_opponent_deck_card(self):
        """Delayed PowerTaskList SHOW_ENTITY(zone=DECK) for a Casts When Drawn card
        (e.g. Shred of Time) must not re-add it to opponent_deck_known_cards after GS cast it."""
        gs, parser = self._make()
        gs.turn = 4
        shred = "[entityName=Shred of Time id=90 zone=DECK zonePos=0 cardId= player=2]"
        self.feed(parser, [
            f"SHOW_ENTITY - Updating Entity={shred} CardID=TIME_025t",
            f"TAG_CHANGE Entity={shred} tag=ZONE value=HAND ",
            f"TAG_CHANGE Entity={shred} tag=ZONE value=SETASIDE ",
            f"HIDE_ENTITY - Entity={shred} tag=ZONE value=SETASIDE",
        ])
        self.assertNotIn(90, gs.opponent_deck_known_cards)
        # Delayed PTL replay still has zone=DECK in Entity=[...]
        self.feed(parser, [
            f"SHOW_ENTITY - Updating Entity={shred} CardID=TIME_025t",
            f"TAG_CHANGE Entity={shred} tag=ZONE value=HAND ",
            f"TAG_CHANGE Entity={shred} tag=ZONE value=SETASIDE ",
        ], pfx=self.PTL)
        self.assertNotIn(90, gs.opponent_deck_known_cards)

    def test_overdrawn_card_subtracts_once_from_remaining_deck(self):
        """Overdrawing via SHOW_ENTITY(DECK->GRAVEYARD) or TAG_CHANGE must subtract 1 card, not 2."""
        gs, parser = self._make()
        gs.initial_deck = {"CATA_492": 2, "CS2_029": 2}
        gs.remaining_deck = dict(gs.initial_deck)
        gs.mulligan_active = False
        gs.turn = 8
        # Populate physical deck entities so _sync_deck_counts_now sees 4 cards in DECK
        for eid in (50, 51, 52, 53):
            self.feed(parser, [f"FULL_ENTITY - Creating ID={eid} CardID=", "        tag=CONTROLLER value=1", "        tag=ZONE value=DECK"])
        self.feed(parser, [
            "SHOW_ENTITY - Updating Entity=[entityName=UNKNOWN ENTITY [cardType=INVALID] id=52 zone=DECK zonePos=0 cardId= player=1] CardID=CATA_492",
            "        tag=CONTROLLER value=1",
            "        tag=ZONE value=GRAVEYARD",
            "TAG_CHANGE Entity=[entityName=Fireball id=53 zone=DECK zonePos=0 cardId=CS2_029 player=1] tag=ZONE value=GRAVEYARD ",
        ])
        self.assertEqual(gs.remaining_deck["CATA_492"], 1)
        self.assertEqual(gs.remaining_deck["CS2_029"], 1)
        self.assertEqual(gs.friendly_overdrawn_cards, ["CATA_492", "CS2_029"])


class OpponentLeakGuardTests(ReviewFixBase):
    """Regression tests ensuring Power.log hidden-opponent leaks are never surfaced."""

    def _make_leak_env(self):
        cards = {
            "JAIL_397": {"id": "JAIL_397", "type": "MINION", "name": "Commander Beatrix", "cost": 5, "rarity": "LEGENDARY",
                         "mechanics": ["START_OF_GAME_KEYWORD", "TAUNT"]},
            "EDR_000": {"id": "EDR_000", "type": "MINION", "name": "Ysera, Emerald Aspect", "cost": 9, "rarity": "LEGENDARY",
                        "mechanics": ["START_OF_GAME_KEYWORD"]},
            "EDR_100t5": {"id": "EDR_100t5", "type": "SPELL", "name": "Living Nightmare", "cost": 0, "rarity": "EPIC", "text": "+2/+2."},
            "EDR_100t5e": {"id": "EDR_100t5e", "type": "ENCHANTMENT", "name": "Living Nightmare", "cost": 0},
            "EDR_102t": {"id": "EDR_102t", "type": "SPELL", "name": "Dark Gift", "cost": 0},
            "BE_993": {"id": "BE_993", "type": "MINION", "name": "Shadewing", "cost": 2},
            "BE_EVENT_108": {"id": "BE_EVENT_108", "type": "SPELL", "name": "Whispers of the Old Gods", "cost": 4},
            "TLC_252": {"id": "TLC_252", "type": "MINION", "name": "Dissolving Ooze", "cost": 3},
            "CS2_029": {"id": "CS2_029", "type": "SPELL", "name": "Fireball", "cost": 4},
            "JAIL_509": {"id": "JAIL_509", "dbfId": 126125, "type": "MINION", "name": "Godfrey the Betrayer", "cost": 4,
                         "mechanics": ["START_OF_GAME_KEYWORD"]},
            "JAIL_509e": {"id": "JAIL_509e", "type": "ENCHANTMENT", "name": "Godfrey's Atlas", "cost": 0},
            "TIME_701": {"id": "TIME_701", "type": "SPELL", "name": "Waveshaping", "cost": 1,
                         "text": "Discover a card from your deck. Put the other two on the bottom of your deck."},
            "CORE_EDR_004_2026": {"id": "CORE_EDR_004_2026", "type": "MINION", "name": "Raptor Herald", "cost": 3},
            "TLC_817t": {"id": "TLC_817t", "type": "SPELL", "name": "Cleanse the Shadow", "cost": 1},
            "TLC_817t3": {"id": "TLC_817t3", "type": "MINION", "name": "Sol'etos, Cycle's Rebirth", "cost": 5},
        }
        gs, parser = self._make(cards)
        gs.turn = 3
        gs.mulligan_active = False
        return gs, parser

    def test_leak1_start_of_game_entity_name_and_slot_not_leaked(self):
        gs, parser = self._make_leak_env()
        gs.turn = 1
        hidden_ent = "[entityName=Commander Beatrix id=53 zone=DECK zonePos=0 cardId= player=2]"
        self.feed(parser, [
            "FULL_ENTITY - Creating ID=53 CardID=",
            "    tag=CONTROLLER value=2",
            "    tag=ZONE value=DECK",
            # Opponent draws id=53 into hand slot 2 before Start of Game reveal
            f"TAG_CHANGE Entity={hidden_ent} tag=ZONE value=HAND ",
            f"TAG_CHANGE Entity={hidden_ent} tag=ZONE_POSITION value=2 ",
            # Start of Game banner reveal + immediate HIDE_ENTITY
            f"BLOCK_START BlockType=TRIGGER Entity={hidden_ent} EffectCardId=x EffectIndex=6 Target=0 SubOption=-1 TriggerKeyword=START_OF_GAME_KEYWORD",
            f"    SHOW_ENTITY - Updating Entity={hidden_ent} CardID=JAIL_397",
            "        tag=CONTROLLER value=2",
            "        tag=CARDTYPE value=MINION",
            "        tag=ZONE value=HAND",
            "        tag=ZONE_POSITION value=2",
            "        tag=START_OF_GAME_KEYWORD value=1",
            "BLOCK_END",
            f"BLOCK_START BlockType=TRIGGER Entity={hidden_ent} EffectCardId=x EffectIndex=4 Target=0 SubOption=-1 TriggerKeyword=START_OF_GAME_KEYWORD",
            f"    HIDE_ENTITY - Entity={hidden_ent} tag=ZONE value=HAND",
            f"    TAG_CHANGE Entity={hidden_ent} tag=REVEALED value=0 ",
            "BLOCK_END",
            # Later TAG_CHANGE still carries leaked entityName with empty cardId
            "TAG_CHANGE Entity=[entityName=Commander Beatrix id=53 zone=HAND zonePos=2 cardId= player=2] tag=ZONE_POSITION value=1 ",
        ])
        # Public Start of Game banner IS recorded at deck level
        self.assertEqual([c["card_id"] for c in gs.opponent_start_of_game_cards], ["JAIL_397"])
        # Hidden entity / hand slot must NOT learn card_id or name
        self.assertEqual(parser.entities[53].get("card_id", ""), "")
        self.assertEqual(parser.entities[53].get("name", ""), "")
        self.assertNotIn(53, gs.opponent_deck_known_cards)
        slot = [c for c in gs.opponent_hand_cards if c["entity_id"] == 53]
        self.assertEqual(len(slot), 1)
        self.assertEqual(slot[0].get("card_id", ""), "")
        self.assertEqual(slot[0].get("name", ""), "")

    def test_leak2_dark_gift_hidden_in_hand_not_leaked_until_played(self):
        gs, parser = self._make_leak_env()
        card_112 = "[entityName=UNKNOWN ENTITY [cardType=INVALID] id=112 zone=SETASIDE zonePos=0 cardId= player=2]"
        gift_115 = "[entityName=UNKNOWN ENTITY [cardType=INVALID] id=115 zone=SETASIDE zonePos=0 cardId= player=2]"
        self.feed(parser, [
            "FULL_ENTITY - Creating ID=112 CardID=",
            "    tag=CONTROLLER value=2",
            "    tag=ZONE value=SETASIDE",
            "FULL_ENTITY - Creating ID=115 CardID=",
            "    tag=CONTROLLER value=2",
            "    tag=ZONE value=SETASIDE",
            "FULL_ENTITY - Creating ID=118 CardID=",
            "    tag=CONTROLLER value=2",
            "    tag=ZONE value=SETASIDE",
            # Hidden card enters opponent hand; hidden Dark Gift spell casts onto it
            f"TAG_CHANGE Entity={card_112} tag=ZONE value=HAND ",
            f"SHOW_ENTITY - Updating Entity={gift_115} CardID=EDR_100t5",
            "    tag=CONTROLLER value=2",
            "    tag=CARDTYPE value=SPELL",
            "    tag=TAG_SCRIPT_DATA_NUM_1 value=112",
            "    tag=ZONE value=PLAY",
            "    tag=IS_NIGHTMARE_BONUS value=1",
            f"TAG_CHANGE Entity={gift_115} tag=ZONE value=GRAVEYARD ",
            "TAG_CHANGE Entity=112 tag=DARK_GIFT_ENTITY value=115 ",
            "TAG_CHANGE Entity=[entityName=Living Nightmare id=118 zone=PLAY zonePos=0 cardId=EDR_100t5e player=2] tag=ATTACHED value=112 ",
        ])
        # While card 112 is still hidden in opponent hand, no Dark Gift info may leak
        self.assertEqual(gs.opponent_known_dark_gifts, {})
        self.assertEqual(gs.opponent_spells_cast, [])
        hc = [c for c in gs.opponent_hand_cards if c["entity_id"] == 112][0]
        self.assertEqual(hc.get("dark_gift_name", ""), "")
        self.assertEqual(hc.get("dark_gift_cid", ""), "")
        self.assertEqual(hc.get("card_id", ""), "")

        # Once opponent publicly plays 112 onto the board, the Dark Gift IS public
        self.feed(parser, [
            "BLOCK_START BlockType=PLAY Entity=[entityName=UNKNOWN ENTITY [cardType=INVALID] id=112 zone=HAND zonePos=1 cardId= player=2] EffectCardId=x EffectIndex=0 Target=0 SubOption=-1",
            "    SHOW_ENTITY - Updating Entity=[entityName=UNKNOWN ENTITY [cardType=INVALID] id=112 zone=HAND zonePos=1 cardId= player=2] CardID=BE_993",
            "        tag=CONTROLLER value=2",
            "        tag=CARDTYPE value=MINION",
            "        tag=ZONE value=PLAY",
            "        tag=DARK_GIFT_ENTITY value=115",
            "    SHOW_ENTITY - Updating Entity=[entityName=UNKNOWN ENTITY [cardType=INVALID] id=118 zone=PLAY zonePos=0 cardId= player=2] CardID=EDR_100t5e",
            "        tag=CONTROLLER value=2",
            "        tag=CARDTYPE value=ENCHANTMENT",
            "        tag=ATTACHED value=112",
            "        tag=ZONE value=PLAY",
            "BLOCK_END",
        ])
        self.assertTrue(any(dg["card_id"] == "EDR_100t5" for dg in gs.opponent_known_dark_gifts.values()))

    def test_leak3_deck_discover_proxy_copied_from_not_propagated_to_opponent(self):
        gs, parser = self._make_leak_env()
        proxy_167 = "[entityName=UNKNOWN ENTITY [cardType=INVALID] id=167 zone=SETASIDE zonePos=0 cardId= player=2]"
        deck_49 = "[entityName=UNKNOWN ENTITY [cardType=INVALID] id=49 zone=DECK zonePos=0 cardId= player=2]"
        self.feed(parser, [
            "FULL_ENTITY - Creating ID=49 CardID=",
            "    tag=CONTROLLER value=2",
            "    tag=ZONE value=DECK",
            "FULL_ENTITY - Creating ID=167 CardID=",
            "    tag=CONTROLLER value=2",
            "    tag=ZONE value=SETASIDE",
            # Chosen proxy is SHOW_ENTITY'd into GRAVEYARD with COPIED_FROM_ENTITY_ID=49
            f"SHOW_ENTITY - Updating Entity={proxy_167} CardID=BE_EVENT_108",
            "    tag=CONTROLLER value=2",
            "    tag=CARDTYPE value=SPELL",
            "    tag=ZONE value=GRAVEYARD",
            "    tag=COPIED_FROM_ENTITY_ID value=49",
            # Original hidden deck card 49 is drawn into opponent hand
            f"TAG_CHANGE Entity={deck_49} tag=ZONE value=HAND ",
            f"TAG_CHANGE Entity={deck_49} tag=ZONE_POSITION value=1 ",
        ])
        self.assertEqual(parser.entities[49].get("card_id", ""), "")
        self.assertNotIn(49, gs.opponent_deck_known_cards)
        self.assertEqual(gs.opponent_spells_cast, [])
        hc = [c for c in gs.opponent_hand_cards if c["entity_id"] == 49][0]
        self.assertEqual(hc.get("card_id", ""), "")
        self.assertEqual(hc.get("name", ""), "")

        # Godfrey overdraw reverse propagation (publicly burned card) must still work
        self.feed(parser, [
            "FULL_ENTITY - Creating ID=100 CardID=JAIL_509e",
            "    tag=CONTROLLER value=2",
            "    tag=ZONE value=PLAY",
            "FULL_ENTITY - Creating ID=107 CardID=",
            "    tag=CONTROLLER value=2",
            "    tag=ZONE value=HAND",
            "    tag=CREATOR value=100",
            "FULL_ENTITY - Creating ID=108 CardID=CS2_029",
            "    tag=CONTROLLER value=2",
            "    tag=ZONE value=GRAVEYARD",
            "    tag=CREATOR value=100",
            "    tag=COPIED_FROM_ENTITY_ID value=107",
        ])
        self.assertEqual(parser.entities[107].get("card_id"), "CS2_029")
        godfrey_hc = [c for c in gs.opponent_hand_cards if c["entity_id"] == 107][0]
        self.assertEqual(godfrey_hc.get("card_id"), "CS2_029")
        self.assertTrue(godfrey_hc.get("is_overdrawn"))

    def test_leak4_standard_discover_unpicked_options_not_recorded(self):
        gs, parser = self._make_leak_env()
        for eid, cid, ctype in ((86, "TLC_252", "MINION"), (87, "CS2_029", "SPELL"), (88, "EDR_000", "MINION")):
            ent_str = f"[entityName=UNKNOWN ENTITY [cardType=INVALID] id={eid} zone=SETASIDE zonePos=0 cardId= player=2]"
            self.feed(parser, [
                f"FULL_ENTITY - Creating ID={eid} CardID=",
                "    tag=CONTROLLER value=2",
                "    tag=ZONE value=SETASIDE",
                f"SHOW_ENTITY - Updating Entity={ent_str} CardID={cid}",
                "    tag=CONTROLLER value=2",
                f"    tag=CARDTYPE value={ctype}",
                "    tag=ZONE value=GRAVEYARD",
                "    tag=WAS_DISCOVER_OPTION value=1",
            ])
        self.assertEqual(gs.opponent_dead_minions, [])
        self.assertEqual(gs.opponent_spells_cast, [])
        self.assertEqual(gs.opponent_played_cards, {})
        self.assertEqual(gs.opponent_start_of_game_cards, [])

    def test_friendly_equivalents_still_work(self):
        gs, parser = self._make_leak_env()
        gs.friendly_name = "Hero"
        # 1. Friendly COPIED_FROM_ENTITY_ID still propagates identity to our hidden deck card
        self.feed(parser, [
            "FULL_ENTITY - Creating ID=10 CardID=",
            "    tag=CONTROLLER value=1",
            "    tag=ZONE value=DECK",
            "FULL_ENTITY - Creating ID=201 CardID=CS2_029",
            "    tag=CONTROLLER value=1",
            "    tag=ZONE value=SETASIDE",
            "    tag=COPIED_FROM_ENTITY_ID value=10",
        ])
        self.assertEqual(parser.entities[10].get("card_id"), "CS2_029")

        # 2. Friendly Dark Gift during Discover still attaches to Discover context
        self.feed(parser, [
            "FULL_ENTITY - Creating ID=210 CardID=EDR_100t5",
            "    tag=CONTROLLER value=1",
            "    tag=ZONE value=SETASIDE",
            "FULL_ENTITY - Creating ID=211 CardID=BE_993",
            "    tag=CONTROLLER value=1",
            "    tag=ZONE value=SETASIDE",
            "    tag=DARK_GIFT_ENTITY value=210",
        ])
        parser.current_discover_eids = [211]
        ctx = parser._build_discover_context()
        self.assertEqual(ctx["attachments"]["BE_993"]["card_id"], "EDR_100t5")
        self.assertEqual(parser.entities[211].get("dark_gift_cid"), "EDR_100t5")

        # 3. Friendly Waveshaping put-on-bottom still marks our deck_bottom
        gs.initial_deck = {"CS2_029": 1}
        gs.remaining_deck = {"CS2_029": 0}
        parser.entities[10]["zone"] = "HAND"
        self.feed(parser, [
            "BLOCK_START BlockType=PLAY Entity=[entityName=Waveshaping id=220 zone=HAND zonePos=1 cardId=TIME_701 player=1] EffectCardId=x EffectIndex=0 Target=0 SubOption=-1",
            "    HIDE_ENTITY - Entity=[entityName=Fireball id=10 zone=HAND zonePos=1 cardId=CS2_029 player=1] tag=ZONE value=DECK",
            "BLOCK_END",
        ])
        self.assertEqual(gs.deck_bottom.get(10), "CS2_029")

    def test_leak5_godfrey_sog_proxy_and_duos_copied_from_blocked(self):
        # 1. Duos scenario: friendly_id=2, opponent_id=4, second opponent is player 3.
        # Godfrey Start-of-Game SETASIDE proxy (id=161) points COPIED_FROM_ENTITY_ID=74 (hidden in player 3 hand);
        # later id=74 is passed via portal to player 4 (opponent_id). Must NOT leak JAIL_509 or mark overdrawn.
        gs, parser = self._make_leak_env()
        gs.friendly_id = 2
        gs.opponent_id = 4
        gs.is_duos = True
        self.feed(parser, [
            "FULL_ENTITY - Creating ID=74 CardID=",
            "    tag=ZONE value=HAND",
            "    tag=CONTROLLER value=3",
            "    tag=ENTITY_ID value=74",
            "FULL_ENTITY - Creating ID=161 CardID=JAIL_509",
            "    tag=CONTROLLER value=3",
            "    tag=CARDTYPE value=MINION",
            "    tag=ZONE value=SETASIDE",
            "    tag=CREATOR value=74",
            "    tag=START_OF_GAME_KEYWORD value=1",
            "    tag=CREATOR_DBID value=126125",
            "    tag=COPIED_FROM_ENTITY_ID value=74",
            # Portal pass from player 3 to player 4 (active opponent)
            "FULL_ENTITY - Creating ID=74 CardID=",
            "    tag=ZONE value=HAND",
            "    tag=CONTROLLER value=4",
            "    tag=ZONE_POSITION value=1",
        ])
        self.assertEqual(parser.entities[74].get("card_id", ""), "")
        self.assertFalse(parser.entities[74].get("is_overdrawn", False))
        hc74 = [c for c in gs.opponent_hand_cards if c["entity_id"] == 74]
        self.assertEqual(len(hc74), 1)
        self.assertEqual(hc74[0].get("card_id", ""), "")
        self.assertFalse(hc74[0].get("is_overdrawn", False))

        # 2. 1v1 scenario: Godfrey SETASIDE proxy after HIDE_ENTITY must not re-identify hidden deck card 135
        gs2, parser2 = self._make_leak_env()
        self.feed(parser2, [
            "FULL_ENTITY - Creating ID=135 CardID=",
            "    tag=CONTROLLER value=2",
            "    tag=ZONE value=DECK",
            "FULL_ENTITY - Creating ID=149 CardID=JAIL_509",
            "    tag=CONTROLLER value=2",
            "    tag=CARDTYPE value=MINION",
            "    tag=ZONE value=SETASIDE",
            "    tag=CREATOR value=135",
            "    tag=START_OF_GAME_KEYWORD value=1",
            "    tag=CREATOR_DBID value=126125",
            "    tag=COPIED_FROM_ENTITY_ID value=135",
        ])
        self.assertEqual(parser2.entities[135].get("card_id", ""), "")
        self.assertFalse(parser2.entities[135].get("is_overdrawn", False))

    def test_leak6_pre_mulligan_start_of_game_does_not_invert_friendly_id(self):
        gs, parser = self._make_leak_env()
        gs.friendly_id = 0
        gs.opponent_id = 0
        gs.turn = 1
        gs.mulligan_active = True
        self.feed(parser, [
            "FULL_ENTITY - Creating ID=53 CardID=",
            "    tag=ZONE value=DECK",
            "    tag=CONTROLLER value=2",
            "FULL_ENTITY - Creating ID=10 CardID=",
            "    tag=ZONE value=DECK",
            "    tag=CONTROLLER value=1",
            # Opponent's Commander Beatrix triggers SHOW_ENTITY + HIDE_ENTITY BEFORE opening hand draw
            "BLOCK_START BlockType=TRIGGER Entity=53 EffectCardId=x EffectIndex=2 Target=0 SubOption=-1",
            "    SHOW_ENTITY - Updating Entity=53 CardID=JAIL_397",
            "        tag=CONTROLLER value=2",
            "        tag=CARDTYPE value=MINION",
            "        tag=ZONE value=DECK",
            "        tag=START_OF_GAME_KEYWORD value=1",
            "    HIDE_ENTITY - Entity=53 tag=ZONE value=DECK",
            "BLOCK_END",
            # Friendly player (player 1) draws opening hand before PrintGame() arrives
            "SHOW_ENTITY - Updating Entity=10 CardID=CS2_029",
            "    tag=CONTROLLER value=1",
            "    tag=CARDTYPE value=SPELL",
            "    tag=ZONE value=HAND",
            "    tag=ZONE_POSITION value=1",
            "GameState.DebugPrintGame() - PlayerID=1, PlayerName=Hero#1234",
            "GameState.DebugPrintGame() - PlayerID=2, PlayerName=UNKNOWN HUMAN PLAYER",
        ])
        self.assertEqual(gs.friendly_id, 1)
        self.assertEqual(gs.opponent_id, 2)
        # Our own Fireball must NOT be in opponent_hand_cards
        self.assertEqual([c for c in gs.opponent_hand_cards if c.get("entity_id") == 10], [])
        self.assertTrue(any(c.get("card_id") == "CS2_029" for c in gs.player_hand_cards))
        # Opponent's pre-mulligan Beatrix must be scrubbed in DECK
        self.assertEqual(parser.entities[53].get("card_id", ""), "")

    def test_hide_entity_into_hand_preserves_bounced_and_created_cards(self):
        gs, parser = self._make_leak_env()
        # 1. Opponent plays a minion (even a Start-of-Game minion!) to PLAY, then it is bounced to HAND via HIDE_ENTITY
        self.feed(parser, [
            "FULL_ENTITY - Creating ID=43 CardID=",
            "    tag=CONTROLLER value=2",
            "    tag=ZONE value=HAND",
            "SHOW_ENTITY - Updating Entity=[entityName=UNKNOWN ENTITY [cardType=INVALID] id=43 zone=HAND zonePos=1 cardId= player=2] CardID=CORE_EDR_004_2026",
            "    tag=CONTROLLER value=2",
            "    tag=CARDTYPE value=MINION",
            "    tag=ZONE value=PLAY",
            "HIDE_ENTITY - Entity=[entityName=Raptor Herald id=43 zone=PLAY zonePos=1 cardId=CORE_EDR_004_2026 player=2] tag=ZONE value=HAND",
        ])
        self.assertEqual(parser.entities[43].get("card_id"), "CORE_EDR_004_2026")
        hc43 = [c for c in gs.opponent_hand_cards if c["entity_id"] == 43]
        self.assertEqual(len(hc43), 1)
        self.assertEqual(hc43[0].get("card_id"), "CORE_EDR_004_2026")

        # 2. Bounced Start-of-Game minion that WAS played to board also keeps identity on HIDE_ENTITY -> HAND
        self.feed(parser, [
            "FULL_ENTITY - Creating ID=44 CardID=",
            "    tag=CONTROLLER value=2",
            "    tag=ZONE value=HAND",
            "SHOW_ENTITY - Updating Entity=[entityName=UNKNOWN ENTITY [cardType=INVALID] id=44 zone=HAND zonePos=2 cardId= player=2] CardID=EDR_000",
            "    tag=CONTROLLER value=2",
            "    tag=CARDTYPE value=MINION",
            "    tag=ZONE value=PLAY",
            "    tag=START_OF_GAME_KEYWORD value=1",
            "HIDE_ENTITY - Entity=[entityName=Ysera, Emerald Aspect id=44 zone=PLAY zonePos=2 cardId=EDR_000 player=2] tag=ZONE value=HAND",
        ])
        self.assertEqual(parser.entities[44].get("card_id"), "EDR_000")
        hc44 = [c for c in gs.opponent_hand_cards if c["entity_id"] == 44]
        self.assertEqual(len(hc44), 1)
        self.assertEqual(hc44[0].get("card_id"), "EDR_000")

        # 3. Publicly created Quest reward shown then HIDE_ENTITY'd into HAND preserves identity
        self.feed(parser, [
            "FULL_ENTITY - Creating ID=82 CardID=TLC_817t",
            "    tag=CONTROLLER value=2",
            "    tag=ZONE value=SECRET",
            "FULL_ENTITY - Creating ID=192 CardID=",
            "    tag=CONTROLLER value=2",
            "    tag=ZONE value=HAND",
            "    tag=CREATOR value=82",
            "SHOW_ENTITY - Updating Entity=192 CardID=TLC_817t3",
            "    tag=CONTROLLER value=2",
            "    tag=CARDTYPE value=MINION",
            "    tag=ZONE value=HAND",
            "    tag=CREATOR value=82",
            "    tag=REVEALED value=1",
            "HIDE_ENTITY - Entity=192 tag=ZONE value=HAND",
        ])
        self.assertEqual(parser.entities[192].get("card_id"), "TLC_817t3")
        hc192 = [c for c in gs.opponent_hand_cards if c["entity_id"] == 192]
        self.assertEqual(len(hc192), 1)
        self.assertEqual(hc192[0].get("card_id"), "TLC_817t3")


class TestCardDatabaseAutoUpdate(unittest.TestCase):
    def setUp(self):
        from src.cards.fetcher import CardDatabase
        self._saved_state = (
            dict(CardDatabase._shared_cards_by_dbfid),
            dict(CardDatabase._shared_cards_by_id),
            dict(CardDatabase._shared_cards_by_name),
            CardDatabase._shared_locale,
            CardDatabase._is_loaded,
        )
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cache_file = os.path.join(self.tmpdir.name, "cards_all.json")
        # >1000 entries to satisfy the sanity check in check_for_update_in_background
        self.initial_cards = [
            {"id": "BE_EVENT_106", "dbfId": 132663, "name": "Arcane Seal", "cost": 4, "type": "SPELL", "collectible": True}
        ] + [
            {"id": f"TEST_{i}", "dbfId": 200000 + i, "name": f"Test Card {i}", "cost": 1, "type": "MINION"}
            for i in range(1005)
        ]
        with open(self.cache_file, "w", encoding="utf-8") as f:
            json.dump(self.initial_cards, f)
        CardDatabase._is_loaded = False
        CardDatabase._shared_locale = ""

    def tearDown(self):
        from src.cards.fetcher import CardDatabase
        dbf, by_id, by_name, loc, loaded = self._saved_state
        CardDatabase._shared_cards_by_dbfid.clear()
        CardDatabase._shared_cards_by_dbfid.update(dbf)
        CardDatabase._shared_cards_by_id.clear()
        CardDatabase._shared_cards_by_id.update(by_id)
        CardDatabase._shared_cards_by_name.clear()
        CardDatabase._shared_cards_by_name.update(by_name)
        CardDatabase._shared_locale = loc
        CardDatabase._is_loaded = loaded
        self.tmpdir.cleanup()

    def test_conditional_check_304_and_200_balance_patch(self):
        import urllib.error
        import urllib.request
        from unittest.mock import patch
        from src.cards.fetcher import CardDatabase

        db = CardDatabase(cache_file=self.cache_file, locale="enUS")
        db.load()
        self.assertEqual(db.get_by_id("BE_EVENT_106")["cost"], 4)

        notified = []
        done = threading.Event()

        def _on_upd(cnt):
            notified.append(cnt)
            done.set()

        db.add_update_listener(_on_upd)

        # 1) Server returns 304 Not Modified -> no rewrite, no listener called
        seen_headers = {}

        def _fake_304(req, timeout=30):
            seen_headers.update(dict(req.header_items()))
            raise urllib.error.HTTPError(req.full_url, 304, "Not Modified", {}, None)

        with patch.object(urllib.request, "urlopen", side_effect=_fake_304):
            started = db.check_for_update_in_background(min_interval_sec=0.0)
            self.assertTrue(started)
            # Wait for background worker to finish
            deadline = time.time() + 3.0
            while db._refresh_in_flight and time.time() < deadline:
                time.sleep(0.01)

        self.assertIn("If-modified-since", {k.capitalize(): v for k, v in seen_headers.items()})
        self.assertEqual(notified, [])
        self.assertEqual(db.get_by_id("BE_EVENT_106")["cost"], 4)

        # 2) Server returns 200 OK with Arcane Seal nerfed to 5 mana -> updates in memory + disk + notifies
        patched = [dict(c) for c in self.initial_cards]
        patched[0]["cost"] = 5
        payload = json.dumps(patched).encode("utf-8")

        class _FakeResp:
            headers = {"ETag": '"patch-v2"', "Last-Modified": "Tue, 15 Dec 2026 20:41:18 GMT"}
            def read(self):
                return payload
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        with patch.object(urllib.request, "urlopen", return_value=_FakeResp()), \
             patch.object(db, "sync_renders") as mock_sync:
            started = db.check_for_update_in_background(min_interval_sec=0.0)
            self.assertTrue(started)
            self.assertTrue(done.wait(timeout=3.0))
            deadline = time.time() + 3.0
            while db._refresh_in_flight and time.time() < deadline:
                time.sleep(0.01)

        self.assertEqual(db.get_by_id("BE_EVENT_106")["cost"], 5)
        self.assertEqual(db.get_by_dbfid(132663)["cost"], 5)
        self.assertEqual(len(notified), 1)
        mock_sync.assert_called_once()
        meta = db._load_http_meta()
        self.assertEqual(meta.get("etag"), '"patch-v2"')

    def test_power_parser_cost_mismatch_triggers_conditional_update(self):
        from unittest.mock import MagicMock
        from src.engine.game_state import GameState
        from src.parsers.power_parser import PowerParser

        db = MagicMock()
        db.get_by_id.return_value = {"id": "BE_EVENT_106", "name": "Arcane Seal", "cost": 4, "type": "SPELL"}
        db.get_by_dbfid.return_value = None
        db.check_for_update_in_background.return_value = True

        gs = GameState(db)
        parser = PowerParser(gs, db)

        for ln in [
            "D 03:50:46.5479937 GameState.DebugPrintPower() -     SHOW_ENTITY - Updating Entity=[entityName=UNKNOWN ENTITY [cardType=INVALID] id=31 zone=DECK zonePos=0 cardId= player=1] CardID=BE_EVENT_106",
            "D 03:50:46.5479937 GameState.DebugPrintPower() -         tag=CONTROLLER value=1",
            "D 03:50:46.5479937 GameState.DebugPrintPower() -         tag=CARDTYPE value=SPELL",
            "D 03:50:46.5479937 GameState.DebugPrintPower() -         tag=COST value=5",
            "D 03:50:46.5479937 GameState.DebugPrintPower() -         tag=ZONE value=HAND",
        ]:
            parser.parse_line(ln)

        db.check_for_update_in_background.assert_called_once_with(min_interval_sec=600.0)


if __name__ == "__main__":
    unittest.main()
