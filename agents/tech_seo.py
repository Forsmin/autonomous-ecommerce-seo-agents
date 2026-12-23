"""Technical & Schema SEO Agent (`tech_seo`).

Generates `schema.org` JSON-LD (Product / CollectionPage / FAQPage /
BreadcrumbList), image ALT suggestions, and internal-link anchors. The LLM
supplies semantic fields; the JSON-LD is assembled deterministically in code
so that required structure and URLs are always valid.
"""

from __future__ import annotations

from typing import Any, Optional
from urllib.parse import urlparse

from config.logging import log_agent
from config.settings import Settings
from state.graph_state import (
    BreadcrumbItem,
    DraftContent,
    FAQItem,
    GraphState,
    ImageAltSuggestion,
    InternalLink,
    PageContext,
    SEOBrief,
    TechnicalSEOOutput,
)
from tools.llm import invoke_structured
from tools.prompt_utils import draft_digest, format_feedback, page_digest, to_json
from tools.text_utils import (
    first_sentences,
    normalize_for_match,
    safe_slug,
    truncate_at_word,
)


SYSTEM_PROMPT = """تو «مهندس SEO فنی و دادهٔ ساختاریافته» برای فروشگاه اینترنتی پوشاک «فشن پوش» (FashionPoosh) هستی.
وظیفهٔ تو تولید خروجی ساختاریافتهٔ TechnicalSEOOutput است: فیلدهای اسکیمای محصول یا دسته، پرسش‌های متداول نهایی، مسیر راهنما (breadcrumb)، متن جایگزین تصاویر (alt) و لینک‌های داخلی.

قواعد اسکیما:
۱. برای «صفحهٔ محصول» فیلد product_schema را پر کن و collection_page_schema را خالی بگذار:
   - name: نام واقعی محصول (از دادهٔ صفحه یا H1)؛ description: خلاصهٔ طبیعی و دقیق محصول در ۱ تا ۳ جمله (حداکثر ۳۰۰ نویسه) از متن پیش‌نویس؛
   - material: جنس پارچه (اگر در ویژگی‌های صفحه بود)، color: رنگ، sizes: فهرست سایزها، category: دستهٔ محصول؛
   - sku: از دادهٔ صفحه (اگر بود)، price: فقط اگر در دادهٔ صفحه قیمت هست (همان عدد، بدون تغییر)، currency: همان واحد پول صفحه؛
   - availability: InStock مگر اینکه دادهٔ صفحه خلافش را بگوید؛ condition: NewCondition؛ brand: «فشن پوش»؛
   - images: همان آدرس‌های تصاویر صفحه (حداکثر ۶ مورد). هیچ آدرس تصویر یا قیمتی از خودت نساز.
۲. برای «صفحهٔ دسته‌بندی» فیلد collection_page_schema را پر کن (name: H1، description: توضیحات متای نهایی) و product_schema را خالی بگذار.
۳. برای «صفحهٔ برگه» هر دو را خالی بگذار.
۴. faq_items: پرسش‌های پیش‌نویس را بازبینی و نهایی کن. پرسش‌ها طبیعی و پاسخ‌ها دقیق و ۲ تا ۳ جمله باشند. اگر پرسش‌های پیش‌نویس خوب‌اند، همان‌ها را با پاسخ‌های نهایی برگردان. تعداد را کمتر از پیش‌نویس نکن.
۵. breadcrumbs: از «خانه» با آدرس صفحهٔ اصلی سایت شروع کن؛ سپس مسیر منطقی (دستهٔ والد ← ... ← صفحهٔ فعلی). نام هر سطح را فارسی و کوتاه بنویس. آدرس‌ها می‌توانند نسبی (مثل /product-category/...) یا مطلق باشند. حداکثر ۵ سطح.

قواعد تصاویر (image_alts):
۶. برای *هر* تصویر ورودی در page.images یک پیشنهاد بده: image_url دقیقاً همان src ورودی باشد.
۷. متن alt بین ۵ تا ۱۲ کلمه، توصیفی و طبیعی: نام محصول/دسته + رنگ یا ویژگی + کلیدواژهٔ اصلی یا بخشی طبیعی از آن. از «عکس»، «تصویر»، «بهترین» و تکرار پشت‌سرهم کلیدواژه پرهیز کن. حداکثر ۱۲۵ نویسه.
۸. اگر alt فعلی مناسب است، نسخهٔ بهبودیافته را با rationale کوتاه بده.

قواعد لینک داخلی (internal_links):
۹. ۲ تا ۵ لینک داخلی به صفحات مرتبط پیشنهاد بده: دسته‌های هم‌خانواده، راهنمای سایز، محصولات مکمل یا ست‌ها. انکرتکست توصیفی و کوتاه (۲ تا ۵ کلمه) باشد و آدرس با / شروع شود یا از related_links صفحه گرفته شود. لینک به خود صفحه، لینک تکراری یا آدرس ساختگی نامرتبط نده.
۱۰. placement: محل طبیعی قرارگیری لینک در متن (مثلاً «پاراگراف معرفی» یا «بخش راهنمای سایز») و rationale: دلیل کوتاه.

قواعد کلی:
۱۱. notes: نکات فنی برای تیم پیاده‌سازی یا بازبین انسانی (مثلاً لینک‌هایی که باید دستی بررسی شوند).
۱۲. همهٔ مقادیر متنی فارسی است. اگر بازخورد منتقد داده شده، نکات مربوط به اسکیما، تصاویر، FAQ و لینک‌ها را کامل اصلاح کن.
"""


