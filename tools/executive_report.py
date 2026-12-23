"""Persian weekly executive SEO report builder.

Writes `reports/executive_seo_report.md` (and an archive copy) covering:
- Trend & season summary + rising/decaying GSC signals
- Content decay alerts with recommended refresh actions
- Off-page / Digital PR results
- Torob & Emalls feed status
- Unoptimized product queue
- Scheduler run status and next actions
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from config.logging import log_agent
from config.settings import Settings
from state.graph_state import TrendReport
from tools.marketplace_sync import load_unoptimized_queue
from tools.text_utils import to_persian_digits
from tools.trend_tracker import run_trend_audit


def _fa(value: Any) -> str:
    return to_persian_digits(str(value if value is not None else "—"))


def _md_cell(value: Any) -> str:
    text = str(value if value is not None else "").replace("\r", " ").replace("\n", " ").replace("|", "\\|").strip()
    return text or "—"


def _feed_summary(settings: Settings) -> dict[str, Any]:
    info: dict[str, Any] = {"torob": None, "emalls": None}
    for key, name in (("torob", "torob_products.json"), ("emalls", "emalls_products.json")):
        path = settings.feeds_dir / name
        if path.exists():
            try:
                import json

                data = json.loads(path.read_text(encoding="utf-8"))
                count = data.get("count") if isinstance(data, dict) else None
                generated = data.get("generated_at") if isinstance(data, dict) else ""
                info[key] = {
                    "path": str(path),
                    "count": count if count is not None else len((data or {}).get("products") or []),
                    "generated_at": str(generated or ""),
                }
            except Exception:
                info[key] = {"path": str(path), "count": "?", "generated_at": ""}
    return info


def build_executive_seo_report(
    settings: Settings,
    *,
    offpage_result: Optional[Any] = None,
    trend_report: Optional[TrendReport] = None,
    scheduler_state: Optional[dict[str, Any]] = None,
    feed_result: Optional[Any] = None,
) -> tuple[str, TrendReport]:
    """Write reports/executive_seo_report.md and return (path, trend_report)."""
    reports_dir = settings.ensure_reports_dir()
    state = scheduler_state or {}
    trend = trend_report or run_trend_audit(settings)
    now = datetime.now()
    feeds = _feed_summary(settings)
    queue = load_unoptimized_queue(settings)

    lines: list[str] = []
    lines.append("# گزارش اجرایی هفتگی سئو — فشن پوش")
    lines.append("")
    lines.append(f"- **تاریخ گزارش:** {_fa(now.strftime('%Y-%m-%d %H:%M'))}")
    lines.append(f"- **دامنه:** {settings.site_domain}")
    lines.append(f"- **فصل بازار:** {trend.season_label or '—'}")
    lines.append(f"- **GSC:** {'تنظیم‌شده' if trend.gsc_configured else 'تنظیم نشده (اختیاری)'}")
    lines.append(f"- **حالت اجرا:** {'DRY_RUN' if settings.dry_run else 'LIVE'}")
    lines.append("")

    lines.append("## ۱) خلاصهٔ مدیریتی")
    lines.append("")
    decaying_count = len(trend.gsc_decaying_pages)
    lines.append(f"- **روند فصلی:** {trend.season_label or '—'} — {len(trend.trend_terms)} واژهٔ ترند در دسترس است.")
    lines.append(f"- **پرس‌وجوهای صعودی GSC:** {_fa(len(trend.gsc_rising_queries))} مورد.")
    lines.append(
        f"- **هشدار کاهش محتوا:** {_fa(decaying_count)} صفحه بیش از {_fa(settings.gsc_decay_threshold_percent)}٪ افت کلیک/نمایش داشته است."
        if decaying_count
        else "- **هشدار کاهش محتوا:** صفحهٔ نزولی شناسایی نشد."
    )
    if offpage_result is not None:
        lines.append(
            f"- **سئوی خارج از صفحه:** {_fa(getattr(offpage_result, 'new_count', 0))} فرصت جدید، "
            f"{_fa(getattr(offpage_result, 'total_in_crm', 0))} فرصت در CRM، "
            f"{_fa(getattr(offpage_result, 'drafts_generated', 0))} پیام آماده."
        )
    else:
        lines.append("- **سئوی خارج از صفحه:** در این اجرا انجام نشد.")
    torob_count = (feeds.get("torob") or {}).get("count") if feeds.get("torob") else None
    emalls_count = (feeds.get("emalls") or {}).get("count") if feeds.get("emalls") else None
    lines.append(
        f"- **فیدهای بازارگاه:** ترب {'موجود' if feeds.get('torob') else 'ساخته نشده'} "
        f"({_fa(torob_count if torob_count is not None else '—')} محصول) | "
        f"ایمالز {'موجود' if feeds.get('emalls') else 'ساخته نشده'} "
        f"({_fa(emalls_count if emalls_count is not None else '—')} محصول)."
    )
    lines.append(f"- **صف محصولات بهینه‌نشده:** {_fa(len(queue))} مورد در انتظار بهینه‌سازی خودکار.")
    lines.append("")

    lines.append("## ۲) روند بازار فصلی و سیگنال‌های رشد")
    lines.append("")
    lines.append("**واژه‌های ترند و فصلی:** " + ("، ".join(trend.trend_terms[:12]) if trend.trend_terms else "—"))
    if trend.rising_terms:
        lines.append("")
        lines.append("**سبک‌های در حال رشد:** " + "، ".join(trend.rising_terms[:10]))
    if trend.gsc_rising_queries:
        lines.append("")
        lines.append("**پرس‌وجوهای صعودی سرچ کنسول:**")
        for query in trend.gsc_rising_queries[:10]:
            lines.append(f"- {query}")
    for note in trend.notes:
        lines.append(f"- _{note}_")
    lines.append("")

    lines.append("## ۳) هشدار کاهش محتوا و برنامهٔ بازآفرینی")
    lines.append("")
    if trend.gsc_decaying_pages:
        lines.append("| صفحه | کلیک/نمایش اخیر | تغییر کلیک | تغییر نمایش | دلیل | پرس‌وجوی اصلی | اقدام پیشنهادی |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        for item in trend.gsc_decaying_pages[:10]:
            lines.append(
                "| {page} | {imp} | {clicks}٪ | {impr}٪ | {reason} | {query} | بازآفرینی محتوا با زاویهٔ فصلی (auto-pilot) |".format(
                    page=_md_cell(item.get("page")),
                    imp=_md_cell(f"{item.get('clicks', 0)} / {item.get('impressions', 0)}"),
                    clicks=_md_cell(item.get("clicks_change_pct")),
                    impr=_md_cell(item.get("impressions_change_pct")),
                    reason=_md_cell(item.get("reason")),
                    query=_md_cell(item.get("top_query") or "—"),
                )
            )
        lines.append("")
        lines.append(
            "این صفحه‌ها در صف `content_refresh_queue` فایل `data/trend_memory.json` ثبت شدند و "
            "در اجرای بعدی `--auto-pilot` با زاویهٔ فصلی به‌روزرسانی می‌شوند."
        )
    else:
        lines.append("- در دورهٔ اخیر هیچ صفحه‌ای افت بیش از حد آستانه نداشته است.")
    lines.append("")

    lines.append("## ۴) سئوی خارج از صفحه و دیجیتال‌پی‌آر")
    lines.append("")
    if offpage_result is not None:
        lines.append(f"- **فرصت‌های کشف‌شده:** {_fa(getattr(offpage_result, 'discovered_count', 0))}")
        lines.append(f"- **فرصت‌های جدید:** {_fa(getattr(offpage_result, 'new_count', 0))}")
        lines.append(f"- **مجموع در CRM:** {_fa(getattr(offpage_result, 'total_in_crm', 0))}")
        lines.append(f"- **پیام‌های آماده:** {_fa(getattr(offpage_result, 'drafts_generated', 0))}")
        lines.append(f"- **ایده‌های لینک‌ساز:** {_fa(getattr(offpage_result, 'assets_generated', 0))}")
        lines.append(f"- **فایل CRM:** {getattr(offpage_result, 'crm_path', '—') or '—'}")
        lines.append(f"- **گزارش کامل خارج از صفحه:** {getattr(offpage_result, 'report_path', '—') or '—'}")
        warnings = list(getattr(offpage_result, "warnings", []) or [])
        for warning in warnings[:5]:
            lines.append(f"- _هشدار: {warning}_")
    else:
        lines.append("- در این اجرا کار خارج از صفحه اجرا نشد.")
    lines.append("")

    lines.append("## ۵) فیدهای ترب و ایمالز و محصولات بهینه‌نشده")
    lines.append("")
    if feed_result is not None and getattr(feed_result, "ok", False):
        lines.append(
            f"- فیدها با {_fa(getattr(feed_result, 'product_count', 0))} محصول به‌روز شدند "
            f"(از متا: {_fa(getattr(feed_result, 'titles_from_meta', 0))}، از حافظه: {_fa(getattr(feed_result, 'titles_from_memory', 0))}، "
            f"تولیدشده: {_fa(getattr(feed_result, 'titles_generated', 0))})."
        )
    for key, label in (("torob", "ترب"), ("emalls", "ایمالز")):
        info = feeds.get(key)
        if info:
            lines.append(
                f"- **فید {label}:** `{info.get('path')}` — {_fa(info.get('count'))} محصول — آخرین ساخت: {info.get('generated_at') or '—'}"
            )
        else:
            lines.append(f"- **فید {label}:** هنوز ساخته نشده است.")
    if queue:
        lines.append("")
        lines.append(f"**محصولات بهینه‌نشده در صف ({_fa(len(queue))} مورد، نمایش ۱۰ مورد اول):**")
        for item in queue[:10]:
            lines.append(f"- {item.get('name') or item.get('url')} — {item.get('url')}")
    lines.append("")

    lines.append("## ۶) وضعیت زمان‌بند و اجراهای اخیر")
    lines.append("")
    lines.append(f"- **آخرین اجرای روزانه (فید و کشف محصول):** {state.get('last_daily_at') or '—'}")
    lines.append(f"- **آخرین اجرای خودران (Auto-Pilot):** {state.get('last_autopilot_at') or '—'} — وضعیت: {state.get('last_autopilot_status') or '—'}")
    lines.append(f"- **آخرین اجرای هفتگی خارج از صفحه:** {state.get('last_offpage_run_at') or '—'}")
    lines.append(f"- **گزارش خارج از صفحه:** {state.get('last_report') or '—'}")
    lines.append("")

    actions: list[str] = []
    if trend.gsc_decaying_pages:
        actions.append("بازآفرینی صفحه‌های نزولی فهرست‌شده در بخش ۳ با اجرای `python main.py --auto-pilot` یا اجرای زمان‌بند.")
    if trend.gsc_rising_queries:
        actions.append("افزودن پرس‌وجوهای صعودی GSC به متن و FAQ صفحه‌های مرتبط در اجرای بعدی.")
    actions.append("به‌روزرسانی فصلی واژه‌های ترند در بریف و متن‌ها (به‌صورت خودکار توسط trend_watcher انجام می‌شود).")
    if not feeds.get("torob") or not feeds.get("emalls"):
        actions.append("تنظیم `CMS_BACKEND=woocommerce` و اجرای `python scheduler.py --run-daily` برای ساخت فیدهای ترب و ایمالز.")
    if queue:
        actions.append("اجرای دستهٔ بعدی Auto-Pilot برای محصولات بهینه‌نشدهٔ صف.")
    if not settings.gsc_ready:
        actions.append("اتصال Google Search Console با `GSC_CREDENTIALS_PATH` و `GSC_SITE_URL` برای فعال‌شدن تحلیل فرصت و کاهش محتوا.")
    actions.append("مرور پیام‌های آمادهٔ CRM در `data/backlink_opportunities.csv` و ارسال دستی آن‌ها (بدون ارسال خودکار).")
    lines.append("## ۷) اقدامات پیشنهادی هفتهٔ آینده")
    lines.append("")
    for index, action in enumerate(actions, start=1):
        lines.append(f"{index}. {action}")
    lines.append("")
    if trend.gsc_error:
        lines.append(f"> خطای GSC: {trend.gsc_error}")
        lines.append("")

    report_path: Path = reports_dir / "executive_seo_report.md"
    summary_path: Path = reports_dir / "weekly_seo_summary.md"
    content = "\n".join(lines)
    report_path.write_text(content, encoding="utf-8")
    summary_path.write_text(content, encoding="utf-8")
    archive_dir = reports_dir / "archive"
    try:
        archive_dir.mkdir(parents=True, exist_ok=True)
        (archive_dir / f"executive_seo_report_{now.date().isoformat()}.md").write_text(content, encoding="utf-8")
        (archive_dir / f"weekly_seo_summary_{now.date().isoformat()}.md").write_text(content, encoding="utf-8")
    except Exception:
        pass
    log_agent("system", f"گزارش اجرایی هفتگی سئو نوشته شد: {report_path} و {summary_path}")
    return str(report_path), trend
