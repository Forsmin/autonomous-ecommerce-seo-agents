#!/usr/bin/env python3
"""CLI entry point for the FashionPoosh autonomous multi-agent SEO system.

Examples:
    python main.py --url "https://fashionpoosh.ir/product-category/manto-koti/"            # keyword is auto-discovered
    python main.py --url "https://fashionpoosh.ir/product/..." --keyword "خرید مانتو کتی زنانه"
    python main.py --csv batch.csv
    python main.py --auto-pilot
    python main.py --auto-gsc --gsc-limit 5
    python main.py --sync-feeds
    python main.py --offpage
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from pathlib import Path
from typing import Any, Optional


def _force_utf8_console() -> None:
    """Make Persian output work in Windows terminals with legacy code pages."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass


_force_utf8_console()

from rich.markup import escape  # noqa: E402
from rich.table import Table  # noqa: E402

from config.logging import console, log_agent, log_error, log_warning, print_kv_table, section  # noqa: E402
from agents.auto_pilot import run_auto_pilot, targets_from_gsc_opportunities  # noqa: E402
from agents.offpage_agent import run_offpage_job  # noqa: E402
from config.settings import Settings, get_settings  # noqa: E402
from graph.workflow import run_pipeline  # noqa: E402
from state.graph_state import GraphState, PageContext  # noqa: E402
from tools.cms_connector import CMSError  # noqa: E402
from tools.llm import LLMError  # noqa: E402
from tools.serp_scraper import ScraperError, SearchConfigError  # noqa: E402

_STATUS_STYLES: dict[str, tuple[str, str]] = {
    "pending": ("white", "در انتظار"),
    "research_done": ("cyan", "پژوهش انجام شد"),
    "draft_ready": ("green", "پیش‌نویس آماده شد"),
    "dry_run": ("blue", "آزمایشی (DRY_RUN) — آمادهٔ بررسی"),
    "deployed": ("green", "در CMS منتشر شد"),
    "human_review": ("red", "در صف بازبینی انسانی"),
    "failed": ("red", "ناموفق"),
    "skipped": ("yellow", "رد شد (CMS غیرفعال)"),
    "blocked": ("red", "مسدود شد"),
}