def _now_origin(target_url: str, fallback_root: str) -> str:
    parsed = urlparse(target_url)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return fallback_root.rstrip("/")


def _abs_url(raw: Optional[str], origin: str) -> str:
    value = (raw or "").strip()
    if not value:
        return origin.rstrip("/") + "/"
    if value.startswith(("http://", "https://")):
        return value
    if value.startswith("//"):
        return "https:" + value
    if not value.startswith("/"):
        value = "/" + value
    return origin.rstrip("/") + value


def _clean_price(price: float) -> int | float:
    numeric = float(price)
    return int(numeric) if numeric.is_integer() else round(numeric, 2)


def _build_breadcrumbs(
    tech: TechnicalSEOOutput,
    draft: DraftContent,
    target_url: str,
    origin: str,
) -> list[BreadcrumbItem]:
    home = BreadcrumbItem(name="خانه", url=origin.rstrip("/") + "/")
    target_abs = _abs_url(target_url, origin)
    crumbs: list[BreadcrumbItem] = []

    for item in tech.breadcrumbs:
        name = item.name.strip()
        if not name:
            continue
        crumbs.append(BreadcrumbItem(name=name, url=_abs_url(item.url or "/", origin)))

    home_keys = {"خانه", "صفحه اصلی", "صفحهٔ اصلی", "فشن پوش", "فروشگاه"}
    if crumbs and normalize_for_match(crumbs[0].name) in home_keys:
        crumbs[0] = home
    else:
        crumbs.insert(0, home)

    if len(crumbs) == 1:
        crumbs.append(BreadcrumbItem(name=draft.h1, url=target_abs))
    elif _abs_url(crumbs[-1].url, origin).rstrip("/") != target_abs.rstrip("/"):
        crumbs.append(BreadcrumbItem(name=draft.h1, url=target_abs))
    else:
        crumbs[-1] = BreadcrumbItem(name=crumbs[-1].name or draft.h1, url=target_abs)

    return crumbs[:5]


