"""CMS Deployment Agent (`deployer`).

Triggered only when the critic passes (`score >= PASS_SCORE` and no hard rule
failure). It always writes a local backup + diff report to `/outputs`, then:
- DRY_RUN=True (default): only plans the CMS requests; nothing is written.
- DRY_RUN=False: pushes the update through the configured CMS connector.
"""

from __future__ import annotations

import html as html_lib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from agents.offpage_agent import generate_syndication_pack, is_syndication_eligible, save_syndication_pack
from config.logging import log_agent, log_error, log_warning
from config.settings import Settings
from state.graph_state import (
    DeploymentReport,
    FAQItem,
    GraphState,
    PageContext,
    PlannedRequest,
    SEOUpdatePayload,
)
from tools.cms_connector import BaseCMSConnector, get_connector
from tools.marketplace_sync import refresh_marketplace_feeds, remember_title_strategy
from tools.schema_validator import faq_from_schema, json_ld_graph, json_ld_types, serialize_json_ld
from tools.text_utils import (
    count_words,
    html_to_text,
    markdown_to_html,
    safe_slug,
    to_persian_digits,
    truncate_at_word,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _fa(val: Any) -> str:
    """Persian digits for reports."""
    return to_persian_digits(str(val if val is not None else "—"))


def _md_cell(value: Any) -> str:
    text = str(value if value is not None else "").replace("\r", " ").replace("\n", " ").replace("|", "\\|").strip()
    return text if text else "—"


def _unique_output_dir(settings: Settings, keyword: str, target_url: str) -> Path:
    root = settings.ensure_outputs_dir()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    slug = safe_slug(keyword) or safe_slug(target_url, "page")
    base = f"{stamp}_{slug}"
    candidate = root / base
    counter = 2
    while candidate.exists():
        candidate = root / f"{base}_{counter}"
        counter += 1
    candidate.mkdir(parents=True, exist_ok=False)
    return candidate


def _faq_section_html(faq: list[FAQItem]) -> str:
    if not faq:
        return ""
    rows = ['<section class="fp-faq">', "<h2>پرسش‌های متداول</h2>"]
    for item in faq:
        rows.append(f"<h3>{html_lib.escape(item.question)}</h3>")
        rows.append(f"<p>{html_lib.escape(item.answer)}</p>")
    rows.append("</section>")
    return "\n".join(rows)


def _build_content_html(draft: Any, faq: list[FAQItem]) -> str:
    parts: list[str] = []
    if draft.intro.strip():
        parts.append(markdown_to_html(draft.intro))
    if draft.category_description.strip():
        parts.append(markdown_to_html(draft.category_description))
    if draft.sizing_and_fabric_tips.strip():
        tips = draft.sizing_and_fabric_tips.strip()
        if not re.search(r"^\s{0,3}#{2,4}\s+", tips, flags=re.MULTILINE):
            tips = "## راهنمای سایز و جنس پارچه\n\n" + tips
        parts.append(markdown_to_html(tips))
    faq_html = _faq_section_html(faq)
    if faq_html:
        parts.append(faq_html)
    return "\n".join(part for part in parts if part.strip())


def build_payload(state: GraphState, settings: Settings) -> SEOUpdatePayload:
    """Convert accepted drafts and technical artifacts into a CMS update payload."""
    draft = state["draft_content"]
    schema_json = state.get("schema_json") or {}
    audit = state.get("audit_report")
    strategy = state.get("keyword_strategy")
    keyword = state["keyword"]
    faq = faq_from_schema(schema_json) or list(draft.faq)
    content_html = _build_content_html(draft, faq)
    script = ""
    if schema_json:
        script = f'<script type="application/ld+json">\n{serialize_json_ld(schema_json)}\n</script>'
    marketplace_title = (draft.marketplace_title or "").strip()
    if not marketplace_title and strategy is not None:
        marketplace_title = (strategy.marketplace_title or "").strip()
    return SEOUpdatePayload(
        meta_title=draft.meta_title,
        meta_description=draft.meta_description,
        h1=draft.h1,
        marketplace_title=marketplace_title,
        intro=draft.intro,
        content_html=content_html,
        json_ld=schema_json,
        json_ld_script=script,
        image_alts=list(state.get("image_alts") or []),
        internal_links=list(state.get("internal_links") or []),
        faq=faq,
        audit_score=audit.score if audit else 0,
        revision_count=int(state.get("revision_count", 0)),
        keyword=keyword,
        generated_at=_now_iso(),
    )


def _build_backup(state: GraphState) -> dict[str, Any]:
    page = state.get("page_data")
    audit = state.get("audit_report")
    brief = state.get("seo_brief")
    return {
        "captured_at": _now_iso(),
        "target_url": state["target_url"],
        "keyword": state["keyword"],
        "page_before": page.model_dump() if page else None,
        "audit_report": audit.model_dump() if audit else None,
        "seo_brief_keyword": brief.keyword if brief else None,
        "competitor_urls": [c.url for c in (state.get("competitor_data") or [])],
        "audit_history": [a.model_dump() for a in (state.get("audit_history") or [])],
    }


def _build_diff_report(
    *,
    state: GraphState,
    payload: SEOUpdatePayload,
    settings: Settings,
    planned: list[PlannedRequest],
    dry_run: bool,
) -> str:
    page: Optional[PageContext] = state.get("page_data")
    draft = state["draft_content"]
    audit = state.get("audit_report")
    schema_json = state.get("schema_json") or {}
    before_text = html_to_text(page.description_html if page else "")
    before_words = count_words(before_text)
    lines: list[str] = []

    lines.append("# گزارش تفاوت تغییرات SEO — فشن پوش")
    lines.append("")
    lines.append(f"- **تاریخ تولید:** {_fa(_now_iso())}")
    lines.append(f"- **آدرس صفحهٔ هدف:** {state['target_url']}")
    lines.append(f"- **کلیدواژهٔ اصلی:** {payload.keyword}")
    lines.append(f"- **نوع صفحه:** {page.page_type if page else 'unknown'}")
    if audit is not None:
        lines.append(
            f"- **امتیاز ممیزی:** {_fa(audit.score)}/۱۰۰ ({'قبول' if audit.passed else 'رد'}) — تلاش‌ها/بازنگری‌ها: {_fa(state.get('revision_count', 0))}"
        )
    lines.append(
        f"- **حالت اجرا:** {'DRY_RUN (بدون تغییر واقعی در CMS)' if dry_run else 'LIVE (ارسال واقعی به CMS)'}"
    )
    lines.append(f"- **بک‌اند CMS:** {settings.cms_backend}")
    lines.append("")

    lines.append("## ۱) تغییرات متا تگ‌ها")
    lines.append("")
    lines.append("| مورد | مقدار قبلی | مقدار جدید | طول جدید (نویسه) |")
    lines.append("| --- | --- | --- | --- |")
    old_title = page.meta_title if page and page.meta_title else "—"
    old_desc = page.meta_description if page and page.meta_description else "—"
    lines.append(
        f"| عنوان متا | {_md_cell(old_title)} | {_md_cell(payload.meta_title)} | {_fa(len(payload.meta_title))} از {_fa(settings.meta_title_max_chars)} |"
    )
    lines.append(
        f"| توضیحات متا | {_md_cell(old_desc)} | {_md_cell(payload.meta_description)} | {_fa(len(payload.meta_description))} از {_fa(settings.meta_description_max_chars)} |"
    )
    lines.append("")

    lines.append("## ۲) تغییرات محتوای صفحه")
    lines.append("")
    lines.append(f"- **H1 قبلی:** {_md_cell(page.name if page and page.name else '—')}")
    lines.append(f"- **H1 جدید:** {payload.h1}")
    lines.append(f"- **عنوان بازارگاه (ترب/ایمالز):** {_md_cell(payload.marketplace_title or '—')}")
    lines.append(
        f"- **تعداد کلمات توضیحات قبلی (متن ساده):** {_fa(before_words)} → **جدید (متن تولیدشده):** {_fa(draft.word_count())}"
    )
    headings = draft.headings()
    lines.append(f"- **تیترهای H2/H3 بدنه ({_fa(len(headings))} مورد):** " + "، ".join(headings) if headings else "- **تیترهای بدنه:** —")
    lines.append(f"- **تعداد پرسش‌های متداول:** {_fa(len(payload.faq))}")
    lines.append(f"- **بخش‌های HTML تولیدشده:** {_fa(len(re.findall(r'<h[2-3]', payload.content_html)))} تیتر، {_fa(len(payload.content_html))} نویسه HTML")
    lines.append("")

    lines.append("## ۳) دادهٔ ساختاریافته (JSON-LD)")
    lines.append("")
    types = json_ld_types(schema_json)
    lines.append(f"- **انواع اسکیما در نسخهٔ جدید:** {'، '.join(types) if types else '—'}")
    old_types = page.existing_schema_types if page else []
    lines.append(f"- **انواع اسکیما در نسخهٔ قبلی:** {'، '.join(old_types) if old_types else '—'}")
    lines.append(f"- **تعداد گره‌های JSON-LD:** {_fa(len(json_ld_graph(schema_json)))}")
    lines.append("- **نمایش کامل JSON-LD:** فایل `schema.jsonld` در همین پوشه")
    lines.append("")

    lines.append("## ۴) متن جایگزین تصاویر (alt)")
    lines.append("")
    if payload.image_alts:
        lines.append("| تصویر | alt قبلی | alt پیشنهادی |")
        lines.append("| --- | --- | --- |")
        for item in payload.image_alts:
            name = item.image_url.rsplit("/", 1)[-1] or item.image_url
            lines.append(f"| {_md_cell(name)} | {_md_cell(item.current_alt or '—')} | {_md_cell(item.suggested_alt)} |")
    else:
        lines.append("- تصویری برای صفحه یافت نشد؛ پیشنهاد alt ثبت نشد.")
    lines.append("")

    lines.append("## ۵) لینک‌های داخلی پیشنهادی")
    lines.append("")
    if payload.internal_links:
        lines.append("| انکرتکست | آدرس مقصد | محل پیشنهادی | دلیل |")
        lines.append("| --- | --- | --- | --- |")
        for link in payload.internal_links:
            lines.append(
                f"| {_md_cell(link.anchor_text)} | {_md_cell(link.target_url)} | {_md_cell(link.placement or '—')} | {_md_cell(link.rationale or '—')} |"
            )
    else:
        lines.append("- لینک داخلی پیشنهاد نشد.")
    lines.append("")

    lines.append("## ۶) خلاصهٔ ممیزی منتقد")
    lines.append("")
    if audit is not None:
        if audit.rubric_scores:
            lines.append("| معیار | وزن | نمره | توضیح |")
            lines.append("| --- | --- | --- | --- |")
            for item in audit.rubric_scores:
                lines.append(
                    f"| {_md_cell(item.criterion)} | {_fa(item.weight)} | {_fa(item.score)} | {_md_cell(item.comment)} |"
                )
            lines.append("")
        if audit.rule_check is not None:
            lines.append(
                f"- **بررسی خودکار:** {'عبور' if audit.rule_check.passed else 'شکست'} | تراکم: {_fa(audit.rule_check.keyword_density_percent)}٪ | "
                f"کلمات: {_fa(audit.rule_check.body_word_count)} | متا: {_fa(audit.rule_check.meta_title_length)}/{_fa(audit.rule_check.meta_description_length)}"
            )
        if audit.strengths:
            lines.append("- **نقاط قوت:** " + "؛ ".join(audit.strengths))
        if audit.critique_notes:
            lines.append("- **نکات منتقد:**")
            for note in audit.critique_notes:
                lines.append(f"  - {note}")
    else:
        lines.append("- گزارش ممیزی موجود نیست.")
    lines.append("")

    lines.append("## ۷) درخواست‌های CMS (برنامه‌ریزی‌شده)")
    lines.append("")
    if planned:
        for request in planned:
            lines.append(f"- `{request.method} {request.url}` — {request.description}")
    elif settings.cms_backend == "none":
        lines.append("- بک‌اند CMS غیرفعال است (`CMS_BACKEND=none`)؛ درخواستی برنامه‌ریزی نشد.")
    else:
        lines.append("- درخواستی برنامه‌ریزی نشد (اتصال CMS یا شناسهٔ صفحه در دسترس نبود).")
    lines.append("")

    notes = list(state.get("tech_seo_notes") or [])
    warnings = list(state.get("warnings") or [])
    lines.append("## ۸) نکات فنی و هشدارها")
    lines.append("")
    if notes:
        lines.append("**نکات فنی ایجنت SEO فنی:**")
        for note in notes:
            lines.append(f"- {note}")
    if warnings:
        lines.append("")
        lines.append("**هشدارهای اجرا:**")
        for warning in warnings:
            lines.append(f"- {warning}")
    if not notes and not warnings:
        lines.append("- موردی ثبت نشد.")
    lines.append("")
    return "\n".join(lines)


def run_deployer(state: GraphState, settings: Settings) -> dict[str, Any]:
    """LangGraph node: persist backup/diff and deploy (or dry-run) the CMS update."""
    audit = state.get("audit_report")
    page = state.get("page_data")
    draft = state.get("draft_content")
    target_url = state["target_url"]
    keyword = state["keyword"]

    if audit is None or not audit.passed or audit.score < settings.pass_score or draft is None:
        message = "استقرار متوقف شد: گزارش ممیزی قبول نشده یا امتیاز کمتر از آستانهٔ قبولی است."
        log_error(message)
        blocked = DeploymentReport(
            status="blocked",
            cms_backend=settings.cms_backend,
            target_url=target_url,
            dry_run=settings.dry_run,
            deployed_at=_now_iso(),
        )
        return {"final_status": "blocked", "deployment_report": blocked, "errors": [message]}

    log_agent(
        "deployer",
        f"شروع مرحلهٔ استقرار | امتیاز ممیزی: {audit.score}/100 | حالت: {'DRY_RUN' if settings.dry_run else 'LIVE'}",
    )

    payload = build_payload(state, settings)
    schema_json = state.get("schema_json") or {}

    out_dir = _unique_output_dir(settings, keyword, target_url)
    backup_path = out_dir / "backup_before.json"
    draft_path = out_dir / "draft_content.json"
    schema_path = out_dir / "schema.jsonld"
    content_path = out_dir / "content.html"
    payload_path = out_dir / "seo_update_payload.json"
    diff_path = out_dir / "diff_report.md"
    report_path = out_dir / "deployment_report.json"

    backup_path.write_text(json.dumps(_build_backup(state), ensure_ascii=False, indent=2), encoding="utf-8")
    draft_path.write_text(json.dumps(draft.model_dump(), ensure_ascii=False, indent=2), encoding="utf-8")
    schema_path.write_text(serialize_json_ld(schema_json), encoding="utf-8")
    content_path.write_text(payload.content_html, encoding="utf-8")
    payload_path.write_text(json.dumps(payload.model_dump(), ensure_ascii=False, indent=2), encoding="utf-8")
    log_agent("deployer", f"پشتیبان نسخهٔ قبلی و پیش‌نویس در {out_dir} ذخیره شد.")

    connector: Optional[BaseCMSConnector] = None
    warnings: list[str] = []
    errors: list[str] = []
    planned: list[PlannedRequest] = []

    # Remember engineered titles for the marketplace feeds / future runs.
    strategy = state.get("keyword_strategy")
    if strategy is not None:
        try:
            remember_title_strategy(settings, target_url, strategy, marketplace_title=payload.marketplace_title)
        except Exception as exc:
            warnings.append(f"ذخیرهٔ حافظهٔ عنوان‌ها ناموفق بود: {exc}")

    try:
        connector = get_connector(settings)
    except Exception as exc:
        warnings.append(f"ساخت اتصال CMS ناموفق بود: {exc}")
        log_warning(str(exc))

    if connector is not None:
        try:
            planned = connector.plan_update(page, payload)  # type: ignore[arg-type]
        except Exception as exc:
            warnings.append(f"برنامه‌ریزی درخواست‌های CMS ناموفق بود: {exc}")
            log_warning(str(exc))

    report = DeploymentReport(
        status="skipped",
        cms_backend=connector.backend_name if connector else "none",
        target_url=target_url,
        dry_run=settings.dry_run,
        backup_path=str(backup_path),
        diff_report_path=str(diff_path),
        payload_path=str(payload_path),
        output_dir=str(out_dir),
        planned_requests=planned,
        deployed_at=_now_iso(),
    )
    final_status = "skipped"

    if settings.dry_run:
        report.status = "dry_run"
        final_status = "dry_run"
        log_agent("deployer", "حالت DRY_RUN فعال است؛ هیچ درخواست نوشتنی به CMS ارسال نمی‌شود.")
        for request in planned:
            log_agent("deployer", f"درخواست برنامه‌ریزی‌شده: {request.method} {request.url} — {request.description}")
        if connector is None:
            log_agent("deployer", "بک‌اند CMS غیرفعال است؛ فقط گزارش محلی ساخته شد.")
        log_agent("deployer", f"گزارش تفاوت‌ها: {diff_path}")
    elif connector is None:
        message = "CMS_BACKEND=none است؛ ارسال واقعی انجام نشد و فقط گزارش محلی ذخیره شد."
        warnings.append(message)
        log_warning(message)
    else:
        try:
            summary = connector.update_page(page, payload)  # type: ignore[arg-type]
            report.status = "deployed"
            report.response_summary = summary
            final_status = "deployed"
            log_agent(
                "deployer",
                "به‌روزرسانی با موفقیت در CMS ثبت شد: "
                + json.dumps(summary, ensure_ascii=False, default=str)[:400],
            )
        except Exception as exc:
            report.status = "failed"
            report.errors = [str(exc)]
            errors.append(str(exc))
            final_status = "failed"
            log_error(f"ارسال به CMS ناموفق بود: {exc}")

    if connector is not None:
        connector.close()

    # --- Register/update the deployed page in data/site_index.json ---
    if final_status in ("deployed", "dry_run"):
        try:
            from agents.internal_linker import register_page_in_index

            if page.page_type == "product":
                entity_type = "product"
            elif page.page_type == "category":
                entity_type = "category"
            elif page.cms_entity == "post":
                entity_type = "post"
            else:
                entity_type = "page"
            index_path = register_page_in_index(
                settings,
                url=page.url,
                title=draft.h1 or page.name or "",
                keyword=keyword,
                entity_type=entity_type,
            )
            if index_path:
                log_agent("deployer", f"صفحه در ایندکس سایت ثبت/به‌روزرسانی شد: {index_path}")
        except Exception as exc:
            warnings.append(f"ثبت صفحه در ایندکس سایت ناموفق بود (استقرار ادامه یافت): {exc}")
            log_warning(f"ثبت صفحه در ایندکس سایت ناموفق بود: {exc}")

    # --- Marketplace feeds (Torob / Emalls) after a successful deploy/dry-run ---
    if (
        final_status in ("dry_run", "deployed")
        and settings.cms_backend == "woocommerce"
        and report.cms_backend == "woocommerce"
    ):
        try:
            feed_result = refresh_marketplace_feeds(settings)
            if feed_result.ok:
                log_agent(
                    "marketplace",
                    f"فیدهای ترب/ایمالز با عنوان بهینهٔ جدید به‌روز شدند ({feed_result.product_count} محصول).",
                )
            elif feed_result.warnings:
                warnings.append(feed_result.warnings[0])
        except Exception as exc:
            warnings.append(f"به‌روزرسانی فید بازارگاه‌ها ناموفق بود (استقرار ادامه یافت): {exc}")
            log_warning(f"به‌روزرسانی فید بازارگاه‌ها ناموفق بود: {exc}")

    # --- Social / Virgool / Pinterest syndication pack -------------------------
    # Generated automatically for deployed (or dry-run previewed) blog posts and
    # category pages. Failure here must never fail or roll back the deployment.
    syndication_pack = None
    if final_status in ("dry_run", "deployed") and is_syndication_eligible(page):
        mode = "published" if final_status == "deployed" else "dry_run_preview"
        try:
            log_agent("offpage", "تولید خودکار بستهٔ سندیکیشن (ویرگول + پینترست) برای صفحهٔ منتشرشده...")
            syndication_pack = generate_syndication_pack(state, settings, mode=mode)
            _, pack_md = save_syndication_pack(syndication_pack, out_dir)
            report.syndication_pack_path = str(pack_md)
            log_agent(
                "offpage",
                f"بستهٔ سندیکیشن آماده شد: {pack_md.name} | پست ویرگول: {len(syndication_pack.virgool.body_markdown.split())} کلمه | "
                f"پین‌ها: {len(syndication_pack.pinterest_pins)} | وضعیت: {mode}",
            )
        except Exception as exc:
            warnings.append(f"تولید بستهٔ سندیکیشن ناموفق بود (استقرار ادامه یافت): {exc}")
            log_warning(f"تولید بستهٔ سندیکیشن ناموفق بود: {exc}")
            syndication_pack = None

    diff_path.write_text(
        _build_diff_report(state=state, payload=payload, settings=settings, planned=planned, dry_run=settings.dry_run),
        encoding="utf-8",
    )
    report_path.write_text(json.dumps(report.model_dump(), ensure_ascii=False, indent=2), encoding="utf-8")
    log_agent(
        "deployer",
        f"خروجی‌های استقرار آماده است: پشتیبان={backup_path.name} | تفاوت‌ها={diff_path.name} | "
        f"JSON-LD={schema_path.name} | HTML={content_path.name} | گزارش={report_path.name}",
    )
    result: dict[str, Any] = {
        "deployment_report": report,
        "final_status": final_status,
        "warnings": warnings,
        "errors": errors,
    }
    if syndication_pack is not None:
        result["syndication_pack"] = syndication_pack
    return result
