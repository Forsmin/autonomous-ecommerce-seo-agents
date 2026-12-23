"""Autonomous keyword & multi-channel title strategist (`keyword_strategist`).

Runs first in the pipeline. When no keyword is given, it derives the best
primary keyword from page data (brand, garment type, gender, material, model
code) + live SERP suggestions/related queries + GSC historical queries + trend
terms. It also engineers three titles:

1. `optimized_h1`        — clean, natural Persian H1 (with standardized model code)
2. `meta_title`          — high-CTR Google SEO title (<= 60 chars)
3. `marketplace_title`   — Torob/Emalls attribute-rich title

All hard limits and the model-code standardization are enforced in code, so the
pipeline still works deterministically when the LLM or search keys are missing.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import unquote, urlparse

from config.logging import log_agent, log_warning
from config.settings import Settings
from state.graph_state import (
    GraphState,
    KeywordStrategy,
    KeywordStrategyDraft,
    PageContext,
)
from tools.cms_connector import get_connector
from agents.internal_linker import load_site_index
from tools.gsc_client import fetch_gsc_queries_for_page
from tools.llm import LLMError, invoke_structured
from tools.prompt_utils import page_digest, to_json
from tools.serp_scraper import (
    ScraperError,
    SearchConfigError,
    build_page_context_from_html,
    fetch_html,
    get_search_suggestions,
)
from tools.text_utils import (
    contains_keyword,
    normalize_for_match,
    normalize_model_code,
    normalize_persian,
    safe_slug,
    to_english_digits,
    truncate_at_word,
)
from tools.trend_tracker import RISING_STYLE_TERMS, season_bundle


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


_MODEL_CODE_RE = re.compile(r"[A-Za-z]{0,4}[0-9]{2,}[A-Za-z0-9-]{0,12}")
_MODEL_TOKEN_RE = re.compile(r"[A-Za-z0-9\u06F0-\u06F9\u0660-\u0669][A-Za-z0-9\u06F0-\u06F9\u0660-\u0669-]{2,}")

_GENDER_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("دخترانه", ("دخترانه", "دختری", "دختر")),
    ("پسرانه", ("پسرانه", "پسری", "پسر")),
    ("بچگانه", ("بچگانه", "کودک", "بچه")),
    ("زنانه", ("زنانه", "بانوان", "زن")),
    ("مردانه", ("مردانه", "آقایان", "مرد")),
)

_GARMENT_TERMS: tuple[str, ...] = (
    "پولوشرت",
    "تیشرت",
    "پیراهن",
    "مانتو",
    "شلوار",
    "سویشرت",
    "هودی",
    "بلوز",
    "بافت",
    "پالتو",
    "بارانی",
    "کاپشن",
    "جلیقه",
    "شلوارک",
    "دامن",
    "تاپ",
    "کیف",
    "کفش",
    "اکسسوری",
    "شال",
    "روسری",
    "جوراب",
    "کت",
    "ست",
)

SYSTEM_PROMPT = """تو «استراتژیست خودمختار کلیدواژه و عنوان» برای فروشگاه اینترنتی پوشاک «فشن پوش» (FashionPoosh) هستی.
وظیفهٔ تو انتخاب بهترین کلیدواژهٔ اصلی و کلیدواژه‌های فرعی برای صفحهٔ هدف، و طراحی سه عنوان برای کانال‌های مختلف است.
ورودی‌ها: اطلاعات واقعی صفحه (نام، دسته‌بندی، ویژگی‌ها، جنس، رنگ، سایز، کد مدل، قیمت)، پیشنهادهای خودکار گوگل، جست‌وجوهای مرتبط، جست‌وجوهای تاریخی سرچ کنسول، واژه‌های ترند فصلی و کلیدواژهٔ اختیاری کاربر.

