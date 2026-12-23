#!/usr/bin/env python3
"""24/7 autonomous scheduler for FashionPoosh SEO & marketplace growth.

Schedules (local time, configured in `.env`):
    Daily (DAILY_SCHEDULE_TIME, default 03:00)
        Refresh the local catalog `data/site_catalog.json` from WooCommerce,
        rebuild the Torob/Emalls feeds and discover newly added WooCommerce
        products that lack SEO optimization.
            Every 3 days (AUTOPILOT_INTERVAL_DAYS=3, AUTOPILOT_SCHEDULE_TIME=04:00)
        Run `--auto-gsc --limit 3` on the top GSC opportunity pages
        (striking distance + low CTR; falls back to auto-pilot discovery when
        GSC has no data) and deploy live only when DRY_RUN=false.
    Weekly (OFFPAGE_SCHEDULE_WEEKDAY=sat, OFFPAGE_SCHEDULE_TIME=09:00)
        Off-page / Digital PR prospecting + trend & content-decay audit and the
        Persian weekly summary `reports/weekly_seo_summary.md`
        (also saved as `reports/executive_seo_report.md`).

Commands:
    python scheduler.py --run-now        # weekly off-page + trend audit + executive report
    python scheduler.py --run-daily      # feeds refresh + unoptimized product discovery
    python scheduler.py --run-autopilot  # auto-pilot batch on GSC + unoptimized products
    python scheduler.py --loop           # keep running; trigger each schedule when due
    python scheduler.py --status         # show schedules, last runs and reports
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Optional


def _force_utf8_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass


_force_utf8_console()

from agents.auto_pilot import run_auto_pilot, targets_from_gsc_opportunities  # noqa: E402
from agents.internal_linker import sync_site_catalog  # noqa: E402
from agents.offpage_agent import run_offpage_job  # noqa: E402
from config.logging import console, log_agent, log_error, log_warning, print_kv_table, section  # noqa: E402
from config.settings import Settings, get_settings  # noqa: E402
from tools.cms_connector import CMSError  # noqa: E402
from tools.executive_report import build_executive_seo_report  # noqa: E402
from tools.gsc_client import fetch_optimization_opportunities  # noqa: E402
from tools.llm import LLMError  # noqa: E402
from tools.marketplace_sync import (  # noqa: E402
    discover_unoptimized_products,
    refresh_marketplace_feeds,
    save_unoptimized_queue,
)
from tools.serp_scraper import ScraperError, SearchConfigError  # noqa: E402
from tools.trend_tracker import run_trend_audit  # noqa: E402

# Python weekday(): Monday=0 ... Sunday=6
WEEKDAY_INDEX: dict[str, int] = {
    "mon": 0,
    "tue": 1,
    "wed": 2,
    "thu": 3,
    "fri": 4,
    "sat": 5,
    "sun": 6,
}

WEEKDAY_LABELS_FA: dict[str, str] = {
    "sat": "شنبه",
    "sun": "یکشنبه",
    "mon": "دوشنبه",
    "tue": "سه‌شنبه",
    "wed": "چهارشنبه",
    "thu": "پنجشنبه",
    "fri": "جمعه",
}


def state_path(settings: Settings) -> Path:
    return settings.ensure_data_dir() / "scheduler_state.json"


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _parse_date(value: Any) -> Optional[date]:
    try:
        return date.fromisoformat(str(value))
    except Exception:
        return None


# -----------------------------------------------------------------------------
# Schedule helpers
# -----------------------------------------------------------------------------
def next_run_at(settings: Settings, now: Optional[datetime] = None) -> datetime:
    """Next future occurrence of the weekly slot."""
    now = now or datetime.now()
    hours, minutes = settings.schedule_time_parts()
    days_ahead = (WEEKDAY_INDEX[settings.offpage_schedule_weekday] - now.weekday()) % 7
    candidate = (now + timedelta(days=days_ahead)).replace(hour=hours, minute=minutes, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=7)
    return candidate


def is_due(settings: Settings, state: dict[str, Any], now: Optional[datetime] = None) -> bool:
    """Weekly off-page slot: scheduled weekday, time passed, and no attempt today."""
    now = now or datetime.now()
    if now.weekday() != WEEKDAY_INDEX[settings.offpage_schedule_weekday]:
        return False
    hours, minutes = settings.schedule_time_parts()
    if (now.hour, now.minute) < (hours, minutes):
        return False
    return state.get("last_offpage_attempt_date") != now.date().isoformat()


def next_daily_at(settings: Settings, now: Optional[datetime] = None) -> datetime:
    now = now or datetime.now()
    hours, minutes = settings.daily_time_parts()
    candidate = now.replace(hour=hours, minute=minutes, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate


def is_daily_due(settings: Settings, state: dict[str, Any], now: Optional[datetime] = None) -> bool:
    """Daily slot: time passed today and no daily attempt has run today."""
    now = now or datetime.now()
    hours, minutes = settings.daily_time_parts()
    if (now.hour, now.minute) < (hours, minutes):
        return False
    return state.get("last_daily_attempt_date") != now.date().isoformat()


def next_autopilot_at(settings: Settings, state: dict[str, Any], now: Optional[datetime] = None) -> datetime:
    """Next auto-pilot slot: last attempt + interval days at the configured time."""
    now = now or datetime.now()
    hours, minutes = settings.autopilot_time_parts()
    last = _parse_date(state.get("last_autopilot_attempt_date"))
    if last is None:
        candidate = now.replace(hour=hours, minute=minutes, second=0, microsecond=0)
        if candidate <= now:
            candidate = now + timedelta(minutes=1)
        return candidate
    target_day = last + timedelta(days=max(1, settings.autopilot_interval_days))
    if target_day < now.date():
        target_day = now.date()
    candidate = datetime.combine(target_day, datetime.min.time()).replace(hour=hours, minute=minutes)
    if candidate <= now:
        if target_day == now.date() and last + timedelta(days=max(1, settings.autopilot_interval_days)) <= now.date():
            # Already due today (time passed): mark as now-ish so status shows due now.
            return now
        candidate += timedelta(days=max(1, settings.autopilot_interval_days))
    return candidate


def is_autopilot_due(settings: Settings, state: dict[str, Any], now: Optional[datetime] = None) -> bool:
    """Auto-pilot slot: interval days elapsed since last attempt and time passed."""
    now = now or datetime.now()
    hours, minutes = settings.autopilot_time_parts()
    if (now.hour, now.minute) < (hours, minutes):
        return False
    last = _parse_date(state.get("last_autopilot_attempt_date"))
    if last is None:
        return True
    interval = max(1, settings.autopilot_interval_days)
    return (now.date() - last).days >= interval


# -----------------------------------------------------------------------------
# Jobs
# -----------------------------------------------------------------------------
def run_daily_job(settings: Settings, state: dict[str, Any]) -> bool:
    """Refresh Torob/Emalls feeds and discover newly added unoptimized products."""
    section("کار روزانه — فید بازارگاه‌ها و کشف محصولات بهینه‌نشده", "bright_white")
    log_agent("system", f"شروع کار روزانه در {datetime.now().strftime('%Y-%m-%d %H:%M')}")

    ok = True
    feed_result = None
    catalog_info: dict[str, Any] = {"path": "", "counts": {}, "total": 0}
    try:
        catalog_info = sync_site_catalog(settings)
        log_agent(
            "system",
            f"کاتالوگ سایت به‌روز شد: {catalog_info.get('path')} ({catalog_info.get('total', 0)} صفحه)",
        )
    except Exception as exc:
        log_warning(f"به‌روزرسانی کاتالوگ سایت ناموفق بود: {exc}")
    try:
        feed_result = refresh_marketplace_feeds(settings)
        if not feed_result.ok:
            ok = False
            for warning in feed_result.warnings:
                log_warning(warning)
    except Exception as exc:
        log_error(f"به‌روزرسانی فیدها ناموفق بود: {exc}")
        ok = False

    targets: list[dict[str, Any]] = []
    try:
        targets, warnings = discover_unoptimized_products(settings)
        for warning in warnings:
            log_warning(warning)
        queue_path = save_unoptimized_queue(settings, targets)
    except Exception as exc:
        log_error(f"کشف محصولات بهینه‌نشده ناموفق بود: {exc}")
        queue_path = ""
        ok = False

    now = datetime.now()
    state["last_daily_attempt_date"] = now.date().isoformat()
    state["last_daily_at"] = now.isoformat(timespec="seconds")
    state["last_daily_status"] = "ok" if ok else "partial"
    state["new_unoptimized_count"] = len(targets)
    state["unoptimized_queue_path"] = queue_path
    state["last_catalog_sync"] = datetime.now().isoformat(timespec="seconds")
    state["last_catalog_path"] = catalog_info.get("path") or ""
    state["last_catalog_count"] = catalog_info.get("total", 0)
    if feed_result is not None and feed_result.ok:
        state["last_feed_sync"] = feed_result.generated_at
        state["last_feed_count"] = feed_result.product_count

    print_kv_table(
        "نتیجهٔ کار روزانه",
        {
            "کاتالوگ سایت": f"{catalog_info.get('path') or '—'} ({catalog_info.get('total', 0)} صفحه)",
            "فید ترب/ایمالز": (
                f"به‌روز شد ({feed_result.product_count} محصول)" if feed_result and feed_result.ok else "ناموفق/غیرفعال"
            ),
            "محصولات بهینه‌نشدهٔ جدید": str(len(targets)),
            "فایل صف": queue_path or "—",
            "وضعیت": "موفق" if ok else "ناقص",
        },
        color="bright_white",
    )
    log_agent("system", "کار روزانه تمام شد.")
    save_state(state_path(settings), state)
    return ok


def run_autopilot_job(settings: Settings, state: dict[str, Any]) -> bool:
    """Run one rate-limited auto-pilot batch (GSC opportunities + unoptimized products)."""
    section("کار دوره‌ای — اجرای خودران (Auto-Pilot)", "bright_blue")
    log_agent("system", f"شروع اجرای خودران در {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    ok = True
    result = None
    gsc_targets: list[Any] = []
    try:
        # Every 3 days: `--auto-gsc --limit 3` (DRY_RUN / LIVE follows .env).
        opportunities = fetch_optimization_opportunities(limit=3, settings=settings)
        gsc_targets = targets_from_gsc_opportunities(opportunities)
        if gsc_targets:
            log_agent(
                "system",
                f"--auto-gsc --limit 3: {len(gsc_targets)} صفحهٔ اولویت‌دار Search Console برای اجرای خط لوله انتخاب شد.",
            )
            result = run_auto_pilot(settings, targets=gsc_targets)
        else:
            log_warning("GSC فرصت اولویت‌داری برنگرداند؛ اجرای خودران عمومی جایگزین می‌شود.")
            result = run_auto_pilot(settings)
    except (LLMError, SearchConfigError, CMSError, ScraperError) as exc:
        log_error(str(exc))
        ok = False
    except Exception as exc:
        log_error(f"خطای پیش‌بینی‌نشده در اجرای خودران: {exc}")
        console.print_exception(show_locals=False)
        ok = False

    now = datetime.now()
    state["last_gsc_targets"] = len(gsc_targets)
    state["last_autopilot_attempt_date"] = now.date().isoformat()
    state["last_autopilot_at"] = now.isoformat(timespec="seconds")
    state["last_autopilot_status"] = "ok" if ok else "failed"
    if result is not None:
        state["last_autopilot_succeeded"] = result.succeeded
        state["last_autopilot_failed"] = result.failed
        state["last_autopilot_targets"] = len(result.targets)
        if result.history_path:
            state["last_autopilot_history"] = result.history_path
        if result.failed and not result.succeeded:
            ok = False
            state["last_autopilot_status"] = "failed"
        print_kv_table(
            "نتیجهٔ اجرای خودران",
            {
                "هدف‌ها": str(len(result.targets)),
                "موفق": str(result.succeeded),
                "ناموفق": str(result.failed),
                "تاریخچه": result.history_path or "—",
            },
            color="bright_blue",
        )
    save_state(state_path(settings), state)
    return ok


def run_weekly_job(settings: Settings, state: dict[str, Any]) -> bool:
    """Weekly off-page/PR job + trend & decay audit + weekly_seo_summary.md."""
    section("کار هفتگی — سئوی خارج از صفحه و گزارش اجرایی", "bright_magenta")
    log_agent("system", f"شروع کار هفتگی در {datetime.now().strftime('%Y-%m-%d %H:%M')}")

    ok = True
    result = None
    try:
        result = run_offpage_job(settings)
    except (LLMError, SearchConfigError, CMSError, ScraperError) as exc:
        log_error(str(exc))
        ok = False
    except Exception as exc:
        log_error(f"خطای پیش‌بینی‌نشده در کار هفتگی سئوی خارج از صفحه: {exc}")
        console.print_exception(show_locals=False)
        ok = False

    trend_report = None
    try:
        trend_report = run_trend_audit(settings)
    except Exception as exc:
        log_warning(f"تحلیل روند و کاهش محتوا ناموفق بود: {exc}")

    executive_path = ""
    try:
        executive_path, _ = build_executive_seo_report(
            settings,
            offpage_result=result,
            trend_report=trend_report,
            scheduler_state=state,
        )
    except Exception as exc:
        log_warning(f"ساخت گزارش اجرایی هفتگی ناموفق بود: {exc}")
        if ok:
            ok = False

    now = datetime.now()
    state["last_offpage_attempt_date"] = now.date().isoformat()
    state["last_offpage_attempt_at"] = now.isoformat(timespec="seconds")
    state["last_status"] = "ok" if ok else "failed"
    if result is not None:
        state["last_offpage_run_date"] = now.date().isoformat()
        state["last_offpage_run_at"] = now.isoformat(timespec="seconds")
        state["last_report"] = result.report_path
        state["last_crm"] = result.crm_path
        print_kv_table(
            "نتیجهٔ کار هفتگی سئوی خارج از صفحه",
            {
                "فرصت‌های جدید": str(result.new_count),
                "مجموع در CRM": str(result.total_in_crm),
                "پیام‌های آماده": str(result.drafts_generated),
                "ایده‌های لینک‌ساز": str(result.assets_generated),
                "گزارش هفتگی": result.report_path,
                "فایل CRM": result.crm_path,
            },
            color="bright_magenta",
        )
        log_agent("offpage", "گزارش هفتگی آماده است؛ آن را مرور کنید و پیام‌ها را دستی ارسال کنید.")
    if executive_path:
        state["last_executive_report"] = executive_path
        state["last_weekly_summary"] = str(Path(executive_path).parent / "weekly_seo_summary.md")
        log_agent(
            "system",
            f"گزارش اجرایی هفتگی آماده است: {state['last_weekly_summary']} (و {executive_path})",
        )
    if trend_report is not None and trend_report.gsc_decaying_pages:
        log_warning(
            f"{len(trend_report.gsc_decaying_pages)} صفحه در حال کاهش عملکرد است؛ در گزارش اجرایی برای بازآفرینی فهرست شد."
        )
    save_state(state_path(settings), state)
    return ok


# -----------------------------------------------------------------------------
# CLI
# -----------------------------------------------------------------------------
def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="fashionpoosh-scheduler",
        description="زمان‌بند ۲۴/۷ ایجنت‌های سئو، بازارگاه‌ها و دیجیتال‌پی‌آر فشن پوش",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--run-now", action="store_true", help="اجرای فوری کار هفتگی (خارج از صفحه + روند + گزارش اجرایی)")
    group.add_argument("--run-daily", action="store_true", help="اجرای فوری کار روزانه (فیدهای ترب/ایمالز + کشف محصولات بهینه‌نشده)")
    group.add_argument("--run-autopilot", action="store_true", help="اجرای فوری دستهٔ خودران روی فرصت‌های GSC و محصولات بهینه‌نشده")
    group.add_argument("--loop", action="store_true", help="اجرای مداوم؛ بررسی همهٔ زمان‌بندی‌ها در هر بازهٔ SCHEDULER_POLL_SECONDS")
    group.add_argument("--status", action="store_true", help="نمایش زمان‌بندی‌ها، اجرای بعدی و آخرین وضعیت‌ها")
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    try:
        settings = get_settings()
    except Exception as exc:
        log_error(f"خواندن تنظیمات ناموفق بود: {exc}")
        return 1

    path = state_path(settings)
    state = load_state(path)

    if args.status:
        status_fa = {"ok": "موفق", "failed": "ناموفق", "partial": "ناقص"}.get(str(state.get("last_status") or ""), "—")
        next_weekly = next_run_at(settings)
        next_daily = next_daily_at(settings)
        next_autopilot = next_autopilot_at(settings, state)
        print_kv_table(
            "وضعیت زمان‌بند خودمختار",
            {
                "اجرای هفتگی (خارج از صفحه + گزارش اجرایی)": (
                    f"{WEEKDAY_LABELS_FA[settings.offpage_schedule_weekday]}‌ها ساعت {settings.offpage_schedule_time} "
                    f"— بعدی: {next_weekly.strftime('%Y-%m-%d %H:%M')}"
                ),
                "اجرای روزانه (فیدها + کشف محصول)": (
                    f"هر روز ساعت {settings.daily_schedule_time} — بعدی: {next_daily.strftime('%Y-%m-%d %H:%M')}"
                ),
                "اجرای خودران (Auto-Pilot)": (
                    f"هر {settings.autopilot_interval_days} روز ساعت {settings.autopilot_schedule_time} — "
                    f"بعدی: {next_autopilot.strftime('%Y-%m-%d %H:%M') if next_autopilot > datetime.now() else 'همین حالا (سررسید)'}"
                ),
                "آخرین کار روزانه": str(state.get("last_daily_at") or "—"),
                "آخرین اجرای خودران": (
                    f"{state.get('last_autopilot_at') or '—'} (موفق: {state.get('last_autopilot_succeeded', '—')}، "
                    f"ناموفق: {state.get('last_autopilot_failed', '—')})"
                ),
                "آخرین تلاش هفتگی": str(state.get("last_offpage_attempt_at") or "—"),
                "آخرین وضعیت هفتگی": status_fa,
                "آخرین گزارش خارج از صفحه": str(state.get("last_report") or "—"),
                "آخرین گزارش اجرایی": str(state.get("last_executive_report") or "—"),
                "آخرین خلاصهٔ هفتگی": str(state.get("last_weekly_summary") or "—"),
                "سقف فرصت GSC خودکار": str(settings.gsc_auto_limit),
                "سرویس جست‌وجو": settings.active_search_provider(),
                "GSC": "تنظیم شده" if settings.gsc_ready else "تنظیم نشده (اختیاری)",
                "ووکامرس": settings.cms_backend,
                "کلید LLM": "تنظیم شده" if settings.llm_ready else "تنظیم نشده",
            },
            color="cyan",
        )
        return 0

    if args.run_daily:
        return 0 if run_daily_job(settings, state) else 1

    if args.run_autopilot:
        return 0 if run_autopilot_job(settings, state) else 1

    if args.run_now:
        return 0 if run_weekly_job(settings, state) else 1

    # --loop mode: manage the full lifecycle automatically
    log_agent(
        "system",
        f"زمان‌بند فعال شد | روزانه {settings.daily_schedule_time} (فید + کشف محصول) | "
        f"خودران هر {settings.autopilot_interval_days} روز ساعت {settings.autopilot_schedule_time} | "
        f"هفتگی {WEEKDAY_LABELS_FA[settings.offpage_schedule_weekday]}‌ها ساعت {settings.offpage_schedule_time} | "
        "برای توقف Ctrl+C را بزنید.",
    )
    poll_seconds = max(10, int(settings.scheduler_poll_seconds))
    try:
        while True:
            state = load_state(path)
            now = datetime.now()
            if is_daily_due(settings, state, now):
                run_daily_job(settings, state)
                state = load_state(path)
            if is_autopilot_due(settings, state, now):
                run_autopilot_job(settings, state)
                state = load_state(path)
            if is_due(settings, state, now):
                run_weekly_job(settings, state)
                state = load_state(path)
            time.sleep(poll_seconds)
    except KeyboardInterrupt:
        log_agent("system", "زمان‌بند متوقف شد.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
