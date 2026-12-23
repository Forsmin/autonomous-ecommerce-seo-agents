"""Google Search Console client with safe fallbacks.

Uses a service account JSON (`GSC_CREDENTIALS_PATH`) for the property in
`GSC_SITE_URL`. When GSC is not configured (or the packages are missing), every
function returns an empty result with a clear error message instead of raising,
so the pipeline, auto-pilot and scheduler keep working without GSC.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from pydantic import BaseModel, Field

from config.logging import log_warning
from config.settings import Settings

SCOPES = ["https://www.googleapis.com/auth/webmasters.readonly"]


class GSCError(RuntimeError):
    """Base GSC error."""


class GSCRow(BaseModel):
    query: str = ""
    page: str = ""
    clicks: float = 0.0
    impressions: float = 0.0
    ctr: float = 0.0
    position: float = 0.0
    prev_clicks: float = 0.0
    prev_impressions: float = 0.0
    clicks_change_pct: float = 0.0
    impressions_change_pct: float = 0.0
    kind: str = "normal"  # normal | rising | decaying | opportunity | low_ctr


class GSCData(BaseModel):
    """Everything we pull from GSC for one analysis window."""

    configured: bool = False
    error: str = ""
    fetched_at: str = ""
    lookback_days: int = 28
    rows: list[GSCRow] = Field(default_factory=list)
    rising_queries: list[str] = Field(default_factory=list)
    decaying_pages: list[dict[str, Any]] = Field(default_factory=list)
    opportunities: list[dict[str, Any]] = Field(default_factory=list)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def is_gsc_configured(settings: Settings) -> bool:
    """True when both credentials file and property URL are present."""
    return settings.gsc_ready


def _service(settings: Settings):
    """Build the Search Console API service, or raise GSCError with a clear reason."""
    if not settings.gsc_site_url.strip():
        raise GSCError("GSC_SITE_URL تنظیم نشده است.")
    credentials_file = settings.gsc_credentials_file()
    if credentials_file is None:
        raise GSCError("GSC_CREDENTIALS_PATH تنظیم نشده است.")
    if not credentials_file.exists():
        raise GSCError(f"فایل اعتبارنامهٔ GSC پیدا نشد: {credentials_file}")
    try:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise GSCError(
            "بسته‌های google-api-python-client و google-auth نصب نیستند. requirements.txt را نصب کنید."
        ) from exc
    try:
        import json
        _info = json.loads(credentials_file.read_text(encoding='utf-8'))
        if 'refresh_token' in _info:
            from google.oauth2.credentials import Credentials
            credentials = Credentials.from_authorized_user_file(str(credentials_file), scopes=SCOPES)
        else:
            credentials = service_account.Credentials.from_service_account_file(str(credentials_file), scopes=SCOPES)
        return build("searchconsole", "v1", credentials=credentials, cache_discovery=False)
    except Exception as exc:
        raise GSCError(f"ساخت سرویس GSC ناموفق بود: {exc}") from exc


def _query_window(
    settings: Settings,
    start_date: date,
    end_date: date,
    dimensions: list[str],
    row_limit: int = 1000,
) -> list[dict[str, Any]]:
    service = _service(settings)
    body = {
        "startDate": start_date.isoformat(),
        "endDate": end_date.isoformat(),
        "dimensions": dimensions,
        "rowLimit": row_limit,
    }
    try:
        response = (
            service.searchanalytics()
            .query(siteUrl=settings.gsc_site_url.strip(), body=body)
            .execute()
        )
    except Exception as exc:
        raise GSCError(f"درخواست GSC ناموفق بود: {exc}") from exc
    rows = response.get("rows") if isinstance(response, dict) else None
    return [row for row in (rows or []) if isinstance(row, dict)]


def _pct_change(current: float, previous: float) -> float:
    if previous <= 0:
        return 100.0 if current > 0 else 0.0
    return round((current - previous) / previous * 100.0, 1)


def _expected_ctr(position: float) -> float:
    """Rough expected CTR (fraction) for a Google position; used for low-CTR detection."""
    if position <= 3:
        return 0.10
    if position <= 6:
        return 0.05
    if position <= 10:
        return 0.025
    if position <= 20:
        return 0.012
    return 0.005


def _fetch_window(settings: Settings, start_date: date, end_date: date) -> dict[tuple[str, str], dict[str, float]]:
    rows = _query_window(settings, start_date, end_date, ["query", "page"], row_limit=1000)
    result: dict[tuple[str, str], dict[str, float]] = {}
    for row in rows:
        keys = row.get("keys") or []
        if not isinstance(keys, list) or len(keys) < 2:
            continue
        query = str(keys[0] or "").strip()
        page = str(keys[1] or "").strip()
        if not query or not page:
            continue
        result[(query, page)] = {
            "clicks": float(row.get("clicks") or 0),
            "impressions": float(row.get("impressions") or 0),
            "ctr": float(row.get("ctr") or 0),
            "position": float(row.get("position") or 0),
        }
    return result


def fetch_gsc_data(
    settings: Settings,
    *,
    target_url: Optional[str] = None,
    lookback_days: Optional[int] = None,
) -> GSCData:
    """Fetch GSC rows for the last N days and the previous period, then classify.

    Classification:
    - rising: queries with a meaningful impressions/clicks increase.
    - decaying: pages losing more than `GSC_DECAY_THRESHOLD_PERCENT` clicks/impressions.
    - opportunities: queries at positions 4-20 with enough impressions, and low-CTR pages.
    When `target_url` is given, rows/rising/decay are limited to that page.
    """
    days = lookback_days or settings.gsc_lookback_days
    data = GSCData(configured=is_gsc_configured(settings), fetched_at=_now_iso(), lookback_days=days)
    if not data.configured:
        missing = []
        if not settings.gsc_site_url.strip():
            missing.append("GSC_SITE_URL")
        credentials = settings.gsc_credentials_file()
        if credentials is None:
            missing.append("GSC_CREDENTIALS_PATH")
        elif not credentials.exists():
            missing.append(f"فایل اعتبارنامه ({credentials})")
        data.error = "GSC تنظیم نشده است: " + "، ".join(missing) if missing else "GSC تنظیم نشده است."
        return data

    try:
        today = datetime.now().date()
        recent_end = today - timedelta(days=2)
        recent_start = recent_end - timedelta(days=days - 1)
        prev_end = recent_start - timedelta(days=1)
        prev_start = prev_end - timedelta(days=days - 1)
        recent = _fetch_window(settings, recent_start, recent_end)
        previous = _fetch_window(settings, prev_start, prev_end)
    except GSCError as exc:
        data.error = str(exc)
        log_warning(str(exc))
        return data

    threshold = abs(float(settings.gsc_decay_threshold_percent))
    min_impr = max(1, int(settings.gsc_min_impressions))

    page_recent: dict[str, dict[str, float]] = {}
    page_previous: dict[str, dict[str, float]] = {}
    for (query, page), values in recent.items():
        bucket = page_recent.setdefault(page, {"clicks": 0.0, "impressions": 0.0})
        bucket["clicks"] += values["clicks"]
        bucket["impressions"] += values["impressions"]
    for (query, page), values in previous.items():
        bucket = page_previous.setdefault(page, {"clicks": 0.0, "impressions": 0.0})
        bucket["clicks"] += values["clicks"]
        bucket["impressions"] += values["impressions"]

    target_norm = (target_url or "").rstrip("/")
    rising: list[tuple[float, str]] = []
    rows: list[GSCRow] = []
    opportunities: list[dict[str, Any]] = []

    for (query, page), values in recent.items():
        if target_norm and page.rstrip("/") != target_norm:
            continue
        prev = previous.get((query, page), {"clicks": 0.0, "impressions": 0.0, "ctr": 0.0, "position": 0.0})
        clicks_pct = _pct_change(values["clicks"], prev["clicks"])
        impr_pct = _pct_change(values["impressions"], prev["impressions"])
        kind = "normal"
        if values["impressions"] >= min_impr and values["clicks"] > prev["clicks"] and clicks_pct >= threshold:
            kind = "rising"
            rising.append((values["impressions"] * (1 + max(clicks_pct, 0) / 100.0), query))
        elif values["impressions"] >= min_impr and impr_pct >= threshold and values["impressions"] > prev["impressions"]:
            if kind == "normal":
                kind = "rising"
                rising.append((values["impressions"] * (1 + impr_pct / 100.0), query))

        position = values["position"]
        ctr_percent = values["ctr"] * 100.0
        striking = 4.0 <= position <= 20.0 and values["impressions"] >= min_impr
        low_ctr = (
            position <= float(settings.gsc_low_ctr_max_position)
            and ctr_percent < float(settings.gsc_low_ctr_percent)
            and values["impressions"] >= max(1, int(settings.gsc_low_ctr_min_impressions))
        )
        if striking or low_ctr:
            opportunity_kind = "low_ctr" if low_ctr and not striking else "opportunity"
            if kind == "normal":
                kind = opportunity_kind
            if low_ctr and not striking:
                reason = (
                    f"رتبهٔ {position:.1f} در ۵ رتبهٔ اول با CTR {ctr_percent:.2f}٪ "
                    f"(کمتر از {float(settings.gsc_low_ctr_percent):.1f}٪)"
                )
                score = values["impressions"] * max(0.0, 6.0 - position) / 5.0
            else:
                reason = f"رتبهٔ {position:.1f} با {values['impressions']:.0f} نمایش؛ فرصت رشد تا صفحهٔ اول"
                score = values["impressions"] * max(0.0, 21.0 - position) / 20.0
            opportunities.append(
                {
                    "page": page,
                    "query": query,
                    "clicks": round(values["clicks"], 1),
                    "impressions": round(values["impressions"], 1),
                    "ctr": round(ctr_percent, 2),
                    "position": round(position, 1),
                    "kind": opportunity_kind,
                    "reason": reason,
                    "score": round(score, 1),
                }
            )

        rows.append(
            GSCRow(
                query=query,
                page=page,
                clicks=round(values["clicks"], 1),
                impressions=round(values["impressions"], 1),
                ctr=round(values["ctr"] * 100.0, 2),
                position=round(position, 1),
                prev_clicks=round(prev["clicks"], 1),
                prev_impressions=round(prev["impressions"], 1),
                clicks_change_pct=clicks_pct,
                impressions_change_pct=impr_pct,
                kind=kind,
            )
        )

    # Page-level decay and low-CTR pages.
    decaying_pages: list[dict[str, Any]] = []
    for page, recent_totals in page_recent.items():
        if target_norm and page.rstrip("/") != target_norm:
            continue
        prev_totals = page_previous.get(page, {"clicks": 0.0, "impressions": 0.0})
        clicks_pct = _pct_change(recent_totals["clicks"], prev_totals["clicks"])
        impr_pct = _pct_change(recent_totals["impressions"], prev_totals["impressions"])
        if prev_totals["impressions"] >= min_impr and (
            clicks_pct <= -threshold or impr_pct <= -threshold
        ):
            decaying_pages.append(
                {
                    "page": page,
                    "clicks": round(recent_totals["clicks"], 1),
                    "impressions": round(recent_totals["impressions"], 1),
                    "prev_clicks": round(prev_totals["clicks"], 1),
                    "prev_impressions": round(prev_totals["impressions"], 1),
                    "clicks_change_pct": clicks_pct,
                    "impressions_change_pct": impr_pct,
                    "top_query": "",
                    "reason": f"کاهش {min(clicks_pct, impr_pct):.1f}٪ کلیک/نمایش نسبت به دورهٔ قبل",
                }
            )

    # Fill top query for decaying pages from the rows we fetched.
    best_query: dict[str, tuple[float, str]] = {}
    for row in rows:
        cur = best_query.get(row.page)
        score = row.impressions
        if cur is None or score > cur[0]:
            best_query[row.page] = (score, row.query)
    for item in decaying_pages:
        found = best_query.get(str(item.get("page") or ""))
        if found:
            item["top_query"] = found[1]

    opportunities.sort(key=lambda item: float(item.get("score") or 0), reverse=True)
    rising_unique: list[str] = []
    seen_rising: set[str] = set()
    for _, query in sorted(rising, key=lambda pair: pair[0], reverse=True):
        key = query.casefold()
        if key not in seen_rising:
            seen_rising.add(key)
            rising_unique.append(query)

    data.rows = rows
    data.rising_queries = rising_unique[:15]
    data.decaying_pages = decaying_pages[:15]
    data.opportunities = opportunities[:30]
    return data


def fetch_optimization_opportunities(
    limit: int = 5,
    settings: Optional[Settings] = None,
) -> list[dict[str, Any]]:
    """Top optimization opportunities from the last 28 days of Search Console data.

    Two rules (the GSC/Phase 2 contract):
      - Striking distance: page position 4.0-20.0 with impressions >= 80.
      - Low CTR: page position 1.0-5.0 with CTR < 0.025 (2.5%).

    Returns up to `limit` prioritized items with `url`, `kind`, `top_query`,
    `keyword_hint`, `reason` and raw metrics. Returns [] with a warning when GSC
    is not configured or the API call fails (safe fallback, no exception).
    """
    if settings is None:
        from config.settings import get_settings

        settings = get_settings()
    if not is_gsc_configured(settings):
        log_warning("GSC تنظیم نشده است؛ کشف فرصت خودکار ممکن نیست (GSC_SITE_URL و GSC_CREDENTIALS_PATH).")
        return []

    days = max(7, int(settings.gsc_lookback_days))
    try:
        today = datetime.now().date()
        end_date = today - timedelta(days=2)
        start_date = end_date - timedelta(days=days - 1)
        rows = _query_window(settings, start_date, end_date, ["query", "page"], row_limit=5000)
    except GSCError as exc:
        log_warning(f"دریافت دادهٔ GSC برای کشف فرصت ناموفق بود: {exc}")
        return []

    pages: dict[str, dict[str, Any]] = {}
    for row in rows:
        keys = row.get("keys") or []
        if not isinstance(keys, list) or len(keys) < 2:
            continue
        query = str(keys[0] or "").strip()
        page = str(keys[1] or "").strip()
        if not query or not page:
            continue
        impressions = float(row.get("impressions") or 0)
        clicks = float(row.get("clicks") or 0)
        position = float(row.get("position") or 0)
        bucket = pages.setdefault(
            page,
            {
                "clicks": 0.0,
                "impressions": 0.0,
                "weighted_position": 0.0,
                "top_query": "",
                "top_query_impressions": -1.0,
            },
        )
        bucket["clicks"] += clicks
        bucket["impressions"] += impressions
        bucket["weighted_position"] += position * impressions
        if impressions > bucket["top_query_impressions"]:
            bucket["top_query_impressions"] = impressions
            bucket["top_query"] = query

    striking_min_impr = max(80, int(settings.gsc_min_impressions))
    opportunities: list[dict[str, Any]] = []
    for page, bucket in pages.items():
        impressions = bucket["impressions"]
        if impressions <= 0:
            continue
        clicks = bucket["clicks"]
        ctr = clicks / impressions
        position = bucket["weighted_position"] / impressions
        ctr_percent = ctr * 100.0
        base = {
            "url": page,
            "page": page,
            "clicks": round(clicks, 1),
            "impressions": round(impressions, 1),
            "ctr": round(ctr_percent, 2),
            "position": round(position, 1),
            "top_query": bucket["top_query"],
            "keyword_hint": bucket["top_query"],
        }
        if 4.0 <= position <= 20.0 and impressions >= striking_min_impr:
            opportunities.append(
                {
                    **base,
                    "kind": "striking_distance",
                    "priority": 1,
                    "score": round(impressions * (21.0 - position) / 20.0, 1),
                    "reason": (
                        f"رتبهٔ {position:.1f} با {impressions:.0f} نمایش در ۲۸ روز؛ "
                        "نزدیک صفحهٔ اول گوگل"
                    ),
                }
            )
        elif 1.0 <= position <= 5.0 and ctr < 0.025 and impressions >= max(1, int(settings.gsc_low_ctr_min_impressions)):
            opportunities.append(
                {
                    **base,
                    "kind": "low_ctr",
                    "priority": 2,
                    "score": round(impressions * (6.0 - position) / 5.0, 1),
                    "reason": (
                        f"رتبهٔ {position:.1f} در ۵ رتبهٔ اول با CTR {ctr_percent:.2f}٪ "
                        "(کمتر از ۲.۵٪)؛ نیاز به بهینه‌سازی عنوان و توضیحات متا"
                    ),
                }
            )

    opportunities.sort(key=lambda item: (int(item.get("priority") or 9), -float(item.get("score") or 0)))
    cap = max(1, int(limit))
    return opportunities[:cap]


def discover_opportunities(settings: Settings, *, limit: Optional[int] = None) -> list[dict[str, Any]]:
    """Auto-discover priority pages for `--auto-gsc` and the 3-day scheduler.

    Uses the last 28 days vs the prior 28 days of Search Console data and ranks
    three groups, highest priority first:

    1. Traffic drop pages: clicks dropped more than 20% (GSC_DECAY_THRESHOLD_PERCENT).
    2. Striking distance pages: position 4.0-20.0 with impressions >= 80
       (GSC_MIN_IMPRESSIONS).
    3. Low CTR pages: position <= 5.0 with CTR < 2.5% (GSC_LOW_CTR_PERCENT).

    Each item carries the page URL, its top GSC query (used as keyword hint),
    the reason in Persian and the raw metrics. Returns [] with a warning when
    GSC is not configured or the API call fails.
    """
    if not is_gsc_configured(settings):
        log_warning("GSC تنظیم نشده است؛ کشف فرصت خودکار ممکن نیست (GSC_SITE_URL و GSC_CREDENTIALS_PATH).")
        return []

    days = max(7, int(settings.gsc_lookback_days))
    try:
        today = datetime.now().date()
        recent_end = today - timedelta(days=2)
        recent_start = recent_end - timedelta(days=days - 1)
        prev_end = recent_start - timedelta(days=1)
        prev_start = prev_end - timedelta(days=days - 1)
        recent_rows = _query_window(settings, recent_start, recent_end, ["query", "page"], row_limit=5000)
        prev_rows = _query_window(settings, prev_start, prev_end, ["query", "page"], row_limit=5000)
    except GSCError as exc:
        log_warning(f"دریافت دادهٔ GSC برای کشف فرصت ناموفق بود: {exc}")
        return []

    def _aggregate(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        pages: dict[str, dict[str, Any]] = {}
        for row in rows:
            keys = row.get("keys") or []
            if not isinstance(keys, list) or len(keys) < 2:
                continue
            query = str(keys[0] or "").strip()
            page = str(keys[1] or "").strip()
            if not query or not page:
                continue
            impressions = float(row.get("impressions") or 0)
            clicks = float(row.get("clicks") or 0)
            position = float(row.get("position") or 0)
            bucket = pages.setdefault(
                page,
                {
                    "clicks": 0.0,
                    "impressions": 0.0,
                    "weighted_position": 0.0,
                    "top_query": "",
                    "top_query_impressions": -1.0,
                },
            )
            bucket["clicks"] += clicks
            bucket["impressions"] += impressions
            bucket["weighted_position"] += position * impressions
            if impressions > bucket["top_query_impressions"]:
                bucket["top_query_impressions"] = impressions
                bucket["top_query"] = query
        for bucket in pages.values():
            impressions = bucket["impressions"]
            bucket["position"] = (bucket["weighted_position"] / impressions) if impressions > 0 else 0.0
            bucket["ctr"] = (bucket["clicks"] / impressions) if impressions > 0 else 0.0
        return pages

    recent = _aggregate(recent_rows)
    previous = _aggregate(prev_rows)
    min_impr = max(1, int(settings.gsc_min_impressions))
    decay_threshold = abs(float(settings.gsc_decay_threshold_percent))
    low_ctr_limit = float(settings.gsc_low_ctr_percent)
    low_ctr_max_pos = float(settings.gsc_low_ctr_max_position)
    low_ctr_min_impr = max(1, int(settings.gsc_low_ctr_min_impressions))

    found: list[dict[str, Any]] = []
    for page, values in recent.items():
        prev = previous.get(page, {"clicks": 0.0, "impressions": 0.0})
        clicks = values["clicks"]
        impressions = values["impressions"]
        ctr_percent = values["ctr"] * 100.0
        position = values["position"]
        clicks_change = _pct_change(clicks, prev["clicks"])
        top_query = values["top_query"]

        base = {
            "url": page,
            "page": page,
            "clicks": round(clicks, 1),
            "impressions": round(impressions, 1),
            "ctr": round(ctr_percent, 2),
            "position": round(position, 1),
            "prev_clicks": round(prev["clicks"], 1),
            "clicks_change_pct": clicks_change,
            "top_query": top_query,
            "keyword_hint": top_query,
        }

        if prev["clicks"] > 0 and clicks_change <= -decay_threshold:
            found.append(
                {
                    **base,
                    "kind": "traffic_drop",
                    "priority": 1,
                    "score": 1000.0 + abs(clicks_change),
                    "reason": (
                        f"افت {abs(clicks_change):.1f}٪ کلیک در ۲۸ روز اخیر نسبت به دورهٔ قبل "
                        f"({prev['clicks']:.0f} → {clicks:.0f} کلیک)"
                    ),
                }
            )
            continue

        if 4.0 <= position <= 20.0 and impressions >= min_impr:
            found.append(
                {
                    **base,
                    "kind": "striking_distance",
                    "priority": 2,
                    "score": round(impressions * (21.0 - position) / 20.0, 1),
                    "reason": (
                        f"رتبهٔ {position:.1f} با {impressions:.0f} نمایش در ۲۸ روز؛ "
                        "نزدیک صفحهٔ اول گوگل"
                    ),
                }
            )
            continue

        if position <= low_ctr_max_pos and ctr_percent < low_ctr_limit and impressions >= low_ctr_min_impr:
            found.append(
                {
                    **base,
                    "kind": "low_ctr",
                    "priority": 3,
                    "score": round(impressions * (6.0 - max(position, 1.0)) / 5.0, 1),
                    "reason": (
                        f"رتبهٔ {position:.1f} در ۵ رتبهٔ اول با CTR {ctr_percent:.2f}٪ "
                        f"(کمتر از {low_ctr_limit:.1f}٪)؛ نیاز به بهینه‌سازی عنوان و توضیحات متا"
                    ),
                }
            )

    found.sort(key=lambda item: (int(item.get("priority") or 9), -float(item.get("score") or 0)))
    cap = limit if limit is not None else settings.gsc_auto_limit
    return found[: max(1, int(cap))]


def fetch_gsc_queries_for_page(url: str, settings: Settings, lookback_days: Optional[int] = None) -> list[str]:
    """Top GSC queries for one page (empty list when GSC is unavailable)."""
    data = fetch_gsc_data(settings, target_url=url, lookback_days=lookback_days)
    if data.error or not data.rows:
        return []
    ordered = sorted(data.rows, key=lambda row: (row.impressions, row.clicks), reverse=True)
    result: list[str] = []
    seen: set[str] = set()
    for row in ordered:
        key = row.query.casefold()
        if key not in seen:
            seen.add(key)
            result.append(row.query)
        if len(result) >= 10:
            break
    return result