EPILOG = """\
نمونه‌ها:
  python main.py --url "https://fashionpoosh.ir/product-category/manto-koti/"
  python main.py --url "https://fashionpoosh.ir/product/manto-koti/" --keyword "مانتو کتی زنانه"
  python main.py --csv batch.csv
  python main.py --auto-pilot
  python main.py --offpage

کلیدواژه اختیاری است: اگر --keyword داده نشود، استراتژیست خودکار آن را از داده‌های
صفحه، پیشنهادهای گوگل، سرچ کنسول و روند فصلی انتخاب می‌کند.
گزینهٔ --auto-pilot هدف‌ها را از GSC و محصولات بهینه‌نشدهٔ ووکامرس پیدا می‌کند و
خط لولهٔ کامل را بدون دخالت دستی اجرا می‌کند.
به‌صورت پیش‌فرض DRY_RUN فعال است و هیچ تغییری در CMS نوشته نمی‌شود.
"""


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="fashionpoosh-seo",
        description="سیستم خودمختار چندعاملی SEO فشن پوش — پژوهش، نگارش، سئوی فنی، ممیزی و استقرار با حلقهٔ خوداصلاحی",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--url", help="آدرس صفحهٔ هدف (محصول، دسته‌بندی یا برگه)")
    parser.add_argument("--keyword", help="کلیدواژهٔ اصلی فارسی (مثلاً «خرید مانتو کتی زنانه»)")
    parser.add_argument("--csv", help="فایل CSV برای اجرای دسته‌ای با ستون‌های url و keyword")
    parser.add_argument(
        "--page-json",
        help="فایل JSON اطلاعات صفحه (PageContext) برای اجرای تک‌صفحه‌ای بدون CMS یا اسکرپ",
    )
    parser.add_argument("--live", action="store_true", help="فعال‌کردن ارسال واقعی به CMS (DRY_RUN=false)")
    parser.add_argument("--dry-run", action="store_true", help="اجبار حالت آزمایشی (رفتار پیش‌فرض)")
    parser.add_argument(
        "--offpage",
        action="store_true",
        help="اجرای کار سئوی خارج از صفحه (پژوهش بک‌لینک، CRM، پیام‌های آماده و گزارش هفتگی) بدون اجرای خط لولهٔ صفحه",
    )
    parser.add_argument(
        "--auto-pilot",
        action="store_true",
        help="اجرای خودران: کشف هدف از GSC و محصولات بهینه‌نشدهٔ ووکامرس و اجرای کامل خط لوله بدون کلیدواژهٔ دستی",
    )
    parser.add_argument(
        "--auto-gsc",
        action="store_true",
        help="کشف خودکار فرصت‌های GSC (رتبهٔ ۴ تا ۲۰ با نمایش بالا و CTR پایین در ۵ رتبهٔ اول) و اجرای خط لوله روی N صفحهٔ اول",
    )
    parser.add_argument(
        "--limit",
        "--gsc-limit",
        dest="gsc_limit",
        type=int,
        default=None,
        help="تعداد صفحه‌های GSC برای --auto-gsc یا --auto-pilot (پیش‌فرض: GSC_AUTO_LIMIT=5)",
    )
    parser.add_argument(
        "--sync-feeds",
        action="store_true",
        help="به‌روزرسانی کاتالوگ سایت (data/site_catalog.json) و ساخت دوبارهٔ فیدهای ترب و ایمالز بدون اجرای خط لوله",
    )
    args = parser.parse_args(argv)

    if args.live and args.dry_run:
        parser.error("--live و --dry-run نمی‌توانند هم‌زمان استفاده شوند.")
    if args.gsc_limit is not None and args.gsc_limit < 1:
        parser.error("--limit باید حداقل ۱ باشد.")
    if args.gsc_limit is not None and not (args.auto_gsc or args.auto_pilot):
        parser.error("--limit فقط همراه --auto-gsc یا --auto-pilot قابل استفاده است.")
    if args.sync_feeds and any(
        [args.url, args.csv, args.page_json, args.keyword, args.offpage, args.auto_pilot, args.auto_gsc, args.live, args.dry_run]
    ):
        parser.error("--sync-feeds را نمی‌توان با گزینه‌های دیگر ترکیب کرد.")
    if args.auto_gsc and args.auto_pilot:
        parser.error("--auto-gsc و --auto-pilot نمی‌توانند هم‌زمان استفاده شوند.")
    if args.offpage and (args.auto_pilot or args.auto_gsc):
        parser.error("--offpage را نمی‌توان با --auto-pilot یا --auto-gsc ترکیب کرد.")
    if args.sync_feeds:
        return args
    if args.auto_gsc:
        if args.csv or args.url or args.page_json or args.keyword:
            parser.error("--auto-gsc را نمی‌توان با --url، --csv، --page-json یا --keyword ترکیب کرد.")
        return args
    if args.auto_pilot:
        if args.csv or args.url or args.page_json or args.keyword:
            parser.error("--auto-pilot را نمی‌توان با --url، --csv، --page-json یا --keyword ترکیب کرد.")
        return args
    if args.offpage:
        if args.csv or args.url or args.page_json:
            parser.error("--offpage را نمی‌توان با --url، --csv یا --page-json ترکیب کرد.")
        if args.live or args.dry_run:
            parser.error("گزینهٔ --offpage نیازی به --live یا --dry-run ندارد.")
        return args
    if args.csv and (args.url or args.keyword or args.page_json):
        parser.error("--csv را نمی‌توان با --url، --keyword یا --page-json ترکیب کرد.")
    if args.page_json and not args.url:
        parser.error("--page-json فقط همراه --url قابل استفاده است.")
    if not args.csv and not args.url:
        parser.error(
            "برای اجرای تک‌صفحه‌ای باید --url را بدهید (--keyword اختیاری است)، یا از --csv، --auto-pilot یا --offpage استفاده کنید."
        )
    return args


def _print_banner(settings: Settings) -> None:
    console.print(
        "[bold cyan]FashionPoosh SEO Agents[/bold cyan] — [bold]فشن پوش[/bold]\n"
        "[dim]سیستم خودمختار چندعاملی SEO با حلقهٔ خوداصلاحی: researcher → writer → tech_seo → critic → deployer[/dim]"
    )
    print_kv_table("پیکربندی اجرا", settings.public_summary(), color="cyan")


