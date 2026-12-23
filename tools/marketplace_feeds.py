"""Torob & Emalls marketplace feeds (Phase 2 module name).

This module is the public entry point for the marketplace feed generator.
It builds:

- `outputs/feeds/torob_products.json`
- `outputs/feeds/emalls_products.json`

Each feed product includes:
    product_id, page_url, title, price (IRT / Toman), old_price, availability
    (instock | outofstock | preorder), image_url, category_name
plus the legacy aliases (`id`, `link`, `image`, `category`, ...).

The title is enriched with Brand + Category + Material + Color + a normalized
English model code (e.g. `S۴۱۴۵۲Z۸` -> `S41452Z8`). Titles engineered by the
pipeline (stored in WooCommerce meta `_fashionpoosh_torob_title` or in
`data/title_strategies.json`) are reused first.

The implementation lives in `tools/marketplace_sync.py`; this module re-exports
it under the Phase 2 name and adds small helpers.
"""

from __future__ import annotations

from typing import Any

from tools.marketplace_sync import (  # noqa: F401
    FeedSyncResult,
    build_feed_items,
    discover_unoptimized_products,
    find_local_feed,
    load_title_memory,
    load_unoptimized_queue,
    parse_price_display,
    refresh_marketplace_feeds,
    remember_title_strategy,
    save_unoptimized_queue,
)
from tools.text_utils import normalize_model_code, normalize_model_codes_in_text


def normalize_feed_title(title: str) -> str:
    """Normalize model codes inside a marketplace title to ASCII digits/letters."""
    return normalize_model_codes_in_text(str(title or "")).strip()


def normalize_sku_or_model_code(value: str) -> str:
    """Normalize one SKU / model code (ASCII digits, uppercase latin letters)."""
    return normalize_model_code(str(value or ""))


def feed_endpoint_map() -> dict[str, str]:
    """Public API routes exposed by `feed_server.py`."""
    return {
        "torob": "/api/feeds/torob",
        "emalls": "/api/feeds/emalls",
        "torob_legacy": "/feeds/torob",
        "emalls_legacy": "/feeds/emalls",
        "health": "/health",
    }


def required_fields_present(item: dict[str, Any]) -> bool:
    """True when a feed item has every Phase 2 required field."""
    required = (
        "product_id",
        "page_url",
        "title",
        "price",
        "old_price",
        "availability",
        "image_url",
        "category_name",
    )
    return all(key in item for key in required)
