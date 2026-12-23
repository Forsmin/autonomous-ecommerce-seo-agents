import csv
import re
from config.settings import get_settings
from tools.cms_connector import WooCommerceConnector

def clean_keyword(name: str) -> str:
    # حذف کلمه «مدل» و کدهای انتهایی برای ساخت کلمه کلیدی استاندارد سئو
    kw = re.sub(r'\s+مدل\s+.*$', '', name).strip()
    words = kw.split()
    return " ".join(words[:5]) if len(words) > 5 else kw

s = get_settings()
c = WooCommerceConnector(s)

print("در حال دریافت محصولات از ووکامرس...")
prods = c._send("GET", c._url("wc/v3/products"), params={"per_page": 100, "status": "publish"}).json()

rows = []
for p in prods:
    if p.get("permalink") and p.get("id") != 1942:  # حذف محصول ۱۹۴۲ که قبلاً آپدیت شد
        kw = clean_keyword(p["name"])
        rows.append({
            "url": p["permalink"],
            "keyword": kw,
            "target_keyword": kw
        })

with open("pages.csv", "w", encoding="utf-8-sig", newline="") as f:
    writer = csv.DictWriter(f, fieldnames=["url", "keyword", "target_keyword"])
    writer.writeheader()
    writer.writerows(rows)

print(f"READY! Total clean product pages saved: {len(rows)}")
