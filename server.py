"""
الخادم المحلي. التشغيل:  python server.py
يستخدم مكتبات Python الأساسية فقط، فما يحتاج تنصيب أي شي.
"""
import json
import os
import secrets
import threading
import webbrowser
from collections import OrderedDict
from datetime import date
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from agent import BASE_URL, AgentError, ShopAgent
from store import Store

HOSTED = bool(os.getenv("RENDER") or os.getenv("HOSTED"))   # على سيرفر لو على الحاسبة
DAILY_LIMIT = 300       # أقصى عدد رسائل باليوم من كل الزوار (على السيرفر فقط)
SESSION_LIMIT = 40
MAX_SESSIONS = 200

HERE = Path(__file__).parent
ENV = HERE / ".env"
TYPES = {".html": "text/html; charset=utf-8", ".json": "application/json", ".woff2": "font/woff2"}
FILES = {f"/{f.name}": f for f in (HERE / "web").iterdir()}
FILES["/"] = HERE / "web" / "index.html"



class Session:
    """كل زائر إله سلته ومحادثته."""
    def __init__(self):
        self.store = Store(None) if HOSTED else Store()
        self.agent = ShopAgent(self.store, os.getenv("AGENT_BASE_URL", BASE_URL))
        self.lock = threading.Lock()
        self.asked = 0


sessions = OrderedDict()
sessions_lock = threading.Lock()
usage = {"day": None, "count": 0}


def over_limit(session):
    if not HOSTED:
        return False
    with sessions_lock:
        if usage["day"] != date.today():
            usage.update(day=date.today(), count=0)
        if usage["count"] >= DAILY_LIMIT or session.asked >= SESSION_LIMIT:
            return True
        usage["count"] += 1
        session.asked += 1
        return False


def read_key():
    if os.getenv("GEMINI_API_KEY"):
        return os.environ["GEMINI_API_KEY"]
    for line in ENV.read_text(encoding="utf-8-sig").splitlines() if ENV.exists() else []:
        if line.startswith("GEMINI_API_KEY="):
            return line.split("=", 1)[1].strip().strip("\"'")
    return ""


def state(store):
    return {"hosted": HOSTED, "has_key": bool(read_key()), "cart": store.summary(),
            "products": [{k: v for k, v in p.items() if k != "tags"} for p in store.products.values()]}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _local(self):
        """نقبل الطلبات من صفحتنا فقط، وعلى الحاسبة من نفس الجهاز فقط."""
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc != host:
            return False
        return HOSTED or host.split(":")[0] in ("localhost", "127.0.0.1")

    def session(self):
        """يلكى جلسة الزائر من الكوكي، أو يفتح وحدة جديدة."""
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", "")).get("sid")
        except CookieError:
            cookie = None
        sid = cookie.value if cookie else ""
        with sessions_lock:
            if sid not in sessions:
                sid = secrets.token_urlsafe(24)
                sessions[sid] = Session()
                self.new_sid = sid
                while len(sessions) > MAX_SESSIONS:
                    sessions.popitem(last=False)
            sessions.move_to_end(sid)
            return sessions[sid]

    def _cookie(self):
        if getattr(self, "new_sid", None):
            secure = "; Secure" if HOSTED else ""
            self.send_header("Set-Cookie", f"sid={self.new_sid}; Path=/; HttpOnly; SameSite=Lax{secure}")
            self.new_sid = None

    def _send(self, code, body, kind="application/json"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._cookie()
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self._local():
            return self._send(403, {"error": "forbidden"})
        if self.path == "/api/state":
            return self._send(200, state(self.session().store))
        file = FILES.get(self.path)
        if not file:
            return self._send(404, {"error": "not found"})
        self._send(200, file.read_bytes(), TYPES.get(file.suffix, "application/octet-stream"))

    def do_POST(self):
        if not self._local() or self.headers.get("Content-Type") != "application/json":
            return self._send(403, {"error": "forbidden"})
        size = int(self.headers.get("Content-Length") or 0)
        if not 0 < size < 20000:
            return self._send(400, {"error": "bad size"})
        s = self.session()
        try:
            data = json.loads(self.rfile.read(size))
            if self.path == "/api/chat":
                return self.chat(s, str(data["text"])[:2000])
            with s.lock:
                if self.path == "/api/key" and not HOSTED:
                    key = "".join(str(data["key"]).split())
                    ENV.write_text(f"GEMINI_API_KEY={key}\n", encoding="utf-8")
                elif self.path == "/api/cart":
                    s.store.set_quantity(int(data["id"]), int(data["quantity"]))
                elif self.path == "/api/reset":
                    s.agent.reset()
                    s.store.clear()
                else:
                    return self._send(404, {"error": "not found"})
            self._send(200, state(s.store))
        except (ValueError, KeyError, TypeError) as e:
            self._send(400, {"error": str(e)})

    def chat(self, s, text):
        """يرسل كل خطوة أول ما تصير، حتى الصفحة تعرضها مباشرة."""
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("X-Accel-Buffering", "no")
        self._cookie()
        self.end_headers()

        def emit(event):
            try:
                self.wfile.write(json.dumps(event, ensure_ascii=False).encode() + b"\n")
                self.wfile.flush()
            except OSError:
                pass    # المستخدم سد الصفحة

        if over_limit(s):
            return emit({"error": "وصل الموقع للحد المسموح من الرسائل. جرب بعدين.", "state": state(s.store)})
        with s.lock:
            try:
                reply = s.agent.ask(text, read_key(), lambda step: emit({"step": step, "state": state(s.store)}))
                emit({"reply": reply, "state": state(s.store)})
            except AgentError as e:
                emit({"error": str(e), "state": state(s.store)})
            except Exception as e:
                s.agent.reset()
                print("error:", repr(e), flush=True)
                emit({"error": "صار خطأ غير متوقع. جرب مرة ثانية.", "state": state(s.store)})


if __name__ == "__main__":
    if HOSTED:
        ThreadingHTTPServer(("0.0.0.0", int(os.getenv("PORT", 10000))), Handler).serve_forever()
    for port in range(int(os.getenv("PORT", 8700)), 65535):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    url = f"http://localhost:{port}"
    print(f"\n  Shop agent is running:  {url}\n  Keep this window open. Press Ctrl+C to stop.\n")
    if not os.getenv("NO_BROWSER"):
        threading.Timer(0.5, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
