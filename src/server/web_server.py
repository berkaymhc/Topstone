import os
import json
import queue
import threading
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from typing import Set
from src.utils.i18n import get_all_translations, get_locale, t
from src.utils.errlog import log_exception

ACTIVE_WEB_PORT = 5878


class SSEManager:
    """Server-Sent Events (SSE) istemcilerini yönetir."""
    def __init__(self):
        self.clients: Set[queue.Queue] = set()
        self.lock = threading.Lock()

    def has_clients(self) -> bool:
        with self.lock:
            return len(self.clients) > 0

    def add_client(self) -> queue.Queue:
        q = queue.Queue(maxsize=50)
        with self.lock:
            self.clients.add(q)
        return q

    def remove_client(self, q: queue.Queue):
        with self.lock:
            self.clients.discard(q)

    def broadcast(self, data: dict):
        if not self.has_clients():
            return
        payload = f"data: {json.dumps(data, ensure_ascii=False)}\n\n"
        with self.lock:
            for q in list(self.clients):
                try:
                    q.put_nowait(payload)
                except queue.Full:
                    pass

def create_handler(game_state, sse_manager: SSEManager, web_dir: str, get_recent_decks_func, select_deck_func):
    class TrackerRequestHandler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=web_dir, **kwargs)

        # ---- Security: only this machine's own pages may use the API ----
        # Blocks DNS rebinding (Host check), cross-site requests from web pages the user visits
        # (Origin / Sec-Fetch-Site check) and cross-origin embedding (CORP).
        _ALLOWED_HOSTNAMES = ("127.0.0.1", "localhost", "[::1]")

        def _host_ok(self) -> bool:
            host = str(self.headers.get("Host", "") or "").strip().lower()
            if not host:
                return True  # HTTP/1.0 clients without Host header
            if host.startswith("["):
                name = host.split("]", 1)[0] + "]"
            else:
                name = host.rsplit(":", 1)[0] if ":" in host else host
            return name in self._ALLOWED_HOSTNAMES

        def _origin_ok(self) -> bool:
            sfs = str(self.headers.get("Sec-Fetch-Site", "") or "").strip().lower()
            if sfs and sfs not in ("same-origin", "none"):
                return False
            origin = str(self.headers.get("Origin", "") or "").strip().lower()
            if not origin:
                return True  # non-browser clients and same-origin navigations
            if origin == "null":
                return False
            try:
                from urllib.parse import urlsplit
                u = urlsplit(origin)
                hostname = (u.hostname or "").lower()
                port = u.port or (443 if u.scheme == "https" else 80)
            except Exception:
                return False
            own_port = self.server.server_address[1]
            if hostname == "::1":
                hostname = "[::1]"
            return hostname in self._ALLOWED_HOSTNAMES and port == own_port

        def _reject(self, code: int = 403, msg: str = "Forbidden"):
            body = json.dumps({"error": msg}).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except Exception:
                pass

        def end_headers(self):
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Referrer-Policy", "no-referrer")
            super().end_headers()

        def list_directory(self, path):
            self.send_error(404, "Not found")
            return None

        def do_GET(self):
            if not self._host_ok():
                return self._reject(403, "Invalid Host header")
            # Simple GETs are harmless to allow cross-site (no CORS headers -> pages can't read them),
            # but API calls from other sites are refused outright.
            if self.path.startswith("/api/") and not self._origin_ok():
                return self._reject(403, "Cross-origin request refused")
            return self._handle_get()

        def do_HEAD(self):
            if not self._host_ok():
                return self._reject(403, "Invalid Host header")
            return super().do_HEAD()

        def do_POST(self):
            if not self._host_ok():
                return self._reject(403, "Invalid Host header")
            if not self._origin_ok():
                return self._reject(403, "Cross-origin request refused")
            return self._handle_post()

        def do_OPTIONS(self):
            # No CORS preflight is ever approved.
            return self._reject(403, "CORS not allowed")

        def _handle_get(self):
            path_only = self.path.split("?", 1)[0]

            if path_only == "/" or path_only == "/index.html":
                self.send_response(302)
                self.send_header("Location", "/stats")
                self.end_headers()
                return
            
            elif path_only == "/overlay" or path_only == "/overlay.html":
                self.path = "/overlay.html"
                return super().do_GET()

            elif path_only == "/obs" or path_only == "/obs.html":
                self.path = "/obs.html"
                return super().do_GET()

            elif path_only == "/obs-studio" or path_only == "/obs_studio.html":
                self.path = "/obs_studio.html"
                return super().do_GET()

            elif path_only == "/api/telemetry":
                tm = getattr(game_state, "telemetry_mgr", None)
                payload = tm.get_status() if tm else {"enabled": False, "pending_count": 0, "sent_count": 0}
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
                return

            elif path_only == "/api/community/stats":
                tm = getattr(game_state, "telemetry_mgr", None)
                payload = tm.get_public_stats() if tm else {"ok": False}
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
                return

            elif path_only == "/api/feedback/status":
                fm = getattr(game_state, "feedback_mgr", None)
                if fm is None:
                    from src.engine.feedback_manager import FeedbackManager
                    fm = FeedbackManager()
                    game_state.feedback_mgr = fm
                payload = fm.get_status()
                payload["diagnostics"] = fm.get_system_diagnostics(game_state)
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
                return

            elif path_only == "/api/collection/export":
                cm = getattr(game_state, "collection_mgr", None)
                payload = cm.export_collection_json() if cm else {"owned": {}, "last_sync": 0}
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))
                return

            elif path_only == "/api/collection":
                cm = getattr(game_state, "collection_mgr", None)
                if cm:
                    try:
                        decks = get_recent_decks_func() or []
                        if cm.get_summary().get("unique_cards", 0) == 0:
                            from src.utils.paths import detect_hearthstone_logs_path
                            cm.sync_from_all_logs(detect_hearthstone_logs_path(), extra_decks=decks)
                        elif decks:
                            cm.sync_from_decks(decks)
                    except Exception as _e:
                        log_exception("web_server._handle_get", _e)
                payload = cm.get_summary() if cm else {"unique_cards": 0, "total_copies": 0, "last_sync": 0}
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
                return

            elif path_only == "/api/collection/pack_advisor":
                qs = self.path.split("?", 1)[1] if "?" in self.path else ""
                std_only = "standard=1" in qs
                payload = {"rows": [], "known_cards": 0}
                cm = getattr(game_state, "collection_mgr", None)
                if cm and getattr(game_state, "card_db", None):
                    try:
                        from src.engine.pack_advisor import build_pack_advice
                        payload = build_pack_advice(game_state.card_db, cm.get_owned_count, standard_only=std_only)
                        payload["known_cards"] = int(cm.get_summary().get("unique_cards", 0) or 0)
                    except Exception as _e:
                        log_exception("web_server.pack_advisor", _e)
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
                return

            elif path_only == "/api/collection/search":
                query_str = self.path.split("?", 1)[1] if "?" in self.path else ""
                q_txt = ""
                owned_only = False
                lim = 40
                if query_str:
                    from urllib.parse import parse_qs
                    qs = parse_qs(query_str)
                    q_txt = (qs.get("q") or [""])[0]
                    owned_only = (qs.get("owned_only") or ["0"])[0] in ("1", "true", "True")
                    try:
                        lim = int((qs.get("limit") or ["40"])[0])
                    except ValueError:
                        lim = 40
                cm = getattr(game_state, "collection_mgr", None)
                items = cm.search_cards(query=q_txt, owned_only=owned_only, limit=lim) if cm else []
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps({"cards": items}, ensure_ascii=False).encode("utf-8"))
                return

            elif path_only == "/replays" or path_only == "/replays.html":
                self.path = "/replays.html"
                return super().do_GET()

            elif path_only == "/stats" or path_only == "/stats.html":
                self.path = "/stats.html"
                return super().do_GET()

            elif path_only == "/api/stats":
                query_str = self.path.split("?", 1)[1] if "?" in self.path else ""
                deck_filter = ""
                if query_str:
                    from urllib.parse import parse_qs
                    qs = parse_qs(query_str)
                    deck_filter = (qs.get("deck") or [""])[0]
                sm = getattr(game_state, "stats_mgr", None)
                rec = getattr(game_state, "replay_recorder", None)
                payload = sm.get_analytics_summary(replay_recorder=rec, deck_filter=deck_filter) if sm else {}
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
                return

            elif path_only == "/api/meta/live":
                query_str = self.path.split("?", 1)[1] if "?" in self.path else ""
                from urllib.parse import parse_qs
                qs = parse_qs(query_str) if query_str else {}
                fmt = (qs.get("format") or ["standard"])[0]
                rank = (qs.get("rank") or ["diamond"])[0]
                tp = (qs.get("time") or ["last-patch"])[0]
                cls_f = (qs.get("class") or ["ALL"])[0]
                sort_by = (qs.get("sort") or ["winrate"])[0]
                q_txt = (qs.get("q") or [""])[0]
                refresh = (qs.get("refresh") or ["0"])[0] in ("1", "true", "True")
                queue = (qs.get("queue") or ["ranked"])[0]
                try:
                    min_games = int((qs.get("min_games") or ["0"])[0])
                except ValueError:
                    min_games = 0
                try:
                    min_wr = float((qs.get("min_wr") or ["0"])[0])
                except ValueError:
                    min_wr = 0.0
                try:
                    max_dust = int((qs.get("max_dust") or ["-1"])[0])
                except ValueError:
                    max_dust = -1
                try:
                    limit = int((qs.get("limit") or ["60"])[0])
                except ValueError:
                    limit = 60

                cm = getattr(game_state, "collection_mgr", None)
                if cm and cm.get_summary().get("unique_cards", 0) == 0:
                    try:
                        decks = get_recent_decks_func() or []
                        if decks:
                            cm.sync_from_decks(decks)
                    except Exception as _e:
                        log_exception("web_server._handle_get", _e)

                lm = getattr(game_state, "live_meta_client", None)
                ap = getattr(game_state, "archetype_predictor", None)
                if lm:
                    payload = lm.query_live_decks(
                        game_format=fmt,
                        rank=rank,
                        time_period=tp,
                        hero_class=cls_f,
                        min_games=min_games,
                        min_winrate=min_wr,
                        max_dust=max_dust,
                        sort_by=sort_by,
                        search_query=q_txt,
                        limit=limit,
                        force_refresh=refresh,
                        queue=queue,
                        collection_mgr=cm,
                        fallback_predictor=ap,
                    )
                else:
                    payload = {"source": "unavailable", "decks": [], "total_matching": 0, "data_points": 0}
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
                return

            elif path_only == "/api/meta":
                query_str = self.path.split("?", 1)[1] if "?" in self.path else ""
                fmt = "ALL"
                if query_str:
                    from urllib.parse import parse_qs
                    qs = parse_qs(query_str)
                    fmt = (qs.get("format") or ["ALL"])[0]
                ap = getattr(game_state, "archetype_predictor", None)
                payload = ap.get_meta_explorer_data(game_format=fmt) if ap else {"tier_list": [], "by_class": {}, "total_archetypes": 0}
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
                return

            elif path_only == "/api/replays":
                rec = getattr(game_state, "replay_recorder", None)
                items = rec.list_replays(limit=100) if rec else []
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps({"replays": items}, ensure_ascii=False).encode("utf-8"))
                return

            elif path_only.startswith("/api/replay/"):
                raw_id = os.path.basename(path_only).rsplit(".", 1)[0]
                rec = getattr(game_state, "replay_recorder", None)
                data = rec.load_replay(raw_id) if rec else None
                if data is None:
                    self.send_response(404)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": "Replay not found"}).encode("utf-8"))
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps(data, ensure_ascii=False).encode("utf-8"))
                return

            elif path_only == "/api/logo.png":
                try:
                    from src.utils.paths import get_asset_path
                    logo_path = get_asset_path("topstone_logo.png")
                    if os.path.exists(logo_path):
                        with open(logo_path, "rb") as lf:
                            data = lf.read()
                        self.send_response(200)
                        self.send_header("Content-Type", "image/png")
                        self.send_header("Cache-Control", "public, max-age=86400")
                        self.end_headers()
                        self.wfile.write(data)
                        return
                except Exception:
                    pass
                self.send_response(404)
                self.end_headers()
                return

            elif path_only.startswith("/api/tile/"):
                raw_cid = os.path.basename(path_only).rsplit(".", 1)[0]
                cid = "".join(ch for ch in raw_cid if ch.isalnum() or ch == "_")
                if cid:
                    try:
                        from src.cards.image_cache import CardImageManager
                        cim = CardImageManager.get_instance()
                        tile_path = cim.get_tile_path(cid)
                        if os.path.exists(tile_path) and os.path.getsize(tile_path) > 0:
                            with open(tile_path, "rb") as tf:
                                data = tf.read()
                            mime = "image/png" if data.startswith(b"\x89PNG") else "image/jpeg"
                            self.send_response(200)
                            self.send_header("Content-Type", mime)
                            self.send_header("Cache-Control", "public, max-age=86400")
                            self.end_headers()
                            self.wfile.write(data)
                            return
                    except Exception:
                        pass
                    self.send_response(302)
                    self.send_header("Location", f"https://art.hearthstonejson.com/v1/tiles/{cid}.png")
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()
                return

            elif path_only == "/api/state":
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps(game_state.to_dict(), ensure_ascii=False).encode("utf-8"))
                return

            elif path_only == "/api/i18n":
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                payload = {"locale": get_locale(), "strings": get_all_translations()}
                self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
                return

            elif path_only == "/api/decks":
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                decks = get_recent_decks_func()
                self.wfile.write(json.dumps(decks, ensure_ascii=False).encode("utf-8"))
                return

            elif path_only == "/api/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()

                client_q = sse_manager.add_client()
                # İlk anlık durumu hemen gönder
                initial_payload = f"data: {json.dumps(game_state.to_dict(), ensure_ascii=False)}\n\n"
                try:
                    self.wfile.write(initial_payload.encode("utf-8"))
                    self.wfile.flush()
                    while True:
                        try:
                            msg = client_q.get(timeout=15.0)
                            self.wfile.write(msg.encode("utf-8"))
                            self.wfile.flush()
                        except queue.Empty:
                            # Keepalive ping
                            self.wfile.write(b": ping\n\n")
                            self.wfile.flush()
                except (ConnectionResetError, BrokenPipeError):
                    pass
                finally:
                    sse_manager.remove_client(client_q)
                return

            return super().do_GET()

        def _read_json_body(self, max_bytes: int = 1024 * 1024):
            try:
                content_len = int(self.headers.get("Content-Length", 0))
            except (TypeError, ValueError):
                return None, "Invalid Content-Length"
            if content_len < 0 or content_len > max_bytes:
                return None, "Payload too large"
            raw = self.rfile.read(content_len) if content_len > 0 else b"{}"
            try:
                return json.loads(raw.decode("utf-8")), None
            except Exception as e:
                return None, str(e)

        def _handle_post(self):
            path_only = self.path.split("?", 1)[0]
            if path_only == "/api/select_deck":
                data, err = self._read_json_body()
                if err:
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": err}).encode("utf-8"))
                    return
                try:
                    deckstring = data.get("deckstring")
                    deck_name = data.get("deck_name", t("app.selected_deck"))
                    success = select_deck_func(deck_name, deckstring)
                    self.send_response(200 if success else 400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"success": success}).encode("utf-8"))
                except Exception as e:
                    self.send_response(500)
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": str(e)}).encode("utf-8"))
                return

            elif path_only == "/api/replays/import":
                content_len = int(self.headers.get("Content-Length", 0))
                if content_len <= 0 or content_len > 8 * 1024 * 1024:
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": "Invalid payload size"}).encode("utf-8"))
                    return
                body = self.rfile.read(content_len)
                try:
                    data = json.loads(body.decode("utf-8"))
                    rec = getattr(game_state, "replay_recorder", None)
                    meta = rec.import_replay(data) if rec else None
                    if meta is None:
                        self.send_response(400)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(json.dumps({"error": "Invalid replay JSON"}).encode("utf-8"))
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(json.dumps({"success": True, "replay": meta}, ensure_ascii=False).encode("utf-8"))
                except Exception as e:
                    self.send_response(500)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": str(e)}).encode("utf-8"))
                return

            elif path_only == "/api/replay/share":
                data, err = self._read_json_body()
                result = {"ok": False, "error": err or "invalid"}
                status = 400
                if not err:
                    rec = getattr(game_state, "replay_recorder", None)
                    tm = getattr(game_state, "telemetry_mgr", None)
                    payload = rec.build_share_payload(str(data.get("id", ""))) if rec else None
                    if payload is None:
                        result = {"ok": False, "error": "not_found"}
                        status = 404
                    elif not tm:
                        result = {"ok": False, "error": "no_service"}
                        status = 503
                    else:
                        result = tm.share_replay(payload)
                        status = 200 if result.get("ok") else 502
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))
                return

            elif path_only == "/api/telemetry/toggle":
                data, err = self._read_json_body()
                if err:
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": err}).encode("utf-8"))
                    return
                try:
                    tm = getattr(game_state, "telemetry_mgr", None)
                    enabled = tm.set_enabled(bool(data.get("enabled", False))) if tm else False
                    status_payload = tm.get_status() if tm else {"enabled": enabled}
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(json.dumps(status_payload, ensure_ascii=False).encode("utf-8"))
                except Exception as e:
                    self.send_response(500)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": str(e)}).encode("utf-8"))
                return

            elif path_only == "/api/telemetry/clear":
                tm = getattr(game_state, "telemetry_mgr", None)
                if tm:
                    tm.clear_queue()
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps(tm.get_status() if tm else {"enabled": False, "pending_count": 0}).encode("utf-8"))
                return

            elif path_only == "/api/collection/scan":
                cm = getattr(game_state, "collection_mgr", None)
                decks = get_recent_decks_func() or []
                try:
                    from src.utils.paths import detect_hearthstone_logs_path
                    summary = cm.sync_from_all_logs(detect_hearthstone_logs_path(), extra_decks=decks) if cm else {"unique_cards": 0, "total_copies": 0}
                except Exception:
                    summary = cm.sync_from_decks(decks) if cm else {"unique_cards": 0, "total_copies": 0}
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps(summary, ensure_ascii=False).encode("utf-8"))
                return

            elif path_only == "/api/collection/mark_standard_cr":
                cm = getattr(game_state, "collection_mgr", None)
                summary = cm.mark_standard_rarities_owned(("COMMON", "RARE")) if cm else {"unique_cards": 0, "total_copies": 0}
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps(summary, ensure_ascii=False).encode("utf-8"))
                return

            elif path_only == "/api/collection/mark_deck_owned":
                data, err = self._read_json_body()
                if err:
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": err}).encode("utf-8"))
                    return
                cm = getattr(game_state, "collection_mgr", None)
                cards_map = data.get("cards") or {}
                if not cards_map and data.get("deckstring"):
                    from src.cards.deckstrings import parse_deckstring
                    parsed = parse_deckstring(str(data["deckstring"]))
                    cards_map = dict(parsed.get("cards") or {})
                    for sb in (parsed.get("sideboards") or {}).values():
                        for k, v in (sb or {}).items():
                            cards_map[k] = cards_map.get(k, 0) + v
                summary = cm.mark_cards_owned(cards_map) if cm else {}
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps(summary, ensure_ascii=False).encode("utf-8"))
                return

            elif path_only == "/api/collection/import":
                data, err = self._read_json_body(max_bytes=4 * 1024 * 1024)
                if err:
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": err}).encode("utf-8"))
                    return
                cm = getattr(game_state, "collection_mgr", None)
                summary = cm.import_collection_json(data) if cm else {}
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps(summary, ensure_ascii=False).encode("utf-8"))
                return

            elif path_only == "/api/meta/sync":
                ap = getattr(game_state, "archetype_predictor", None)
                updated = ap.sync_remote_meta(force=True) if ap else False
                payload = ap.get_meta_explorer_data(game_format="ALL") if ap else {"tier_list": [], "by_class": {}, "total_archetypes": 0}
                payload["synced"] = updated
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
                return

            elif path_only == "/api/collection/analyze":
                data, err = self._read_json_body()
                if err:
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": err}).encode("utf-8"))
                    return
                try:
                    cm = getattr(game_state, "collection_mgr", None)
                    if not cm:
                        raise RuntimeError("CollectionManager unavailable")
                    if data.get("deckstring"):
                        res = cm.analyze_deckstring(str(data["deckstring"]), deck_name=str(data.get("deck_name", "")))
                        res["deckstring"] = str(data["deckstring"])
                    else:
                        res = cm.analyze_card_map(data.get("cards") or {}, deck_name=str(data.get("deck_name", "")))
                        if data.get("deckcode"):
                            res["deckstring"] = str(data["deckcode"])
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(json.dumps(res, ensure_ascii=False).encode("utf-8"))
                except Exception as e:
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": str(e)}).encode("utf-8"))
                return

            elif path_only == "/api/collection/update":
                data, err = self._read_json_body()
                if err:
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": err}).encode("utf-8"))
                    return
                try:
                    cm = getattr(game_state, "collection_mgr", None)
                    if cm and data.get("card_id"):
                        cm.set_owned_count(str(data["card_id"]), int(data.get("count", 1)))
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(json.dumps(cm.get_summary() if cm else {}).encode("utf-8"))
                except Exception as e:
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": str(e)}).encode("utf-8"))
                return

            elif path_only == "/api/feedback/submit":
                data, err = self._read_json_body(max_bytes=8_500_000)
                if err:
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": err}).encode("utf-8"))
                    return
                try:
                    fm = getattr(game_state, "feedback_mgr", None)
                    if fm is None:
                        from src.engine.feedback_manager import FeedbackManager
                        fm = FeedbackManager()
                        game_state.feedback_mgr = fm
                    result = fm.submit_report(
                        category=data.get("category", "bug"),
                        title=data.get("title", ""),
                        description=data.get("description", ""),
                        contact=data.get("contact", ""),
                        include_diagnostics=bool(data.get("include_diagnostics", True)),
                        image_b64=data.get("image_b64", ""),
                        image_name=data.get("image_name", ""),
                        game_state=game_state,
                    )
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))
                except Exception as e:
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": str(e)}, ensure_ascii=False).encode("utf-8"))
                return

            elif path_only == "/api/opponent/note":
                data, err = self._read_json_body(max_bytes=64_000)
                if err:
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": err}).encode("utf-8"))
                    return
                try:
                    opp_name = str(data.get("opponent_name", "") or "").strip()
                    note_txt = str(data.get("note", "") or "")
                    res = game_state.stats_mgr.set_opponent_note(opp_name, note_txt) if hasattr(game_state, "stats_mgr") and game_state.stats_mgr else {"opponent_name": opp_name, "note": ""}
                    game_state.notify()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(json.dumps({"ok": True, **res}, ensure_ascii=False).encode("utf-8"))
                except Exception as e:
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": str(e)}, ensure_ascii=False).encode("utf-8"))
                return

            self._reject(404, "Not found")

        def log_message(self, format, *args):
            # HTTP erişim loglarının terminali kirletmemesi için susturuyoruz
            pass

    return TrackerRequestHandler

def run_web_server(host: str, port: int, game_state, sse_manager: SSEManager, web_dir: str, get_recent_decks, select_deck):
    global ACTIVE_WEB_PORT
    handler_cls = create_handler(game_state, sse_manager, web_dir, get_recent_decks, select_deck)
    server = None
    for candidate_port in range(port, port + 5):
        try:
            server = ThreadingHTTPServer((host, candidate_port), handler_cls)
            ACTIVE_WEB_PORT = candidate_port
            break
        except OSError:
            continue
    if server is None:
        print(f"[WebServer] Could not bind ports {port}-{port+4}")
        return
    print(f"[WebServer] HTTP & SSE Server active: http://{host}:{ACTIVE_WEB_PORT} (OBS: http://{host}:{ACTIVE_WEB_PORT}/obs)")
    server.serve_forever()
