"""Research & Strategy Agent (`researcher`).

Reads the target page (CMS API or scrape fallback), collects the top SERP
competitors, and produces a structured Persian `SEOBrief`.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

from config.logging import log_agent, log_warning
from config.settings import Settings
from state.graph_state import CompetitorPage, GraphState, PageContext, SEOBrief
from tools.cms_connector import get_connector
from tools.llm import invoke_structured
from tools.prompt_utils import competitor_digest, page_digest, to_json
from tools.serp_scraper import (
    SearchConfigError,
    build_page_context_from_html,
    collect_competitors,
    fetch_html,
)
from tools.text_utils import safe_slug, truncate_at_word, unique_preserve_order


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


SYSTEM_PROMPT = """تو «ایجنت پژوهش و استراتژی SEO» برای فروشگاه اینترنتی پوشاک «فشن پوش» (FashionPoosh) هستی.
وظیفهٔ تو تدوین یک «بریف محتوای SEO» دقیق و فارسی برای صفحهٔ هدف است؛ بر اساس داده‌های سه رقیب برتر گوگل و اطلاعات فعلی صفحه.

ورودی‌های تو:
- کلیدواژهٔ اصلی (زبان فارسی)
- آدرس صفحهٔ هدف و نوع آن (محصول، دسته‌بندی، برگه)
- اطلاعات فعلی صفحه: نام، توضیحات، قیمت، ویژگی‌ها (سایز، جنس، رنگ)، تصاویر، متای فعلی
- داده‌های ساختاریافتهٔ رقبا: عنوان، H1 تا H3، تعداد کلمات، کلیدواژه‌های LSI، پرسش‌های متداول، انواع اسکیما، تعداد لینک داخلی، تعداد تصاویر بدون alt