def _load_page_json(path: str) -> PageContext:
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"فایل page-json پیدا نشد: {path}")
    data = json.loads(file_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("محتوای فایل page-json باید یک شیء JSON باشد.")
    return PageContext.model_validate(data)


def _read_batch(path: str) -> list[tuple[str, str]]:
    """Read a batch CSV. Column `url` is required; `keyword` is optional (auto-discovered)."""
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"فایل CSV پیدا نشد: {path}")
    with file_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError("فایل CSV ستون ندارد.")
        headers = {name.strip().lower(): name for name in reader.fieldnames if name and name.strip()}
        url_key = next((headers[key] for key in ("url", "target_url", "address", "آدرس", "لینک") if key in headers), None)
        keyword_key = next(
            (headers[key] for key in ("keyword", "focus_keyword", "کلیدواژه", "کلمه کلیدی") if key in headers),
            None,
        )
        if not url_key:
            raise ValueError("فایل CSV باید ستون url داشته باشد (یا آدرس/لینک). ستون keyword اختیاری است.")
        rows: list[tuple[str, str]] = []
        for line_no, row in enumerate(reader, start=2):
            url = (row.get(url_key) or "").strip()
            keyword = (row.get(keyword_key) or "").strip() if keyword_key else ""
            if not url and not keyword:
                continue
            if not url:
                raise ValueError(f"سطر {line_no} CSV: ستون url خالی است.")
            rows.append((url, keyword))
    if not rows:
        raise ValueError("فایل CSV هیچ ردیف معتبری ندارد.")
    return rows


def _status_style(status: str) -> tuple[str, str]:
    return _STATUS_STYLES.get(status, ("white", status or "نامشخص"))


def _print_run_summary(state: GraphState, elapsed: float) -> None:
    status = state.get("final_status", "pending")
    color, label = _status_style(status)
    report = state.get("audit_report")
    deployment = state.get("deployment_report")
    draft = state.get("draft_content")
    competitors = state.get("competitor_data") or []

    strategy = state.get("keyword_strategy")
    rows: dict[str, str] = {
        "وضعیت نهایی": label,
        "امتیاز ممیزی": f"{report.score} از 100 ({'قبول' if report.passed else 'رد'})" if report else "—",
        "تعداد بازنگری‌ها": str(state.get("revision_count", 0)),
        "رقیبان تحلیل‌شده": str(sum(1 for c in competitors if c.status == "ok")),
        "کلمات پیش‌نویس": str(draft.word_count()) if draft else "—",
        "مدت اجرا": f"{elapsed:.1f} ثانیه",
    }
    if strategy is not None:
        rows["کلیدواژهٔ خودکار"] = strategy.primary_keyword
        rows["H1 بهینه"] = strategy.optimized_h1
        rows["عنوان بازارگاه (ترب/ایمالز)"] = strategy.marketplace_title or "—"
    if deployment is not None:
        rows["بک‌اند CMS"] = deployment.cms_backend
        rows["پوشه خروجی"] = deployment.output_dir or "—"
        rows["گزارش تفاوت‌ها"] = deployment.diff_report_path or "—"
        rows["پشتیبان قبل از تغییر"] = deployment.backup_path or "—"
        if deployment.planned_requests:
            rows["درخواست‌های CMS (برنامه‌ریزی‌شده)"] = str(len(deployment.planned_requests))
    print_kv_table(f"خلاصهٔ اجرا — {label}", rows, color=color)

    if status == "dry_run":
        log_agent(
            "deployer",
            "برای ارسال واقعی به CMS، ابتدا گزارش تفاوت‌ها را بررسی کنید و سپس اجرا را با گزینهٔ --live تکرار کنید.",
        )
    elif status == "human_review":
        log_agent("human_review", "فایل‌های بازبینی در پوشهٔ outputs/human_review ذخیره شده‌اند.")
    elif status == "failed":
        log_agent("deployer", "ارسال به CMS ناموفق بود؛ جزئیات در deployment_report.json ذخیره شد.")


