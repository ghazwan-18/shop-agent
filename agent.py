"""
ايجنت المتجر: الموديل يقرر، والكود ينفذ.
الحلقة: يفكر -> يطلب أداة -> ننفذها -> يشوف النتيجة -> يكرر لحد ما يخلص.
"""
import json
import time
import urllib.error
import urllib.request

BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
MODELS = ["gemini-3.1-flash-lite", "gemini-3.5-flash", "gemini-2.5-flash"]     # الأسرع أول
TIMEOUT = 20         # إذا الموديل تأخر أكثر من هذا (ثانية)، نجرب اللي بعده
MAX_STEPS = 10

SYSTEM_PROMPT = """You are the sales assistant of "رفّ", a small demo online shop in Iraq. Prices are in Iraqi dinars.
Reply in the customer's language and dialect (usually Iraqi Arabic). Be friendly, short and honest.

Rules:
- Products, prices, stock and totals come only from the tools. Never invent or calculate them yourself.
- To suggest products call search_products. Use the customer's budget as max_price. Categories: الكترونيات, العاب, البيت, هدايا, الدراسة.
- If a search finds nothing, try other words or no query at all. If it still fails, say the shop does not have it.
- Suggest at most 3 products and say in a few words why each one fits. If a product is out of stock, say so.
- Add to the cart only what the customer asked for or agreed to.
- To order: you need the customer's name and area. Call prepare_order, show the summary, and ask for confirmation. Call confirm_order only after the customer clearly agrees in a new message.
- Never mention a coupon code the customer did not give you.
- This is a demo: never ask for a card number, password or phone number. Payment is on delivery.
- Write prices like 25,000 د.ع. Do not use tables."""


def _tool(name, description, properties=None, required=()):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties or {}, "required": list(required)}}}


TEXT, NUMBER = {"type": "string"}, {"type": "integer"}
TOOLS = [
    _tool("search_products", "Search the shop. All filters are optional. Returns up to 8 products.",
          {"query": TEXT | {"description": "Arabic keywords, for example: سماعة or هدية ام"},
           "category": TEXT, "max_price": NUMBER, "min_price": NUMBER}),
    _tool("add_to_cart", "Add a quantity of a product to the cart.",
          {"product_id": NUMBER, "quantity": NUMBER}, ["product_id", "quantity"]),
    _tool("change_quantity", "Set the quantity of a product in the cart. 0 removes it.",
          {"product_id": NUMBER, "quantity": NUMBER}, ["product_id", "quantity"]),
    _tool("view_cart", "Cart items, discount and total."),
    _tool("apply_coupon", "Apply a coupon code the customer gave.", {"code": TEXT}, ["code"]),
    _tool("prepare_order", "Prepare the order and get the final total with delivery. Does not place it.",
          {"name": TEXT, "area": TEXT | {"description": "Governorate and area, for example: بغداد، الكرادة"}},
          ["name", "area"]),
    _tool("confirm_order", "Place the prepared order. Works only after the customer confirmed in a new message."),
    _tool("track_order", "Status of an order by its number.", {"order_number": NUMBER}, ["order_number"]),
]


class AgentError(Exception):
    pass


