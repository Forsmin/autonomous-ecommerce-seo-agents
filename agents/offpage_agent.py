"""Off-Page SEO & Digital PR Strategist Agent (`offpage_agent.py`).

Responsibilities (all white-hat, nothing is sent or posted automatically):

1. Run the weekly prospecting job: discover backlink prospects (unlinked brand
   mentions, guest post / PR targets, competitor footprint, directories), keep
   a backlink CRM (`data/backlink_opportunities.csv`), write personalized
   Persian outreach drafts and a weekly action plan
   (`reports/offpage_action_plan.md`).
2. Generate linkable asset ideas (data-driven guides, infographics, ...).
3. Build a canonical-safe syndication pack (Virgool summary + Pinterest pins)
   for pages published by `deployer.py` (blog posts and category pages).

Outreach messages are drafts for a human to send. This agent never sends
email, submits contact forms, posts comments, or buys links.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional

from config.logging import log_agent, log_warning
from config.settings import Settings
from state.graph_state import DraftContent, GraphState, PageContext
from state.offpage_state import (
    ASSET_FORMAT_LABELS,
    OUTREACH_CHANNEL_LABELS,
    PROSPECT_TYPE_LABELS,
    BacklinkProspect,
    LinkableAssetBatch,
    LinkableAssetIdea,
    OffPageRunResult,
    OutreachDraft,
    OutreachDraftBatch,
    PinterestPin,
    PinterestPinDraft,
    SyndicationDraft,
    SyndicationPack,
    VirgoolPost,
)
from tools.backlink_crm import (
    apply_outreach_drafts,
    build_action_plan_markdown,
    crm_path,
    load_crm,
    save_crm,
    upsert_prospects,
)
from tools.backlink_prospecting import discover_prospects
from tools.llm import invoke_structured
from tools.prompt_utils import to_json
from tools.text_utils import normalize_persian, truncate_at_word, unique_preserve_order

BRAND_DESCRIPTION = "فروشگاه اینترنتی پوشاک زنانه با تمرکز بر مانتو، شومیز، شلوار و اکسسوری، همراه با راهنمای سایز و اطلاعات شفاف جنس پارچه"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clean_ws(value: str) -> str:
    return " ".join((value or "").split())


# =============================================================================
# System prompts (Persian)
# =============================================================================
SYSTEM_PROMPT_OUTREACH = """تو «متخصص دیجیتال‌پی‌آر و لینک‌سازی سفید» برای فروشگاه اینترنتی پوشاک «فشن پوش» (FashionPoosh) هستی.
وظیفهٔ تو نوشتن پیام‌های کوتاه، محترمانه، شخصی‌سازی‌شده و صادقانهٔ فارسی برای هر فرصت بک‌لینک است. این پیام‌ها پیش‌نویس هستند و انسان آن‌ها را دستی ارسال می‌کند.

قواعد سخت (نقض هر کدام پذیرفتنی نیست):
۱. هرگز خرید لینک فالو، پرداخت پول برای لینک، مبادلهٔ اجباری لینک، یا وعدهٔ غیرواقعی (رتبهٔ گوگل، فروش تضمینی) پیشنهاد نده.
۲. هر پیام باید مخصوص همان سایت و همان صفحه باشد: به عنوان یا موضوع واقعی صفحه در ورودی اشاره کن و از متن کلیشه‌ای و کپی‌شده پرهیز کن.
۳. لحن: فارسی معیار، مودبانه، صمیمی و حرفه‌ای، کوتاه (حدود ۶۰ تا ۱۲۰ کلمه). بدون چاپلوسی افراطی، بدون فشار، بدون تهدید و بدون تکرار پشت‌سرهم کلیدواژه.
۴. در پیام «اشارهٔ بدون لینک»: بگو در حال بررسی اشاره‌های آنلاین به برند بودید و صفحهٔ آن‌ها را دیدید؛ توضیح بده افزودن لینک به صفحهٔ اصلی فشن پوش چه فایده‌ای برای خواننده دارد؛ با احترام درخواست اصلاح کن؛ بگو اگر تمایل ندارند کاملاً درک می‌کنید.
۵. در پیام «مقالهٔ مهمان / رپورتاژ»: خودت را معرفی کن، دو ایدهٔ محتوایی مرتبط پیشنهاد بده، دربارهٔ دستورالعمل‌های تحریریه یا شرایط همکاری سؤال کن و تصریح کن که محتوای تبلیغاتی در صورت انتشار با برچسب مشخص و لینک sponsored منتشر می‌شود.
۶. در پیام «اثر انگشت رقبا»: به صفحه‌ای که چند فروشگاه یا گزینه را معرفی کرده اشاره کن و پیشنهاد بده «فشن پوش» هم به‌عنوان یک گزینهٔ معتبر اضافه شود.
۷. در پیام «دایرکتوری / فهرست فروشگاه‌ها»: با لحن رسمی درخواست ثبت فروشگاه در فهرست را مطرح کن و بپرس چه اطلاعاتی لازم است.
۸. امضای همهٔ پیام‌ها: «با احترام، تیم محتوای فشن پوش» همراه با آدرس سایت. نام فرد جعلی، شماره تلفن جعلی یا آدرس جعلی نساز. آدرس سایت را فقط از ورودی بردار.
۹. در هر پیام یک راه خروج محترمانه بگذار: اگر تمایل ندارند یا اشتباه شده، پیام را نادیده بگیرند.
۱۰. channel را بر اساس اطلاعات تماس ورودی انتخاب کن: اگر ایمیل عمومی هست email؛ وگرنه اگر صفحهٔ تماس هست contact_page؛ وگرنه manual.
۱۱. subject کوتاه، مشخص و بدون کلیک‌بیت (حداکثر ۸۰ نویسه) باشد. prospect_id هر draft باید دقیقاً همان شناسهٔ ورودی باشد.
۱۲. خروجی: OutreachDraftBatch شامل یک draft برای هر فرصت ورودی. متن‌ها فقط فارسی هستند.
"""

SYSTEM_PROMPT_ASSETS = """تو «استراتژیست محتوای لینک‌ساز» برای برند پوشاک زنانهٔ «فشن پوش» (FashionPoosh) هستی.
وظیفهٔ تو پیشنهاد ایده‌های «دارایی لینک‌ساز» (Linkable Asset) است؛ محتوای ارزشمند و قابل استنادی که وبلاگ‌نویس‌ها، مجله‌های مد و خبرنگاران به‌صورت طبیعی به آن لینک می‌دهند.