def _merge_image_alts(
    page: Optional[PageContext],
    draft: DraftContent,
    tech: TechnicalSEOOutput,
    keyword: str,
    settings: Settings,
) -> list[ImageAltSuggestion]:
    if not page or not page.images:
        return []
    by_url = {item.image_url.strip(): item for item in tech.image_alts}
    base_name = page.name or draft.h1
    fallback_alt = truncate_at_word(f"{base_name} – {keyword}", settings.max_image_alt_chars)
    merged: list[ImageAltSuggestion] = []
    for image in page.images:
        found = by_url.get(image.src.strip())
        if found and found.suggested_alt.strip():
            alt = truncate_at_word(found.suggested_alt, settings.max_image_alt_chars)
            merged.append(
                ImageAltSuggestion(
                    image_url=image.src,
                    current_alt=image.alt,
                    suggested_alt=alt,
                    rationale=found.rationale,
                )
            )
        else:
            merged.append(
                ImageAltSuggestion(
                    image_url=image.src,
                    current_alt=image.alt,
                    suggested_alt=fallback_alt,
                    rationale="پیشنهاد خودکار: مدل برای این تصویر alt نداد.",
                )
            )
    return merged


def _normalize_internal_links(
    tech: TechnicalSEOOutput,
    target_url: str,
    keyword: str,
    existing_links: Optional[list[InternalLink]] = None,
) -> list[InternalLink]:
    links: list[InternalLink] = []
    seen: set[str] = set()
    # Graph-driven contextual links (injected by internal_linker) come first.
    for link in list(existing_links or []) + list(tech.internal_links):
        anchor = link.anchor_text.strip()
        target = link.target_url.strip()
        if not anchor or not target or target.startswith("#") or target.startswith("mailto:") or target.startswith("tel:"):
            continue
        if not target.startswith(("http://", "https://", "/")):
            target = "/" + target.lstrip("/")
        if target.rstrip("/") == target_url.rstrip("/"):
            continue
        if target in seen:
            continue
        seen.add(target)
        links.append(link.model_copy(update={"anchor_text": anchor, "target_url": target}))
    return links[:6]


def _resolve_faq(draft: DraftContent, tech: TechnicalSEOOutput) -> list[FAQItem]:
    tech_faq = [item for item in tech.faq_items if item.question.strip() and item.answer.strip()]
    if tech_faq and len(tech_faq) >= len(draft.faq):
        return tech_faq
    return list(draft.faq)