قواعد سخت (نقض هر کدام در کد اصلاح می‌شود):
۱. primary_keyword: کوتاه (حداکثر ۴۵ نویسه)، فارسی طبیعی و پرتبدیل؛ عبارت دقیقی که خریدار ایرانی در گوگل جست‌وجو می‌کند. اگر کلیدواژهٔ کاربر داده شده، آن را محور قرار بده. از عبارت‌های ساختگی یا کلیشه‌ای پرهیز کن. کد مدل را با ارقام انگلیسی بنویس (مثلاً S41452Z8 نه S۴۱۴۵۲Z۸).
۲. secondary_keywords: ۳ تا ۵ عبارت فارسی مرتبط (مترادف، نوع/جنسیت/جنس/کاربرد، جست‌وجوهای صعودی GSC). تکراری نباشند و با primary یکی نباشند.
۳. lsi_keywords: ۵ تا ۱۲ واژه یا عبارت هم‌معنا و مرتبط (رنگ، جنس، سایز، کاربرد، سبک) که در متن به‌طور طبیعی می‌آیند.
۴. search_intent یکی از transactional، commercial، informational، navigational، mixed و search_intent_fa توضیح کوتاه فارسی آن.
۵. optimized_h1: عنوان H1 تمیز، طبیعی و کاربرپسند فارسی (حداکثر ۱۱۰ نویسه). اگر کد مدل وجود دارد، با ارقام انگلیسی و استاندارد در انتهای عنوان بیاید (مثلاً «پولوشرت مردانه ال‌سی وایکیکی S41452Z8»). از وعدهٔ دروغین، کلیک‌بیت و تکرار پشت‌سرهم کلیدواژه پرهیز کن. کلیدواژهٔ اصلی باید در آن باشد.
۶. meta_title: عنوان متای گوگل با نرخ کلیک بالا، حداکثر ۶۰ نویسه، شامل کلیدواژهٔ اصلی (نزدیک ابتدا) و در صورت جا شدن «| فشن پوش» در انتها.
۷. marketplace_title: عنوان بهینه برای ترب و ایمالز با الگوی «نوع پوشاک + جنسیت + برند + مدل + جنس یا ویژگی کلیدی»؛ فارسی، حداکثر ۱۲۰ نویسه، شامل کد مدل استاندارد با ارقام انگلیسی (مثل «مدل S41452Z8») و ویژگی‌های واقعی صفحه (جنس، طرح، نوع یقه و...). هیچ ویژگی‌ای از خودت نساز.
۸. target_audience: مخاطب هدف فارسی کوتاه. title_rationale: حداکثر ۳ دلیل کوتاه فارسی برای انتخاب عنوان‌ها.
۹. فقط از داده‌های واقعی صفحه استفاده کن؛ نام برند را جعل نکن. همهٔ مقادیر متنی فارسی است (به‌جز کد مدل لاتین).
"""


# -----------------------------------------------------------------------------
# Page helpers
# -----------------------------------------------------------------------------
def ensure_page_context(
    target_url: str,
    keyword_hint: str,
    settings: Settings,
    warnings: list[str],
) -> PageContext:
    """Load page data from CMS, then scraping, then a minimal fallback."""
    connector = None
    try:
        connector = get_connector(settings)
    except Exception as exc:
        warnings.append(f"اتصال CMS ناموفق بود؛ اطلاعات صفحه از اسکرپ خوانده می‌شود: {exc}")
    if connector is not None:
        try:
            page = connector.fetch_page(target_url)
            log_agent(
                "keyword_strategist",
                f"اطلاعات صفحه از CMS ({connector.backend_name}) خوانده شد: «{page.name or target_url}».",
            )
            return page
        except Exception as exc:
            warnings.append(f"دریافت اطلاعات صفحه از CMS ناموفق بود؛ اسکرپ آدرس هدف جایگزین شد: {exc}")
        finally:
            connector.close()

    if re.match(r"^https?://", target_url or ""):
        try:
            html = fetch_html(target_url, settings)
            page = build_page_context_from_html(html, target_url, settings)
            page.name = page.name or keyword_hint
            log_agent(
                "keyword_strategist",
                f"صفحهٔ هدف اسکرپ شد (نوع: {page.page_type}، {len(page.images)} تصویر، {len(page.attributes)} ویژگی).",
            )
            return page
        except Exception as exc:
            warnings.append(f"اسکرپ صفحهٔ هدف ناموفق بود؛ استراتژی با داده‌های حداقلی ساخته می‌شود: {exc}")

    path = urlparse(target_url).path.lower()
    if "/product/" in path or "/محصول/" in path:
        page_type = "product"
    elif any(part in path for part in ("category", "product-cat", "/دسته", "/فروشگاه")):
        page_type = "category"
    else:
        page_type = "unknown"
    return PageContext(
        url=target_url,
        page_type=page_type,  # type: ignore[arg-type]
        name=normalize_persian(keyword_hint),
        slug=safe_slug(target_url) or None,
        currency=settings.store_currency,
        source="minimal",
    )


def extract_model_code(page: PageContext) -> str:
    """Find a model code in SKU / model attributes / product name and standardize it."""
    candidates: list[tuple[str, bool]] = []
    if page.sku:
        candidates.append((str(page.sku), True))
    for key, values in (page.attributes or {}).items():
        key_fold = key.casefold()
        if any(token in key_fold for token in ("مدل", "کد", "model", "sku", "code")):
            for value in values:
                candidates.append((str(value), True))
    candidates.append((page.name or "", False))

    for raw, allow_numeric in candidates:
        text = to_english_digits(raw)
        for match in _MODEL_CODE_RE.finditer(text):
            code = normalize_model_code(match.group(0))
            if len(code) >= 4 and sum(ch.isdigit() for ch in code) >= 2:
                if allow_numeric or any(ch.isalpha() for ch in code):
                    return code
    return ""


def _replace_model_code(text: str, code: str) -> str:
    """Replace any Persian/Latin variant of the model code with its ASCII standard."""
    if not text or not code:
        return text or ""

    def repl(match: re.Match[str]) -> str:
        token = match.group(0)
        if normalize_model_code(token) == code:
            return code
        return token

    return _MODEL_TOKEN_RE.sub(repl, text)


def _strip_model_code(text: str, code: str) -> str:
    if not text or not code:
        return text or ""
    pieces = [token for token in text.split() if normalize_model_code(token) != code]
    return re.sub(r"\s+", " ", " ".join(pieces)).strip(" -–—|،,")


def detect_gender(page: PageContext) -> str:
    haystack = " ".join(
        [
            page.name or "",
            " ".join(page.categories or []),
            " ".join(" ".join(values) for values in (page.attributes or {}).values()),
        ]
    )
    tokens = set(normalize_for_match(haystack).split())
    for label, cues in _GENDER_PATTERNS:
        for cue in cues:
            if cue in tokens or cue in " ".join(tokens):
                return label
    return ""


def garment_type(page: PageContext) -> str:
    haystack = normalize_for_match(" ".join([page.name or "", " ".join(page.categories or [])]))
    for term in _GARMENT_TERMS:
        if term in haystack:
            return term
    if page.categories:
        return normalize_persian(page.categories[0])
    return ""


def _attribute_values(page: PageContext, keys: tuple[str, ...]) -> list[str]:
    values: list[str] = []
    for key, items in (page.attributes or {}).items():
        key_fold = key.casefold()
        if any(token in key_fold for token in keys):
            for item in items:
                clean = normalize_persian(str(item)).strip()
                if clean and clean not in values:
                    values.append(clean)
    return values


def material_from_attributes(page: PageContext) -> str:
    values = _attribute_values(page, ("جنس", "پارچه", "الیاف", "material", "fabric"))
    return truncate_at_word("، ".join(values), 35) if values else ""


def brand_from_attributes(page: PageContext) -> str:
    values = _attribute_values(page, ("برند", "brand"))
    return values[0] if values else ""


def build_marketplace_title(page: PageContext, settings: Settings, model_code: str, fallback: str) -> str:
    """Deterministic Torob/Emalls title: garment + gender + brand + model + material."""
    name = normalize_persian(page.name or "").strip()
    base = normalize_persian(_replace_model_code(name, model_code)) if model_code else name
    base = _strip_model_code(base, model_code)
    gender = detect_gender(page)
    brand = brand_from_attributes(page)
    material = material_from_attributes(page)

    parts: list[str] = []
    if base:
        parts.append(base)
    else:
        garment = garment_type(page)
        parts.extend([part for part in (garment, gender) if part])
    present = normalize_for_match(" ".join(parts))
    if gender and base and normalize_for_match(gender) not in present:
        parts.append(gender)
        present = normalize_for_match(" ".join(parts))
    if brand and normalize_for_match(brand) not in present:
        parts.append(brand)
        present = normalize_for_match(" ".join(parts))
    if model_code:
        parts.append(f"مدل {model_code}")
        present = normalize_for_match(" ".join(parts))
    if material and normalize_for_match(material) not in present:
        parts.append(f"جنس {material}")
    if not parts:
        parts = [fallback or settings.site_name]

    title = " ".join(part.strip() for part in parts if part and part.strip())
    title = re.sub(r"\s+", " ", title).strip()
    return truncate_at_word(title, settings.marketplace_title_max_chars) or fallback


def build_meta_title(primary: str, optimized_h1: str, settings: Settings, page_type: str) -> str:
    """Deterministic SEO meta title that always includes the primary keyword."""
    primary = normalize_persian(primary).strip()
    suffix = f" | {settings.site_name}"
    max_chars = settings.meta_title_max_chars
    base = normalize_persian(optimized_h1).strip() or primary
    if not contains_keyword(base, primary):
        if page_type in ("product", "category") and not primary.startswith("خرید"):
            base = f"خرید {primary}"
        else:
            base = primary
    candidate = base + suffix
    if len(candidate) > max_chars:
        room = max_chars - len(suffix)
        if room >= 20:
            candidate = truncate_at_word(base, room).rstrip("|–—- ") + suffix
        else:
            candidate = truncate_at_word(base, max_chars)
    if not contains_keyword(candidate, primary):
        candidate = truncate_at_word(primary + suffix, max_chars)
        if not contains_keyword(candidate, primary):
            candidate = truncate_at_word(primary, max_chars)
    return candidate


def _fill_secondary(candidates: list[str], primary: str) -> list[str]:
    """Keep 3-5 unique secondary keywords (pad with natural purchase modifiers)."""
    primary_key = normalize_for_match(primary)
    ordered: list[str] = []
    for candidate in candidates:
        clean = normalize_persian(str(candidate or "")).strip()
        if len(clean) < 3:
            continue
        key = normalize_for_match(clean)
        if not key or key == primary_key:
            continue
        if all(normalize_for_match(existing) != key for existing in ordered):
            ordered.append(clean)
        if len(ordered) >= 5:
            break
    if len(ordered) < 3:
        for pattern in (f"خرید {primary}", f"قیمت {primary}", f"انواع {primary}", f"مدل {primary}"):
            key = normalize_for_match(pattern)
            if key != primary_key and all(normalize_for_match(e) != key for e in ordered):
                ordered.append(pattern)
            if len(ordered) >= 5:
                break
    return ordered[:5]


def build_deterministic_strategy(
    page: PageContext,
    hint: str,
    settings: Settings,
    *,
    suggestions: Optional[list[str]] = None,
    related: Optional[list[str]] = None,
    gsc_queries: Optional[list[str]] = None,
    trend_terms: Optional[list[str]] = None,
) -> KeywordStrategy:
    """Full deterministic strategy used as fallback and as the base for enforcement."""
    name = normalize_persian(page.name or "").strip()
    hint_clean = normalize_persian(hint or "").strip()
    model_code = extract_model_code(page)

    if hint_clean:
        primary = hint_clean
        primary = _replace_model_code(primary, model_code) if model_code else primary
        primary = truncate_at_word(primary, 45)
        source = "user"
    elif name:
        candidate = _replace_model_code(name, model_code) if model_code else name
        primary = truncate_at_word(candidate, 42)
        source = "fallback"
    else:
        slug = unquote(urlparse(page.url).path.rstrip("/").rsplit("/", 1)[-1]).replace("-", " ")
        primary = truncate_at_word(normalize_persian(slug) or f"خرید از {settings.site_name}", 42)
        source = "fallback"
    if not primary:
        primary = f"خرید از {settings.site_name}"

    gender = detect_gender(page)
    garment = garment_type(page)
    material = material_from_attributes(page)

    # --- 1) Clean H1 with standardized model code
    h1_base = _replace_model_code(name or primary, model_code) if model_code else (name or primary)
    if model_code and normalize_model_code(model_code) not in to_english_digits(h1_base):
        h1 = f"{h1_base} {model_code}".strip()
    else:
        h1 = h1_base
    if not contains_keyword(h1, primary):
        h1 = f"{primary} {model_code}".strip() if model_code else primary
    h1 = truncate_at_word(h1, 120)

    # --- 2) Google meta title
    meta_title = build_meta_title(primary, h1, settings, page.page_type)

    # --- 3) Torob / Emalls title
    marketplace_title = build_marketplace_title(page, settings, model_code, primary)

    # --- secondary / LSI
    extras: list[str] = []
    for item in list(suggestions or []) + list(related or []) + list(gsc_queries or []) + list(trend_terms or []):
        clean = normalize_persian(str(item or "")).strip()
        if clean and clean not in extras:
            extras.append(clean)
    combos: list[str] = []
    if garment and gender:
        combos.append(f"{garment} {gender}")
    if model_code:
        combos.append(model_code)
    if garment and material:
        combos.append(f"{garment} {material}")
    if gender and material:
        combos.append(f"{material} {gender}")
    secondary = _fill_secondary(combos + extras, primary)

    lsi: list[str] = []
    attribute_values = [value for values in (page.attributes or {}).values() for value in values]
    for item in secondary + extras + [gender, material, garment] + attribute_values:
        clean = normalize_persian(str(item or "")).strip()
        if clean and clean not in lsi and normalize_for_match(clean) != normalize_for_match(primary):
            lsi.append(clean)
        if len(lsi) >= 15:
            break

    if page.page_type == "product":
        intent, intent_fa = "transactional", "خرید و مقایسهٔ محصول"
    elif page.page_type == "category":
        intent, intent_fa = "commercial", "بررسی و انتخاب از دستهٔ خرید"
    else:
        intent, intent_fa = "informational", "اطلاعات و راهنمای خرید"

    audience_bits = [part for part in (gender, "علاقه‌مند به", garment or "پوشاک") if part]
    audience = " ".join(audience_bits) if gender or garment else "خریداران پوشاک در ایران"

    return KeywordStrategy(
        primary_keyword=primary,
        secondary_keywords=secondary,
        lsi_keywords=lsi,
        search_intent=intent,
        search_intent_fa=intent_fa,
        optimized_h1=h1,
        meta_title=meta_title,
        marketplace_title=marketplace_title,
        model_code=model_code,
        target_audience=audience,
        title_rationale=[
            "کلیدواژهٔ اصلی از داده‌های واقعی صفحه و سیگنال‌های جست‌وجو انتخاب شد.",
            "کد مدل با ارقام انگلیسی استاندارد شد تا در جست‌وجوی مدل پیدا شود.",
            "عنوان بازارگاه با الگوی نوع پوشاک، جنسیت، برند، مدل و جنس ساخته شد.",
        ]
        if settings.enable_title_optimization
        else [],
        serp_suggestions=list(suggestions or [])[:15],
        related_queries=list(related or [])[:15],
        gsc_queries=list(gsc_queries or [])[:10],
        trend_terms=list(trend_terms or [])[:12],
        source=source,  # type: ignore[arg-type]
        generated_at=_now_iso(),
    )


def _enforce_strategy(
    draft: KeywordStrategyDraft,
    deterministic: KeywordStrategy,
    settings: Settings,
    page: PageContext,
) -> KeywordStrategy:
    """Apply hard title rules on top of the LLM strategy."""
    model_code = deterministic.model_code
    primary = normalize_persian(draft.primary_keyword or "").strip() or deterministic.primary_keyword
    if model_code:
        primary = _replace_model_code(primary, model_code)
    primary = truncate_at_word(primary, 45) or deterministic.primary_keyword

    secondary = _fill_secondary(
        list(draft.secondary_keywords or []) + deterministic.secondary_keywords + list(draft.lsi_keywords or []),
        primary,
    )

    lsi: list[str] = []
    for item in list(draft.lsi_keywords or []) + deterministic.lsi_keywords + secondary:
        clean = normalize_persian(str(item or "")).strip()
        if clean and clean not in lsi and normalize_for_match(clean) != normalize_for_match(primary):
            lsi.append(clean)
        if len(lsi) >= 15:
            break

    intent = (draft.search_intent or "").strip().lower()
    allowed = {"transactional", "commercial", "informational", "navigational", "mixed"}
    if intent not in allowed:
        intent = deterministic.search_intent
        if intent not in allowed:
            intent = "commercial"
    intent_fa = normalize_persian(draft.search_intent_fa or "").strip() or deterministic.search_intent_fa

    # H1
    h1 = normalize_persian(draft.optimized_h1 or "").strip() if settings.enable_title_optimization else ""
    if not h1:
        h1 = deterministic.optimized_h1
    if model_code:
        h1 = _replace_model_code(h1, model_code)
        if model_code not in to_english_digits(h1):
            if len(h1) + len(model_code) + 1 > 120:
                h1 = truncate_at_word(h1, 120 - len(model_code) - 1)
            h1 = f"{h1} {model_code}".strip()
    if not contains_keyword(h1, primary):
        h1 = f"{primary} {model_code}".strip() if model_code else primary
    h1 = truncate_at_word(h1, 120) or deterministic.optimized_h1

    # Meta title
    meta_title = normalize_persian(draft.meta_title or "").strip() if settings.enable_title_optimization else ""
    if meta_title:
        if model_code:
            meta_title = _replace_model_code(meta_title, model_code)
        too_long = len(meta_title) > settings.meta_title_max_chars
        missing_keyword = not contains_keyword(meta_title, primary)
        if too_long or missing_keyword:
            meta_title = build_meta_title(primary, h1, settings, page.page_type)
    else:
        meta_title = build_meta_title(primary, h1, settings, page.page_type)

    # Marketplace title
    marketplace_title = (
        normalize_persian(draft.marketplace_title or "").strip() if settings.enable_title_optimization else ""
    )
    if marketplace_title:
        if model_code:
            marketplace_title = _replace_model_code(marketplace_title, model_code)
            if model_code not in to_english_digits(marketplace_title):
                marketplace_title = f"{marketplace_title} مدل {model_code}"
        if len(marketplace_title) > settings.marketplace_title_max_chars:
            marketplace_title = truncate_at_word(marketplace_title, settings.marketplace_title_max_chars)
        if not marketplace_title:
            marketplace_title = deterministic.marketplace_title
    else:
        marketplace_title = deterministic.marketplace_title

    rationale: list[str] = []
    for item in draft.title_rationale or []:
        clean = normalize_persian(str(item or "")).strip()
        if clean and clean not in rationale:
            rationale.append(clean)
    if not rationale:
        rationale = list(deterministic.title_rationale)

    return KeywordStrategy(
        primary_keyword=primary,
        secondary_keywords=secondary,
        lsi_keywords=lsi,
        search_intent=intent,
        search_intent_fa=intent_fa,
        optimized_h1=h1,
        meta_title=meta_title,
        marketplace_title=marketplace_title,
        model_code=model_code,
        target_audience=normalize_persian(draft.target_audience or "").strip() or deterministic.target_audience,
        title_rationale=rationale[:4],
        serp_suggestions=deterministic.serp_suggestions,
        related_queries=deterministic.related_queries,
        gsc_queries=deterministic.gsc_queries,
        trend_terms=deterministic.trend_terms,
        source="llm",
        generated_at=_now_iso(),
    )


def _build_user_prompt(
    *,
    target_url: str,
    page: PageContext,
    hint: str,
    settings: Settings,
    model_code: str,
    suggestions: list[str],
    related: list[str],
    gsc_queries: list[str],
    trend_terms: list[str],
) -> str:
    season_code, season_label, _terms = season_bundle()
    sections = [
        "## اطلاعات پایه",
        f"- آدرس صفحهٔ هدف: {target_url}\n- نوع صفحه: {page.page_type}\n- برند: {settings.site_name}\n"
        f"- کلیدواژهٔ پیشنهادی کاربر: {hint or 'ندارد (خودت انتخاب کن)'}\n"
        f"- کد مدل تشخیص‌داده‌شده (استاندارد): {model_code or 'ندارد'}\n"
        f"- فصل فعلی بازار: {season_label}\n"
        f"- محدودیت طول عنوان متا: {settings.meta_title_max_chars} نویسه، عنوان بازارگاه: {settings.marketplace_title_max_chars} نویسه",
        "## اطلاعات واقعی صفحه (منبع حقیقت)\n" + to_json(page_digest(page)),
        "## سیگنال‌های جست‌وجو\n"
        + to_json(
            {
                "پیشنهادهای خودکار گوگل": suggestions[:12],
                "جست‌وجوهای مرتبط": related[:12],
                "جست‌وجوهای تاریخی سرچ کنسول": gsc_queries[:10],
                "واژه‌های ترند فصلی و سبک": trend_terms[:12],
                "تشخیص خودکار": {
                    "جنسیت": detect_gender(page),
                    "نوع پوشاک": garment_type(page),
                    "جنس": material_from_attributes(page),
                    "برند": brand_from_attributes(page),
                },
            }
        ),
        "## وظیفه\nاستراتژی کلیدواژه و سه عنوان (H1 تمیز، عنوان متای گوگل، عنوان ترب/ایمالز) را طبق قواعد سیستم تولید کن. "
        "کد مدل را با ارقام انگلیسی استاندارد بنویس و هیچ ویژگی یا ادعای ساختگی اضافه نکن.",
    ]
    return "\n\n".join(sections)


def run_keyword_strategist(state: GraphState, settings: Settings) -> dict[str, Any]:
    """LangGraph node: discover keyword + engineer H1 / meta / marketplace titles."""
    target_url = state["target_url"]
    hint = normalize_persian((state.get("keyword") or "").strip())
    warnings: list[str] = []

    log_agent(
        "keyword_strategist",
        f"تحلیل خودکار صفحه «{target_url}» برای انتخاب کلیدواژه و عنوان‌ها (کلیدواژهٔ ورودی: {hint or 'ندارد'})...",
    )

    page = state.get("page_data")
    if page is None:
        page = ensure_page_context(target_url, hint, settings, warnings)
    else:
        log_agent("keyword_strategist", f"استفاده از اطلاعات صفحهٔ از پیش بارگذاری‌شده (منبع: {page.source}).")

    model_code = extract_model_code(page)
    season_code, _season_label, seasonal_terms = season_bundle()

    # --- Live SERP autocomplete + related queries (optional)
    seed_queries: list[str] = []
    if hint:
        seed_queries.append(hint)
    if page.name:
        seed_queries.append(normalize_persian(page.name))
    garment = garment_type(page)
    gender = detect_gender(page)
    if garment:
        seed_queries.append(" ".join(part for part in (garment, gender) if part))
    suggestions: list[str] = []
    related: list[str] = []
    if seed_queries and settings.active_search_provider() != "none":
        try:
            suggestions, related = get_search_suggestions(seed_queries, settings)
        except (SearchConfigError, ScraperError) as exc:
            warnings.append(f"پیشنهادها و جست‌وجوهای مرتبط گوگل دریافت نشدند: {exc}")
        except Exception as exc:
            warnings.append(f"خطای دریافت پیشنهادهای جست‌وجو: {exc}")
    elif settings.active_search_provider() == "none":
        log_agent("keyword_strategist", "سرویس جست‌وجو تنظیم نشده؛ کلیدواژه از داده‌های صفحه و ترند فصلی ساخته می‌شود.")

    # --- GSC historical queries for this page (optional)
    gsc_queries: list[str] = []
    if settings.gsc_ready:
        try:
            gsc_queries = fetch_gsc_queries_for_page(target_url, settings)
        except Exception as exc:
            warnings.append(f"دریافت جست‌وجوهای GSC ناموفق بود: {exc}")
    else:
        log_agent("keyword_strategist", "GSC تنظیم نشده؛ از جست‌وجوهای تاریخی صرف‌نظر شد.")

    trend_terms: list[str] = list(seasonal_terms) + [term for term in RISING_STYLE_TERMS if term not in seasonal_terms]
    trend_terms = trend_terms[:12]

    deterministic = build_deterministic_strategy(
        page,
        hint,
        settings,
        suggestions=suggestions,
        related=related,
        gsc_queries=gsc_queries,
        trend_terms=trend_terms,
    )

    strategy = deterministic
    if settings.llm_ready:
        log_agent("keyword_strategist", "تحلیل کلیدواژه و طراحی عنوان‌ها با مدل زبانی...")
        try:
            draft = invoke_structured(
                settings,
                KeywordStrategyDraft,
                SYSTEM_PROMPT,
                _build_user_prompt(
                    target_url=target_url,
                    page=page,
                    hint=hint,
                    settings=settings,
                    model_code=model_code,
                    suggestions=suggestions,
                    related=related,
                    gsc_queries=gsc_queries,
                    trend_terms=trend_terms,
                ),
                temperature=min(settings.llm_temperature_research, 0.4),
                agent_name="keyword_strategist",
            )
            strategy = _enforce_strategy(draft, deterministic, settings, page)
        except LLMError as exc:
            log_warning(f"استراتژیست کلیدواژه با LLM ناموفق بود؛ استراتژی قطعی استفاده می‌شود. ({exc})")
            warnings.append(f"تحلیل LLM کلیدواژه ناموفق بود؛ حالت قطعی استفاده شد: {exc}")
        except Exception as exc:
            log_warning(f"خطای غیرمنتظرهٔ استراتژیست کلیدواژه؛ حالت قطعی استفاده می‌شود. ({exc})")
            warnings.append(f"خطای استراتژیست کلیدواژه؛ حالت قطعی استفاده شد: {exc}")
    else:
        log_agent("keyword_strategist", "کلید LLM تنظیم نشده؛ استراتژی کلیدواژه و عنوان‌ها با قواعد قطعی ساخته می‌شود.")
        if strategy.source == "fallback":
            warnings.append("کلید LLM تنظیم نشده است؛ کلیدواژه و عنوان‌ها به‌صورت قطعی از داده‌های صفحه انتخاب شدند.")

    keywords_preview = "، ".join(strategy.secondary_keywords[:3])
    log_agent(
        "keyword_strategist",
        f"کلیدواژهٔ اصلی انتخاب‌شده: «{strategy.primary_keyword}» | کلیدواژه‌های فرعی: {keywords_preview} | "
        f"کد مدل: {strategy.model_code or '—'} | منبع: {strategy.source}",
    )
    log_agent("keyword_strategist", f"H1 تمیز: «{strategy.optimized_h1}»")
    log_agent("keyword_strategist", f"عنوان متای گوگل: «{strategy.meta_title}» ({len(strategy.meta_title)} نویسه)")
    log_agent("keyword_strategist", f"عنوان ترب/ایمالز: «{strategy.marketplace_title}»")
    if strategy.title_rationale:
        log_agent("keyword_strategist", "دلیل انتخاب: " + " | ".join(strategy.title_rationale[:2]))

    return {
        "keyword": strategy.primary_keyword,
        "keyword_strategy": strategy,
        "page_data": page,
        "warnings": warnings,
    }
