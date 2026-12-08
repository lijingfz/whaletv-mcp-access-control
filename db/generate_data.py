#!/usr/bin/env python3
"""Generate deterministic demo data for ecommerce_demo as CSV files in db/seed/.

Row counts (see IMPLEMENTATION-PLAN.md §4.2):
  categories 30 | suppliers 40 | products 500 | product_suppliers ~600
  customers 2000 | addresses ~3000 | employees 60
  orders 15000 | order_items ~40000 | payments ~15000 | shipments ~13500 | reviews ~8000

Fixed seed (42) so every deployment produces identical data; the loader
verifies row counts against db/seed/manifest.json.
"""
from __future__ import annotations

import csv
import json
import random
from datetime import date, datetime, timedelta
from pathlib import Path

from faker import Faker

SEED = 42
OUT = Path(__file__).resolve().parent / "seed"
END = datetime(2025, 12, 31, 23, 59, 59)
START = END - timedelta(days=730)  # 24 months

fake = Faker("zh_CN")
Faker.seed(SEED)
rnd = random.Random(SEED)

PROVINCES = {
    "广东": ["广州", "深圳", "东莞", "佛山"], "浙江": ["杭州", "宁波", "温州"], "江苏": ["南京", "苏州", "无锡"],
    "北京": ["北京"], "上海": ["上海"], "四川": ["成都", "绵阳"], "湖北": ["武汉", "宜昌"], "山东": ["青岛", "济南"],
    "福建": ["福州", "厦门"], "湖南": ["长沙", "株洲"], "河南": ["郑州", "洛阳"], "陕西": ["西安"], "重庆": ["重庆"],
}
PROVINCE_WEIGHTS = [20, 12, 12, 8, 8, 7, 6, 6, 5, 5, 5, 3, 3]

CATEGORIES = {
    "手机数码": ["智能手机", "平板电脑", "耳机音箱", "智能手表", "数码配件"],
    "家用电器": ["冰箱", "洗衣机", "空调", "厨房小电", "生活电器"],
    "服饰鞋包": ["男装", "女装", "运动鞋", "箱包", "配饰"],
    "美妆个护": ["护肤", "彩妆", "洗护", "口腔护理"],
    "食品生鲜": ["零食", "饮料", "粮油", "生鲜水果"],
    "家居家装": ["床上用品", "家具", "灯具", "收纳"],
}
BRANDS = {
    "手机数码": ["华为", "小米", "苹果", "OPPO", "vivo", "荣耀", "索尼"],
    "家用电器": ["海尔", "美的", "格力", "西门子", "九阳", "苏泊尔"],
    "服饰鞋包": ["李宁", "安踏", "优衣库", "波司登", "太平鸟"],
    "美妆个护": ["珀莱雅", "薇诺娜", "花西子", "欧莱雅", "舒客"],
    "食品生鲜": ["三只松鼠", "良品铺子", "农夫山泉", "金龙鱼", "佳沃"],
    "家居家装": ["水星家纺", "林氏木业", "欧普照明", "乐扣乐扣"],
}
PRICE_RANGE = {
    "手机数码": (199, 8999), "家用电器": (99, 12999), "服饰鞋包": (59, 1999),
    "美妆个护": (29, 899), "食品生鲜": (9, 399), "家居家装": (39, 5999),
}
CARRIERS = ["顺丰", "中通", "圆通", "京东物流", "邮政"]
DEPARTMENTS = {"销售": 18, "客服": 14, "运营": 10, "技术": 8, "财务": 4, "人事": 3, "管理": 3}
REVIEW_TEXT = {
    5: ["质量很好，物流很快，下次还会回购。", "非常满意，和描述一致，包装完好。", "性价比很高，推荐购买。"],
    4: ["整体不错，就是发货慢了一天。", "东西挺好，包装一般。", "用着还行，价格稍贵。"],
    3: ["一般，没有想象中好。", "凑合能用，不算惊艳。", "中规中矩。"],
    2: ["有点小瑕疵，客服态度还可以。", "和图片有差距，有些失望。"],
    1: ["质量差，不推荐。", "收到就是坏的，退货中。"],
}
# Monthly seasonality (Jan..Dec); 11 (Double 11) and 6 (618) peak.
SEASON = [0.8, 0.7, 0.85, 0.9, 0.95, 1.4, 0.9, 0.9, 1.0, 1.0, 1.9, 1.2]