ویژگی‌های یک دارایی لینک‌ساز خوب:
- بر پایهٔ دادهٔ اصیل یا تجربهٔ واقعی است (نظرسنجی، تحلیل فروش، جدول سایز، مقایسهٔ پارچه‌ها، ترند رنگ)؛
- برای خوانندهٔ ایرانی کاربردی و به‌روز است و به فصل یا مناسبت‌های ایران توجه دارد؛
- قابل استناد است (جدول، آمار، اینفوگرافیک، چک‌لیست یا ابزار)؛
- قابلیت به‌روزرسانی سالانه دارد و به‌راحتی در شبکه‌های اجتماعی بازنشر می‌شود؛
- مستقیماً به محصولات یا دسته‌بندی‌های فشن پوش مرتبط است.

قواعد خروجی:
۱. ۵ تا ۷ ایدهٔ متنوع بده. حداقل دو ایده از نوع اینفوگرافیک یا داده‌نگاری (data_study) باشد.
۲. مثال‌های الهام‌بخش: «راهنمای جامع انتخاب سایز و فرم بدن در پوشاک زنانه» و «اینفوگرافیک ترندهای رنگ سال در ایران». این ایده‌ها را کپی خام نکن؛ نسخهٔ بهبودیافته یا ایده‌های مکمل و تازه پیشنهاد بده.
۳. برای هر ایده: title فارسی و مشخص، format (guide|infographic|data_study|checklist|calculator|roundup)، target_keyword فارسی طبیعی، summary (۲ تا ۳ جمله)، why_linkable (دلیل جذب لینک طبیعی)، outreach_angle (جملهٔ کوتاهی که در پیام به وبلاگ‌نویس‌ها برای معرفی این محتوا استفاده می‌شود)، data_needed (فهرست داده‌ها یا منابع داخلی لازم) و priority (high|medium|low).
۴. هیچ‌کدام از ایده‌ها نباید به خرید لینک، تبادل لینک یا روش‌های خاکستری وابسته باشد.
۵. خروجی LinkableAssetBatch با کلید assets و کاملاً فارسی.
"""

SYSTEM_PROMPT_SYNDICATION = """تو «مسئول سندیکیشن محتوا و سئوی شبکه‌های اجتماعی» برای «فشن پوش» (FashionPoosh) هستی.
وظیفهٔ تو ساخت یک بستهٔ سندیکیشن برای یک صفحهٔ منتشرشده (مقالهٔ وبلاگ یا صفحهٔ دسته‌بندی) است: یک پست خلاصه برای ویرگول و چند پین برای پینترست.

قواعد پست ویرگول (canonical-safe):
۱. پست ویرگول نباید کپی کامل متن اصلی باشد. یک خلاصهٔ بازنویسی‌شده و ارزشمند در ۲۵۰ تا ۴۰۰ کلمه بنویس که خواننده را تشویق کند نسخهٔ کامل را بخواند.
۲. عنوان ویرگول باید با H1 اصلی متفاوت و جذاب باشد (حداکثر ۸۰ نویسه) و در آن از وعدهٔ دروغین استفاده نشود.
۳. در متن، حداقل یک لینک متنی طبیعی به نسخهٔ اصلی با انکرتکست توصیفی بگذار؛ آدرس را فقط از canonical_url ورودی بردار و هیچ آدرس دیگری نساز. مثال: «ادامهٔ این مطلب را در [فشن پوش](canonical_url) بخوانید».
۴. در متن اشاره کن که این مطلب خلاصه است و نسخهٔ کامل و به‌روز در فشن پوش منتشر شده است. از بازنشر کامل متن اصلی خودداری کن.
۵. excerpt حداکثر ۲۰۰ نویسه. tags بین ۳ تا ۵ برچسب فارسی مرتبط بدون علامت #.
۶. لحن: اول‌شخص، صمیمی و مفید مانند نویسندهٔ وبلاگ؛ فارسی روان با نیم‌فاصلهٔ درست؛ بدون کلیشه و بدون ترجمهٔ ماشینی. FAQ و بخش‌های اصلی متن اصلی را به‌صورت نکته‌های کاربردی خلاصه کن.

