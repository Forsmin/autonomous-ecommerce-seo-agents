"""Torob & Emalls marketplace feed generator + title memory.

Generates and refreshes:
- `outputs/feeds/torob_products.json`
- `outputs/feeds/emalls_products.json`

Each product uses:
- `marketplace_title` (from WooCommerce meta `_fashionpoosh_torob_title`, then the
  local title-strategy memory, then a deterministic attribute-rich title),
- real WooCommerce price converted to IRT (Toman),
- real stock status and image URLs,
- product permalink, SKU, brand and category.

`data/title_strategies.json` remembers the engineered titles for every URL so
feeds and reports stay in sync even before the CMS meta is live.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Optional

from pydantic import BaseModel, Field

from agents.keyword_strategist import build_marketplace_title, extract_model_code
from config.logging import log_agent, log_warning
from config.settings import Settings
from state.graph_state import KeywordStrategy, PageContext
from tools.cms_connector import get_connector
from tools.text_utils import (
    html_to_text,
    normalize_model_codes_in_text,
    normalize_persian,
    truncate_at_word,
)


class FeedSyncResult(BaseModel):
    ok: bool = False
    generated_at: str = ""
    feeds_dir: str = ""
    torob_path: str = ""
    emalls_path: str = ""
    torob_feed_path: str = ""
    emalls_feed_path: str = ""
    product_count: int = 0
    titles_from_meta: int = 0
    titles_from_memory: int = 0
    titles_generated: int = 0
    warnings: list[str] = Field(default_factory=list)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _today() -> str:
    return datetime.now().date().isoformat()


# -----------------------------------------------------------------------------
# Title strategy memory
# -----------------------------------------------------------------------------
def title_memory_path(settings: Settings):
    return settings.ensure_data_dir() / "title_strategies.json"


def load_title_memory(settings: Settings) -> dict[str, Any]:
    path = title_memory_path(settings)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _normalize_url(url: str) -> str:
    return (url or "").strip().split("#")[0].rstrip("/")


def remember_title_strategy(
    settings: Settings,
    url: str,
    strategy: KeywordStrategy,
    *,
    marketplace_title: Optional[str] = None,
) -> str:
    """Store the engineered titles for a URL in data/title_strategies.json."""
    memory = load_title_memory(settings)
    key = _normalize_url(url)
    memory[key] = {
        "url": key,
        "primary_keyword": strategy.primary_keyword,
        "secondary_keywords": list(strategy.secondary_keywords),
        "optimized_h1": strategy.optimized_h1,
        "meta_title": strategy.meta_title,
        "marketplace_title": marketplace_title or strategy.marketplace_title,
        "model_code": strategy.model_code,
        "source": strategy.source,
        "updated_at": _now_iso(),
    }
    path = title_memory_path(settings)
    path.write_text(json.dumps(memory, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(path)


def _meta_mapping(product: dict[str, Any]) -> dict[str, Any]:
    meta = product.get("meta_data")
    mapping: dict[str, Any] = {}
    if isinstance(meta, list):
        for item in meta:
            if isinstance(item, dict) and item.get("key"):
                mapping[str(item["key"])] = item.get("value")
    elif isinstance(meta, dict):
        mapping = meta
    return mapping


# -----------------------------------------------------------------------------
# Product -> feed item
# -----------------------------------------------------------------------------
def _html_to_plain(value: Any, limit: int = 300) -> str:
    text = html_to_text(str(value or ""))
    return truncate_at_word(text, limit) if text else ""


def _attributes_map(product: dict[str, Any]) -> dict[str, list[str]]:
    attributes: dict[str, list[str]] = {}
    for attr in product.get("attributes") or []:
        if not isinstance(attr, dict):
            continue
        name = normalize_persian(str(attr.get("name") or "")).strip()
        options = [normalize_persian(str(option)).strip() for option in (attr.get("options") or []) if str(option).strip()]
        if name and options:
            attributes[name] = options
    return attributes


def _product_url(settings: Settings, product: dict[str, Any]) -> str:
    permalink = str(product.get("permalink") or "").strip()
    if permalink:
        return permalink
    slug = str(product.get("slug") or "").strip()
    if slug:
        return f"{settings.cms_base_url}/product/{slug}/" if settings.cms_base_url else f"{settings.site_root}/product/{slug}/"
    return f"{settings.site_root}/?p={product.get('id', '')}"


def _price_irt(settings: Settings, product: dict[str, Any]) -> Optional[int]:
    raw = product.get("price")
    if raw in (None, ""):
        raw = product.get("sale_price")
    if raw in (None, ""):
        raw = product.get("regular_price")
    if raw in (None, ""):
        return None
    try:
        value = float(str(raw).replace(",", ""))
    except (TypeError, ValueError):
        return None
    currency = str(product.get("currency") or settings.store_currency or "IRR").upper()
    if currency == "IRR":
        value = value / 10.0
    if value <= 0:
        return None
    return int(round(value))


def _old_price_irt(settings: Settings, product: dict[str, Any], price_irt: Optional[int]) -> int:
    """Regular price in IRT when it is higher than the current price, else 0."""
    regular_raw = product.get("regular_price")
    if regular_raw in (None, ""):
        regular_raw = product.get("price")
    if regular_raw in (None, "") or price_irt is None:
        return 0
    try:
        value = float(str(regular_raw).replace(",", ""))
    except (TypeError, ValueError):
        return 0
    currency = str(product.get("currency") or settings.store_currency or "IRR").upper()
    if currency == "IRR":
        value = value / 10.0
    old_price = int(round(value))
    return old_price if old_price > price_irt else 0


def _availability(product: dict[str, Any]) -> tuple[str, str]:
    stock_status = str(product.get("stock_status") or "").strip().lower()
    if not stock_status:
        stock_status = "instock" if product.get("in_stock") else "outofstock"
    availability = "instock" if stock_status == "instock" else "preorder" if stock_status == "onbackorder" else "outofstock"
    return stock_status, availability


def _images(product: dict[str, Any]) -> list[str]:
    urls: list[str] = []
    for image in product.get("images") or []:
        if isinstance(image, dict):
            src = str(image.get("src") or "").strip()
        else:
            src = str(image or "").strip()
        if src.startswith(("http://", "https://")) and src not in urls:
            urls.append(src)
    return urls


def _category_name(product: dict[str, Any]) -> str:
    for category in product.get("categories") or []:
        if isinstance(category, dict) and category.get("name"):
            return normalize_persian(str(category["name"]))
    return ""


def _brand_for(product: dict[str, Any], attributes: dict[str, list[str]], marketplace_title: str) -> str:
    for key, values in attributes.items():
        if "برند" in key.casefold() or "brand" in key.casefold():
            if values:
                return values[0]
    for raw in product.get("brands") or []:
        if isinstance(raw, dict) and raw.get("name"):
            return normalize_persian(str(raw["name"]))
    # Fall back to the first word(s) if the title already carries the store brand.
    return ""


def build_feed_items(
    settings: Settings,
    products: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, int], list[str]]:
    """Build Torob/Emalls items from raw WooCommerce products."""
    memory = load_title_memory(settings)
    stats = {"from_meta": 0, "from_memory": 0, "generated": 0}
    items: list[dict[str, Any]] = []
    warnings: list[str] = []
    generated_at = _now_iso()

    for product in products:
        if not isinstance(product, dict):
            continue
        url = _product_url(settings, product)
        name = normalize_persian(str(product.get("name") or "")).strip()
        meta = _meta_mapping(product)
        title_from_meta = normalize_persian(str(meta.get("_fashionpoosh_torob_title") or "")).strip()
        remembered = memory.get(_normalize_url(url)) or {}
        title_from_memory = normalize_persian(str(remembered.get("marketplace_title") or "")).strip()

        attributes = _attributes_map(product)
        categories = [
            normalize_persian(str(cat.get("name")))
            for cat in (product.get("categories") or [])
            if isinstance(cat, dict) and cat.get("name")
        ]
        images = _images(product)
        page = PageContext(
            url=url,
            page_type="product",
            name=name,
            sku=str(product.get("sku")) if product.get("sku") else None,
            categories=categories,
            attributes=attributes,
            images=[],
            currency=str(product.get("currency") or settings.store_currency or "IRR"),
            source="woocommerce",
        )
        model_code = extract_model_code(page)
        if title_from_meta:
            marketplace_title = title_from_meta
            stats["from_meta"] += 1
        elif title_from_memory:
            marketplace_title = title_from_memory
            stats["from_memory"] += 1
        else:
            marketplace_title = build_marketplace_title(page, settings, model_code, name or url)
            stats["generated"] += 1
        if not marketplace_title:
            marketplace_title = name or str(product.get("sku") or product.get("id") or "محصول")
        # Model codes with Persian/Arabic digits -> ASCII (e.g. S۴۱۴۵۲Z۸ -> S41452Z8).
        marketplace_title = normalize_model_codes_in_text(marketplace_title)
        marketplace_title = truncate_at_word(marketplace_title, settings.marketplace_title_max_chars)

        stock_status, availability = _availability(product)
        price_irt = _price_irt(settings, product)
        old_price_irt = _old_price_irt(settings, product, price_irt)
        if price_irt is None:
            warnings.append(f"قیمت محصول «{name or url}» نامعتبر بود و صفر ثبت شد.")
        sku = str(product.get("sku") or "")
        brand = _brand_for(product, attributes, marketplace_title) or settings.site_name
        category = _category_name(product) or (categories[0] if categories else "")
        description = _html_to_plain(product.get("short_description")) or _html_to_plain(product.get("description"))

        base = {
            "id": str(product.get("id") or sku or url),
            "product_id": str(product.get("id") or sku or url),
            "title": marketplace_title,
            "name": name or marketplace_title,
            "page_url": url,
            "price": price_irt if price_irt is not None else 0,
            "old_price": old_price_irt,
            "price_currency": "IRT",
            "availability": availability,
            "image_url": images[0] if images else "",
            "category_name": _category_name(product) or (categories[0] if categories else ""),
            "stock_status": stock_status,
            "url": url,
            "link": url,
            "image": images[0] if images else "",
            "image_link": images[0] if images else "",
            "additional_images": images[1:6],
            "sku": sku,
            "brand": brand,
            "category": category,
            "description": description,
            "updated_at": generated_at,
        }
        items.append(base)

    return items, stats, warnings


def _torob_feed(settings: Settings, items: list[dict[str, Any]]) -> dict[str, Any]:
    products = []
    for item in items:
        products.append(
            {
                "product_id": item["product_id"],
                "id": item["id"],
                "page_url": item["page_url"],
                "title": item["title"],
                "price": item["price"],
                "old_price": item["old_price"],
                "price_currency": "IRT",
                "availability": item["availability"],
                "image_url": item["image_url"],
                "image_link": item["image_link"],
                "category_name": item["category_name"],
                "link": item["link"],
                "sku": item["sku"],
                "brand": item["brand"],
                "category": item["category"],
                "description": item["description"],
            }
        )
    return {
        "generated_at": _now_iso(),
        "store": settings.site_name,
        "site_url": settings.site_root,
        "currency": "IRT",
        "count": len(products),
        "products": products,
    }


def _emalls_feed(settings: Settings, items: list[dict[str, Any]]) -> dict[str, Any]:
    products = []
    for item in items:
        products.append(
            {
                "product_id": item["product_id"],
                "id": item["id"],
                "page_url": item["page_url"],
                "name": item["title"],
                "title": item["title"],
                "price": item["price"],
                "old_price": item["old_price"],
                "price_currency": "IRT",
                "availability": item["availability"],
                "image_url": item["image_url"],
                "category_name": item["category_name"],
                "stock_status": item["stock_status"],
                "image": item["image"],
                "additional_images": item["additional_images"],
                "url": item["url"],
                "sku": item["sku"],
                "brand": item["brand"],
                "category": item["category"],
                "description": item["description"],
                "updated_at": item["updated_at"],
            }
        )
    return {
        "generated_at": _now_iso(),
        "store": settings.site_name,
        "site_url": settings.site_root,
        "currency": "IRT",
        "count": len(products),
        "products": products,
    }


def refresh_marketplace_feeds(settings: Settings) -> FeedSyncResult:
    """Fetch published WooCommerce products and write both feed files atomically."""
    result = FeedSyncResult(generated_at=_now_iso(), feeds_dir=str(settings.feeds_dir))
    if settings.cms_backend != "woocommerce":
        message = "بک‌اند CMS ووکامرس نیست؛ فیدهای ترب و ایمالز ساخته نشدند."
        result.warnings.append(message)
        log_warning(message)
        return result

    connector = None
    try:
        connector = get_connector(settings)
        if connector is None or not hasattr(connector, "list_products"):
            raise RuntimeError("اتصال ووکامرس پشتیبانی فهرست محصولات را ندارد.")
        products = connector.list_products()
    except Exception as exc:
        message = f"دریافت محصولات ووکامرس برای ساخت فید ناموفق بود: {exc}"
        result.warnings.append(message)
        log_warning(message)
        return result
    finally:
        if connector is not None:
            connector.close()

    items, stats, warnings = build_feed_items(settings, [p for p in products if isinstance(p, dict)])
    result.warnings.extend(warnings)
    result.product_count = len(items)
    result.titles_from_meta = stats["from_meta"]
    result.titles_from_memory = stats["from_memory"]
    result.titles_generated = stats["generated"]

    feeds_dir = settings.feeds_dir
    feeds_dir.mkdir(parents=True, exist_ok=True)
    torob_path = feeds_dir / "torob_products.json"
    emalls_path = feeds_dir / "emalls_products.json"
    torob_feed_path = feeds_dir / "torob_feed.json"
    emalls_feed_path = feeds_dir / "emalls_feed.json"
    torob_payload = json.dumps(_torob_feed(settings, items), ensure_ascii=False, indent=2)
    emalls_payload = json.dumps(_emalls_feed(settings, items), ensure_ascii=False, indent=2)
    for target, payload in (
        (torob_path, torob_payload),
        (emalls_path, emalls_payload),
        (torob_feed_path, torob_payload),
        (emalls_feed_path, emalls_payload),
    ):
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(payload, encoding="utf-8")
        tmp.replace(target)

    result.ok = True
    result.torob_path = str(torob_path)
    result.emalls_path = str(emalls_path)
    result.torob_feed_path = str(torob_feed_path)
    result.emalls_feed_path = str(emalls_feed_path)
    log_agent(
        "marketplace",
        f"فیدهای ترب و ایمالز به‌روز شدند: {len(items)} محصول | عنوان از متای ووکامرس: {stats['from_meta']} | "
        f"از حافظهٔ عنوان: {stats['from_memory']} | تولیدشده: {stats['generated']}",
    )
    return result


# -----------------------------------------------------------------------------
# Unoptimized products discovery (used by auto-pilot & daily scheduler job)
# -----------------------------------------------------------------------------
def _has_seo_meta(product: dict[str, Any]) -> bool:
    meta = _meta_mapping(product)
    has_title = any(
        isinstance(meta.get(key), str) and str(meta.get(key)).strip()
        for key in ("_yoast_wpseo_title", "rank_math_title")
    )
    has_description = any(
        isinstance(meta.get(key), str) and str(meta.get(key)).strip()
        for key in ("_yoast_wpseo_metadesc", "rank_math_description")
    )
    has_agent_meta = bool(meta.get("_fashionpoosh_seo_meta"))
    return has_agent_meta or (has_title and has_description)


def discover_unoptimized_products(settings: Settings) -> tuple[list[dict[str, Any]], list[str]]:
    """Return published WooCommerce products that lack SEO meta (title/description)."""
    warnings: list[str] = []
    targets: list[dict[str, Any]] = []
    if settings.cms_backend != "woocommerce":
        warnings.append("CMS_BACKEND ووکامرس نیست؛ کشف محصولات بهینه‌نشده ممکن نیست.")
        return targets, warnings
    connector = None
    try:
        connector = get_connector(settings)
        if connector is None or not hasattr(connector, "list_products"):
            warnings.append("اتصال ووکامرس فهرست محصولات را پشتیبانی نمی‌کند.")
            return targets, warnings
        products = connector.list_products()
    except Exception as exc:
        warnings.append(f"دریافت محصولات ووکامرس ناموفق بود: {exc}")
        return targets, warnings
    finally:
        if connector is not None:
            connector.close()

    for product in products:
        if not isinstance(product, dict):
            continue
        if _has_seo_meta(product):
            continue
        url = _product_url(settings, product)
        targets.append(
            {
                "url": url,
                "id": product.get("id"),
                "name": normalize_persian(str(product.get("name") or "")),
                "sku": str(product.get("sku") or ""),
                "discovered_at": _now_iso(),
            }
        )
    return targets, warnings


def save_unoptimized_queue(settings: Settings, targets: list[dict[str, Any]]) -> str:
    """Persist newly discovered unoptimized products to data/unoptimized_products.json."""
    path = settings.ensure_data_dir() / "unoptimized_products.json"
    payload = {"updated_at": _now_iso(), "count": len(targets), "products": targets}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(path)


def load_unoptimized_queue(settings: Settings) -> list[dict[str, Any]]:
    path = settings.data_dir / "unoptimized_products.json"
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        products = data.get("products") if isinstance(data, dict) else []
        return [item for item in (products or []) if isinstance(item, dict) and item.get("url")]
    except Exception:
        return []


def find_local_feed(settings: Settings, marketplace: str) -> Optional[str]:
    """Return the path of an existing feed file, or None."""
    names = (
        ("torob_feed.json", "torob_products.json")
        if marketplace == "torob"
        else ("emalls_feed.json", "emalls_products.json")
    )
    for name in names:
        path = settings.feeds_dir / name
        if path.exists():
            return str(path)
    return None


def parse_price_display(irt: int) -> str:
    """Format Toman price with thousands separators (utility for reports/tests)."""
    return f"{int(irt):,}".replace(",", "٬")
