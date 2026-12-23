"""Deterministic JSON-LD syntax checks and Persian-aware SEO rule checks.

The critic agent combines these hard checks with the LLM qualitative audit.
Hard failures cap the score below the pass threshold, so the self-correction
loop cannot be fooled by an optimistic model.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

from config.settings import Settings
from state.graph_state import (
    AuditReport,  # noqa: F401  (re-exported for convenience)
    DraftContent,
    FAQItem,
    ImageAltSuggestion,
    InternalLink,
    PageContext,
    RuleCheckResult,
    SEOBrief,
    SEOUpdatePayload,  # noqa: F401
)
from tools.text_utils import (
    contains_keyword,
    count_words,
    extract_markdown_headings,
    has_heading_with_keyword,
    keyword_density_percent,
    keyword_occurrences,
    normalize_for_match,
    tokenize,
)

SUPPORTED_JSONLD_TYPES = {
    "Product",
    "ProductGroup",
    "Offer",
    "AggregateOffer",
    "CollectionPage",
    "SearchResultsPage",
    "WebPage",
    "WebSite",
    "FAQPage",
    "Question",
    "Answer",
    "BreadcrumbList",
    "ListItem",
    "Organization",
    "Brand",
    "ImageObject",
    "Article",
    "ItemList",
}


# =============================================================================
# JSON-LD helpers
# =============================================================================
def _is_http_url(value: Any) -> bool:
    return isinstance(value, str) and bool(re.match(r"^https?://[^\s]+$", value.strip()))


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _node_types(node: dict[str, Any]) -> list[str]:
    raw = node.get("@type")
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, list):
        return [str(v) for v in raw if v]
    return []


def json_ld_graph(schema_json: Any) -> list[dict[str, Any]]:
    """Return the list of JSON-LD nodes from a bundle (`@graph` or single node)."""
    if isinstance(schema_json, str):
        try:
            schema_json = json.loads(schema_json)
        except Exception:
            return []
    if isinstance(schema_json, dict):
        graph = schema_json.get("@graph")
        if isinstance(graph, list):
            return [node for node in graph if isinstance(node, dict)]
        if schema_json.get("@type"):
            return [schema_json]
    if isinstance(schema_json, list):
        return [node for node in schema_json if isinstance(node, dict)]
    return []


def json_ld_types(schema_json: Any) -> list[str]:
    types: list[str] = []
    for node in json_ld_graph(schema_json):
        for t in _node_types(node):
            if t not in types:
                types.append(t)
    return types


def faq_from_schema(schema_json: Any) -> list[FAQItem]:
    """Read FAQ items back from the assembled FAQPage node."""
    items: list[FAQItem] = []
    for node in json_ld_graph(schema_json):
        if "FAQPage" not in _node_types(node):
            continue
        for entity in _as_list(node.get("mainEntity")):
            if not isinstance(entity, dict):
                continue
            question = str(entity.get("name") or "").strip()
            answer_node = entity.get("acceptedAnswer")
            answer = str(answer_node.get("text") or "").strip() if isinstance(answer_node, dict) else ""
            if question and answer:
                items.append(FAQItem(question=question, answer=answer))
    return items


def serialize_json_ld(schema_json: dict[str, Any]) -> str:
    """Serialize JSON-LD for embedding in a `<script>` tag (safe against `</script>`)."""
    raw = json.dumps(schema_json, ensure_ascii=False, indent=2)
    return raw.replace("</", "<\\/")


def validate_json_ld(schema_json: Any) -> list[str]:
    """Validate structure and required fields of every JSON-LD node.

    Returns a list of human-readable Persian error messages (empty = valid).
    """
    errors: list[str] = []
    if schema_json is None:
        return ["JSON-LD تولید نشده است."]

    data = schema_json
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception as exc:
            return [f"سینتکس JSON-LD نامعتبر است: {exc}"]
    if not isinstance(data, (dict, list)):
        return ["JSON-LD باید یک شیء یا آرایهٔ JSON باشد."]

    # Round-trip check guarantees serializability and no NaN.
    try:
        json.dumps(data, ensure_ascii=False, allow_nan=False)
    except Exception as exc:
        errors.append(f"JSON-LD قابل سریالایز شدن نیست: {exc}")

    if isinstance(data, dict):
        context = str(data.get("@context", ""))
        if "schema.org" not in context:
            errors.append("JSON-LD فاقد @context معتبر «https://schema.org» است.")

    nodes = json_ld_graph(data)
    if not nodes:
        return errors + ["JSON-LD هیچ گره‌ای (node) ندارد."]

    for node in nodes:
        types = _node_types(node)
        if not types:
            errors.append("یک گرهٔ JSON-LD فاقد @type است.")
            continue
        for node_type in types:
            if node_type not in SUPPORTED_JSONLD_TYPES:
                errors.append(f"نوع اسکیمای پشتیبانی‌نشده: {node_type}")
            if node_type == "Product":
                errors.extend(_validate_product(node))
            elif node_type == "CollectionPage":
                errors.extend(_validate_collection_page(node))
            elif node_type == "FAQPage":
                errors.extend(_validate_faq_page(node))
            elif node_type == "BreadcrumbList":
                errors.extend(_validate_breadcrumbs(node))
            elif node_type == "Offer":
                errors.extend(_validate_offer(node))
    return errors


def _validate_product(node: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if not str(node.get("name") or "").strip():
        errors.append("Product: فیلد name خالی است.")
    if not str(node.get("description") or "").strip():
        errors.append("Product: فیلد description خالی است.")
    brand = node.get("brand")
    brand_name = brand.get("name") if isinstance(brand, dict) else brand
    if not str(brand_name or "").strip():
        errors.append("Product: فیلد brand.name خالی است.")
    url = node.get("url")
    if url is not None and not _is_http_url(url):
        errors.append("Product: آدرس url باید با http/https شروع شود.")
    images = _as_list(node.get("image"))
    for image in images:
        image_url = image.get("url") if isinstance(image, dict) else image
        if not _is_http_url(image_url):
            errors.append("Product: آدرس تصویر باید یک URL مطلق http/https باشد.")
    offers = node.get("offers")
    if offers is not None:
        offer_nodes = _as_list(offers)
        if not offer_nodes:
            errors.append("Product: فیلد offers خالی است.")
        for offer in offer_nodes:
            if isinstance(offer, dict):
                errors.extend(_validate_offer(offer))
            else:
                errors.append("Product: offers باید شیء Offer باشد.")
    return errors


def _validate_offer(node: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    price = node.get("price")
    if price is None or isinstance(price, bool):
        errors.append("Offer: فیلد price الزامی است.")
    else:
        try:
            numeric = float(str(price))
            if numeric < 0:
                errors.append("Offer: قیمت نمی‌تواند منفی باشد.")
        except (TypeError, ValueError):
            errors.append("Offer: قیمت باید عدد باشد.")
    if not str(node.get("priceCurrency") or "").strip():
        errors.append("Offer: فیلد priceCurrency الزامی است.")
    availability = node.get("availability")
    if availability is not None and not str(availability).startswith("https://schema.org/"):
        errors.append("Offer: availability باید یک URL معتبر schema.org باشد.")
    return errors


def _validate_collection_page(node: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if not str(node.get("name") or "").strip():
        errors.append("CollectionPage: فیلد name خالی است.")
    if not str(node.get("description") or "").strip():
        errors.append("CollectionPage: فیلد description خالی است.")
    if not _is_http_url(node.get("url")):
        errors.append("CollectionPage: فیلد url باید URL مطلق http/https باشد.")
    return errors


def _validate_faq_page(node: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    entities = _as_list(node.get("mainEntity"))
    if not entities:
        return ["FAQPage: فهرست mainEntity خالی است."]
    seen_questions: set[str] = set()
    for entity in entities:
        if not isinstance(entity, dict) or "Question" not in _node_types(entity):
            errors.append("FAQPage: هر عضو mainEntity باید از نوع Question باشد.")
            continue
        name = str(entity.get("name") or "").strip()
        if not name:
            errors.append("FAQPage: متن پرسش خالی است.")
        elif normalize_for_match(name) in seen_questions:
            errors.append(f"FAQPage: پرسش تکراری «{name}».")
        seen_questions.add(normalize_for_match(name))
        answer = entity.get("acceptedAnswer")
        if not isinstance(answer, dict) or "Answer" not in _node_types(answer):
            errors.append(f"FAQPage: پاسخ پرسش «{name}» از نوع Answer نیست.")
            continue
        text = str(answer.get("text") or "").strip()
        if len(text) < 10:
            errors.append(f"FAQPage: متن پاسخ پرسش «{name}» خیلی کوتاه است.")
    return errors


def _validate_breadcrumbs(node: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    items = _as_list(node.get("itemListElement"))
    if not items:
        return ["BreadcrumbList: فهرست itemListElement خالی است."]
    for expected_position, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            errors.append("BreadcrumbList: هر عضو itemListElement باید شیء باشد.")
            continue
        if item.get("position") != expected_position:
            errors.append(f"BreadcrumbList: position مورد انتظار {expected_position} است.")
        if not str(item.get("name") or "").strip():
            errors.append(f"BreadcrumbList: نام آیتم {expected_position} خالی است.")
        if not _is_http_url(item.get("item")):
            errors.append(f"BreadcrumbList: آدرس آیتم «{item.get('name', expected_position)}» باید URL مطلق باشد.")
    return errors


# =============================================================================
# SEO hard checks
# =============================================================================
def run_hard_checks(
    *,
    draft: Optional[DraftContent],
    schema_json: Any,
    keyword: str,
    brief: Optional[SEOBrief],
    page: Optional[PageContext],
    image_alts: list[ImageAltSuggestion],
    internal_links: list[InternalLink],
    faq: list[Any],
    settings: Settings,
) -> RuleCheckResult:
    """Run every deterministic SEO rule and return a `RuleCheckResult`."""
    failures: list[str] = []
    warnings: list[str] = []
    keyword = (keyword or "").strip()

    if draft is None:
        return RuleCheckResult(passed=False, failures=["پیش‌نویس محتوا تولید نشده است."])

    faq = faq or draft.faq
    intro = draft.intro
    body_markdown = "\n".join([draft.category_description, draft.sizing_and_fabric_tips])
    density_text = "\n".join(
        [draft.intro, draft.category_description, draft.sizing_and_fabric_tips] + [item.answer for item in faq]
    )
    density = keyword_density_percent(density_text, keyword)
    occurrences = keyword_occurrences(density_text, keyword)
    body_words = draft.word_count()

    # ---- Meta tags -----------------------------------------------------------
    meta_title = draft.meta_title.strip()
    meta_description = draft.meta_description.strip()
    title_len = len(meta_title)
    desc_len = len(meta_description)

    if not meta_title:
        failures.append("عنوان متا (Meta Title) خالی است.")
    else:
        if title_len > settings.meta_title_max_chars:
            failures.append(
                f"عنوان متا {title_len} نویسه است؛ حداکثر مجاز {settings.meta_title_max_chars} نویسه است."
            )
        if not contains_keyword(meta_title, keyword):
            failures.append("کلیدواژه اصلی در عنوان متا (Meta Title) نیامده است.")
        if title_len < 30:
            warnings.append(f"عنوان متا کوتاه است ({title_len} نویسه)؛ استفاده کامل از ۴۵ تا ۶۰ نویسه توصیه می‌شود.")

    if not meta_description:
        failures.append("توضیحات متا (Meta Description) خالی است.")
    else:
        if desc_len > settings.meta_description_max_chars:
            failures.append(
                f"توضیحات متا {desc_len} نویسه است؛ حداکثر مجاز {settings.meta_description_max_chars} نویسه است."
            )
        if not contains_keyword(meta_description, keyword):
            failures.append("کلیدواژه اصلی در توضیحات متا (Meta Description) نیامده است.")
        if desc_len < 100:
            warnings.append(f"توضیحات متا کوتاه است ({desc_len} نویسه)؛ ۱۲۰ تا ۱۵۵ نویسه توصیه می‌شود.")

    # ---- Keyword placement ---------------------------------------------------
    if not contains_keyword(draft.h1, keyword):
        failures.append("کلیدواژه اصلی در تگ H1 نیامده است.")

    opening_tokens = tokenize(f"{intro} {draft.category_description}")[:100]
    if not contains_keyword(" ".join(opening_tokens), keyword):
        failures.append("کلیدواژه اصلی در ۱۰۰ کلمهٔ اول بدنه نیامده است.")

    headings = extract_markdown_headings(body_markdown)
    if page and page.page_type == "category":
        pass
    elif len(headings) < 2:
        failures.append("ساختار عنوان‌بندی بدنه ناکافی است؛ حداقل دو تیتر H2/H3 لازم است.")
    elif not has_heading_with_keyword(body_markdown, keyword):
        failures.append("کلیدواژه اصلی در هیچ‌یک از تیترهای H2/H3 بدنه نیامده است.")

    # ---- Hard Zero-Risk Guards (Catalog & Cannibalization) -----------------
    try:
        from agents.internal_linker import load_site_index, normalize_url
        _idx = load_site_index(settings)
        _cat_titles = " ".join(str(x.get("title","")) for x in _idx)
        _all_txt = f"{intro} {body_markdown}"
        _banned = ["ساعت مچی","عینک آفتابی","عطر","ادکلن","کفش چرم","دستبند","گردنبند"]
        _found_phantom = [w for w in _banned if w in _all_txt and w.split()[0] not in _cat_titles]
        if _found_phantom:
            failures.append("اشاره به کالای ناموجود در فروشگاه: " + ", ".join(_found_phantom))
        _cur_u = normalize_url(page.url if page else "")
        _kw_norm = normalize_for_match(keyword)
        if _kw_norm and any(normalize_for_match(str(x.get("keyword",""))) == _kw_norm and normalize_url(str(x.get("url",""))) != _cur_u for x in _idx):
            failures.append(f"هم‌پوشانی کلیدواژه (Cannibalization): کلیدواژه «{keyword}» قبلاً برای صفحه دیگری ثبت شده است.")
    except Exception:
        pass

    # ---- Keyword density -----------------------------------------------------
    if occurrences == 0:
        failures.append("کلیدواژه اصلی در متن بدنه اصلاً تکرار نشده است.")
    elif density > settings.max_keyword_density:
        failures.append(
            f"تراکم کلیدواژه {density}٪ است و از سقف {settings.max_keyword_density}٪ بیشتر است (پرکردن مصنوعی کلیدواژه)."
        )
    elif density < settings.min_keyword_density:
        failures.append(
            f"تراکم کلیدواژه {density}٪ است و از حداقل {settings.min_keyword_density}٪ کمتر است؛ تکرار طبیعی بیشتری لازم است."
        )

    # ---- Content completeness ------------------------------------------------
    recommended_words = brief.recommended_word_count if brief else 600
    min_words = 45 if (page and page.page_type == "category") else max(150, int(recommended_words * settings.completeness_min_ratio))
    if body_words < min_words:
        failures.append(
            f"تعداد کلمات بدنه ({body_words}) کمتر از حداقل لازم ({min_words} کلمه) برای پوشش محتوای رقبا است."
        )
    elif body_words < recommended_words:
        warnings.append(
            f"طول محتوا ({body_words} کلمه) کمتر از مقدار توصیه‌شدهٔ بریف ({recommended_words} کلمه) است."
        )

    if brief:
        draft_text_for_coverage = normalize_for_match(
            " ".join(
                [draft.meta_title, draft.meta_description, draft.h1, draft.intro, draft.category_description, draft.sizing_and_fabric_tips]
                + [f"{item.question} {item.answer}" for item in faq]
            )
        )
        uncovered_high = []
        for gap in brief.content_gaps:
            if gap.priority != "high":
                continue
            gap_tokens = [t for t in tokenize(gap.topic) if len(t) >= 4]
            if gap_tokens and not any(token in draft_text_for_coverage for token in gap_tokens):
                uncovered_high.append(gap.topic)
        if uncovered_high:
            warnings.append("این شکاف‌های محتوایی با اولویت بالا در پیش‌نویس پوشش داده نشده‌اند: " + "، ".join(uncovered_high[:3]))

    # ---- FAQ -----------------------------------------------------------------
    faq_count = len(faq)
    if faq_count < settings.min_faq_items:
        failures.append(f"تعداد پرسش‌های متداول ({faq_count}) کمتر از حداقل {settings.min_faq_items} است.")
    seen_questions: set[str] = set()
    for index, item in enumerate(faq, start=1):
        question = item.question.strip()
        answer = item.answer.strip()
        if not question or not answer:
            failures.append(f"پرسش متداول شمارهٔ {index} پرسش یا پاسخ خالی دارد.")
            continue
        if len(answer) < 20:
            failures.append(f"پاسخ پرسش متداول «{question}» خیلی کوتاه است.")
        key = normalize_for_match(question)
        if key in seen_questions:
            failures.append(f"پرسش متداول تکراری: «{question}»")
        seen_questions.add(key)

    # ---- JSON-LD -------------------------------------------------------------
    schema_errors = validate_json_ld(schema_json)
    types = json_ld_types(schema_json)
    required_type_errors: list[str] = []
    page_type = page.page_type if page else "unknown"
    if page_type == "product":
        if "Product" not in types:
            required_type_errors.append("برای صفحه محصول، اسکیمای Product الزامی است.")
    elif page_type == "category":
        if "CollectionPage" not in types:
            required_type_errors.append("برای صفحه دسته‌بندی، اسکیمای CollectionPage الزامی است.")
    else:
        if not any(t in types for t in ("Product", "CollectionPage", "WebPage")):
            required_type_errors.append("یکی از اسکیماهای Product، CollectionPage یا WebPage الزامی است.")
    if faq and "FAQPage" not in types:
        required_type_errors.append("برای بخش پرسش‌های متداول، اسکیمای FAQPage الزامی است.")
    if "BreadcrumbList" not in types:
        required_type_errors.append("اسکیمای BreadcrumbList الزامی است.")
    json_ld_valid = not (schema_errors + required_type_errors)
    for error in schema_errors + required_type_errors:
        failures.append(f"JSON-LD: {error}")

    for node in json_ld_graph(schema_json):
        if "Product" in _node_types(node) and not node.get("offers"):
            warnings.append("اسکیمای Product فاقد offers/price است؛ برای ریچ‌ریزالت محصول، قیمت را در CMS بررسی کنید.")
        if "Product" in _node_types(node) and not _as_list(node.get("image")):
            warnings.append("اسکیمای Product تصویر ندارد؛ برای ریچ‌ریزالت محصول حداقل یک تصویر لازم است.")

    # ---- Image ALT suggestions ----------------------------------------------
    images = page.images if page else []
    if images:
        alt_map = {item.image_url: item.suggested_alt for item in image_alts}
        missing_alt = 0
        too_long = 0
        for image in images:
            suggested = (alt_map.get(image.src) or "").strip()
            if not suggested:
                missing_alt += 1
            elif len(suggested) > settings.max_image_alt_chars:
                too_long += 1
        if missing_alt:
            failures.append(f"برای {missing_alt} تصویر، متن جایگزین (alt) پیشنهاد نشده است.")
        if too_long:
            failures.append(f"متن جایگزین {too_long} تصویر از {settings.max_image_alt_chars} نویسه بلندتر است.")
        if alt_map and not any(contains_keyword(alt, keyword) for alt in alt_map.values()):
            warnings.append("کلیدواژه اصلی در هیچ‌یک از متن‌های جایگزین تصاویر نیامده است.")

    # ---- Internal links ------------------------------------------------------
    link_count = len(internal_links)
    if link_count < settings.min_internal_links:
        failures.append(f"تعداد لینک‌های داخلی پیشنهادی ({link_count}) کمتر از حداقل {settings.min_internal_links} است.")
    seen_targets: set[str] = set()
    for index, link in enumerate(internal_links, start=1):
        anchor = link.anchor_text.strip()
        target = link.target_url.strip()
        if not anchor or not target:
            failures.append(f"لینک داخلی شمارهٔ {index} انکرتکست یا آدرس خالی دارد.")
            continue
        if not re.match(r"^(https?://|/)", target):
            failures.append(f"آدرس لینک داخلی «{target}» باید نسبی (با / شروع شود) یا مطلق باشد.")
        if page and target.rstrip("/") == page.url.rstrip("/"):
            failures.append(f"لینک داخلی «{anchor}» به خود صفحهٔ هدف اشاره می‌کند.")
        if target in seen_targets:
            failures.append(f"لینک داخلی تکراری به آدرس «{target}».")
        seen_targets.add(target)

    return RuleCheckResult(
        keyword_density_percent=density,
        meta_title_length=title_len,
        meta_description_length=desc_len,
        body_word_count=body_words,
        faq_count=faq_count,
        internal_link_count=link_count,
        json_ld_valid=json_ld_valid,
        json_ld_types=types,
        passed=not failures,
        failures=failures,
        warnings=warnings,
    )
