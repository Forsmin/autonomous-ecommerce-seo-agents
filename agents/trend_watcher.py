"""Trend & decay watcher agent (`trend_watcher`).

Runs after the keyword strategist and before research. It:
1. Detects the current season and live Iranian apparel trends (Tavily/Serper).
2. Reads Google Search Console data for rising queries and decaying pages.
3. Learns into `data/trend_memory.json` (keyword lifecycle database).
4. Passes seasonal/rising terms to the researcher and writer; flags content
   refresh when the target page is losing clicks/impressions (> threshold).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from config.logging import log_agent, log_warning
from config.settings import Settings
from state.graph_state import GraphState, TrendReport
from tools.gsc_client import fetch_gsc_data
from tools.text_utils import normalize_persian
from tools.trend_tracker import (
    discover_live_trends,
    season_bundle,
    update_trend_memory,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def run_trend_watcher(state: GraphState, settings: Settings) -> dict[str, Any]:
    """LangGraph node: gather trend + GSC intelligence and update trend memory."""
    keyword = (state.get("keyword") or "").strip()
    target_url = state["target_url"]
    target_norm = target_url.rstrip("/")
    warnings: list[str] = []

    season_code, season_label, seasonal_terms = season_bundle()
    log_agent("trend_watcher", f"رصد روند فصل «{season_label}» و تحلیل داده‌های GSC برای «{keyword or target_url}»...")

    rising_terms, live_notes, used_live = discover_live_trends(settings)
    for note in live_notes:
        log_agent("trend_watcher", note)

    gsc_data = fetch_gsc_data(settings)
    gsc_error = gsc_data.error
    if not gsc_data.configured:
        log_agent(
            "trend_watcher",
            "GSC تنظیم نشده است؛ تحلیل صعود/نزول فقط با جست‌وجوی زنده و حافظهٔ روند انجام می‌شود.",
        )
    elif gsc_data.error:
        warnings.append(f"دریافت دادهٔ GSC ناموفق بود: {gsc_data.error}")
        log_warning(gsc_data.error)

    page_rows = [row for row in gsc_data.rows if row.page.rstrip("/") == target_norm]
    threshold = abs(float(settings.gsc_decay_threshold_percent))
    page_rising: list[str] = []
    for row in sorted(page_rows, key=lambda item: item.impressions, reverse=True):
        if row.impressions_change_pct >= threshold or row.kind == "rising":
            if row.query not in page_rising:
                page_rising.append(row.query)
        if len(page_rising) >= 8:
            break

    decaying_pages = list(gsc_data.decaying_pages)
    target_decaying = next(
        (item for item in decaying_pages if str(item.get("page") or "").rstrip("/") == target_norm),
        None,
    )
    refresh_recommended = target_decaying is not None
    refresh_reason = str(target_decaying.get("reason") or "") if target_decaying else ""

    trend_terms: list[str] = []
    for term in page_rising + rising_terms + seasonal_terms:
        clean = normalize_persian(term).strip()
        if clean and clean not in trend_terms:
            trend_terms.append(clean)
        if len(trend_terms) >= 14:
            break

    memory_file = update_trend_memory(
        settings,
        keyword=keyword,
        page_url=target_url,
        gsc_data=gsc_data,
        trend_terms=seasonal_terms,
        rising_terms=rising_terms,
        decaying_pages=decaying_pages,
    )

    report = TrendReport(
        season=season_code,
        season_label=season_label,
        seasonal_terms=seasonal_terms,
        rising_terms=rising_terms,
        trend_terms=trend_terms,
        gsc_rising_queries=page_rising or list(gsc_data.rising_queries[:10]),
        gsc_decaying_pages=decaying_pages,
        content_refresh_recommended=refresh_recommended,
        refresh_reason=refresh_reason,
        gsc_configured=gsc_data.configured,
        gsc_error=gsc_error,
        live_search_used=used_live,
        trend_memory_path=memory_file,
        notes=live_notes,
        generated_at=_now_iso(),
    )

    log_agent(
        "trend_watcher",
        f"واژه‌های ترند برای این صفحه: {'، '.join(trend_terms[:6]) or '—'}",
    )
    if page_rising:
        log_agent("trend_watcher", "پرس‌وجوهای صعودی این صفحه در GSC: " + "، ".join(page_rising[:5]))
    if refresh_recommended:
        log_warning(
            f"صفحهٔ هدف در حال کاهش عملکرد است ({refresh_reason})؛ بازآفرینی محتوا با زاویهٔ فصلی فعال شد."
        )
    log_agent("trend_watcher", f"حافظهٔ روند به‌روز شد: {memory_file}")

    return {
        "trend_report": report,
        "warnings": warnings,
    }
