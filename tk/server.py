"""Local web backend for the TradeKing dashboard (stdlib only)."""
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .core import APP_DIR, DATA_DIR


def web_dir():
    base = getattr(sys, "_MEIPASS", APP_DIR)
    return os.path.join(base, "web")


class Handler(BaseHTTPRequestHandler):
    engine = None

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        if not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body, default=str).encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionError, OSError):
            pass

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def do_GET(self):
        e = self.engine
        path = self.path.split("?")[0]
        try:
            if path in ("/", "/index.html"):
                with open(os.path.join(web_dir(), "index.html"), "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            if path == "/api/state":
                return self._send(200, e.state())
            if path == "/api/report":
                p = os.path.join(DATA_DIR, "report.json")
                if not os.path.exists(p):
                    p = os.path.join(getattr(sys, "_MEIPASS", APP_DIR), "data", "report.json")
                with open(p, "rb") as f:
                    return self._send(200, f.read())
            if path == "/api/journal":
                return self._send(200, e.journal())
            if path == "/api/global":
                snap = e.globe.snapshot() if e.globe else {}
                snap["in_play"] = e.stocks_in_play() if not e.replay else []
                return self._send(200, snap)
            if path == "/api/week":
                return self._send(200, {"status": e._week_status(), "result": e.week_result()})
            self._send(404, {"error": "not found"})
        except Exception as ex:
            self._send(500, {"error": str(ex)})

    def do_POST(self):
        e = self.engine
        path = self.path.split("?")[0]
        try:
            b = self._body()
            if path == "/api/login":
                name = e.login(b.get("mpin", ""), b.get("totp", ""))
                return self._send(200, {"ok": True, "name": name})
            if path == "/api/logout":
                e.logout()
                return self._send(200, {"ok": True})
            if path == "/api/settings":
                return self._send(200, {"ok": True, "settings": e.update_settings(b)})
            if path == "/api/replay":
                if b.get("action") == "stop":
                    e.stop_replay()
                else:
                    threading.Thread(target=self._replay, args=(e, b), daemon=True).start()
                return self._send(200, {"ok": True})
            if path == "/api/week":
                e.start_week_review(int(b.get("days", 5)))
                return self._send(200, {"ok": True})
            if path == "/api/gold/refresh":
                threading.Thread(target=e.globe.refresh_gold, daemon=True).start()
                return self._send(200, {"ok": True})
            if path == "/api/swing/refresh":
                threading.Thread(target=e.refresh_swing, daemon=True).start()
                return self._send(200, {"ok": True})
            self._send(404, {"error": "not found"})
        except Exception as ex:
            self._send(400, {"ok": False, "error": str(ex)})

    @staticmethod
    def _replay(e, b):
        try:
            e.start_replay(b.get("day") or None, float(b.get("speed", 2)), bool(b.get("week")))
        except Exception as ex:
            e.log(f"Replay failed: {ex}", "error")


def serve(engine, port=0):
    Handler.engine = engine
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd.server_address[1]
