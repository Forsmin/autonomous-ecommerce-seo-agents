"""Seasonal & trend tracking plus the persistent trend memory database.

- `season_bundle()`: current Iranian apparel season, curated seasonal terms and
  rising style terms (بگ، مام استایل، لینن، دورس سه نخ، تدی، ...).
- `discover_live_trends()`: live search (Tavily/Serper) for what is trending now.
- `data/trend_memory.json`: long-lived keyword/trend lifecycle database. The
  system remembers which keywords rise/decay over months and years.
- `run_trend_audit()`: trend + GSC decay audit used by the weekly report.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Optional

from config.logging import log_agent, log_warning
from config.settings import Settings
from state.graph_state import TrendReport
from tools.gsc_client import GSCData, fetch_gsc_data
from tools.serp_scraper import SearchConfigError, search_serp
from tools.text_utils import extract_frequent_phrases, normalize_persian

# Rising style terms observed in the Iranian apparel market.
RISING_STYLE_TERMS: tuple[str, ...] = (
    "بگ",
    "مام استایل",
    "لینن",
    "دورس سه نخ",
    "تدی",
    "توکرکی",
    "اورسایز",
    "کروپ",
    "نیم زیپ",
    "یقه ایستاده",
    "وینتیج",
    "مجلسی",
    "اسپرت",
    "راحتی",
)

WARM_SEASON_TERMS: tuple[str, ...] = (
    "بگ",
    "مام استایل",
    "لینن",
    "تیشرت",
    "پولوشرت",
    "شلوارک",
    "سارافون",
    "لباس تابستانی",
    "پارچهٔ خنک",
    "سبک",
)

COLD_SEASON_TERMS: tuple[str, ...] = (
    "دورس سه نخ",
    "تدی",
    "توکرکی",
    "بافت",
    "پالتو",
    "بارانی",
    "کاپشن",
    "هودی",
    "سویشرت",
    "لباس زمستانی",
    "پارچهٔ ضخیم",
)

# Known apparel vocabulary used to filter noisy live-search phrases.
FASHION_VOCABULARY: tuple[str, ...] = (
    "مانتو",
    "کتی",
    "پولوشرت",
    "تیشرت",
    "پیراهن",
    "شلوار",
    "بلوز",
    "سویشرت",
    "هودی",
    "کیف",
    "کفش",
    "اکسسوری",
    "بافت",
    "پالتو",
    "بارانی",
    "کاپشن",
    "لباس",
    "ست",
    "دامن",
    "تاپ",
    "بگ",
    "لینن",
    "دورس",
    "تدی",
    "توکرکی",
    "اورسایز",
    "کروپ",
    "مجلسی",
    "اسپرت",
    "وینتیج",
    "مام استایل",
    "نیم زیپ",
    "سه نخ",
    "زمستانی",
    "تابستانی",
    "پاییزی",
    "بهاری",
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _today() -> str:
    return datetime.now().date().isoformat()


def season_bundle(now: Optional[datetime] = None) -> tuple[str, str, list[str]]:
    """Return (season_code, season_label_fa, seasonal_terms) for the current date.

    Iranian apparel seasons: March-August = spring/summer (warm), else autumn/winter (cold).
    """
    moment = now or datetime.now()
    if 3 <= moment.month <= 8:
        return "warm", "بهار و تابستان", list(WARM_SEASON_TERMS)
    return "cold", "پاییز و زمستان", list(COLD_SEASON_TERMS)


def trend_terms_for_page(page: Optional[Any], keyword: str = "", extra: Optional[list[str]] = None) -> list[str]:
    """Curated seasonal/style terms relevant to one page (no network)."""
    season_code, _label, seasonal_terms = season_bundle()
    haystack = " ".join(
        [
            keyword or "",
            getattr(page, "name", "") or "",
            " ".join(getattr(page, "categories", []) or []),
            " ".join(" ".join(values) for values in (getattr(page, "attributes", {}) or {}).values()),
        ]
    )
    haystack_norm = haystack.casefold()
    terms: list[str] = [term for term in RISING_STYLE_TERMS if term.casefold() in haystack_norm]
    for term in seasonal_terms:
        if term not in terms:
            terms.append(term)
    for term in extra or []:
        if term and term not in terms:
            terms.append(term)
    return terms[:12]


def discover_live_trends(
    settings: Settings,
    *,
    now: Optional[datetime] = None,
) -> tuple[list[str], list[str], bool]:
    """Query live search for current Iranian fashion trends.

    Returns (rising_terms, notes, used_live_search). Never raises; without search
    keys it returns the curated rising style terms and a note.
    """
    season_code, season_label, _curated = season_bundle(now)
    terms: list[str] = list(RISING_STYLE_TERMS)
    notes: list[str] = []

    if settings.active_search_provider() == "none":
        notes.append("سرویس جست‌وجو تنظیم نشده است؛ روندها از واژه‌های فصلی و حافظهٔ روند استفاده شد.")
        return terms[:12], notes, False

    queries = [
        f"ترند پوشاک زنانه و مردانه {season_label} ایران",
        f"مد روز {season_label} لباس",
        f"خرید پوشاک {season_label} ترند",
    ]
    detected: list[str] = []
    errors: list[str] = []
    for query in queries:
        try:
            results = search_serp(query, settings, max_results=4)
        except SearchConfigError as exc:
            notes.append(str(exc))
            return terms[:12], notes, False
        except Exception as exc:
            errors.append(str(exc))
            continue
        corpus = " ".join(f"{r.title} {r.snippet}" for r in results)
        corpus_norm = normalize_persian(corpus).casefold()
        for term in RISING_STYLE_TERMS:
            if term.casefold() in corpus_norm and term not in detected:
                detected.append(term)
        for phrase, _score in extract_frequent_phrases(corpus, top_n=25):
            phrase_norm = phrase.casefold()
            if len(phrase.split()) > 4:
                continue
            if any(vocab in phrase_norm for vocab in FASHION_VOCABULARY) and phrase not in detected:
                detected.append(phrase)
        if len(detected) >= 10:
            break

    used_live = bool(detected)
    if errors and not detected:
        notes.append("جست‌وجوی ترند ناموفق بود؛ واژه‌های فصلی استفاده شد: " + errors[0][:160])
        log_warning(errors[0])
    merged: list[str] = []
    for term in detected + terms:
        clean = normalize_persian(term).strip()
        if clean and clean not in merged:
            merged.append(clean)
        if len(merged) >= 14:
            break
    return merged, notes, used_live


# -----------------------------------------------------------------------------
# Persistent trend memory
# -----------------------------------------------------------------------------
def memory_path(settings: Settings):
    return settings.ensure_data_dir() / "trend_memory.json"


def _empty_memory() -> dict[str, Any]:
    return {
        "version": 1,
        "updated_at": "",
        "site_domain": "",
        "keywords": {},
        "content_refresh_queue": [],
        "snapshots": [],
    }


def load_trend_memory(settings: Settings) -> dict[str, Any]:
    path = memory_path(settings)
    if not path.exists():
        return _empty_memory()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return _empty_memory()
        data.setdefault("keywords", {})
        data.setdefault("content_refresh_queue", [])
        data.setdefault("snapshots", [])
        return data
    except Exception:
        return _empty_memory()


def save_trend_memory(settings: Settings, memory: dict[str, Any]) -> str:
    path = memory_path(settings)
    memory["updated_at"] = _now_iso()
    memory["site_domain"] = settings.site_domain
    path.write_text(json.dumps(memory, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(path)


def _touch_keyword(
    memory: dict[str, Any],
    keyword: str,
    *,
    status: str = "stable",
    page_url: str = "",
    tags: Optional[list[str]] = None,
    impressions: Optional[float] = None,
    clicks: Optional[float] = None,
    position: Optional[float] = None,
) -> None:
    clean = normalize_persian(keyword).strip()
    if not clean:
        return
    key = clean.casefold()
    keywords: dict[str, Any] = memory["keywords"]
    entry = keywords.get(key)
    now = _now_iso()
    if not isinstance(entry, dict):
        entry = {
            "keyword": clean,
            "first_seen": now,
            "last_seen": now,
            "times_seen": 0,
            "status": status,
            "peak_impressions": 0,
            "page_urls": [],
            "tags": [],
            "history": [],
        }
        keywords[key] = entry
    entry["last_seen"] = now
    entry["times_seen"] = int(entry.get("times_seen") or 0) + 1
    entry["status"] = status
    if page_url and page_url not in entry["page_urls"]:
        entry["page_urls"].append(page_url)
        entry["page_urls"] = entry["page_urls"][-10:]
    for tag in tags or []:
        if tag and tag not in entry["tags"]:
            entry["tags"].append(tag)
        entry["tags"] = entry["tags"][-15:]
    if impressions is not None:
        entry["peak_impressions"] = max(int(entry.get("peak_impressions") or 0), int(round(impressions)))
    if any(value is not None for value in (impressions, clicks, position)):
        history = entry.setdefault("history", [])
        history.append(
            {
                "date": _today(),
                "impressions": round(float(impressions or 0), 1),
                "clicks": round(float(clicks or 0), 1),
                "position": round(float(position or 0), 1),
            }
        )
        entry["history"] = history[-30:]


def update_trend_memory(
    settings: Settings,
    *,
    keyword: str = "",
    page_url: str = "",
    gsc_data: Optional[GSCData] = None,
    trend_terms: Optional[list[str]] = None,
    rising_terms: Optional[list[str]] = None,
    decaying_pages: Optional[list[dict[str, Any]]] = None,
) -> str:
    """Update the trend & keyword lifecycle database and return its path."""
    memory = load_trend_memory(settings)
    tags = (trend_terms or [])[:6]
    if keyword:
        _touch_keyword(memory, keyword, status="stable", page_url=page_url, tags=tags)
    for term in (rising_terms or [])[:10]:
        _touch_keyword(memory, term, status="rising", page_url=page_url, tags=["trend"])

    if gsc_data is not None and gsc_data.rows:
        ordered = sorted(gsc_data.rows, key=lambda row: row.impressions, reverse=True)[:25]
        for row in ordered:
            status = "rising" if row.kind == "rising" else "decaying" if row.impressions_change_pct <= -15 else "stable"
            _touch_keyword(
                memory,
                row.query,
                status=status,
                page_url=row.page,
                tags=tags[:2],
                impressions=row.impressions,
                clicks=row.clicks,
                position=row.position,
            )

    queue: list[dict[str, Any]] = memory.setdefault("content_refresh_queue", [])
    existing_queue_pages = {str(item.get("page") or "").rstrip("/") for item in queue if isinstance(item, dict)}
    for item in decaying_pages or []:
        page = str(item.get("page") or "").strip()
        if not page or page.rstrip("/") in existing_queue_pages:
            continue
        queue.append(
            {
                "page": page,
                "reason": str(item.get("reason") or "کاهش کلیک/نمایش در دورهٔ اخیر"),
                "top_query": str(item.get("top_query") or ""),
                "clicks_change_pct": item.get("clicks_change_pct"),
                "impressions_change_pct": item.get("impressions_change_pct"),
                "detected_at": _today(),
                "status": "pending",
            }
        )
        existing_queue_pages.add(page.rstrip("/"))
    memory["content_refresh_queue"] = queue[-100:]

    season_code, season_label, _terms = season_bundle()
    snapshots: list[dict[str, Any]] = memory.setdefault("snapshots", [])
    snapshots.append(
        {
            "date": _today(),
            "season": season_code,
            "season_label": season_label,
            "trend_terms": list(trend_terms or [])[:8],
            "rising_terms": list(rising_terms or [])[:8],
            "decaying_pages": len(decaying_pages or []),
        }
    )
    memory["snapshots"] = snapshots[-60:]
    return save_trend_memory(settings, memory)


def run_trend_audit(settings: Settings, *, now: Optional[datetime] = None) -> TrendReport:
    """Site-wide trend + GSC decay audit for the weekly executive report."""
    season_code, season_label, seasonal_terms = season_bundle(now)
    rising_terms, live_notes, used_live = discover_live_trends(settings, now=now)
    gsc_data = fetch_gsc_data(settings)
    notes = list(live_notes)
    warnings: list[str] = []
    if not gsc_data.configured:
        notes.append("GSC تنظیم نشده است؛ تحلیل کاهش صفحه‌ها انجام نشد.")
    elif gsc_data.error:
        notes.append(f"خطای GSC: {gsc_data.error}")
        warnings.append(gsc_data.error)

    decaying_pages = list(gsc_data.decaying_pages)
    rising_queries = list(gsc_data.rising_queries)
    trend_terms: list[str] = []
    for term in rising_terms + seasonal_terms + rising_queries:
        clean = normalize_persian(term).strip()
        if clean and clean not in trend_terms:
            trend_terms.append(clean)
        if len(trend_terms) >= 14:
            break

    path = update_trend_memory(
        settings,
        gsc_data=gsc_data,
        trend_terms=seasonal_terms,
        rising_terms=rising_terms,
        decaying_pages=decaying_pages,
    )
    reasons = [str(item.get("reason") or "") for item in decaying_pages[:3]]
    report = TrendReport(
        season=season_code,
        season_label=season_label,
        seasonal_terms=seasonal_terms,
        rising_terms=rising_terms,
        trend_terms=trend_terms,
        gsc_rising_queries=rising_queries,
        gsc_decaying_pages=decaying_pages,
        content_refresh_recommended=bool(decaying_pages),
        refresh_reason="؛ ".join(reason for reason in reasons if reason),
        gsc_configured=gsc_data.configured,
        gsc_error=gsc_data.error,
        live_search_used=used_live,
        trend_memory_path=path,
        notes=notes,
        generated_at=_now_iso(),
    )
    log_agent(
        "trend_watcher",
        f"روند فصل «{season_label}» | واژه‌های ترند: {len(trend_terms)} | "
        f"پرس‌وجوهای صعودی GSC: {len(rising_queries)} | صفحه‌های نزولی: {len(decaying_pages)}",
    )
    return report