قواعد پینترست:
۷. {pinterest_pin_count} پین متنوع بساز. title حداکثر ۱۰۰ نویسه و شامل کلیدواژهٔ اصلی یا بخش طبیعی آن؛ description حداکثر ۵۰۰ نویسه، طبیعی و الهام‌بخش، با یک دعوت به اقدام روشن (مثلاً «راهنمای کامل را در فشن پوش بخوانید») و حداکثر ۳ هشتگ فارسی. از هشتگ‌های بی‌ارتباط و تکرار پشت‌سرهم کلیدواژه پرهیز کن.
۸. image_url را فقط از میان آدرس تصاویر واقعی صفحه (فهرست images در ورودی) انتخاب کن. اگر تصویری در ورودی نبود، image_url را خالی بگذار و آدرسی از خودت نساز.
۹. alt_text توصیفی و کوتاه (حداکثر ۱۲۵ نویسه). board_suggestion نام بورد مناسب (مثلاً «پوشاک زنانه»، «راهنمای سایز»، «مد و استایل»).
۱۰. خروجی SyndicationDraft با فیلدهای virgool و pinterest_pins و کاملاً فارسی.
"""


# =============================================================================
# Outreach drafts
# =============================================================================
def _default_channel(prospect: BacklinkProspect) -> str:
    if prospect.contact_email:
        return "email"
    if prospect.contact_url:
        return "contact_page"
    return "manual"


def _fallback_outreach(prospect: BacklinkProspect, settings: Settings) -> OutreachDraft:
    """Deterministic, polite Persian template used when the LLM is unavailable."""
    brand = settings.site_name
    site = settings.site_root
    title = truncate_at_word(prospect.title, 70) or prospect.domain
    signature = f"با احترام،\nتیم محتوای {brand}\n{site}"
    channel = _default_channel(prospect)

    if prospect.prospect_type == "unlinked_mention":
        subject = f"پیشنهاد افزودن لینک «{brand}» به صفحهٔ «{truncate_at_word(prospect.title, 45) or prospect.domain}»"
        message = (
            "سلام و وقت بخیر،\n\n"
            f"تیم محتوای «{brand}» هستم. هنگام بررسی اشاره‌های آنلاین به برندمان، صفحهٔ «{title}» را در {prospect.domain} دیدیم "
            f"که در آن به «{brand}» اشاره شده است.\n\n"
            f"ممنون می‌شویم اگر نام «{brand}» را به صفحهٔ اصلی ما پیوند دهید: {site}\n"
            "این لینک به خوانندگان شما کمک می‌کند تا به‌راحتی به راهنمای خرید و محصولات ما دسترسی داشته باشند.\n\n"
            "اگر قبلاً لینک را افزوده‌اید یا تمایل به تغییر ندارید، کاملاً درک می‌کنیم؛ لطفاً این پیام را نادیده بگیرید.\n\n"
            f"{signature}"
        )
    elif prospect.prospect_type == "guest_post":
        subject = f"پیشنهاد همکاری محتوایی با «{brand}»"
        message = (
            "سلام و وقت بخیر،\n\n"
            f"تیم محتوای «{brand}» هستم؛ {BRAND_DESCRIPTION} در آدرس {site}.\n"
            f"صفحهٔ «{title}» در سایت شما را دیدیم و فکر می‌کنیم موضوع آن با مخاطبان ما در حوزهٔ مد و پوشاک هم‌پوشانی خوبی دارد.\n\n"
            "برای همکاری محتوایی دو ایده داریم:\n"
            "۱) راهنمای انتخاب سایز و فرم بدن در پوشاک زنانه\n"
            "۲) راهنمای جنس پارچه و نگهداری لباس‌ها برای فصل‌های مختلف\n\n"
            "اگر امکان انتشار مقالهٔ مهمان یا همکاری تحریریه دارید، لطفاً دستورالعمل‌های محتوایی و شرایط خود را اعلام کنید. "
            "ما محتوای اختصاصی و مفید تهیه می‌کنیم و در صورت انتشار محتوای تبلیغاتی، آن را با برچسب مشخص و لینک sponsored منتشر خواهیم کرد.\n\n"
            f"{signature}"
        )
    elif prospect.prospect_type == "competitor_footprint":
        subject = f"معرفی «{brand}» برای تکمیل «{truncate_at_word(prospect.title, 45) or prospect.domain}»"
        message = (
            "سلام و وقت بخیر،\n\n"
            f"تیم محتوای «{brand}» هستم. صفحهٔ «{title}» شما را دیدیم که در آن چند فروشگاه یا گزینهٔ پوشاک معرفی شده است.\n\n"
            f"اگر در حال به‌روزرسانی این صفحه هستید، ممنون می‌شویم «{brand}» را هم به‌عنوان یک گزینهٔ دیگر معرفی کنید: {site}\n"
            f"ما {BRAND_DESCRIPTION} هستیم و تلاش می‌کنیم اطلاعات سایز و جنس پارچه را شفاف در اختیار خریداران بگذاریم.\n\n"
            "اگر اطلاعات بیشتری لازم دارید خوشحال می‌شویم بشنویم؛ و اگر تمایل ندارید، لطفاً این پیام را نادیده بگیرید.\n\n"
            f"{signature}"
        )
    else:  # directory
        subject = f"درخواست ثبت «{brand}» در {prospect.domain}"
        message = (
            "سلام و وقت بخیر،\n\n"
            f"تیم محتوای «{brand}» هستم؛ {BRAND_DESCRIPTION} در آدرس {site}.\n"
            f"درخواست داریم فروشگاه «{brand}» را در فهرست «{title}» ({prospect.domain}) ثبت کنید.\n\n"
            "اگر برای ثبت اطلاعات یا مدارک مشخصی لازم است، لطفاً راهنمایی بفرمایید تا ارسال کنیم. "
            "در صورت انتشار فهرست برای عموم، ممنون می‌شویم نام و نشانی ما را هم اضافه کنید.\n\n"
            f"{signature}"
        )

    return OutreachDraft(
        prospect_id=prospect.id,
        prospect_domain=prospect.domain,
        subject=truncate_at_word(subject, 90),
        message=message,
        channel=channel,  # type: ignore[arg-type]
    )


def _generate_outreach_drafts(
    prospects: list[BacklinkProspect],
    settings: Settings,
    warnings: list[str],
) -> list[OutreachDraft]:
    """Personalize drafts with the LLM; fall back to safe templates on any failure."""
    if not prospects:
        return []
    fallbacks = {prospect.id: _fallback_outreach(prospect, settings) for prospect in prospects}

    payload = [
        {
            "prospect_id": p.id,
            "prospect_type": p.prospect_type,
            "type_label": PROSPECT_TYPE_LABELS.get(p.prospect_type, p.prospect_type),
            "domain": p.domain,
            "url": p.url,
            "title": p.title[:160],
            "snippet": p.snippet[:300],
            "domain_category": p.domain_category,
            "links_to_us": p.links_to_us,
            "contact_email": p.contact_email,
            "contact_url": p.contact_url,
            "priority": p.priority,
        }
        for p in prospects
    ]
    user_prompt = (
        "## اطلاعات برند\n"
        f"- نام فارسی: {settings.site_name}\n- نام انگلیسی: {settings.site_brand_en}\n"
        f"- دامنه: {settings.site_domain}\n- آدرس کامل سایت: {settings.site_root}\n"
        f"- معرفی: {BRAND_DESCRIPTION}\n\n"
        "## فرصت‌های بک‌لینک (ورودی)\n" + to_json(payload, max_chars=12000) + "\n\n"
        f"## وظیفه\nبرای هر {len(payload)} فرصت، دقیقاً یک OutreachDraft فارسی شخصی‌سازی‌شده در OutreachDraftBatch برگردان. "
        "هیچ پیشنهاد خرید لینک یا مبادلهٔ لینک نده. آدرس سایت را فقط از ورودی بردار."
    )
    log_agent("offpage", f"نوشتن پیام‌های خوشامد شخصی‌سازی‌شده برای {len(prospects)} فرصت...")

    try:
        batch = invoke_structured(
            settings,
            OutreachDraftBatch,
            SYSTEM_PROMPT_OUTREACH,
            user_prompt,
            temperature=0.45,
            agent_name="offpage",
        )
    except Exception as exc:
        warnings.append(f"تولید پیام‌های شخصی‌سازی‌شده با LLM ناموفق بود؛ از قالب‌های استاندارد فارسی استفاده شد: {exc}")
        log_warning("LLM در دسترس نبود یا خروجی معتبر نداد؛ قالب‌های استاندارد فارسی برای پیام‌ها استفاده شد.")
        return list(fallbacks.values())

    by_id: dict[str, OutreachDraft] = {}
    by_domain: dict[str, OutreachDraft] = {}
    for draft in batch.drafts:
        if not draft.subject.strip() or len(draft.message.strip()) < 40:
            continue
        if draft.prospect_id in fallbacks:
            by_id[draft.prospect_id] = draft
        if draft.prospect_domain:
            by_domain[draft.prospect_domain.lower().removeprefix("www.")] = draft

    drafts: list[OutreachDraft] = []
    missing = 0
    for prospect in prospects:
        draft = by_id.get(prospect.id) or by_domain.get(prospect.domain)
        if draft is None:
            missing += 1
            drafts.append(fallbacks[prospect.id])
            continue
        channel = draft.channel if draft.channel in OUTREACH_CHANNEL_LABELS else _default_channel(prospect)
        drafts.append(
            OutreachDraft(
                prospect_id=prospect.id,
                prospect_domain=prospect.domain,
                subject=normalize_persian(draft.subject)[:150],
                message=draft.message.strip().replace("```", "'''"),
                channel=channel,  # type: ignore[arg-type]
            )
        )
    if missing:
        warnings.append(f"برای {missing} فرصت، مدل پیامی تولید نکرد و قالب استاندارد جایگزین شد.")
    return drafts


# =============================================================================
# Linkable assets
# =============================================================================
def _fallback_assets(focus_keyword: Optional[str] = None) -> list[LinkableAssetIdea]:
    """Curated white-hat linkable asset ideas (used when the LLM is unavailable)."""
    return [
        LinkableAssetIdea(
            title="راهنمای جامع انتخاب سایز و فرم بدن در پوشاک زنانه",
            format="guide",
            target_keyword="راهنمای سایز پوشاک زنانه",
            summary=(
                "جدول کامل سایزبندی ایرانی و روش اندازه‌گیری برای مانتو، شومیز، شلوار و پیراهن، "
                "همراه با راهنمای انتخاب سایز بر اساس فرم بدن (ساعت شنی، گلابی، مستطیل و سیب)."
            ),
            why_linkable=(
                "وبلاگ‌نویس‌ها و مجله‌های مد بارها به جدول سایز و راهنمای اندازه‌گیری ارجاع می‌دهند؛ "
                "این صفحه یک منبع مرجع، همیشگی و قابل به‌روزرسانی است."
            ),
            outreach_angle="پیشنهاد به وبلاگ‌نویس‌ها: «جدول سایز مرجع ما را برای خوانندگان‌تان پیوست و لینک کنید.»",
            data_needed=["جدول سایز داخلی فروشگاه", "نظرسنجی از مشتریان دربارهٔ تن‌خورد سایزها"],
            priority="high",
        ),
        LinkableAssetIdea(
            title="اینفوگرافیک ترندهای رنگ سال در ایران",
            format="infographic",
            target_keyword="ترند رنگ سال پوشاک",
            summary=(
                "پیش‌بینی رنگ‌های محبوب پوشاک زنانه در ایران برای هر فصل بر اساس داده‌های فروش و "
                "روند جست‌وجوی داخلی، در قالب یک اینفوگرافیک با پالت رنگی و کدهای رنگ."
            ),
            why_linkable=(
                "اینفوگرافیک‌های رنگ سال به‌راحتی در مجله‌ها و شبکه‌های اجتماعی بازنشر می‌شوند و "
                "منبع خوبی برای لینک‌دهی طبیعی با ذکر منبع هستند."
            ),
            outreach_angle="برای مجله‌های مد و صفحات استایل: «اینفوگرافیک رنگ سال را با ذکر منبع بازنشر کنید.»",
            data_needed=["داده‌های فروش داخلی به تفکیک رنگ", "روند جست‌وجوی رنگ‌ها در گوگل ترندز"],
            priority="high",
        ),
        LinkableAssetIdea(
            title="راهنمای جنس پارچه‌ها: کدام پارچه برای کدام فصل مناسب است؟",
            format="guide",
            target_keyword="جنس پارچه پوشاک زنانه",
            summary=(
                "مقایسهٔ کاربردی کرپ، ویسکوز، لینن، پنبه، جین و پارچه‌های کشدار از نظر تنفس، ایستایی، "
                "میزان چروک، نحوهٔ شست‌وشو و فصل مناسب استفاده."
            ),
            why_linkable="محتوای آموزشی همیشگی و قابل استناد که خریداران و وبلاگ‌نویس‌ها در راهنمای خرید به آن رجوع می‌کنند.",
            outreach_angle="پیشنهاد به وبلاگ‌های سبک زندگی و مد برای درج در بخش «راهنمای خرید».",
            data_needed=["فهرست پارچه‌های پرفروش فروشگاه", "نکات شست‌وشوی هر پارچه از تولیدکننده"],
            priority="medium",
        ),
        LinkableAssetIdea(
            title="گزارش داده‌ای: پرفروش‌ترین مدل‌های مانتو در هر فصل",
            format="data_study",
            target_keyword="پرفروش‌ترین مانتو زنانه",
            summary=(
                "گزارش سالانه از پرفروش‌ترین مدل‌ها، رنگ‌ها و بازه‌های قیمتی مانتو بر اساس داده‌های فروش "
                "فشن پوش، همراه با نمودارهای ساده و مقایسهٔ فصلی."
            ),
            why_linkable=(
                "داده‌های اصیل فروش برای رسانه‌های استارتاپی، مجله‌های اقتصادی و مد جذاب است و "
                "به‌عنوان منبع خبری به آن استناد می‌شود."
            ),
            outreach_angle="ارسال خلاصهٔ گزارش به رسانه‌های استارتاپی و کسب‌وکار برای انتشار با ذکر منبع.",
            data_needed=["خروجی فروش سالانه به تفکیک دسته و رنگ", "نمودارهای روند فروش"],
            priority="medium",
        ),
        LinkableAssetIdea(
            title="چک‌لیست کامل شست‌وشو و نگهداری لباس‌های زنانه",
            format="checklist",
            target_keyword="نحوه شست‌وشوی لباس زنانه",
            summary=(
                "چک‌لیست قابل چاپ برای شست‌وشو، اتوکشی و نگهداری انواع پارچه و لباس، از مانتو و شومیز "
                "تا بافت و لباس مجلسی."
            ),
            why_linkable="چک‌لیست‌های کاربردی راحت ذخیره و به اشتراک گذاشته می‌شوند و در پست‌های وبلاگی به آن‌ها لینک داده می‌شود.",
            outreach_angle="همکاری با وبلاگ‌های خانه‌داری و مد برای معرفی چک‌لیست به‌عنوان راهنمای سریع.",
            data_needed=["دستورالعمل شست‌وشوی هر گروه پارچه", "نسخهٔ PDF یا تصویر قابل دانلود"],
            priority="low",
        ),
        LinkableAssetIdea(
            title="مقایسهٔ سایزبندی برندهای ایرانی و بین‌المللی",
            format="calculator",
            target_keyword="تبدیل سایز ایرانی به بین‌المللی",
            summary="ابزار ساده برای تبدیل سایز ایرانی به سایزهای S/M/L، اروپایی و آمریکایی همراه با جدول مقایسه.",
            why_linkable="ابزار تعاملی و جدول تبدیل سایز برای خریداران آنلاین بسیار کاربردی است و به‌طور طبیعی لینک دریافت می‌کند.",
            outreach_angle="ارائه به انجمن‌های خرید آنلاین و وبلاگ‌های راهنمای خرید.",
            data_needed=["جدول تبدیل سایز داخلی", "تأیید کارشناس تولید"],
            priority="medium",
        ),
    ]


def _generate_linkable_assets(
    settings: Settings,
    focus_keyword: Optional[str],
    warnings: list[str],
) -> list[LinkableAssetIdea]:
    """Ask the LLM for fresh linkable asset ideas, falling back to curated ones."""
    keyword = (focus_keyword or "پوشاک زنانه").strip()
    user_prompt = (
        "## اطلاعات برند\n"
        f"- نام: {settings.site_name} ({settings.site_brand_en})\n- دامنه: {settings.site_domain}\n"
        f"- حوزه: {BRAND_DESCRIPTION}\n- کلیدواژهٔ تمرکز: «{keyword}»\n\n"
        "## وظیفه\n۵ تا ۷ ایدهٔ «دارایی لینک‌ساز» فارسی برای فصل جاری پیشنهاد بده که وبلاگ‌نویس‌ها و مجله‌های مد "
        "به‌صورت طبیعی به آن‌ها لینک بدهند. حداقل دو ایده اینفوگرافیک یا داده‌نگاری باشد. "
        "خروجی LinkableAssetBatch با کلید assets و کاملاً فارسی."
    )
    try:
        batch = invoke_structured(
            settings,
            LinkableAssetBatch,
            SYSTEM_PROMPT_ASSETS,
            user_prompt,
            temperature=0.7,
            agent_name="offpage",
        )
        assets: list[LinkableAssetIdea] = []
        for asset in batch.assets:
            title = truncate_at_word(_clean_ws(asset.title), 140)
            if not title:
                continue
            assets.append(
                asset.model_copy(
                    update={
                        "title": title,
                        "summary": _clean_ws(asset.summary)[:600],
                        "why_linkable": _clean_ws(asset.why_linkable)[:600],
                        "outreach_angle": _clean_ws(asset.outreach_angle)[:400],
                        "target_keyword": _clean_ws(asset.target_keyword)[:100],
                        "data_needed": [item.strip() for item in asset.data_needed if item.strip()][:8],
                    }
                )
            )
        if not assets:
            raise ValueError("فهرست ایده‌های بازگشتی خالی بود.")
        return assets[: settings.offpage_max_assets]
    except Exception as exc:
        warnings.append(f"تولید ایده‌های دارایی لینک‌ساز با LLM ناموفق بود؛ از فهرست پیش‌فرض استفاده شد: {exc}")
        log_warning("تولید ایده‌های لینک‌ساز با LLM ناموفق بود؛ فهرست پیش‌فرض فارسی استفاده شد.")
        return _fallback_assets(focus_keyword)[: settings.offpage_max_assets]


# =============================================================================
# Weekly off-page job
# =============================================================================
def run_offpage_job(settings: Settings, focus_keyword: Optional[str] = None) -> OffPageRunResult:
    """Run prospecting -> CRM update -> outreach drafts -> assets -> weekly report."""
    run_at = _now_iso()
    log_agent("offpage", "شروع کار هفتگی سئوی خارج از صفحه: جست‌وجوی فرصت‌های بک‌لینک سفید و دیجیتال‌پی‌آر...")

    discovery = discover_prospects(settings, focus_keyword=focus_keyword)
    warnings: list[str] = list(discovery.warnings)
    log_agent(
        "offpage",
        f"{len(discovery.prospects)} فرصت کاندید از {len(discovery.queries)} عبارت جست‌وجو کشف شد "
        f"(رقبای تحلیل‌شده: {'، '.join(discovery.competitor_domains) or '—'}).",
    )

    path = crm_path(settings)
    existing = load_crm(path)
    merged, new_ids = upsert_prospects(existing, discovery.prospects, run_at)
    log_agent("offpage", f"CRM به‌روز شد: {len(new_ids)} فرصت جدید | مجموع {len(merged)} فرصت در {path.name}.")

    # Drafts: only for active prospects (new/drafted) that have no message yet.
    eligible = sorted(
        (p for p in merged if p.status in ("new", "drafted") and not p.outreach_message.strip()),
        key=lambda p: (-p.priority_score, p.domain),
    )[: max(1, settings.offpage_max_drafts)]
    drafts = _generate_outreach_drafts(eligible, settings, warnings)
    drafts_written = apply_outreach_drafts(merged, drafts, settings)
    log_agent("offpage", f"{drafts_written} پیام پیش‌نویس فارسی شخصی‌سازی‌شده برای ارسال دستی آماده شد.")

    assets = _generate_linkable_assets(settings, focus_keyword, warnings)
    log_agent("offpage", f"{len(assets)} ایدهٔ دارایی لینک‌ساز تولید شد: " + " | ".join(a.title for a in assets[:3]))

    save_crm(path, merged)
    run_info: dict[str, Any] = {
        "run_at": run_at,
        "new_count": len(new_ids),
        "focus_keyword": focus_keyword or "",
        "queries": discovery.queries,
        "warnings": warnings,
    }
    report_text = build_action_plan_markdown(merged, assets, settings, run_info)
    reports_dir = settings.ensure_reports_dir()
    report_path = reports_dir / "offpage_action_plan.md"
    report_path.write_text(report_text, encoding="utf-8")
    archive_dir = reports_dir / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    archive_path = archive_dir / f"offpage_action_plan_{datetime.now().strftime('%Y-%m-%d')}.md"
    archive_path.write_text(report_text, encoding="utf-8")

    log_agent("offpage", f"گزارش هفتگی نوشته شد: {report_path} — این فایل را هر هفته مرور کنید.")
    log_agent("offpage", f"آرشیو گزارش: {archive_path}")
    log_agent("offpage", f"فایل CRM: {path}")
    log_agent(
        "offpage",
        "یادآوری: پیام‌ها فقط پیش‌نویس هستند و باید دستی ارسال شوند؛ هیچ لینک فالویی خریده نمی‌شود و هیچ پیامی خودکار فرستاده نمی‌شود.",
    )

    return OffPageRunResult(
        run_at=run_at,
        crm_path=str(path),
        report_path=str(report_path),
        archive_path=str(archive_path),
        discovered_count=len(discovery.prospects),
        new_count=len(new_ids),
        total_in_crm=len(merged),
        drafts_generated=drafts_written,
        assets_generated=len(assets),
        queries=discovery.queries,
        assets=assets,
        warnings=warnings,
    )


# =============================================================================
# Syndication pack (Virgool + Pinterest) for deployed pages
# =============================================================================
def is_syndication_eligible(page: Optional[PageContext]) -> bool:
    """Syndication runs for blog posts and category pages (product pages excluded)."""
    if page is None:
        return False
    return page.cms_entity == "post" or page.page_type == "category"


def _source_kind(page: Optional[PageContext]) -> str:
    if page is not None and page.cms_entity == "post":
        return "blog_post"
    if page is not None and page.page_type == "category":
        return "category"
    return "other"


def _source_kind_label(kind: str) -> str:
    return {"blog_post": "مقالهٔ وبلاگ", "category": "صفحهٔ دسته‌بندی", "other": "صفحه"}.get(kind, "صفحه")


def _canonical(url: str) -> str:
    return (url or "").strip().split("#", 1)[0]


def _default_tags(keyword: str, brand: str) -> list[str]:
    tokens = [token for token in keyword.replace("خرید", " ").split() if len(token) >= 3]
    return unique_preserve_order(tokens + ["مد و پوشاک", "پوشاک زنانه", brand, keyword])[:5]


def _fallback_syndication(state: GraphState, settings: Settings) -> SyndicationDraft:
    """Deterministic canonical-safe pack used when the LLM is unavailable."""
    draft: DraftContent = state["draft_content"]
    page = state.get("page_data")
    keyword = state["keyword"]
    canonical = _canonical(state["target_url"])
    brand = settings.site_name

    title = truncate_at_word(f"{keyword}؛ نکته‌هایی که قبل از خرید باید بدانید", 80)
    excerpt = truncate_at_word(_clean_ws(draft.intro or draft.meta_description), 200)
    key_points = [f"- {heading}" for heading in draft.headings()[:3]]
    if draft.faq:
        key_points.append(f"- پاسخ کوتاه به پرسش «{draft.faq[0].question}»")
    body = "\n\n".join(
        [
            _clean_ws(draft.intro or draft.meta_description),
            "## نکته‌های کلیدی",
            "\n".join(key_points) if key_points else "- انتخاب سایز و جنس پارچه را جدی بگیرید.",
            "## جمع‌بندی",
            f"این مطلب خلاصه‌ای از راهنمای کامل «{draft.h1}» در {brand} است. "
            f"برای خواندن جزئیات، تصاویر و راهنمای سایز، نسخهٔ کامل را در [{brand}]({canonical}) بخوانید.",
        ]
    )
    tags = _default_tags(keyword, brand)

    images = [image.src for image in (page.images if page else [])]
    pin_count = max(1, min(3, settings.offpage_pinterest_pins))
    pin_titles = [
        draft.h1,
        f"راهنمای {keyword}",
        f"{keyword} | {brand}",
    ]
    description = truncate_at_word(
        f"{draft.meta_description} راهنمای کامل و به‌روز را در {brand} بخوانید.",
        450,
    )
    pins = [
        PinterestPinDraft(
            title=truncate_at_word(pin_titles[index % len(pin_titles)], 100),
            description=description,
            image_url=images[index % len(images)] if images else "",
            alt_text=truncate_at_word(draft.h1, 125),
            board_suggestion="پوشاک زنانه",
        )
        for index in range(pin_count)
    ]
    return SyndicationDraft(
        virgool={"title": title, "excerpt": excerpt, "body_markdown": body, "tags": tags},  # type: ignore[arg-type]
        pinterest_pins=pins,
    )


def generate_syndication_pack(
    state: GraphState,
    settings: Settings,
    mode: Literal["published", "dry_run_preview"] = "dry_run_preview",
) -> SyndicationPack:
    """Build a canonical-safe Virgool summary post + Pinterest pins for a page."""
    draft: Optional[DraftContent] = state.get("draft_content")
    target_url = (state.get("target_url") or "").strip()
    if draft is None or not target_url:
        raise ValueError("برای ساخت بستهٔ سندیکیشن، پیش‌نویس محتوا و آدرس صفحهٔ هدف لازم است.")

    page = state.get("page_data")
    keyword = state["keyword"]
    kind = _source_kind(page)
    canonical = _canonical(target_url)
    brand = settings.site_name

    images = page.images if page else []
    allowed_images = [image.src for image in images]
    payload = {
        "source_kind": _source_kind_label(kind),
        "canonical_url": canonical,
        "keyword": keyword,
        "title": draft.h1,
        "meta_title": draft.meta_title,
        "meta_description": draft.meta_description,
        "intro": draft.intro,
        "body_excerpt": draft.category_description[:1600],
        "sizing_excerpt": draft.sizing_and_fabric_tips[:600],
        "headings": draft.headings()[:10],
        "faq_questions": [item.question for item in draft.faq[:5]],
        "images": [{"src": image.src, "alt": image.alt, "filename": image.filename} for image in images[:10]],
        "site_name": brand,
        "site_domain": settings.site_domain,
        "pinterest_pin_count": settings.offpage_pinterest_pins,
    }
    user_prompt = (
        f"## صفحهٔ منتشرشده ({_source_kind_label(kind)})\n" + to_json(payload, max_chars=14000) + "\n\n"
        "## وظیفه\nبستهٔ سندیکیشن را بساز: یک پست خلاصهٔ ویرگول (canonical-safe با لینک متنی به canonical_url) و "
        f"{settings.offpage_pinterest_pins} پین متنوع پینترست. image_url را فقط از images بردار. خروجی SyndicationDraft و کاملاً فارسی."
    )
    system_prompt = SYSTEM_PROMPT_SYNDICATION.replace("{pinterest_pin_count}", str(max(1, settings.offpage_pinterest_pins)))

    try:
        log_agent("offpage", f"ساخت بستهٔ سندیکیشن ویرگول/پینترست برای «{draft.h1}»...")
        llm_draft = invoke_structured(
            settings,
            SyndicationDraft,
            system_prompt,
            user_prompt,
            temperature=0.7,
            agent_name="offpage",
        )
        if not llm_draft.virgool.body_markdown.strip():
            raise ValueError("متن ویرگول خالی بود.")
    except Exception as exc:
        log_warning(f"تولید بستهٔ سندیکیشن با LLM ناموفق بود؛ نسخهٔ استاندارد فارسی ساخته شد: {exc}")
        llm_draft = _fallback_syndication(state, settings)

    # --- Virgool (canonical-safe) ------------------------------------------
    virgool_title = truncate_at_word(_clean_ws(llm_draft.virgool.title) or draft.h1, 80)
    virgool_excerpt = truncate_at_word(
        _clean_ws(llm_draft.virgool.excerpt) or _clean_ws(draft.intro or draft.meta_description),
        200,
    )
    body = llm_draft.virgool.body_markdown.strip()
    if len(body) < 120:  # too thin: never publish an empty summary
        body = _fallback_syndication(state, settings).virgool.body_markdown
    if canonical not in body:
        body = body.rstrip() + f"\n\n---\nمنبع و نسخهٔ کامل: [{brand}]({canonical})\n"
    canonical_note = (
        f"این پست یک خلاصهٔ بازنویسی‌شده است و نسخهٔ کامل و منبع اصلی در {canonical} منتشر شده است. "
        "متن کامل مقاله را در ویرگول بازنشر نکنید و لینک به نسخهٔ اصلی را حفظ کنید."
    )
    tags = unique_preserve_order(
        [normalize_persian(str(tag)).strip().lstrip("#") for tag in llm_draft.virgool.tags if str(tag).strip()]
    )
    if len(tags) < 3:
        tags = unique_preserve_order(tags + _default_tags(keyword, brand))
    tags = [tag for tag in tags if tag][:6]

    # --- Pinterest pins -----------------------------------------------------
    raw_pins: list[PinterestPinDraft] = list(llm_draft.pinterest_pins)
    if not raw_pins:
        raw_pins = _fallback_syndication(state, settings).pinterest_pins
    pins: list[PinterestPin] = []
    for index, pin in enumerate(raw_pins[: max(1, settings.offpage_pinterest_pins)]):
        title = truncate_at_word(_clean_ws(pin.title) or draft.h1, 100)
        description = truncate_at_word(
            _clean_ws(pin.description) or _clean_ws(draft.meta_description) or draft.intro,
            500,
        )
        image_url = pin.image_url.strip()
        if image_url and image_url not in allowed_images:
            image_url = ""  # never use an image URL that is not on the page
        if not image_url and allowed_images:
            image_url = allowed_images[index % len(allowed_images)]
        alt_text = truncate_at_word(_clean_ws(pin.alt_text) or title, 125)
        board = _clean_ws(pin.board_suggestion) or "پوشاک زنانه"
        pins.append(
            PinterestPin(
                title=title,
                description=description,
                image_url=image_url,
                destination_url=canonical,
                alt_text=alt_text,
                board_suggestion=board,
            )
        )

    compliance_notes = [
        "پست ویرگول باید به‌صورت خلاصه، با ذکر منبع و لینک به نسخهٔ اصلی منتشر شود تا محتوای تکراری ایجاد نشود.",
        "همهٔ پین‌ها به آدرس اصلی صفحه (canonical) لینک می‌شوند؛ فقط از تصاویر واقعی همین صفحه استفاده کنید.",
        "این بسته پیش‌نویس است؛ انتشار آن در ویرگول و پینترست باید دستی و توسط صاحب سایت انجام شود.",
    ]
    if mode == "dry_run_preview":
        compliance_notes.append(
            "حالت DRY_RUN: صفحه هنوز در CMS منتشر نشده است؛ این بسته پیش‌نمایش است و پس از انتشار واقعی استفاده کنید."
        )

    return SyndicationPack(
        source_url=canonical,
        source_title=draft.h1,
        source_kind=kind,  # type: ignore[arg-type]
        mode=mode,
        generated_at=_now_iso(),
        canonical_url=canonical,
        virgool=VirgoolPost(
            title=virgool_title,
            excerpt=virgool_excerpt,
            body_markdown=body,
            tags=tags,
            canonical_url=canonical,
            canonical_note=canonical_note,
        ),
        pinterest_pins=pins,
        compliance_notes=compliance_notes,
    )


def syndication_pack_markdown(pack: SyndicationPack) -> str:
    """Render the syndication pack as a Persian Markdown file for manual publishing."""
    mode_label = (
        "آمادهٔ انتشار (صفحه در CMS منتشر شده)"
        if pack.mode == "published"
        else "پیش‌نمایش DRY_RUN — پس از انتشار واقعی صفحه استفاده کنید"
    )
    lines: list[str] = [
        "# بستهٔ سندیکیشن محتوا (ویرگول و پینترست) — فشن پوش",
        "",
        f"- **منبع:** [{pack.source_title}]({pack.source_url})",
        f"- **نوع صفحه:** {_source_kind_label(pack.source_kind)}",
        f"- **آدرس اصلی (canonical):** {pack.canonical_url}",
        f"- **وضعیت:** {mode_label}",
        f"- **تاریخ تولید:** {pack.generated_at}",
        "",
        "> این بسته فقط پیش‌نویس است. انتشار در ویرگول و پینترست دستی انجام می‌شود.",
        "",
        "## ۱) پست خلاصه برای ویرگول",
        "",
        f"**عنوان:** {pack.virgool.title}",
        "",
        f"**خلاصه (excerpt):** {pack.virgool.excerpt}",
        "",
        "**برچسب‌ها:** " + ("، ".join(pack.virgool.tags) if pack.virgool.tags else "—"),
        "",
        f"**یادداشت canonical:** {pack.virgool.canonical_note}",
        "",
        "**متن آمادهٔ کپی (Markdown):**",
        "",
        "```markdown",
        pack.virgool.body_markdown.strip(),
        "```",
        "",
        "## ۲) پین‌های پینترست",
        "",
    ]
    if pack.pinterest_pins:
        for index, pin in enumerate(pack.pinterest_pins, start=1):
            lines.extend(
                [
                    f"### پین {index}",
                    "",
                    f"- **عنوان:** {pin.title}",
                    f"- **توضیحات:** {pin.description}",
                    f"- **آدرس تصویر:** {pin.image_url or '— (تصویر شاخص را از صفحه انتخاب کنید)'}",
                    f"- **لینک مقصد:** {pin.destination_url}",
                    f"- **متن جایگزین (alt):** {pin.alt_text or '—'}",
                    f"- **بورد پیشنهادی:** {pin.board_suggestion or '—'}",
                    "",
                ]
            )
    else:
        lines.extend(["- پینی تولید نشد.", ""])
    lines.append("## ۳) نکات ایمنی و سئو")
    lines.append("")
    for note in pack.compliance_notes:
        lines.append(f"- {note}")
    lines.append("")
    return "\n".join(lines)


def save_syndication_pack(pack: SyndicationPack, output_dir: Path | str) -> tuple[Path, Path]:
    """Write `syndication_pack.json` and `syndication_pack.md` into an output folder."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    json_path = out / "syndication_pack.json"
    md_path = out / "syndication_pack.md"
    json_path.write_text(json.dumps(pack.model_dump(), ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(syndication_pack_markdown(pack), encoding="utf-8")
    return json_path, md_path
