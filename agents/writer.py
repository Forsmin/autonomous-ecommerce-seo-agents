"""SEO Copywriter & Content Agent (`writer`).

Writes natural Persian SEO copy from the brief. On revision passes it receives
the critic's `critique_notes` and the previous draft to fix only what failed.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from config.logging import log_agent, log_warning
from config.settings import Settings
from state.graph_state import DraftContent, GraphState, PageContext, SEOBrief
from tools.llm import invoke_structured
from tools.prompt_utils import brief_digest, draft_digest, format_feedback, page_digest, to_json
from tools.text_utils import truncate_at_word


SYSTEM_PROMPT = """تو «کپی‌رایتر ارشد SEO فارسی‌زبان» برای فروشگاه اینترنتی پوشاک «فشن پوش» (FashionPoosh) هستی.
وظیفهٔ تو نوشتن متن سئوشده، طبیعی، قابل‌اعتماد و فروش‌محور برای صفحهٔ هدف است؛ دقیقاً مطابق بریف SEO و بر اساس اطلاعات واقعی صفحه.

خروجی تو باید شیء ساختاریافتهٔ DraftContent با این فیلدها باشد: meta_title، meta_description، h1، intro، category_description، sizing_and_fabric_tips، faq.

قواعد سخت (نقض هر کدام باعث رد شدن در ممیزی می‌شود):
۱. meta_title: بین ۴۵ تا ۶۰ نویسه (با فاصله)، شامل کلیدواژهٔ اصلی (ترجیحاً نزدیک ابتدای عنوان). در صورت جا شدن، نام برند «| فشن پوش» را در انتها بیاور. از وعدهٔ دروغین و کلیک‌بیت پرهیز کن.
۲. meta_description: بین ۱۲۰ تا ۱۵۵ نویسه، شامل کلیدواژهٔ اصلی، یک مزیت روشن و یک دعوت به اقدام (CTA). ارقام را فارسی بنویس.
۳. h1: یکتا، طبیعی و شامل کلیدواژهٔ اصلی.
۴. intro: دو تا سه جملهٔ جذاب با ارزش پیشنهادی؛ کلیدواژهٔ اصلی باید در ۱۰۰ کلمهٔ اول بدنه (intro یا ابتدای توضیحات) بیاید.
۵. category_description: متن اصلی صفحه به صورت Markdown با تیترهای ## (H2) و در صورت نیاز ### (H3):
   - ۴ تا ۷ بخش متناسب با نوع صفحه (معرفی و ارزش خرید، ویژگی‌ها و جزئیات، کاربرد و ست‌وکاری، نکات خرید و نگهداری)؛
   - کلیدواژهٔ اصلی باید در حداقل یکی از تیترهای H2/H3 و به‌طور طبیعی در متن تکرار شود؛
   - تراکم کلیدواژه را در محدودهٔ طبیعی (حدود ۰.۵ تا ۲ درصد) نگه دار؛ از تکرار پشت‌سرهم، فهرست‌کردن کلیدواژه‌ها و جمله‌های کلیدی‌واژه‌ای مثل «خرید مانتو کتی زنانه ارزان» پشت سر هم پرهیز کن؛
   - همهٔ شکاف‌های محتوایی با اولویت بالا در بریف را پوشش بده؛
   - طول کل متن بدنه (با راهنما و FAQ) باید دست‌کم برابر ۸۰٪ طول توصیه‌شدهٔ بریف و در حالت ایده‌آل برابر با آن باشد.
۶. sizing_and_fabric_tips: راهنمای عملی سایز و جنس پارچه به صورت Markdown با تیتر ## (اگر می‌خواهی بخش را در متن اصلی هم داشته باشی، آن را اینجا یک بار بنویس تا تکرار نشود):
   - سایزبندی رایج ایرانی (۳۶ تا ۴۸) و راهنمای اندازه‌گیری دور سینه/کمر/باسن و قد آستین؛
   - جنس پارچه، میزان کشسانی، وجود آستر، مناسب فصل، نحوهٔ شست‌وشو و اتوکشی؛
   - فقط از اطلاعات صفحه و بریف استفاده کن؛ اگر اطلاعاتی موجود نیست، توصیه‌ای کلی و صادقانه بنویس و از ادعای غیرواقعی (مثل درصد دقیق پنبه) خودداری کن.
