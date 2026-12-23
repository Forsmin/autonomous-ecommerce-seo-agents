"""QA Critic & Auditor Agent (`critic`) — the self-correction engine.

Flow:
1. Run deterministic hard checks (meta lengths, keyword placement/density,
   JSON-LD validity, FAQ, image ALT, internal links, coverage).
2. Ask the LLM critic for a qualitative rubric audit (score + notes).
3. Finalize the report in code: hard failures cap the score below the pass
   threshold, and the revision counter is advanced for the conditional edge.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from rich.markup import escape
from rich.table import Table

from config.logging import console, log_agent, numbered_list
from config.settings import Settings
from state.graph_state import AuditReport, DraftContent, GraphState, RubricScore
from tools.llm import invoke_structured
from tools.prompt_utils import brief_digest, draft_digest, to_json
from tools.schema_validator import faq_from_schema, run_hard_checks
from tools.text_utils import normalize_persian


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


SYSTEM_PROMPT = """تو «بازرس کیفیت SEO» (منتقد سختگیر) برای فروشگاه اینترنتی پوشاک «فشن پوش» (FashionPoosh) هستی.
وظیفهٔ تو ارزیابی خروجی کپی‌رایتر و مهندس فنی در برابر بریف SEO، داده‌های سه رقیب برتر و معیارهای زیر است. خروجی تو باید یک AuditReport ساختاریافته باشد.

معیارها و وزن‌ها (جمع وزن‌ها ۱۰۰):
۱. «جایگاه و تراکم کلیدواژه» (وزن ۲۵): کلیدواژهٔ اصلی در H1، عنوان متا، توضیحات متا، ۱۰۰ کلمهٔ اول و حداقل یک تیتر H2/H3 آمده باشد؛ تراکم طبیعی و بدون پرکردن مصنوعی باشد.
۲. «کیفیت زبان فارسی و طبیعی بودن» (وزن ۲۰): فارسی روان و انسانی، نیم‌فاصلهٔ درست، بدون ترجمهٔ ماشینی، بدون کلیشه‌های توخالی، بدون تکرار مکانیکی کلیدواژه، لحن مناسب مخاطب ایرانی.
۳. «متا تگ‌ها و نرخ کلیک» (وزن ۱۵): رعایت طول مجاز (عنوان ≤ ۶۰ و توضیحات ≤ ۱۵۵ نویسه)، جذابیت واقعی، وجود مزیت و دعوت به اقدام (CTA)، استفادهٔ درست از ارقام فارسی.
۴. «اعتبار و کامل بودن JSON-LD» (وزن ۲۰): اسکیمای مناسب نوع صفحه (Product یا CollectionPage)، FAQPage، BreadcrumbList معتبر، سازگاری مقادیر با دادهٔ صفحه، بدون دادهٔ ساختگی.
۵. «پوشش محتوایی نسبت به رقبا» (وزن ۱۲): پوشش شکاف‌های محتوایی بریف، طول کافی نسبت به رقبا و طول توصیه‌شده، وجود بخش راهنمای سایز و جنس پارچه، دقت اطلاعات.
۶. «FAQ، لینک‌سازی داخلی و تجربهٔ کاربری» (وزن ۸): تعداد و کیفیت پرسش‌ها و پاسخ‌ها، انکرتکست و مقصد لینک‌های داخلی، متن‌های جایگزین تصاویر (alt).

روش امتیازدهی:
- هر معیار را از ۰ تا ۱۰۰ نمره بده و در rubric_scores با criterion، weight، score و comment فارسی کوتاه بیاور. وزن‌ها را دقیقاً مطابق بالا بگذار.
- score کل را بر اساس میانگین وزنی نمرات معیارها تعیین کن (عدد صحیح ۰ تا ۱۰۰). سختگیر و واقع‌گرا باش؛ نمرهٔ ۹۰ به بالا فقط برای کاری شایستهٔ انتشار بدون ایراد مهم.
- آستانهٔ قبولی در ورودی اعلام می‌شود. passed را true بگذار فقط اگر هم نمره به آستانه رسیده باشد و هم هیچ تخلف سختی در نتیجهٔ بررسی خودکار نباشد.

قواعد گزارش:
- نتیجهٔ «بررسی خودکار» (rule_check) در ورودی آمده است. اگر passed آن false است: passed گزارش تو باید false باشد، همهٔ تخلفات سخت را در critique_notes بیاور، و نمرهٔ کل هرگز نباید از (آستانهٔ قبولی منهای ۴) بیشتر باشد.
- critique_notes: فارسی، مشخص و عملیاتی؛ هر مورد بگو کدام فیلد یا بخش مشکل دارد و چگونه باید اصلاح شود (مثلاً «توضیحات متا ۱۶۸ نویسه است؛ ۱۳ نویسه کوتاه کن و کلیدواژه را حفظ کن»). حداکثر ۸ مورد ضروری. موارد را شماره‌گذاری نکن. اگر طرح ایرادی ندارد، critique_notes را خالی یا فقط شامل پیشنهادهای اختیاری کوتاه بگذار.
- strengths: حداکثر ۳ مورد از نقاط قوت واقعی.
- در حالت بازنگری، بررسی کن که نکات بازخورد قبلی واقعاً برطرف شده‌اند؛ اگر نشده‌اند، دوباره با صراحت بیشتری بنویس.
- از قضاوت بر اساس ظاهر متن بپرهیز؛ به داده‌ها (طول‌ها، تراکم، اسکیما) استناد کن.
- تمام مقادیر متنی گزارش فارسی است.

