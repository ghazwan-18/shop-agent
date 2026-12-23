"""
المتجر: المنتجات والسلة والطلبات.
كل الأسعار والحسابات هنا بالكود، حتى الموديل ما يخمن أي رقم.
"""
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).parent
FREE_DELIVERY = 75000
COUPONS = {"TALIB10": 10}      # كود الخصم: النسبة المئوية


def normalize(text):
    text = re.sub(r"[\u064B-\u0652\u0640]", "", str(text).lower())
    text = re.sub("[أإآ]", "ا", text)
    for a, b in (("ة", "ه"), ("ى", "ي"), ("گ", "ق"), ("چ", "ج")):
        text = text.replace(a, b)
    return text


def words(text):
    out = set()
    for w in re.findall(r"\w+", normalize(text)):
        for prefix in ("ال", "لل"):
            if w.startswith(prefix) and len(w) > 4:
                w = w[2:]
        if len(w) > 1:
            out.add(w)
    return out


class Store:
    def __init__(self, orders_file=HERE / "orders.json"):
        self.products = {p["id"]: p for p in json.loads((HERE / "products.json").read_text(encoding="utf-8"))}
        self.orders_file = Path(orders_file) if orders_file else None
        try:
            self.orders = json.loads(self.orders_file.read_text(encoding="utf-8")) if self.orders_file else []
        except (FileNotFoundError, json.JSONDecodeError):
            self.orders = []
        self.clear()

    def clear(self):
        self.cart = {}          # رقم المنتج: الكمية
        self.coupon = None

    def product(self, product_id):
        if product_id not in self.products:
            raise ValueError(f"no product with id {product_id}; use search_products to get ids")
        return self.products[product_id]

    def search(self, query="", category="", max_price=None, min_price=None):
        wanted, found = words(query), []
        for p in self.products.values():
            if category and normalize(category) != normalize(p["category"]):
                continue
            if max_price is not None and p["price"] > max_price:
                continue
            if min_price is not None and p["price"] < min_price:
                continue
            name = words(p["name"])
            score = 3 * len(wanted & name) + len(wanted & (words(p["tags"]) | words(p["description"]) | words(p["category"])))
            if wanted and not score:
                continue
            found.append((p["stock"] > 0, score, p))
        found.sort(key=lambda f: (-f[0], -f[1], -f[2]["price"]))
        return [{k: p[k] for k in ("id", "name", "category", "price", "stock", "description")} for _, _, p in found[:8]]

    def set_quantity(self, product_id, quantity):
        product_id, quantity = int(product_id), int(quantity)
        p = self.product(product_id)
        if quantity < 0:
            raise ValueError("quantity cannot be negative")
        if quantity > p["stock"]:
            raise ValueError(f"only {p['stock']} in stock for {p['name']}")
        if quantity:
            self.cart[product_id] = quantity
        else:
            self.cart.pop(product_id, None)

    def use_coupon(self, code):
        code = code.strip().upper()
        if code not in COUPONS:
            raise ValueError("this coupon code is not valid")
        self.coupon = code

    def summary(self, area=None):
        items = [{"id": i, "name": self.products[i]["name"], "price": self.products[i]["price"],
                  "quantity": q, "total": self.products[i]["price"] * q} for i, q in self.cart.items()]
        subtotal = sum(i["total"] for i in items)
        discount = subtotal * COUPONS.get(self.coupon, 0) // 100
        result = {"items": items, "subtotal": subtotal, "coupon": self.coupon, "discount": discount}
        if area is None:
            return result | {"total_without_delivery": subtotal - discount}
        in_baghdad = "بغداد" in area or "baghdad" in area.lower()
        delivery = 0 if subtotal - discount >= FREE_DELIVERY else 5000 if in_baghdad else 8000
        return result | {"delivery": delivery, "total": subtotal - discount + delivery}

    def place_order(self, name, area):
        for i, q in self.cart.items():
            if q > self.products[i]["stock"]:
                raise ValueError(f"{self.products[i]['name']} is no longer available in this quantity")
        order = {"number": 1001 + len(self.orders), "name": name, "area": area, "status": "قيد التجهيز",
                 "date": f"{datetime.now(timezone(timedelta(hours=3))):%Y-%m-%d %H:%M}"} | self.summary(area)
        for i, q in self.cart.items():
            self.products[i]["stock"] -= q
        self.orders.append(order)
        if self.orders_file:
            self.orders_file.write_text(json.dumps(self.orders, ensure_ascii=False, indent=1), encoding="utf-8")
        self.clear()
        return order
