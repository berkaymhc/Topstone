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
        imp = det.build_discover_deck_impact("GEN", deck)
        self.assertFalse(imp["is_tutor"])
        self.assertEqual(imp["cards"][0]["prob"], 0.0)  # no fake "draw odds" for a generic Discover
        self.assertTrue(det.build_discover_deck_impact("DECK", deck)["is_tutor"])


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