def assemble_jsonld(
    *,
    page: Optional[PageContext],
    draft: DraftContent,
    tech: TechnicalSEOOutput,
    faq: list[FAQItem],
    breadcrumbs: list[BreadcrumbItem],
    target_url: str,
    origin: str,
    keyword: str,
    settings: Settings,
) -> dict[str, Any]:
    """Deterministically build a single JSON-LD graph (also unit-checked by validator)."""
    nodes: list[dict[str, Any]] = []
    page_type = page.page_type if page else "unknown"
    url = _abs_url(page.url if page else target_url, origin)
    website = {"@type": "WebSite", "name": settings.site_name, "url": origin.rstrip("/") + "/"}

    if page_type == "product":
        src = tech.product_schema
        product: dict[str, Any] = {
            "@type": "Product",
            "@id": url + "#product",
            "name": (src.name.strip() if src and src.name.strip() else (page.name if page and page.name else draft.h1)),
            "description": (
                src.description.strip()
                if src and src.description.strip()
                else (first_sentences(draft.intro, 2) or draft.meta_description)
            ),
            "brand": {
                "@type": "Brand",
                "name": (src.brand.strip() if src and src.brand.strip() else settings.site_name),
            },
            "url": url,
        }

        images: list[str] = []
        if src and src.images:
            images = [image.strip() for image in src.images if isinstance(image, str) and image.strip()]
        if not images and page and page.images:
            images = [image.src for image in page.images]
        images = [_abs_url(image, origin) for image in images]
        images = [img for img in images if img.startswith(("http://", "https://"))]
        if images:
            product["image"] = images[:8]

        sku = (src.sku.strip() if src and src.sku and src.sku.strip() else None) or (page.sku if page else None)
        if sku:
            product["sku"] = str(sku)
        if src:
            if src.material and src.material.strip():
                product["material"] = src.material.strip()
            if src.color and src.color.strip():
                product["color"] = src.color.strip()
            sizes = [size.strip() for size in src.sizes if size and size.strip()]
            if sizes:
                product["size"] = sizes
        category = (src.category.strip() if src and src.category and src.category.strip() else None) or (
            "، ".join(page.categories) if page and page.categories else None
        )
        if category:
            product["category"] = category

        price: Optional[float] = None
        if src and src.price is not None:
            price = src.price
        elif page and page.price is not None:
            price = page.price
        currency = (
            (src.currency.strip() if src and src.currency and src.currency.strip() else None)
            or (page.currency if page else None)
            or settings.store_currency
        )
        if price is not None:
            product["offers"] = {
                "@type": "Offer",
                "url": url,
                "price": _clean_price(price),
                "priceCurrency": currency,
                "availability": f"https://schema.org/{(src.availability if src else 'InStock')}",
                "itemCondition": f"https://schema.org/{(src.condition if src else 'NewCondition')}",
                "seller": {"@type": "Organization", "name": settings.site_name},
            }
        nodes.append(product)

    elif page_type == "category":
        src_col = tech.collection_page_schema
        nodes.append(
            {
                "@type": "CollectionPage",
                "@id": url + "#collection",
                "name": (src_col.name.strip() if src_col and src_col.name.strip() else draft.h1),
                "description": (
                    src_col.description.strip()
                    if src_col and src_col.description.strip()
                    else draft.meta_description
                ),
                "url": url,
                "isPartOf": website,
            }
        )
    else:
        nodes.append(
            {
                "@type": "WebPage",
                "@id": url + "#webpage",
                "name": draft.h1,
                "description": draft.meta_description,
                "url": url,
                "isPartOf": website,
            }
        )

    if faq:
        nodes.append(
            {
                "@type": "FAQPage",
                "@id": url + "#faq",
                "mainEntity": [
                    {
                        "@type": "Question",
                        "name": item.question,
                        "acceptedAnswer": {"@type": "Answer", "text": item.answer},
                    }
                    for item in faq
                ],
            }
        )

    nodes.append(
        {
            "@type": "BreadcrumbList",
            "@id": url + "#breadcrumb",
            "itemListElement": [
                {
                    "@type": "ListItem",
                    "position": index,
                    "name": crumb.name,
                    "item": _abs_url(crumb.url, origin),
                }
                for index, crumb in enumerate(breadcrumbs, start=1)
            ],
        }
    )

    return {"@context": "https://schema.org", "@graph": nodes}


def _build_user_prompt(
    keyword: str,
    target_url: str,
    page: Optional[PageContext],
    draft: DraftContent,
    brief: Optional[SEOBrief],
    feedback: list[str],
    revision: int,
    settings: Settings,
) -> str:
    sections = [
        "## اطلاعات پایه",
        f"- کلیدواژهٔ اصلی: «{keyword}»\n- آدرس صفحهٔ هدف: {target_url}\n- نوع صفحه: {page.page_type if page else 'unknown'}\n"
        f"- دامنهٔ سایت: {settings.site_domain}\n- نام برند: {settings.site_name}\n- واحد پول پیش‌فرض: {page.currency if page else settings.store_currency}\n"
        f"- تلاش: {revision + 1}",
        "## اطلاعات صفحه (منبع حقیقت برای قیمت، تصاویر و ویژگی‌ها)\n" + to_json(page_digest(page)),
        "## پیش‌نویس نهایی کپی‌رایتر\n"
        + to_json(
            {
                "h1": draft.h1,
                "meta_title": draft.meta_title,
                "meta_description": draft.meta_description,
                "intro": draft.intro,
                "headings": [line for line in draft.category_description.splitlines() if line.strip().startswith("#")],
                "faq": [item.model_dump() for item in draft.faq],
                "sizing_and_fabric_tips_excerpt": draft.sizing_and_fabric_tips[:600],
            }
        ),
    ]
    if brief is not None:
        sections.append(
            "## خلاصهٔ بریف\n"
            + to_json(
                {
                    "secondary_keywords": brief.secondary_keywords,
                    "internal_link_ideas": brief.internal_link_ideas,
                    "image_alt_guidance": brief.image_alt_guidance,
                }
            )
        )
    if feedback:
        sections.append("## بازخورد منتقد (نکات فنی را کامل اصلاح کن)\n" + format_feedback(feedback))
    sections.append(
        "## وظیفه\nخروجی TechnicalSEOOutput را تولید کن: "
        "اسکیمای صفحهٔ مناسب، FAQ نهایی، breadcrumbs، image_alts برای همهٔ تصاویر صفحه و internal_links."
    )
    return "\n\n".join(sections)


