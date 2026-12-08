#!/usr/bin/env python3
"""Build docs/solution-showcase.html: one self-contained file.

- Injects the L2 policy (policy/data-policy.json), sample customer rows and the GRANT
  statements so the page always matches what is deployed.
- Subsets Alibaba PuHuiTi (Light / Regular / Medium) to the characters actually used
  and embeds them as base64 WOFF2.

Usage:  python docs/showcase/build.py
"""
from __future__ import annotations

import base64
import csv
import html
import io
import json
import os
import re
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont

ROOT = Path(__file__).resolve().parents[2]
SRC = Path(__file__).with_name("showcase.src.html")
OUT = ROOT / "docs" / "solution-showcase.html"
FONT_DIR = Path(os.environ.get("PUHUI_DIR", Path.home() / ".local/share/fonts/puhuiti"))
WEIGHTS = {300: "Alibaba-PuHuiTi-Light.ttf", 400: "Alibaba-PuHuiTi-Regular.ttf", 500: "Alibaba-PuHuiTi-Medium.ttf"}


def policy_json() -> str:
    p = json.loads((ROOT / "policy" / "data-policy.json").read_text(encoding="utf-8"))
    slim = {
        "role_priority": p["role_priority"],
        "all_tables": p["all_tables"],
        "roles": {k: {"group": v["group"], "db_user": v["db_user"], "tables": v["tables"]} for k, v in p["roles"].items()},
    }
    return json.dumps(slim, ensure_ascii=False, separators=(",", ":"))


def customers_json(n: int = 5) -> str:
    with (ROOT / "db" / "seed" / "customers.csv").open(encoding="utf-8") as f:
        rows = [r for _, r in zip(range(n), csv.DictReader(f))]
    for r in rows:
        r["created_at"] = r["created_at"][:10]
    return json.dumps(rows, ensure_ascii=False, separators=(",", ":"))


def products_json(n: int = 3) -> str:
    with (ROOT / "db" / "seed" / "products.csv").open(encoding="utf-8") as f:
        rows = [{"name": r["name"], "price": r["price"]} for _, r in zip(range(n), csv.DictReader(f))]
    return json.dumps(rows, ensure_ascii=False, separators=(",", ":"))


def grants_html() -> str:
    lines = [ln for ln in (ROOT / "db" / "grants.sql").read_text(encoding="utf-8").splitlines() if ln.startswith("GRANT")]
    out, current = [], None
    for ln in lines:
        user = re.search(r"TO '([^']+)'", ln).group(1)
        if user != current:
            if current:
                out.append("")
            out.append(f"-- {user}")
            current = user
        out.append(ln)
    return html.escape("\n".join(out))


def font_faces(text: str) -> str:
    chars = set(text) | {chr(c) for c in range(0x20, 0x7F)} | set("，。、；：？！“”‘’（）《》【】—…·●○✓✕←→↑↓①②③④⑤⑥⑦⑧⑨⑩⑪⑫")
    unicodes = sorted(ord(c) for c in chars if ord(c) >= 0x20)
    faces = []
    for weight, name in WEIGHTS.items():
        font = TTFont(FONT_DIR / name)
        opts = subset.Options()
        opts.flavor = "woff2"
        opts.layout_features = ["*"]
        opts.name_IDs = ["*"]
        opts.notdef_outline = True
        sub = subset.Subsetter(opts)
        sub.populate(unicodes=unicodes)
        sub.subset(font)
        buf = io.BytesIO()
        font.flavor = "woff2"
        font.save(buf)
        b64 = base64.b64encode(buf.getvalue()).decode()
        faces.append(
            f"@font-face{{font-family:'PuHui';font-weight:{weight};font-style:normal;font-display:swap;"
            f"src:url(data:font/woff2;base64,{b64}) format('woff2');}}"
        )
        print(f"  weight {weight}: {len(buf.getvalue()) / 1024:.0f} KB")
    return "\n".join(faces)


def main() -> None:
    page = SRC.read_text(encoding="utf-8")
    page = page.replace("/*__POLICY__*/null", policy_json())
    page = page.replace("/*__CUSTOMERS__*/null", customers_json())
    page = page.replace("/*__PRODUCTS__*/null", products_json())
    page = page.replace("<!--__GRANTS__-->", grants_html())
    print(f"subsetting PuHuiTi from {FONT_DIR}")
    page = page.replace("/*__FONTS__*/", font_faces(page))
    OUT.write_text(page, encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)} ({OUT.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