def pick_province():
    p = rnd.choices(list(PROVINCES), weights=PROVINCE_WEIGHTS)[0]
    return p, rnd.choice(PROVINCES[p])


def ts(d: datetime) -> str:
    return d.strftime("%Y-%m-%d %H:%M:%S")


def rand_dt(a: datetime, b: datetime) -> datetime:
    return a + timedelta(seconds=rnd.randint(0, int((b - a).total_seconds())))


def money(x: float) -> str:
    return f"{x:.2f}"


def write(name: str, header: list[str], rows: list[list]) -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    with (OUT / f"{name}.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    print(f"{name:18s} {len(rows):>7,} rows")
    return len(rows)


def main() -> None:
    manifest: dict[str, int] = {}

    # categories ------------------------------------------------------------
    cats, cat_rows, cid = [], [], 1
    for top, subs in CATEGORIES.items():
        top_id = cid
        cat_rows.append([cid, top, "", 1]); cid += 1
        for s in subs:
            cat_rows.append([cid, s, top_id, 2]); cats.append((cid, top)); cid += 1
    manifest["categories"] = write("categories", ["category_id", "name", "parent_id", "level"], cat_rows)

    # suppliers -------------------------------------------------------------
    sup_rows = []
    for i in range(1, 41):
        p, c = pick_province()
        sup_rows.append([i, fake.company(), fake.name(), fake.phone_number(), p, c, f"{rnd.uniform(3.0, 5.0):.1f}"])
    manifest["suppliers"] = write("suppliers", ["supplier_id", "name", "contact_name", "contact_phone", "province", "city", "rating"], sup_rows)

    # products --------------------------------------------------------------
    prod_rows, products = [], []
    for i in range(1, 501):
        sub_id, top = rnd.choice(cats)
        brand = rnd.choice(BRANDS[top])
        lo, hi = PRICE_RANGE[top]
        price = round(rnd.uniform(lo, hi) / 10) * 10 - 0.1
        cost = round(price * rnd.uniform(0.45, 0.8), 2)
        created = rand_dt(START - timedelta(days=365), START + timedelta(days=400))
        status = "on_sale" if rnd.random() < 0.9 else "off_shelf"
        name = f"{brand} {fake.word()}{rnd.choice(['系列', 'Pro', 'Plus', '青春版', '旗舰版', ''])} {rnd.randint(1, 99)}".strip()
        prod_rows.append([i, f"SKU{i:06d}", name, sub_id, brand, money(price), money(cost), rnd.randint(0, 2000), status, ts(created)])
        products.append((i, price, created, status))
    manifest["products"] = write("products", ["product_id", "sku", "name", "category_id", "brand", "price", "cost_price", "stock_qty", "status", "created_at"], prod_rows)

    # product_suppliers -----------------------------------------------------
    ps_rows, seen = [], set()
    for pid, price, _, _ in products:
        for sid in rnd.sample(range(1, 41), rnd.choice([1, 1, 1, 2])):
            if (pid, sid) in seen:
                continue
            seen.add((pid, sid))
            ps_rows.append([pid, sid, money(price * rnd.uniform(0.4, 0.75)), rnd.randint(3, 30)])
    manifest["product_suppliers"] = write("product_suppliers", ["product_id", "supplier_id", "purchase_price", "lead_days"], ps_rows)

    # customers -------------------------------------------------------------
    cust_rows, customers = [], []
    for i in range(1, 2001):
        p, c = pick_province()
        gender = rnd.choice("MF")
        created = rand_dt(START - timedelta(days=365), END - timedelta(days=30))
        vip = rnd.choices([0, 1, 2, 3], weights=[55, 25, 14, 6])[0]
        cust_rows.append([i, fake.name_male() if gender == "M" else fake.name_female(), fake.email(), fake.phone_number(),
                          gender, fake.date_of_birth(minimum_age=18, maximum_age=65).isoformat(), p, c, vip, ts(created)])
        customers.append((i, created, vip, p, c))
    manifest["customers"] = write("customers", ["customer_id", "full_name", "email", "phone", "gender", "birth_date", "province", "city", "vip_level", "created_at"], cust_rows)

    # addresses -------------------------------------------------------------
    addr_rows, cust_addrs, aid = [], {}, 1
    for cid_, _, _, p, c in customers:
        n = rnd.choices([1, 2, 3], weights=[45, 40, 15])[0]
        cust_addrs[cid_] = []
        for k in range(n):
            pp, cc = (p, c) if k == 0 else pick_province()
            addr_rows.append([aid, cid_, fake.name(), fake.phone_number(), pp, cc, fake.district(), fake.street_address(), 1 if k == 0 else 0])
            cust_addrs[cid_].append(aid); aid += 1
    manifest["addresses"] = write("addresses", ["address_id", "customer_id", "recipient", "phone", "province", "city", "district", "street", "is_default"], addr_rows)

    # employees -------------------------------------------------------------
    emp_rows, eid = [], 1
    mgr_ids = {}
    for dept, n in DEPARTMENTS.items():
        base = {"销售": 9000, "客服": 7000, "运营": 11000, "技术": 20000, "财务": 12000, "人事": 10000, "管理": 35000}[dept]
        for k in range(n):
            is_mgr = k == 0
            title = f"{dept}总监" if is_mgr else rnd.choice([f"{dept}专员", f"高级{dept}专员", f"{dept}主管"])
            salary = base * (2.2 if is_mgr else rnd.uniform(0.8, 1.5))
            emp_rows.append([eid, fake.name(), f"emp{eid:03d}@whaletv-demo.example", dept, title,
                             fake.date_between(start_date="-10y", end_date="-3m").isoformat(), money(salary),
                             "" if is_mgr else mgr_ids[dept]])
            if is_mgr:
                mgr_ids[dept] = eid
            eid += 1
    manifest["employees"] = write("employees", ["employee_id", "name", "email", "department", "title", "hire_date", "salary", "manager_id"], emp_rows)

    # orders / order_items / payments / shipments / reviews -------------------
    # Build month buckets with seasonality.
    months = []
    cur = START.replace(day=1)
    while cur <= END:
        months.append(cur)
        nxt = (cur.replace(day=28) + timedelta(days=4)).replace(day=1)
        cur = nxt
    weights = [SEASON[m.month - 1] for m in months]

    on_sale = [p for p in products if p[3] == "on_sale"]
    vip_pool = [c for c in customers]
    vip_w = [1 + c[2] * 1.2 for c in vip_pool]  # VIPs order more

    order_rows, item_rows, pay_rows, ship_rows, rev_rows = [], [], [], [], []
    item_id = pay_id = ship_id = rev_id = 1
    for oid in range(1, 15001):
        m = rnd.choices(months, weights=weights)[0]
        m_end = min((m.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(seconds=1), END)
        odt = rand_dt(m, m_end)
        cust = rnd.choices(vip_pool, weights=vip_w)[0]
        cid_ = cust[0]
        if odt < cust[1]:
            odt = cust[1] + timedelta(hours=rnd.randint(1, 72))
        addr = rnd.choice(cust_addrs[cid_])
        channel = rnd.choices(["app", "web", "miniprogram", "offline"], weights=[55, 20, 20, 5])[0]
        status = rnd.choices(["delivered", "shipped", "paid", "created", "cancelled", "refunded"],
                             weights=[70, 8, 6, 4, 7, 5])[0]
        n_items = rnd.choices([1, 2, 3, 4], weights=[55, 28, 12, 5])[0]
        total = 0.0
        for pid, price, pcreated, _ in rnd.sample(on_sale, n_items):
            qty = rnd.choices([1, 2, 3], weights=[75, 18, 7])[0]
            unit = round(price * rnd.choice([1, 1, 1, 0.95, 0.9, 0.85]), 2)
            sub = round(unit * qty, 2)
            total += sub
            item_rows.append([item_id, oid, pid, qty, money(unit), money(sub)])
            if status == "delivered" and rnd.random() < 0.55:
                rating = rnd.choices([5, 4, 3, 2, 1], weights=[55, 25, 10, 6, 4])[0]
                rev_rows.append([rev_id, item_id, cid_, pid, rating, rnd.choice(REVIEW_TEXT[rating]),
                                 ts(odt + timedelta(days=rnd.randint(5, 25)))])
                rev_id += 1
            item_id += 1
        discount = round(total * rnd.choice([0, 0, 0, 0.05, 0.1, 0.15]), 2) if total > 100 else 0.0
        shipping = 0.0 if total >= 99 else 10.0
        pay = round(total - discount + shipping, 2)
        order_rows.append([oid, f"SO{odt:%Y%m%d}{oid:06d}", cid_, addr, status, channel, ts(odt),
                           money(total), money(discount), money(shipping), money(pay)])

        if status != "created":
            method = rnd.choices(["alipay", "wechat", "card", "cod"], weights=[40, 45, 12, 3])[0]
            if status == "cancelled":
                pstat, paid_at = ("failed", "") if rnd.random() < 0.5 else ("refunded", ts(odt + timedelta(minutes=rnd.randint(1, 30))))
            elif status == "refunded":
                pstat, paid_at = "refunded", ts(odt + timedelta(minutes=rnd.randint(1, 30)))
            else:
                pstat, paid_at = "success", ts(odt + timedelta(minutes=rnd.randint(1, 30)))
            pay_rows.append([pay_id, oid, method, money(pay), pstat, paid_at, f"TX{fake.hexify('^' * 24).upper()}"])
            pay_id += 1

        if status in ("shipped", "delivered", "refunded"):
            shipped = odt + timedelta(hours=rnd.randint(6, 48))
            if status == "shipped":
                sstat, delivered = "in_transit", ""
            elif status == "delivered":
                sstat, delivered = "delivered", ts(shipped + timedelta(days=rnd.randint(1, 6)))
            else:
                sstat, delivered = "returned", ts(shipped + timedelta(days=rnd.randint(1, 6)))
            ship_rows.append([ship_id, oid, rnd.choice(CARRIERS), f"{rnd.choice(['SF', 'ZT', 'YT', 'JD', 'EMS'])}{rnd.randint(10**11, 10**12 - 1)}",
                              ts(shipped), delivered, sstat])
            ship_id += 1

    manifest["orders"] = write("orders", ["order_id", "order_no", "customer_id", "address_id", "status", "channel", "order_date", "total_amount", "discount_amount", "shipping_fee", "pay_amount"], order_rows)
    manifest["order_items"] = write("order_items", ["item_id", "order_id", "product_id", "quantity", "unit_price", "subtotal"], item_rows)
    manifest["payments"] = write("payments", ["payment_id", "order_id", "method", "amount", "status", "paid_at", "transaction_ref"], pay_rows)
    manifest["shipments"] = write("shipments", ["shipment_id", "order_id", "carrier", "tracking_no", "shipped_at", "delivered_at", "status"], ship_rows)
    manifest["reviews"] = write("reviews", ["review_id", "order_item_id", "customer_id", "product_id", "rating", "content", "created_at"], rev_rows)

    # Load order matters for readability; no FK constraints are declared so it is not enforced.
    manifest_doc = {
        "seed": SEED,
        "load_order": ["categories", "suppliers", "products", "product_suppliers", "customers", "addresses",
                       "employees", "orders", "order_items", "payments", "shipments", "reviews"],
        "row_counts": manifest,
    }
    (OUT / "manifest.json").write_text(json.dumps(manifest_doc, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"total {sum(manifest.values()):,} rows -> {OUT}")


if __name__ == "__main__":
    main()
