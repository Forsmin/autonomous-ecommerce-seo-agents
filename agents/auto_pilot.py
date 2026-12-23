"""Hands-free Auto-Pilot: discover targets and run the full SEO pipeline.

Targets come from two sources:
1. Google Search Console opportunities: positions 4-20 with high impressions,
   low-CTR pages and decaying pages (>15% drop in the previous period).
2. WooCommerce products/categories that have never been optimized (no SEO meta).

Each target runs the complete graph without a keyword:
keyword_strategist -> trend_watcher -> researcher -> writer -> internal_linker
-> tech_seo -> critic (self-correction loop) -> deployer.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any, Optional

from pydantic import BaseModel, Field

from config.logging import log_agent, log_warning, print_kv_table, section
from config.settings import Settings
from graph.workflow import run_pipeline
from tools.cms_connector import CMSError, get_connector
from tools.gsc_client import fetch_gsc_data
from tools.llm import LLMError
from tools.serp_scraper import ScraperError

TARGET_SOURCE_LABELS: dict[str, str] = {
    "gsc_opportunity": "فرصت گوگل (رتبهٔ ۴ تا ۲۰)",
    "gsc_low_ctr": "نرخ کلیک پایین در GSC",
    "gsc_decay": "صفحهٔ در حال کاهش در GSC",
    "unoptimized_product": "محصول بهینه‌نشدهٔ ووکامرس",
    "unoptimized_category": "دستهٔ بهینه‌نشدهٔ ووکامرس",
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class AutoPilotTarget(BaseModel):
    url: str
    source: str = "gsc_opportunity"
    reason: str = ""
    keyword_hint: str = ""
    score: float = 0.0


class AutoPilotTargetResult(BaseModel):
    url: str
    source: str = ""
    keyword: str = ""
    status: str = "failed"
    score: int = 0
    output_dir: str = ""
    error: str = ""


class AutoPilotResult(BaseModel):
    started_at: str = ""
    finished_at: str = ""
    dry_run: bool = True
    targets: list[AutoPilotTarget] = Field(default_factory=list)
    results: list[AutoPilotTargetResult] = Field(default_factory=list)
    succeeded: int = 0
    failed: int = 0
    warnings: list[str] = Field(default_factory=list)
    history_path: str = ""


def targets_from_gsc_opportunities(items: list[dict[str, Any]]) -> list[AutoPilotTarget]:
    """Convert `gsc_client.discover_opportunities` items into auto-pilot targets."""
    source_for = {
        "traffic_drop": "gsc_decay",
        "low_ctr": "gsc_low_ctr",
        "striking_distance": "gsc_opportunity",
    }
    targets: list[AutoPilotTarget] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or item.get("page") or "").strip()
        if not url:
            continue
        kind = str(item.get("kind") or "striking_distance")
        targets.append(
            AutoPilotTarget(
                url=url,
                source=source_for.get(kind, "gsc_opportunity"),
                reason=str(item.get("reason") or ""),
                keyword_hint=str(item.get("keyword_hint") or item.get("top_query") or "").strip(),
                score=float(item.get("score") or 0),
            )
        )
    return targets


def _target_from_gsc(settings: Settings, warnings: list[str]) -> list[AutoPilotTarget]:
    data = fetch_gsc_data(settings)
    targets: list[AutoPilotTarget] = []
    if not data.configured:
        warnings.append("GSC تنظیم نشده است؛ از فرصت‌های سرچ کنسول صرف‌نظر شد.")
        return targets
    if data.error:
        warnings.append(f"دریافت دادهٔ GSC ناموفق بود: {data.error}")
        return targets

    for item in data.opportunities:
        page = str(item.get("page") or "").strip()
        if not page:
            continue
        kind = str(item.get("kind") or "opportunity")
        targets.append(
            AutoPilotTarget(
                url=page,
                source="gsc_low_ctr" if kind == "low_ctr" else "gsc_opportunity",
                reason=str(item.get("reason") or ""),
                keyword_hint=str(item.get("query") or "").strip(),
                score=float(item.get("score") or 0),
            )
        )
    for item in data.decaying_pages:
        page = str(item.get("page") or "").strip()
        if not page:
            continue
        targets.append(
            AutoPilotTarget(
                url=page,
                source="gsc_decay",
                reason=str(item.get("reason") or "کاهش کلیک/نمایش نسبت به دورهٔ قبل"),
                keyword_hint=str(item.get("top_query") or "").strip(),
                # Decaying pages are urgent: give them a score bump.
                score=1000.0,
            )
        )
    return targets


def _target_from_cms(settings: Settings, warnings: list[str]) -> list[AutoPilotTarget]:
    targets: list[AutoPilotTarget] = []
    if settings.cms_backend != "woocommerce":
        warnings.append("CMS_BACKEND ووکامرس نیست؛ از محصولات بهینه‌نشده صرف‌نظر شد.")
        return targets
    connector = None
    try:
        connector = get_connector(settings)
        if connector is None or not hasattr(connector, "list_site_pages"):
            warnings.append("اتصال CMS فهرست صفحات را پشتیبانی نمی‌کند.")
            return targets
        pages = connector.list_site_pages()
    except Exception as exc:
        warnings.append(f"کشف محصولات/دسته‌های بهینه‌نشده ناموفق بود: {exc}")
        return targets
    finally:
        if connector is not None:
            connector.close()

    for page in pages:
        if page.page_type not in ("product", "category"):
            continue
        if page.meta_title and page.meta_description and page.cms_entity != "post":
            # Both SEO meta fields already exist -> treat as optimized.
            continue
        source = "unoptimized_product" if page.page_type == "product" else "unoptimized_category"
        targets.append(
            AutoPilotTarget(
                url=page.url,
                source=source,
                reason=(
                    "محصول فاقد عنوان/توضیحات متای SEO است و هرگز بهینه نشده."
                    if page.page_type == "product"
                    else "دسته‌بندی فاقد عنوان/توضیحات متای SEO است و هرگز بهینه نشده."
                ),
                keyword_hint="",
                score=50.0 if page.page_type == "product" else 40.0,
            )
        )
    return targets


def discover_auto_pilot_targets(
    settings: Settings,
    *,
    limit: Optional[int] = None,
) -> tuple[list[AutoPilotTarget], list[str]]:
    """Combine GSC opportunities and unoptimized WooCommerce content (deduped, capped)."""
    warnings: list[str] = []
    targets = _target_from_gsc(settings, warnings)
    targets.extend(_target_from_cms(settings, warnings))
    if not targets and not warnings:
        warnings.append("هیچ هدفی پیدا نشد؛ GSC یا CMS ووکامرس را تنظیم کنید.")

    # Dedupe by URL, keeping the highest score/source priority and best keyword hint.
    best: dict[str, AutoPilotTarget] = {}
    for target in targets:
        key = target.url.rstrip("/").split("#")[0].lower()
        current = best.get(key)
        if current is None:
            best[key] = target
            continue
        keep = target if target.score > current.score else current
        other = current if keep is target else target
        merged = keep.model_copy(
            update={
                "keyword_hint": keep.keyword_hint or other.keyword_hint,
                "reason": "; ".join(part for part in (keep.reason, other.reason) if part),
            }
        )
        best[key] = merged

    _done = set()
    _hp = settings.ensure_data_dir() / "autopilot_runs.json"
    if _hp.exists():
        try:
            for _run in json.loads(_hp.read_text(encoding="utf-8")).get("runs", []):
                for _res in _run.get("results", []):
                    if _res.get("status") == "deployed":
                        _done.add(str(_res.get("url", "")).rstrip("/").split("#")[0].lower())
        except Exception:
            pass
    ordered = [x for x in sorted(best.values(), key=lambda item: item.score, reverse=True) if x.url.rstrip("/").split("#")[0].lower() not in _done]
    cap = limit if limit is not None else settings.auto_pilot_batch_size
    return ordered[: max(1, int(cap))], warnings


def _append_history(settings: Settings, result: AutoPilotResult) -> str:
    path = settings.ensure_data_dir() / "autopilot_runs.json"
    history: list[dict[str, Any]] = []
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("runs"), list):
                history = data["runs"]
        except Exception:
            history = []
    history.append(
        {
            "started_at": result.started_at,
            "finished_at": result.finished_at,
            "dry_run": result.dry_run,
            "targets": [t.model_dump() for t in result.targets],
            "results": [r.model_dump() for r in result.results],
            "succeeded": result.succeeded,
            "failed": result.failed,
            "warnings": result.warnings,
        }
    )
    path.write_text(
        json.dumps({"updated_at": _now_iso(), "runs": history[-30:]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return str(path)


def run_auto_pilot(
    settings: Settings,
    *,
    limit: Optional[int] = None,
    targets: Optional[list[AutoPilotTarget]] = None,
    delay_seconds: Optional[float] = None,
) -> AutoPilotResult:
    """Run the full pipeline hands-free for the best available targets."""
    result = AutoPilotResult(started_at=_now_iso(), dry_run=settings.dry_run)
    section("اجرای خودران (Auto-Pilot) — کشف هدف و بهینه‌سازی کامل", "bright_blue")
    warnings: list[str] = []
    if targets is None:
        targets, warnings = discover_auto_pilot_targets(settings, limit=limit)
    result.targets = targets
    result.warnings.extend(warnings)
    for warning in warnings:
        log_warning(warning)

    if not targets:
        result.finished_at = _now_iso()
        result.history_path = _append_history(settings, result)
        log_warning("هیچ هدفی برای اجرای خودران پیدا نشد.")
        return result

    log_agent(
        "auto_pilot",
        f"{len(targets)} هدف انتخاب شد | حالت: {'DRY_RUN' if settings.dry_run else 'LIVE'} | "
        f"سقف دستهٔ خودران: {settings.auto_pilot_batch_size}",
    )

    pause = settings.auto_pilot_delay_seconds if delay_seconds is None else max(0.0, float(delay_seconds))
    for index, target in enumerate(targets, start=1):
        section(
            f"هدف {index} از {len(targets)} — {TARGET_SOURCE_LABELS.get(target.source, target.source)}",
            "bright_blue",
        )
        log_agent("auto_pilot", f"آدرس: {target.url} | کلیدواژهٔ پیشنهادی GSC: {target.keyword_hint or '—'}")
        if target.reason:
            log_agent("auto_pilot", f"دلیل انتخاب: {target.reason}")
        try:
            state = run_pipeline(target.url, target.keyword_hint or "", settings)
            strategy = state.get("keyword_strategy")
            deployment = state.get("deployment_report")
            report = state.get("audit_report")
            final_status = str(state.get("final_status") or "failed")
            record = AutoPilotTargetResult(
                url=target.url,
                source=target.source,
                keyword=(strategy.primary_keyword if strategy else state.get("keyword") or ""),
                status=final_status,
                score=(report.score if report else 0),
                output_dir=(deployment.output_dir if deployment else "") or "",
                error="",
            )
        except (LLMError, CMSError, ScraperError) as exc:
            record = AutoPilotTargetResult(
                url=target.url,
                source=target.source,
                keyword=target.keyword_hint,
                status="failed",
                error=str(exc),
            )
            log_warning(f"اجرای هدف ناموفق بود: {exc}")
        except Exception as exc:
            record = AutoPilotTargetResult(
                url=target.url,
                source=target.source,
                keyword=target.keyword_hint,
                status="failed",
                error=str(exc),
            )
            log_warning(f"خطای پیش‌بینی‌نشده در هدف {target.url}: {exc}")
        result.results.append(record)
        if record.status in ("dry_run", "deployed"):
            result.succeeded += 1
        else:
            result.failed += 1
        if index < len(targets) and pause > 0:
            time.sleep(pause)

    result.finished_at = _now_iso()
    result.history_path = _append_history(settings, result)
    print_kv_table(
        "خلاصهٔ اجرای خودران",
        {
            "کل هدف‌ها": str(len(targets)),
            "موفق": str(result.succeeded),
            "ناموفق": str(result.failed),
            "حالت": "DRY_RUN" if settings.dry_run else "LIVE",
            "تاریخچهٔ اجرا": result.history_path,
        },
        color="bright_blue",
    )
    for record in result.results:
        log_agent(
            "auto_pilot",
            f"{record.url} → {record.status} | کلیدواژه: {record.keyword or '—'} | امتیاز: {record.score}",
        )
    return result