۷. faq: ۴ تا ۶ پرسش متداول (از پرسش‌های بریف؛ اگر کمتر از ۴ بود، خودت پرسش‌های واقعی خریداران ایرانی اضافه کن). هر پاسخ ۲ تا ۴ جملهٔ مفید و طبیعی باشد. پرسش‌ها تکراری نباشند.
۸. لحن: فارسی معیار، صمیمی و حرفه‌ای، خطاب به مخاطب ایرانی علاقه‌مند به پوشاک. نیم‌فاصله را درست به کار ببر (می‌شود، مانتوها، سایزبندی). از ترجمهٔ ماشینی، کلیشه‌هایی مثل «در دنیای امروز» و جملات توخالی پرهیز کن.
۹. از کلمات انگلیسی غیرضروری استفاده نکن؛ نام برند «فشن پوش» استثناست.
۱۰. در حالت بازنگری (وقتی پیش‌نویس قبلی و بازخورد منتقد داده شده): *همهٔ* نکات بازخورد را دقیقاً اصلاح کن، اما بخش‌هایی را که منتقد درست دانسته از نو تغییر نده. عنوان متا و توضیحات متا را در محدودهٔ مجاز نگه دار و مطمئن شو کلیدواژه در آن‌ها باقی می‌ماند.
۱۱. خروجی فقط شامل مقادیر فارسی روان است؛ هیچ توضیح اضافه یا برچسبی همراه متن ندِه.

12. صداقت کامل در معرفی کالاها: هرگز محصولاتی که در اطلاعات واقعی صفحه یا دسته‌بندی وجود ندارند (مثل ساعت مچی، عینک آفتابی یا کالاهای ناموجود) را به عنوان موجودی فروشگاه معرفی نکن. فقط درباره همان محصولات و دسته‌های واقعی که در داده‌های صفحه آمده بنویس."""


def _enforce_meta_limits(draft: DraftContent, keyword: str, settings: Settings) -> DraftContent:
    """Hard-trim meta fields at word boundaries so the writer never overshoots."""
    updates: dict[str, Any] = {}
    title = re.sub(r"\s+", " ", draft.meta_title).strip().strip('"«»')
    description = re.sub(r"\s+", " ", draft.meta_description).strip().strip('"«»')

    if not title:
        title = f"خرید {keyword} | {settings.site_name}"
    if len(title) > settings.meta_title_max_chars:
        title = truncate_at_word(title, settings.meta_title_max_chars)
        log_warning(f"عنوان متا بلند بود و در مرز کلمه کوتاه شد ({len(title)} نویسه).")
    updates["meta_title"] = title

    if not description:
        description = f"{keyword} را از {settings.site_name} بخرید؛ راهنمای سایز، جنس پارچه و ارسال سریع."
    if len(description) > settings.meta_description_max_chars:
        description = truncate_at_word(description, settings.meta_description_max_chars)
        log_warning(f"توضیحات متا بلند بود و در مرز کلمه کوتاه شد ({len(description)} نویسه).")
    updates["meta_description"] = description

    if len(draft.h1) > 120:
        updates["h1"] = truncate_at_word(draft.h1, 120)

    return draft.model_copy(update=updates)


def _apply_strategy(draft: DraftContent, strategy: Optional[Any]) -> DraftContent:
    """Apply the strategist's engineered titles (H1, meta title, marketplace title)."""
    if strategy is None:
        return draft
    updates: dict[str, Any] = {}
    optimized_h1 = (getattr(strategy, "optimized_h1", "") or "").strip()
    meta_title = (getattr(strategy, "meta_title", "") or "").strip()
    marketplace_title = (getattr(strategy, "marketplace_title", "") or "").strip()
    if optimized_h1:
        updates["h1"] = optimized_h1
    if meta_title:
        updates["meta_title"] = meta_title
    if marketplace_title:
        updates["marketplace_title"] = marketplace_title
    return draft.model_copy(update=updates) if updates else draft


