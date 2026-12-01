import os
import json
import time
import queue
import threading
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from typing import Set
from src.utils.i18n import get_all_translations, get_locale, t

class SSEManager:
    """Server-Sent Events (SSE) istemcilerini yönetir."""
    def __init__(self):
        self.clients: Set[queue.Queue] = set()
        self.lock = threading.Lock()

    def add_client(self) -> queue.Queue:
        q = queue.Queue(maxsize=50)
        with self.lock:
            self.clients.add(q)
        return q

    def remove_client(self, q: queue.Queue):
        with self.lock:
            self.clients.discard(q)

    def broadcast(self, data: dict):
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

        def do_GET(self):
            if self.path == "/" or self.path == "/index.html":
                self.path = "/index.html"
                return super().do_GET()
            
            elif self.path == "/overlay" or self.path == "/overlay.html":
                self.path = "/overlay.html"
                return super().do_GET()

            elif self.path == "/api/state":
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(json.dumps(game_state.to_dict(), ensure_ascii=False).encode("utf-8"))
                return

            elif self.path == "/api/i18n":
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                payload = {"locale": get_locale(), "strings": get_all_translations()}
                self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
                return

            elif self.path == "/api/decks":
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                decks = get_recent_decks_func()
                self.wfile.write(json.dumps(decks, ensure_ascii=False).encode("utf-8"))
                return

            elif self.path == "/api/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.send_header("Access-Control-Allow-Origin", "*")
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

        def do_POST(self):
            if self.path == "/api/select_deck":
                content_len = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_len)
                try:
                    data = json.loads(body.decode("utf-8"))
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

        def log_message(self, format, *args):
            # HTTP erişim loglarının terminali kirletmemesi için susturuyoruz
            pass

    return TrackerRequestHandler

def run_web_server(host: str, port: int, game_state, sse_manager: SSEManager, web_dir: str, get_recent_decks, select_deck):
    handler_cls = create_handler(game_state, sse_manager, web_dir, get_recent_decks, select_deck)
    server = ThreadingHTTPServer((host, port), handler_cls)
    print(f"[WebServer] HTTP & SSE Server active: http://{host}:{port}")
    server.serve_forever()