def run_tech_seo(state: GraphState, settings: Settings) -> dict[str, Any]:
    """LangGraph node: build JSON-LD, image ALTs and internal links."""
    draft = state.get("draft_content")
    if draft is None:
        raise RuntimeError("پیش‌نویس محتوا در وضعیت موجود نیست؛ ایجنت کپی‌رایتر باید ابتدا اجرا شود.")
    page = state.get("page_data")
    brief = state.get("seo_brief")
    keyword = state["keyword"]
    target_url = state["target_url"]
    revision = state.get("revision_count", 0)
    feedback = state.get("revision_feedback") or []

    existing_links = list(state.get("internal_links") or [])
    log_agent("tech_seo", f"تولید دادهٔ ساختاریافته و بهینه‌سازی فنی (تلاش {revision + 1})...")
    user_prompt = _build_user_prompt(keyword, target_url, page, draft, brief, feedback, revision, settings)
    tech = invoke_structured(
        settings,
        TechnicalSEOOutput,
        SYSTEM_PROMPT,
        user_prompt,
        temperature=settings.llm_temperature_tech,
        agent_name="tech_seo",
    )

    origin = _now_origin(target_url, settings.site_root)
    faq = _resolve_faq(draft, tech)
    image_alts = _merge_image_alts(page, draft, tech, keyword, settings)
    internal_links = _normalize_internal_links(tech, target_url, keyword, existing_links=existing_links)
    breadcrumbs = _build_breadcrumbs(tech, draft, target_url, origin)

    schema_json = assemble_jsonld(
        page=page,
        draft=draft,
        tech=tech,
        faq=faq,
        breadcrumbs=breadcrumbs,
        target_url=target_url,
        origin=origin,
        keyword=keyword,
        settings=settings,
    )

    notes = list(state.get("internal_linker_notes") or []) + [note.strip() for note in tech.notes if note and note.strip()]
    if page and page.images:
        auto_filled = sum(1 for item in image_alts if item.rationale.startswith("پیشنهاد خودکار"))
        if auto_filled:
            notes.append(f"برای {auto_filled} تصویر، alt به‌صورت خودکار جایگزین شد.")
    if page and page.page_type == "product" and page.price is None:
        notes.append("قیمت محصول در دادهٔ صفحه موجود نبود؛ اسکیمای Product بدون offers تولید شد.")

    node_types = [node.get("@type") for node in schema_json.get("@graph", [])]
    log_agent(
        "tech_seo",
        f"JSON-LD ساخته شد: {'، '.join(str(t) for t in node_types)} | تصاویر با alt: {len(image_alts)} | "
        f"لینک داخلی: {len(internal_links)} | سطوح breadcrumb: {len(breadcrumbs)} | FAQ: {len(faq)}",
    )
    if internal_links:
        log_agent(
            "tech_seo",
            "لینک‌های داخلی: " + " | ".join(f"«{link.anchor_text}» ← {link.target_url}" for link in internal_links),
        )
    for suggestion in image_alts[:4]:
        log_agent("tech_seo", f"alt پیشنهادی ({safe_slug(suggestion.image_url, 'image')}): «{suggestion.suggested_alt}»")

    return {
        "schema_json": schema_json,
        "internal_links": internal_links,
        "image_alts": image_alts,
        "tech_seo_notes": notes,
        "warnings": notes if any("قیمت محصول" in note for note in notes) else [],
    }
