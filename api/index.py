"""
نسخة Vercel من الخادم.
السيرفر هنا ما يتذكر شي بين الطلبات، لذلك جلسة الزائر (السلة والمحادثة) تنحفظ عند المتصفح
داخل token موقّع، وأي تعديل عليه ينرفض.
"""
import base64
import hashlib
import hmac
import json
import os
import sys
import zlib
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agent import BASE_URL, AgentError, ShopAgent  # noqa: E402
from store import Store  # noqa: E402

SESSION_LIMIT = 40
MAX_BODY = 1_000_000


def key():
    return os.getenv("GEMINI_API_KEY", "").strip()


def sign(data):
    return hmac.new(b"raff-session:" + key().encode(), data, hashlib.sha256).digest()


class Session:
    def __init__(self, token=""):
        self.store = Store(None)
        self.agent = ShopAgent(self.store, os.getenv("AGENT_BASE_URL", BASE_URL))
        self.asked = 0
        if token:
            self.load(token)

    def load(self, token):
        raw = base64.urlsafe_b64decode(token)
        if not hmac.compare_digest(raw[:32], sign(raw[32:])):
            raise ValueError("bad session")
        unzip = zlib.decompressobj()
        d = json.loads(unzip.decompress(raw[32:], 5_000_000))
        self.asked, self.store.orders = d["asked"], d["orders"]
        self.store.cart = {int(i): q for i, q in d["cart"].items()}
        self.store.coupon = d["coupon"]
        for i, stock in d["stock"].items():
            self.store.products[int(i)]["stock"] = stock
        self.agent.history, self.agent.pending, self.agent.turn = d["history"], d["pending"], d["turn"]

    def token(self):
        data = zlib.compress(json.dumps({
            "asked": self.asked, "orders": self.store.orders, "cart": self.store.cart,
            "coupon": self.store.coupon, "stock": {i: p["stock"] for i, p in self.store.products.items()},
            "history": self.agent.history, "pending": self.agent.pending, "turn": self.agent.turn,
        }, ensure_ascii=False).encode())
        return base64.urlsafe_b64encode(sign(data) + data).decode()

    def state(self, with_token=True):
        s = {"hosted": True, "has_key": bool(key()), "cart": self.store.summary(),
             "products": [{k: v for k, v in p.items() if k != "tags"} for p in self.store.products.values()]}
        return s | {"token": self.token()} if with_token else s


class handler(BaseHTTPRequestHandler):
    def action(self):
        url = urlsplit(self.path)
        return parse_qs(url.query).get("do", [url.path.rstrip("/").split("/")[-1]])[0]

    def send(self, code, body, kind="application/json"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.action() != "state":
            return self.send(404, {"error": "not found"})
        self.send(200, Session().state())

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        if self.headers.get("Content-Type") != "application/json" or not 0 < size < MAX_BODY:
            return self.send(400, {"error": "bad request"})
        try:
            data = json.loads(self.rfile.read(size))
            action = self.action()
            if action == "reset":
                old = Session(data.get("token", ""))
                s = Session()
                s.asked = old.asked
                return self.send(200, s.state())
            s = Session(data.get("token", ""))
            if action == "cart":
                s.store.set_quantity(int(data["id"]), int(data["quantity"]))
                return self.send(200, s.state())
            if action == "chat":
                return self.chat(s, str(data["text"])[:2000])
            self.send(404, {"error": "not found"})
        except (ValueError, KeyError, TypeError, zlib.error) as e:
            self.send(400, {"error": str(e)})

    def chat(self, s, text):
        events = []
        if s.asked >= SESSION_LIMIT:
            events.append({"error": "وصلت للحد المسموح من الرسائل.", "state": s.state()})
        else:
            s.asked += 1
            try:
                reply = s.agent.ask(text, key(), lambda step: events.append({"step": step, "state": s.state(False)}))
                events.append({"reply": reply, "timings": s.agent.timings, "state": s.state()})
            except AgentError as e:
                events.append({"error": str(e), "timings": s.agent.timings, "state": s.state()})
            except Exception as e:
                print("error:", repr(e), flush=True)
                s.agent.reset()
                events.append({"error": "صار خطأ غير متوقع. جرب مرة ثانية.", "state": s.state()})
        self.send(200, b"".join(json.dumps(e, ensure_ascii=False).encode() + b"\n" for e in events),
                  "application/x-ndjson")