def _build_user_prompt(
    keyword: str,
    target_url: str,
    brief: SEOBrief,
    page: Optional[PageContext],
    previous: Optional[DraftContent],
    feedback: list[str],
    revision: int,
    settings: Settings,
    strategy: Optional[Any] = None,
    trend: Optional[Any] = None,
) -> str:
    page_type = page.page_type if page else "unknown"
    sections = [
        "## اطلاعات پایه",
        f"- کلیدواژهٔ اصلی: «{keyword}»\n- آدرس صفحهٔ هدف: {target_url}\n- نوع صفحه: {page_type}\n"
        f"- تلاش: {revision + 1} از {settings.max_revisions + 1}\n- برند: {settings.site_name}",
        "## بریف SEO (از ایجنت پژوهش)\n" + to_json(brief_digest(brief)),
        "## اطلاعات واقعی صفحه (منبع حقیقت)\n" + to_json(page_digest(page)),
    ]

    if strategy is not None:
        sections.append(
            "## استراتژی کلیدواژه و عنوان‌ها (از استراتژیست خودکار — الزامی)\n"
            + to_json(
                {
                    "primary_keyword": strategy.primary_keyword,
                    "secondary_keywords": strategy.secondary_keywords,
                    "lsi_keywords": strategy.lsi_keywords[:12],
                    "optimized_h1": strategy.optimized_h1,
                    "meta_title": strategy.meta_title,
                    "marketplace_title": strategy.marketplace_title,
                    "search_intent_fa": strategy.search_intent_fa,
                }
            )
        )
        sections.append(
            "## دستور عنوان‌ها\nH1 باید «" + strategy.optimized_h1 + "» و عنوان متا باید «" + strategy.meta_title + "» باشد. "
            "عنوان بازارگاه (ترب/ایمالز) را در فیلد marketplace_title بنویس. کلیدواژهٔ اصلی را در ۱۰۰ کلمهٔ اول، "
            "حداقل یک تیتر H2 و متن به‌طور طبیعی به کار ببر و از کلیدواژه‌های فرعی و LSI استفاده کن."
        )
    if trend is not None:
        trend_terms = list(getattr(trend, "trend_terms", []) or [])[:10]
        rising_queries = list(getattr(trend, "gsc_rising_queries", []) or [])[:6]
        if trend_terms or rising_queries:
            sections.append(
                "## روند فصلی و ترندها\n"
                + to_json(
                    {
                        "فصل": getattr(trend, "season_label", ""),
                        "واژه‌های ترند و فصلی": trend_terms,
                        "جست‌وجوهای صعودی GSC": rising_queries,
                        "نیاز به بازآفرینی محتوا": getattr(trend, "content_refresh_recommended", False),
                        "دلیل": getattr(trend, "refresh_reason", ""),
                    }
                )
                + "\nواژه‌های فصلی/ترند را در صورت تناسب طبیعی با محصول یا دسته در متن، تیترها و پرسش‌ها بیاور "
                "و از کلیشه‌سازی یا ادعای ساختگی پرهیز کن."
            )

    if previous is not None and feedback:
        sections.append(
            "## بازخورد منتقد (اولویت دارد و باید کامل برطرف شود)\n" + format_feedback(feedback)
        )
        sections.append("## پیش‌نویس قبلی\n" + to_json(draft_digest(previous)))
        sections.append(
            "## دستور بازنگری\nنکات بازخورد را یکی‌یکی برطرف کن. ساختار و بخش‌هایی را که مشکل نداشته‌اند حفظ کن. "
            "مطمئن شو عنوان متا ≤ ۶۰ نویسه و شامل کلیدواژه، توضیحات متا ≤ ۱۵۵ نویسه و شامل کلیدواژه، "
            "کلیدواژه در H1 و ۱۰۰ کلمهٔ اول و حداقل یک H2، تراکم طبیعی، FAQ کافی و طول کافی باشد."
        )
    elif previous is not None:
        sections.append("## پیش‌نویس قبلی\n" + to_json(draft_digest(previous)))

    sections.append(
        ("## قانون طراحی مینیمال دسته‌بندی\nاین صفحه یک دسته‌بندی فروشگاهی است. برای حفظ زیبایی ویترین فروشگاه، فقط یک پاراگراف کوتاه و شیک (۲ تا ۳ خط، حدود ۶۰ تا ۱۱۰ کلمه) در category_description بنویس، sizing_and_fabric_tips را خالی بگذار و از تیترهای طولانی خودداری کن." if page_type == "category" else "") +
        "## وظیفه\nخروجی DraftContent را مطابق قواعد سیستم و بریف تولید کن. "
        "متن بدنه را در قالب Markdown با تیترهای ## و ### بنویس و بخش راهنمای سایز و جنس پارچه را جداگانه در sizing_and_fabric_tips بگذار."
    )
    return "\n\n".join(sections)