def _execute(
    url: str,
    keyword: str,
    settings: Settings,
    page_data: Optional[PageContext],
) -> tuple[Optional[GraphState], Optional[str]]:
    label = keyword or url
    start = time.perf_counter()
    try:
        state = run_pipeline(url, keyword or "", settings, page_data=page_data)
    except (LLMError, SearchConfigError, CMSError, ScraperError) as exc:
        elapsed = time.perf_counter() - start
        log_error(f"{exc}")
        log_error(f"اجرای «{label}» متوقف شد ({elapsed:.1f} ثانیه).")
        return None, str(exc)
    except Exception as exc:  # unexpected: show traceback for debugging
        elapsed = time.perf_counter() - start
        log_error(f"خطای پیش‌بینی‌نشده در اجرای «{label}»: {exc}")
        console.print_exception(show_locals=False)
        log_error(f"اجرا پس از {elapsed:.1f} ثانیه متوقف شد.")
        return None, str(exc)
    elapsed = time.perf_counter() - start
    _print_run_summary(state, elapsed)
    return state, None


def _run_auto_pilot(settings: Settings, limit: Optional[int] = None) -> int:
    """Run the hands-free auto-pilot batch from the CLI."""
    try:
        result = run_auto_pilot(settings, limit=limit)
    except (LLMError, SearchConfigError, CMSError, ScraperError) as exc:
        log_error(str(exc))
        return 1
    except Exception as exc:
        log_error(f"خطای پیش‌بینی‌نشده در اجرای خودران: {exc}")
        console.print_exception(show_locals=False)
        return 1
    if not result.targets:
        log_agent(
            "auto_pilot",
            "هدف خودکاری پیدا نشد؛ GSC (GSC_SITE_URL و GSC_CREDENTIALS_PATH) یا CMS_BACKEND=woocommerce را تنظیم کنید یا از --url استفاده کنید.",
        )
        return 0
    return 1 if result.failed else 0


def _run_auto_gsc(settings: Settings, limit: Optional[int] = None) -> int:
    """Discover the top N GSC opportunity pages and run the pipeline on them."""
    from tools.gsc_client import fetch_optimization_opportunities

    if not settings.gsc_ready:
        log_warning(
            "GSC تنظیم نشده است؛ GSC_CREDENTIALS_PATH و GSC_SITE_URL را در .env بگذارید تا --auto-gsc کار کند."
        )
        return 0
    opportunities = fetch_optimization_opportunities(
        limit=limit if limit is not None else settings.gsc_auto_limit,
        settings=settings,
    )
    if not opportunities:
        log_warning("هیچ صفحهٔ اولویت‌داری در GSC پیدا نشد (یا دادهٔ کافی در ۲۸ روز اخیر وجود ندارد).")
        return 0
    section(f"فرصت‌های خودکار GSC — {len(opportunities)} صفحهٔ اول", "cyan")
    table = Table(title="صفحه‌های اولویت‌دار Search Console", border_style="cyan", header_style="bold cyan")
    table.add_column("#", justify="right")
    table.add_column("نوع")
    table.add_column("آدرس")
    table.add_column("کلیک/نمایش", justify="right")
    table.add_column("رتبه", justify="right")
    table.add_column("پرس‌وجوی اصلی")
    kind_labels = {
        "traffic_drop": "افت ترافیک",
        "striking_distance": "نزدیک صفحهٔ اول",
        "low_ctr": "CTR پایین",
    }
    for index, item in enumerate(opportunities, start=1):
        table.add_row(
            str(index),
            escape(kind_labels.get(str(item.get("kind")), str(item.get("kind") or "—"))),
            escape(str(item.get("url") or "")),
            escape(f"{item.get('clicks', 0)} / {item.get('impressions', 0)}"),
            escape(str(item.get("position", "—"))),
            escape(str(item.get("top_query") or "—")),
        )
    console.print(table)
    targets = targets_from_gsc_opportunities(opportunities)
    if args_live_warning(settings):
        log_warning("حالت زنده (LIVE) فعال است: تغییرات واقعی روی CMS ارسال می‌شود.")
    try:
        result = run_auto_pilot(settings, targets=targets)
    except (LLMError, SearchConfigError, CMSError, ScraperError) as exc:
        log_error(str(exc))
        return 1
    except Exception as exc:
        log_error(f"خطای پیش‌بینی‌نشده در اجرای خودکار GSC: {exc}")
        console.print_exception(show_locals=False)
        return 1
    return 1 if result.failed and not result.succeeded else 0


def args_live_warning(settings: Settings) -> bool:
    return not settings.dry_run