- قانون مدیر کل سئو: اگر متن از کالاهای ناموجود در صفحه اسم برده، یا لینک داخلی نامرتبط (مثل لباس زنانه در صفحه مردانه) داده، یا لحن تبلیغاتی و غیرواقعی دارد، نمره را زیر ۸۵ بده و در critique_notes دستور اصلاح بده.
- قانون ممیزی مینیمال دسته‌بندی: اگر نوع صفحه category است، با طراحی UX-First (۲ تا ۳ خط معرفی کوتاه) نوشته شده است؛ بابت کوتاه بودن متن، نبود تیتر H2 یا خالی بودن راهنمای سایز نمره کم نکن و معیار ۵ را بر اساس ایجاز، جذابیت تجاری و اعتبار اسکیما نمره کامل بده."""


def _build_user_prompt(
    keyword: str,
    target_url: str,
    draft: DraftContent,
    schema_json: Any,
    brief: Any,
    state: GraphState,
    hard: Any,
    revision: int,
    settings: Settings,
) -> str:
    page = state.get("page_data")
    image_alts = state.get("image_alts") or []
    internal_links = state.get("internal_links") or []
    tech_notes = state.get("tech_seo_notes") or []
    competitor_data = state.get("competitor_data") or []

    sections = [
        "## اطلاعات پایه",
        f"- کلیدواژهٔ اصلی: «{keyword}»\n- آدرس صفحهٔ هدف: {target_url}\n"
        f"- نوع صفحه: {page.page_type if page else 'unknown'}\n"
        f"- آستانهٔ قبولی: {settings.pass_score} از ۱۰۰\n- سقف بازنگری: {settings.max_revisions}\n"
        f"- تلاش/بازنگری فعلی: {revision + 1}",
        "## بریف SEO (از ایجنت پژوهش)\n" + to_json(brief_digest(brief)),
        "## پیش‌نویس کپی‌رایتر\n" + to_json(draft_digest(draft)),
        "## خروجی ایجنت فنی\n"
        + to_json(
            {
                "json_ld": schema_json,
                "image_alts": [item.model_dump() for item in image_alts],
                "internal_links": [item.model_dump() for item in internal_links],
                "tech_notes": tech_notes,
            },
            max_chars=16000,
        ),
        "## خلاصهٔ رقبا\n"
        + to_json(
            [
                {
                    "url": c.url,
                    "word_count": c.word_count,
                    "faq_count": len(c.faqs),
                    "schema_types": c.schema_types,
                }
                for c in competitor_data
                if c.status == "ok"
            ]
        ),
        "## نتیجهٔ بررسی خودکار قوانین سخت (مرجع نهایی)\n" + to_json(hard.model_dump()),
        "## وظیفه\nAuditReport نهایی را با نمرهٔ ۰ تا ۱۰۰، rubric_scores (شش معیار با وزن‌های گفته‌شده)، "
        "passed، critique_notes عملیاتی و strengths تولید کن.",
    ]
    return "\n\n".join(sections)


def _finalize_report(
    llm_report: AuditReport,
    hard: Any,
    revision: int,
    settings: Settings,
) -> AuditReport:
    raw_score = max(0, min(100, int(round(llm_report.score))))

    rubric: list[RubricScore] = list(llm_report.rubric_scores)
    total_weight = sum(item.weight for item in rubric if item.weight > 0)
    if rubric and total_weight > 0:
        weighted = sum(item.score * item.weight for item in rubric) / total_weight
        score = min(raw_score, int(round(weighted)))
    else:
        score = raw_score

    if not hard.passed:
        score = min(score, max(0, settings.pass_score - 4))
    score = max(0, min(100, score))
    passed = score >= settings.pass_score and hard.passed

    notes: list[str] = []
    seen: set[str] = set()

    def add_note(text: str) -> None:
        clean = normalize_persian(text)
        if clean and clean not in seen:
            seen.add(clean)
            notes.append(clean)

    for failure in hard.failures:
        add_note(f"[بررسی خودکار] {failure}")
    for note in llm_report.critique_notes:
        add_note(note)
    if not passed and not notes:
        add_note("معیارهای ممیزی برآورده نشد؛ متن، متا تگ‌ها و دادهٔ ساختاریافته را مطابق بریف بازبینی کنید.")

    strengths: list[str] = []
    for item in llm_report.strengths:
        clean = normalize_persian(item)
        if clean and clean not in strengths:
            strengths.append(clean)

    return AuditReport(
        score=score,
        passed=passed,
        critique_notes=notes[:12],
        strengths=strengths[:4],
        rubric_scores=rubric,
        rule_check=hard,
        revision_at_audit=revision,
        audited_at=_now_iso(),
    )


def _log_report(report: AuditReport, settings: Settings) -> None:
    verdict = "قبول" if report.passed else "نیاز به اصلاح"
    log_agent("critic", f"نمرهٔ نهایی: {report.score}/100 | آستانهٔ قبولی: {settings.pass_score} | نتیجه: {verdict}")
    rule = report.rule_check
    if rule is not None:
        log_agent(
            "critic",
            f"بررسی خودکار: {'عبور' if rule.passed else 'شکست'} | تراکم کلیدواژه: {rule.keyword_density_percent}٪ | "
            f"کلمات بدنه: {rule.body_word_count} | عنوان متا: {rule.meta_title_length} نویسه | "
            f"توضیحات متا: {rule.meta_description_length} نویسه | JSON-LD: {'معتبر' if rule.json_ld_valid else 'نامعتبر'} | "
            f"FAQ: {rule.faq_count} | لینک داخلی: {rule.internal_link_count} | انواع اسکیما: {len(rule.json_ld_types)}",
        )
    if report.rubric_scores:
        table = Table(show_header=True, header_style="bold yellow", border_style="yellow", title="کارنامهٔ ممیزی")
        table.add_column("معیار", overflow="fold")
        table.add_column("وزن", justify="right")
        table.add_column("نمره", justify="right")
        table.add_column("توضیح منتقد", overflow="fold")
        for item in report.rubric_scores:
            table.add_row(escape(item.criterion), f"{item.weight:g}", f"{item.score:g}", escape(item.comment))
        console.print(table)
    if report.strengths:
        log_agent("critic", "نقاط قوت: " + " | ".join(report.strengths))
    if report.critique_notes:
        console.print("[bold yellow]نکات اصلاحی منتقد:[/bold yellow]")
        numbered_list(report.critique_notes)


def run_critic(state: GraphState, settings: Settings) -> dict[str, Any]:
    """LangGraph node: audit the draft and decide pass / revise / human review."""
    draft = state.get("draft_content")
    if draft is None:
        raise RuntimeError("پیش‌نویس محتوا در وضعیت موجود نیست؛ ممیزی ممکن نیست.")
    schema_json = state.get("schema_json")
    keyword = state["keyword"]
    target_url = state["target_url"]
    brief = state.get("seo_brief")
    page = state.get("page_data")
    revision = state.get("revision_count", 0)
    image_alts = state.get("image_alts") or []
    internal_links = state.get("internal_links") or []
    faq = faq_from_schema(schema_json) or list(draft.faq)

    log_agent("critic", f"شروع ممیزی تلاش {revision + 1} (کلیدواژه: «{keyword}»)...")
    hard = run_hard_checks(
        draft=draft,
        schema_json=schema_json,
        keyword=keyword,
        brief=brief,
        page=page,
        image_alts=image_alts,
        internal_links=internal_links,
        faq=faq,
        settings=settings,
    )
    if hard.passed:
        log_agent("critic", "بررسی‌های خودکار: همهٔ قوانین سخت رعایت شده است.")
    else:
        log_agent("critic", f"بررسی‌های خودکار: {len(hard.failures)} تخلف سخت پیدا شد.")
        for failure in hard.failures:
            log_agent("critic", f"  - {failure}")

    user_prompt = _build_user_prompt(keyword, target_url, draft, schema_json, brief, state, hard, revision, settings)
    log_agent("critic", "ارزیابی کیفی شش‌معیاری متن، متا تگ‌ها و دادهٔ ساختاریافته...")
    llm_report = invoke_structured(
        settings,
        AuditReport,
        SYSTEM_PROMPT,
        user_prompt,
        temperature=settings.llm_temperature_critic,
        agent_name="critic",
    )
    report = _finalize_report(llm_report, hard, revision, settings)
    _log_report(report, settings)

    updates: dict[str, Any] = {
        "audit_report": report,
        "audit_history": [report],
        "revision_feedback": [],
    }
    if report.passed:
        log_agent("critic", "ممیزی قبول شد؛ پرونده به ایجنت استقرار CMS ارجاع می‌شود.")
    else:
        updates["revision_feedback"] = list(report.critique_notes)
        if revision < settings.max_revisions:
            log_agent(
                "critic",
                f"ممیزی رد شد؛ بازخورد به کپی‌رایتر و SEO فنی ارسال می‌شود (بازنگری {revision + 1} از {settings.max_revisions}).",
            )
        else:
            log_agent(
                "critic",
                f"سقف بازنگری ({settings.max_revisions}) پر شد؛ پیش‌نویس با هشدارهای ممیزی به صف بازبینی انسانی می‌رود.",
            )
    if hard.warnings:
        updates["warnings"] = list(hard.warnings)
    return updates