def run_writer(state: GraphState, settings: Settings) -> dict[str, Any]:
    """LangGraph node: write or revise the Persian SEO draft."""
    brief = state.get("seo_brief")
    if brief is None:
        raise RuntimeError("بریف SEO در وضعیت موجود نیست؛ ایجنت پژوهش باید ابتدا اجرا شود.")
    keyword = (state.get("keyword") or "").strip() or (brief.keyword or "").strip()
    target_url = state["target_url"]
    page = state.get("page_data")
    strategy = state.get("keyword_strategy")
    trend = state.get("trend_report")
    revision = int(state.get("revision_count", 0))
    feedback = state.get("revision_feedback") or []
    previous = state.get("draft_content")

    # Every writer run after the first is a revision pass: count it here so that
    # `revision_count` always equals the number of revisions actually performed.
    if previous is not None:
        revision += 1
        log_agent("writer", f"بازنگری پیش‌نویس (دور {revision} از {settings.max_revisions}) و اعمال {len(feedback)} نکتهٔ منتقد.")
    else:
        log_agent("writer", f"نوشتن پیش‌نویس اولیه برای «{keyword}» بر اساس بریف...")

    user_prompt = _build_user_prompt(
        keyword, target_url, brief, page, previous, feedback, revision, settings, strategy=strategy, trend=trend
    )
    log_agent("writer", "تولید متن، متا تگ‌ها، راهنمای سایز و پرسش‌های متداول به فارسی طبیعی...")
    draft = invoke_structured(
        settings,
        DraftContent,
        SYSTEM_PROMPT,
        user_prompt,
        temperature=settings.llm_temperature_writer,
        agent_name="writer",
    )
    draft = _apply_strategy(draft, strategy)
    draft = _enforce_meta_limits(draft, keyword, settings)

    log_agent(
        "writer",
        f"پیش‌نویس آماده شد | عنوان متا: {len(draft.meta_title)} نویسه | توضیحات متا: "
        f"{len(draft.meta_description)} نویسه | بدنه: {draft.word_count()} کلمه | "
        f"تیترها: {len(draft.headings())} | FAQ: {len(draft.faq)}",
    )
    log_agent("writer", f"H1: «{draft.h1}» | عنوان متا: «{draft.meta_title}»")
    log_agent("writer", f"توضیحات متا: «{draft.meta_description}»")
    if draft.marketplace_title:
        log_agent("writer", f"عنوان بازارگاه (ترب/ایمالز): «{draft.marketplace_title}»")

    return {"draft_content": draft, "revision_count": revision, "final_status": "draft_ready"}