def _run_sync_feeds(settings: Settings) -> int:
    """Refresh data/site_catalog.json and rebuild Torob & Emalls feeds."""
    from agents.internal_linker import sync_site_catalog
    from tools.marketplace_feeds import refresh_marketplace_feeds

    section("همگام‌سازی کاتالوگ سایت و فیدهای ترب/ایمالز", "cyan")
    warnings: list[str] = []
    catalog_info: dict[str, Any] = {"path": "", "counts": {}, "total": 0}
    try:
        catalog_info = sync_site_catalog(settings, warnings=warnings)
    except Exception as exc:
        warnings.append(f"همگام‌سازی کاتالوگ سایت ناموفق بود: {exc}")
    try:
        feed_result = refresh_marketplace_feeds(settings)
    except Exception as exc:
        log_error(f"ساخت فیدهای بازارگاه ناموفق بود: {exc}")
        return 1
    warnings.extend(feed_result.warnings)
    print_kv_table(
        "نتیجهٔ همگام‌سازی",
        {
            "کاتالوگ سایت": f"{catalog_info.get('path') or '—'} ({catalog_info.get('total', 0)} صفحه)",
            "دسته‌بندی/محصول/نوشته/برگه": ", ".join(
                f"{key}: {value}" for key, value in (catalog_info.get("counts") or {}).items()
            )
            or "—",
            "فید ترب": feed_result.torob_path or "—",
            "فید ایمالز": feed_result.emalls_path or "—",
            "تعداد محصول در فید": str(feed_result.product_count),
            "وضعیت": "موفق" if feed_result.ok else "ناموفق/غیرفعال",
        },
        color="cyan",
    )
    for warning in warnings:
        log_warning(warning)
    return 0 if feed_result.ok else 1