class ShopAgent:
    def __init__(self, store, base_url=BASE_URL):
        self.store, self.base_url = store, base_url
        self.models = list(MODELS)
        self.timings = []       # زمن كل رد، لمتابعة السرعة
        self.reset()

    def reset(self):
        self.history, self.pending, self.turn = [], None, 0

    # ------------------------------------------------------- الأدوات
    def search_products(self, query="", category="", max_price=None, min_price=None):
        return {"products": self.store.search(query, category, max_price, min_price)}

    def add_to_cart(self, product_id, quantity):
        product_id, quantity = int(product_id), int(quantity)
        if quantity < 1:
            raise ValueError("quantity must be at least 1")
        self.store.set_quantity(product_id, self.store.cart.get(product_id, 0) + quantity)
        return self.store.summary()

    def change_quantity(self, product_id, quantity):
        self.store.set_quantity(product_id, quantity)
        return self.store.summary()

    def view_cart(self):
        return self.store.summary()

    def apply_coupon(self, code):
        self.store.use_coupon(code)
        return self.store.summary()

    def prepare_order(self, name, area):
        if not self.store.cart:
            raise ValueError("the cart is empty")
        if not name.strip() or not area.strip():
            raise ValueError("ask the customer for the name and the area")
        summary = self.store.summary(area)
        self.pending = {"name": name, "area": area, "turn": self.turn, "summary": summary}
        return summary | {"next": "show this to the customer and ask for confirmation"}

    def confirm_order(self):
        # حماية بالكود: ما ينحجز طلب إلا إذا الزبون شاف الملخص ورد برسالة جديدة
        p = self.pending
        if not p:
            raise ValueError("call prepare_order first")
        if p["turn"] == self.turn:
            raise ValueError("the customer has not confirmed yet; show the summary and wait for the reply")
        if p["summary"] != self.store.summary(p["area"]):
            self.pending = None
            raise ValueError("the cart changed; call prepare_order again and show the new total")
        self.pending = None
        return self.store.place_order(p["name"], p["area"])

    def track_order(self, order_number):
        for order in self.store.orders:
            if order["number"] == order_number:
                return {k: order[k] for k in ("number", "status", "date", "total")}
        raise ValueError("no order with this number")

    def run_tool(self, name, arguments):
        if name not in {t["function"]["name"] for t in TOOLS}:
            return {"error": f"unknown tool {name}"}
        try:
            return getattr(self, name)(**json.loads(arguments or "{}"))
        except (ValueError, TypeError, KeyError, AttributeError) as e:
            return {"error": str(e)}        # الموديل يقرا الخطأ ويصلح خطوته

    # ------------------------------------------------------- الموديل
    def _think(self, key, tool_choice="auto"):
        failure = ""
        for model in list(self.models):
            body = {"model": model, "tools": TOOLS, "tool_choice": tool_choice,
                    "messages": [{"role": "system", "content": SYSTEM_PROMPT}] + self.history}
            request = urllib.request.Request(
                self.base_url + "chat/completions", json.dumps(body).encode(),
                {"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
            started = time.time()
            try:
                with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                    message = json.load(response)["choices"][0]["message"]
                self.models.sort(key=lambda m: m != model)
                self.timings.append(f"{model} {time.time() - started:.1f}s")
                return message
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")
                if e.code in (401, 403) or "api key" in detail.lower():
                    raise AgentError("مفتاح الـ API غير صحيح. غيّره من زر المفتاح فوك.") from e
                if e.code not in (404, 429) and e.code < 500:
                    raise AgentError(f"الخدمة رفضت الطلب ({e.code}): {detail[:300]}") from e
                self.timings.append(f"{model} error {e.code}")
                failure = "limit" if e.code == 429 else failure or f"({e.code})"
            except (KeyError, IndexError, json.JSONDecodeError):
                failure = failure or "(رد فارغ)"
            except TimeoutError:
                failure = failure or "(تأخر بالرد)"
            except OSError as e:        # انقطاع النت
                if isinstance(getattr(e, "reason", None), TimeoutError):
                    failure = failure or "(تأخر بالرد)"
                    continue
                raise AgentError("ماكو اتصال بالخدمة. تأكد من الإنترنت وجرب مرة ثانية.") from e
        if failure == "limit":
            raise AgentError("خلص الحد المجاني حالياً. انتظر دقيقة وجرب، وإذا بقى فالحد اليومي خلص.")
        raise AgentError(f"الموديل ما متوفر هسه {failure}. جرب بعد شوية.")

    def ask(self, text, key, on_step):
        """حلقة الايجنت."""
        starts = [i for i, m in enumerate(self.history) if m["role"] == "user"]
        if len(starts) >= 12:
            self.history = self.history[starts[-11]:]
        backup = list(self.history)
        self.turn += 1
        self.history.append({"role": "user", "content": text})
        try:
            for step in range(MAX_STEPS + 1):
                message = self._think(key, "auto" if step < MAX_STEPS else "none")
                calls = message.get("tool_calls")
                self.history.append({k: v for k, v in message.items() if v is not None})
                if not calls or step == MAX_STEPS:
                    return message.get("content") or "تم."
                for call in calls:
                    name, arguments = call["function"]["name"], call["function"]["arguments"]
                    output = self.run_tool(name, arguments)
                    self.history.append({"role": "tool", "tool_call_id": call["id"],
                                         "content": json.dumps(output, ensure_ascii=False)})
                    on_step({"tool": name, "input": arguments, "output": output})
        except AgentError:
            self.history = backup
            raise