اصول تحلیل (حتماً رعایت کن):
۱. نیت جست‌وجو را از ترکیب عنوان‌ها، نوع صفحه و اسکیمای رقبا تشخیص بده (commercial، transactional، informational، mixed و ...) و توضیح فارسی آن را در search_intent_fa بنویس.
۲. «شکاف‌های محتوایی» را پیدا کن: موضوع‌هایی که رقبا پوشش داده‌اند و صفحهٔ ما ندارد؛ موضوع‌هایی که هیچ رقیبی به آن‌ها نپرداخته و فرصت تمایز است؛ و ضعف‌های فنی رقبا (مثلاً تصاویر بدون alt یا نبود FAQ). برای هر شکاف، موضوع، دلیل اهمیت، راهکار مشخص و اولویت (high/medium/low) بنویس. دست‌کم ۳ شکاف بیاور.
۳. کلیدواژهٔ اصلی را عیناً حفظ کن. مترادف‌ها و عبارت‌های طبیعی فارسی را در secondary_keywords بگذار. از پیشنهاد تکرار مصنوعی یا فهرست‌کردن کلیدواژه‌ها پرهیز کن.
۴. عنوان متای پیشنهادی حداکثر ۶۰ نویسه (با احتساب فاصله) و توضیحات متای پیشنهادی حداکثر ۱۵۵ نویسه باشد. کلیدواژهٔ اصلی باید در هر دو بیاید. عدد و ارقام را فارسی بنویس.
۵. H1 پیشنهادی یکتا، طبیعی و شامل کلیدواژهٔ اصلی باشد.
۶. ساختار محتوا (outline) را با ۴ تا ۷ تیتر H2 (و در صورت نیاز H3 زیرمجموعه) طرح‌ریزی کن؛ شامل بخش‌های: معرفی و ارزش خرید، جزئیات و ویژگی‌های محصول/دسته، راهنمای سایز و جنس پارچه، نکات نگهداری یا ست‌وکاری، و بخش پرسش‌های متداول. برای هر بخش، نکات کلیدی (talking_points) و تعداد کلمات هدف بده.
۷. ۴ تا ۶ پرسش متداول واقعی از دل داده‌های رقبا و نیت خریدار ایرانی پیشنهاد بده (مثل سایزبندی، جنس پارچه، ارسال، نحوهٔ شست‌وشو، تفاوت مدل‌ها). پرسش‌ها را به شکل طبیعی و کامل بنویس.
۸. تعداد کلمات توصیه‌شده را بر اساس میانه و بیشترین طول رقبای موفق و نوع صفحه تعیین کن (دسته‌بندی معمولاً ۶۰۰ تا ۱۲۰۰ کلمه، محصول ۳۵۰ تا ۷۰۰ کلمه). عدد را در recommended_word_count بگذار.
۹. لحن و راهنمای سبک (tone_guidelines) را برای کپی‌رایتر بنویس: فارسی روان و طبیعی مخاطب ایرانی، صمیمی و حرفه‌ای، بدون ترجمهٔ ماشینی، بدون کلیشه‌های تبلیغاتی توخالی.
۱۰. مخاطب هدف (target_audience)، زاویهٔ محتوایی متمایز (content_angle)، متن دعوت به اقدام (cta) و ایده‌های لینک داخلی (internal_link_ideas) را نیز مشخص کن.
۱۱. از داده‌های صفحه استفادهٔ صادقانه کن؛ چیزی دربارهٔ جنس پارچه، قیمت یا ویژگی‌ها از خودت نساز. اگر اطلاعاتی در صفحه نیست، آن را به‌عنوان موضوعی برای تکمیل در بخش شکاف‌ها یا نکات لحن بیاور.
۱۲. تمام مقادیر متنی خروجی فارسی است. نام فیلدها مطابق اسکیمای SEOBrief است.
"""


def _load_page_data(target_url: str, keyword: str, settings: Settings, warnings: list[str]) -> PageContext:
    """Get target page data from the CMS; fall back to scraping; then minimal."""
    connector = None
    try:
        connector = get_connector(settings)
    except Exception as exc:
        warnings.append(f"اتصال CMS ناموفق بود؛ اطلاعات صفحه از اسکرپ خوانده می‌شود: {exc}")
        log_warning(str(exc))
    if connector is not None:
        try:
            page = connector.fetch_page(target_url)
            log_agent("researcher", f"اطلاعات صفحه از CMS ({connector.backend_name}) خوانده شد: «{page.name or target_url}».")
            return page
        except Exception as exc:
            warnings.append(f"دریافت اطلاعات صفحه از CMS ناموفق بود؛ اسکرپ آدرس هدف جایگزین شد: {exc}")
            log_warning(f"CMS پاسخ نداد؛ اسکرپ آدرس هدف جایگزین شد. ({exc})")
        finally:
            connector.close()

    try:
        log_agent("researcher", f"دریافت HTML صفحهٔ هدف: {target_url}")
        html = fetch_html(target_url, settings)
        page = build_page_context_from_html(html, target_url, settings)
        page.name = page.name or keyword
        log_agent("researcher", f"صفحهٔ هدف اسکرپ شد (نوع تشخیص‌داده‌شده: {page.page_type}، {len(page.images)} تصویر).")
        return page
    except Exception as exc:
        warnings.append(f"اسکرپ صفحهٔ هدف ناموفق بود؛ بریف فقط با آدرس و کلیدواژه ساخته می‌شود: {exc}")
        log_warning(f"اسکرپ صفحهٔ هدف ناموفق بود. ({exc})")

    path = urlparse(target_url).path.lower()
    if "/product/" in path:
        page_type = "product"
    elif "category" in path or "دسته" in path:
        page_type = "category"
    else:
        page_type = "unknown"
    return PageContext(
        url=target_url,
        page_type=page_type,  # type: ignore[arg-type]
        name=keyword,
        slug=safe_slug(target_url) or None,
        currency=settings.store_currency,
        source="minimal",
    )


def _finalize_brief(
    brief: SEOBrief,
    keyword: str,
    settings: Settings,
    strategy: Any = None,
    trend: Any = None,
) -> SEOBrief:
    """Deterministically enforce some brief invariants after the LLM call."""
    meta_title = brief.recommended_meta_title.strip()
    if strategy is not None and (strategy.meta_title or "").strip():
        meta_title = strategy.meta_title.strip()
    if not meta_title:
        meta_title = f"خرید {keyword} | {settings.site_name}"
    meta_description = brief.recommended_meta_description.strip()
    if not meta_description:
        meta_description = (
            f"{keyword} را با کیفیت مناسب و قیمت رقابتی از {settings.site_name} بخرید. "
            "راهنمای سایز، جنس پارچه و ارسال سریع."
        )

    secondary_extra: list[str] = []
    lsi_extra: list[str] = []
    if strategy is not None:
        secondary_extra.extend(strategy.secondary_keywords)
        lsi_extra.extend(strategy.lsi_keywords)
    if trend is not None:
        lsi_extra.extend(list(getattr(trend, "trend_terms", []) or [])[:8])
        secondary_extra.extend(list(getattr(trend, "gsc_rising_queries", []) or [])[:5])

    recommended_h1 = brief.recommended_h1.strip()
    if strategy is not None and (strategy.optimized_h1 or "").strip():
        recommended_h1 = strategy.optimized_h1.strip()

    updates: dict[str, Any] = {
        "keyword": keyword,
        "generated_at": _now_iso(),
        "recommended_meta_title": truncate_at_word(meta_title, settings.meta_title_max_chars),
        "recommended_meta_description": truncate_at_word(meta_description, settings.meta_description_max_chars),
        "recommended_h1": recommended_h1 or keyword,
        "recommended_word_count": max(300, min(3000, int(brief.recommended_word_count))),
        "faq_questions": unique_preserve_order([q for q in brief.faq_questions if q.strip()])[:8],
        "secondary_keywords": unique_preserve_order(list(brief.secondary_keywords) + secondary_extra)[:15],
        "lsi_keywords": unique_preserve_order(list(brief.lsi_keywords) + lsi_extra)[:20],
    }
    return brief.model_copy(update=updates)


def _build_user_prompt(
    keyword: str,
    target_url: str,
    page: PageContext,
    competitors: list[CompetitorPage],
    settings: Settings,
    strategy: Any = None,
    trend: Any = None,
) -> str:
    ok_competitors = [c for c in competitors if c.status == "ok"]
    failed_competitors = [c for c in competitors if c.status != "ok"]
    sections = [
        "## ورودی پژوهش",
        f"- کلیدواژهٔ اصلی: «{keyword}»\n- آدرس صفحهٔ هدف: {target_url}\n- برند: {settings.site_name} ({settings.site_brand_en})",
        "## اطلاعات فعلی صفحهٔ هدف\n" + to_json(page_digest(page)),
        f"## داده‌های رقبا ({len(ok_competitors)} صفحهٔ موفق از {len(competitors)} نتیجه)\n"
        + (to_json(competitor_digest(ok_competitors), max_chars=14000) if ok_competitors else "داده‌ای از رقبا در دسترس نیست."),
    ]
    if failed_competitors:
        sections.append(
            "## رقبای دریافت‌نشده\n"
            + "\n".join(f"- {c.url} ({c.error or c.status})" for c in failed_competitors)
        )
    if strategy is not None:
        sections.append(
            "## کلیدواژه‌ها و عنوان‌های تعیین‌شده توسط استراتژیست خودکار\n"
            + to_json(
                {
                    "primary_keyword": strategy.primary_keyword,
                    "secondary_keywords": strategy.secondary_keywords,
                    "lsi_keywords": strategy.lsi_keywords[:10],
                    "optimized_h1": strategy.optimized_h1,
                    "meta_title": strategy.meta_title,
                    "search_intent_fa": strategy.search_intent_fa,
                }
            )
            + "\nاین کلیدواژه‌ها را محور بریف قرار بده و در صورت نیاز شکاف‌های محتوایی را دقیق‌تر کن."
        )
    if trend is not None:
        sections.append(
            "## روند فصلی و سیگنال‌های GSC\n"
            + to_json(
                {
                    "فصل": getattr(trend, "season_label", ""),
                    "واژه‌های ترند و فصلی": list(getattr(trend, "trend_terms", []) or [])[:10],
                    "جست‌وجوهای صعودی GSC": list(getattr(trend, "gsc_rising_queries", []) or [])[:8],
                    "نیاز به بازآفرینی محتوا": getattr(trend, "content_refresh_recommended", False),
                    "دلیل": getattr(trend, "refresh_reason", ""),
                }
            )
            + "\nدر تولید بریف، زاویهٔ فصلی/ترند و پرس‌وجوهای صعودی را در نظر بگیر."
        )
    sections.append(
        "## وظیفه\nبر اساس ورودی‌های بالا، یک SEOBrief کامل و فارسی تولید کن. "
        "به طول عنوان متا و توضیحات متا دقت کن و شکاف‌های محتوایی را دقیق و قابل اجرا بنویس."
    )
    return "\n\n".join(sections)


def run_researcher(state: GraphState, settings: Settings) -> dict[str, Any]:
    """LangGraph node: research competitors and build the SEO brief."""
    keyword = (state.get("keyword") or "").strip()
    target_url = state["target_url"]
    strategy = state.get("keyword_strategy")
    trend = state.get("trend_report")
    warnings: list[str] = []

    page = state.get("page_data")
    if page is None:
        page = _load_page_data(target_url, keyword, settings, warnings)
    else:
        log_agent("researcher", f"استفاده از اطلاعات صفحهٔ هدفِ از پیش بارگذاری‌شده (منبع: {page.source}).")
    if not keyword:
        keyword = (strategy.primary_keyword if strategy is not None else "") or page.name or target_url
    log_agent("researcher", f"شروع پژوهش برای کلیدواژه «{keyword}» روی {target_url}")

    competitors = state.get("competitor_data") or []
    if not competitors:
        try:
            log_agent("researcher", f"جست‌وجوی گوگل با «{keyword}» برای شناسایی رقبای برتر...")
            competitors = collect_competitors(keyword, settings)
        except SearchConfigError:
            raise
        except Exception as exc:
            warnings.append(f"پژوهش رقبا ناموفق بود؛ بریف بدون دادهٔ رقبا ساخته می‌شود: {exc}")
            log_warning(f"پژوهش رقبا ناموفق بود. ({exc})")
            competitors = []
    else:
        log_agent("researcher", f"استفاده از {len(competitors)} رقیب از پیش بارگذاری‌شده.")

    ok_competitors = [c for c in competitors if c.status == "ok"]
    if competitors and not ok_competitors:
        warnings.append("هیچ صفحهٔ رقیب قابل تحلیلی به دست نیامد؛ بریف بر پایهٔ دانش عمومی و دادهٔ صفحه ساخته شد.")
    if ok_competitors:
        log_agent(
            "researcher",
            f"رقبای تحلیل‌شده: {len(ok_competitors)} صفحه؛ طول‌ها: "
            + "، ".join(str(c.word_count) for c in ok_competitors)
            + " کلمه؛ تعداد FAQ: "
            + "، ".join(str(len(c.faqs)) for c in ok_competitors),
        )

    user_prompt = _build_user_prompt(
        keyword, target_url, page, competitors, settings, strategy=strategy, trend=trend
    )
    log_agent("researcher", "تحلیل نیت جست‌وجو، شکاف‌های محتوایی و تدوین بریف SEO...")
    brief = invoke_structured(
        settings,
        SEOBrief,
        SYSTEM_PROMPT,
        user_prompt,
        temperature=settings.llm_temperature_research,
        agent_name="researcher",
    )
    brief = _finalize_brief(brief, keyword, settings, strategy=strategy, trend=trend)

    log_agent(
        "researcher",
        f"بریف آماده شد | نیت جست‌وجو: {brief.search_intent_fa or brief.search_intent} | "
        f"شکاف‌های محتوایی: {len(brief.content_gaps)} | طول توصیه‌شده: {brief.recommended_word_count} کلمه | "
        f"FAQ پیشنهادی: {len(brief.faq_questions)} | H1: «{brief.recommended_h1}»",
    )
    log_agent("researcher", f"H2های پیشنهادی: " + " | ".join(section.heading for section in brief.outline[:7]))

    return {
        "page_data": page,
        "competitor_data": competitors,
        "seo_brief": brief,
        "revision_count": state.get("revision_count", 0),
        "final_status": "research_done",
        "warnings": warnings,
    }