def _run_offpage(settings: Settings, keyword: Optional[str]) -> int:
    """Run the weekly off-page / digital PR job from the CLI."""
    section("کار سئوی خارج از صفحه و دیجیتال‌پی‌آر", "bright_magenta")
    try:
        result = run_offpage_job(settings, focus_keyword=(keyword or "").strip() or None)
    except (LLMError, SearchConfigError, CMSError, ScraperError) as exc:
        log_error(str(exc))
        return 1
    except Exception as exc:
        log_error(f"خطای پیش‌بینی‌نشده در کار سئوی خارج از صفحه: {exc}")
        console.print_exception(show_locals=False)
        return 1

    print_kv_table(
        "خلاصهٔ کار سئوی خارج از صفحه",
        {
            "فرصت‌های کشف‌شده": str(result.discovered_count),
            "فرصت‌های جدید": str(result.new_count),
            "مجموع در CRM": str(result.total_in_crm),
            "پیام‌های آماده": str(result.drafts_generated),
            "ایده‌های لینک‌ساز": str(result.assets_generated),
            "فایل CRM": result.crm_path,
            "گزارش هفتگی": result.report_path,
            "آرشیو گزارش": result.archive_path,
        },
        color="bright_magenta",
    )
    for warning in result.warnings:
        log_warning(warning)
    log_agent(
        "offpage",
        "گزارش هفتگی را مرور کنید و پیام‌های آماده را دستی ارسال کنید؛ وضعیت هر فرصت را در CSV ثبت کنید.",
    )
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    try:
        base_settings = get_settings()
    except Exception as exc:
        log_error(f"خواندن تنظیمات ناموفق بود: {exc}")
        return 1

    overrides: dict[str, Any] = {}
    if args.live:
        overrides["dry_run"] = False
    elif args.dry_run:
        overrides["dry_run"] = True
    settings = base_settings.model_copy(update=overrides) if overrides else base_settings
    settings.ensure_outputs_dir()

    _print_banner(settings)

    if args.offpage:
        if not settings.llm_ready:
            log_warning("کلید LLM تنظیم نشده است؛ پیام‌ها و ایده‌ها با قالب‌های استاندارد فارسی ساخته می‌شوند.")
        if settings.active_search_provider() == "none":
            log_warning("هیچ سرویس جست‌جویی تنظیم نشده است؛ برای پژوهش بک‌لینک باید TAVILY_API_KEY یا SERPER_API_KEY را در .env بگذارید.")
        return _run_offpage(settings, args.keyword)

    if args.auto_pilot:
        if not settings.llm_ready:
            log_warning("کلید LLM تنظیم نشده است؛ خط لولهٔ خودران برای تولید محتوا به کلید LLM نیاز دارد.")
        if not settings.gsc_ready:
            log_warning("GSC تنظیم نشده است؛ هدف‌ها فقط از محصولات بهینه‌نشدهٔ ووکامرس انتخاب می‌شوند.")
        if settings.cms_backend != "woocommerce":
            log_warning("CMS_BACKEND=woocommerce نیست؛ کشف محصولات بهینه‌نشده ممکن نیست.")
        if args.live:
            log_warning("حالت زنده (LIVE) فعال است: تغییرات واقعی روی CMS ارسال می‌شود.")
        return _run_auto_pilot(settings, limit=args.gsc_limit)

    if args.sync_feeds:
        return _run_sync_feeds(settings)

    if args.auto_gsc:
        if not settings.llm_ready:
            log_warning("کلید LLM تنظیم نشده است؛ خط لولهٔ --auto-gsc برای تولید محتوا به کلید LLM نیاز دارد.")
        return _run_auto_gsc(settings, limit=args.gsc_limit)

    if not settings.llm_ready:
        log_warning("کلید LLM تنظیم نشده است؛ اجرا با خطای پیکربندی متوقف خواهد شد. LLM_API_KEY را در .env قرار دهید.")
    if args.live:
        log_warning("حالت زنده (LIVE) فعال است: تغییرات واقعی روی CMS ارسال می‌شود.")
    if not settings.dry_run and settings.cms_backend == "none":
        log_warning("CMS_BACKEND=none است؛ در حالت زنده ارسالی انجام نمی‌شود و فقط گزارش محلی ذخیره خواهد شد.")

    page_data: Optional[PageContext] = None
    if args.csv:
        try:
            jobs = _read_batch(args.csv)
        except Exception as exc:
            log_error(str(exc))
            return 2
        log_agent("system", f"اجرای دسته‌ای: {len(jobs)} صفحه از فایل {args.csv}")
    else:
        jobs = [(args.url.strip(), (args.keyword or "").strip())]
        if args.page_json:
            try:
                page_data = _load_page_json(args.page_json)
            except Exception as exc:
                log_error(str(exc))
                return 2
            log_agent("system", f"اطلاعات صفحه از فایل «{args.page_json}» بارگذاری شد (نوع: {page_data.page_type}).")

    results: list[tuple[str, str, Optional[GraphState], Optional[str]]] = []
    for index, (url, keyword) in enumerate(jobs, start=1):
        section(f"صفحهٔ {index} از {len(jobs)} — {keyword or url}", "cyan")
        log_agent(
            "system",
            f"آدرس هدف: {url} | کلیدواژه: {keyword or 'تشخیص خودکار'} | حالت: {'DRY_RUN' if settings.dry_run else 'LIVE'}",
        )
        state, error = _execute(url, keyword, settings, page_data if len(jobs) == 1 else None)
        results.append((url, keyword, state, error))

    if len(jobs) > 1:
        table = Table(title="خلاصهٔ اجرای دسته‌ای", border_style="cyan", header_style="bold cyan")
        table.add_column("#", justify="right")
        table.add_column("کلیدواژه")
        table.add_column("وضعیت")
        table.add_column("امتیاز", justify="right")
        table.add_column("بازنگری", justify="right")
        table.add_column("پوشهٔ خروجی / خطا")
        for index, (url, keyword, state, error) in enumerate(results, start=1):
            if state is None:
                table.add_row(
                    str(index), escape(keyword or "خودکار"), "[red]خطا[/red]", "—", "—", escape((error or "")[:80])
                )
                continue
            report = state.get("audit_report")
            deployment = state.get("deployment_report")
            color, label = _status_style(state.get("final_status", "unknown"))
            table.add_row(
                str(index),
                escape(state.get("keyword") or keyword or "خودکار"),
                f"[{color}]{escape(label)}[/{color}]",
                str(report.score) if report else "—",
                str(state.get("revision_count", 0)),
                escape((deployment.output_dir if deployment else None) or "—"),
            )
        console.print(table)

    failures = sum(
        1
        for _, _, state, error in results
        if error is not None or state is None or state.get("final_status") == "failed"
    )
    log_agent("system", f"اجرا تمام شد: {len(results) - failures} موفق، {failures} ناموفق از {len(results)} صفحه.")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
