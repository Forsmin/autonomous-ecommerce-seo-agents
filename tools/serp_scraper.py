"""SERP research and competitor HTML extraction.

- `search_serp`: Tavily (preferred) or Serper.dev top results.
- `fetch_html`: direct HTTP fetch with optional Firecrawl fallback.
- `parse_competitor_page`: headings H1-H3, word count, LSI keywords, FAQs,
  schema types, image/link stats from a competitor page.
- `collect_competitors`: end-to-end SERP -> top N competitor extractions.
- `build_page_context_from_html`: lightweight target-page context when the CMS
  API is not available (scraped fallback).
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup, Tag
from pydantic import BaseModel

from config.logging import log_agent, log_warning
from config.settings import Settings
from state.graph_state import (
    CompetitorPage,
    FAQItem,
    ImageAsset,
    KeywordFrequency,
    PageContext,
)
from tools.text_utils import (
    count_words,
    extract_frequent_phrases,
    html_to_text,
    normalize_persian,
    unique_preserve_order,
)


class SearchConfigError(RuntimeError):
    """No SERP provider is configured."""


class ScraperError(RuntimeError):
    """Fetching or parsing a page failed."""


class SearchResult(BaseModel):
    title: str = ""
    url: str
    snippet: str = ""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# =============================================================================
# SERP search
# =============================================================================
def search_serp(keyword: str, settings: Settings, max_results: Optional[int] = None) -> list[SearchResult]:
    """Search Google results via Tavily or Serper for the target keyword."""
    limit = max_results or settings.serp_results_per_query
    provider = settings.active_search_provider()
    if provider == "none":
        raise SearchConfigError(
            "هیچ سرویس جستجویی تنظیم نشده است. TAVILY_API_KEY یا SERPER_API_KEY را در .env قرار دهید "
            "یا SEARCH_PROVIDER را بررسی کنید."
        )
    if provider == "tavily":
        return _tavily_search(keyword, settings, limit)
    return _serper_search(keyword, settings, limit)


def _tavily_search(keyword: str, settings: Settings, limit: int) -> list[SearchResult]:
    try:
        from tavily import TavilyClient
    except ImportError as exc:  # pragma: no cover
        raise SearchConfigError("بسته tavily-python نصب نیست. requirements.txt را نصب کنید.") from exc
    client = TavilyClient(api_key=settings.tavily_api_key.get_secret_value().strip())
    try:
        response = client.search(query=keyword, max_results=limit, search_depth="advanced")
    except Exception as exc:
        raise ScraperError(f"جستوجوی Tavily ناموفق بود: {exc}") from exc

    results: list[SearchResult] = []
    for item in response.get("results", []) if isinstance(response, dict) else []:
        url = str(item.get("url", "")).strip()
        if url:
            results.append(
                SearchResult(
                    title=normalize_persian(str(item.get("title", ""))),
                    url=url,
                    snippet=normalize_persian(str(item.get("content", ""))),
                )
            )
    return results[:limit]


def _serper_search(keyword: str, settings: Settings, limit: int) -> list[SearchResult]:
    api_key = settings.serper_api_key.get_secret_value().strip()
    try:
        response = httpx.post(
            "https://google.serper.dev/search",
            headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
            json={"q": keyword, "gl": "ir", "hl": "fa", "num": limit},
            timeout=25.0,
        )
        response.raise_for_status()
        data = response.json()
    except Exception as exc:
        raise ScraperError(f"جستوجوی Serper ناموفق بود: {exc}") from exc

    results: list[SearchResult] = []
    for item in data.get("organic", [])[:limit]:
        url = str(item.get("link", "")).strip()
        if url:
            results.append(
                SearchResult(
                    title=normalize_persian(str(item.get("title", ""))),
                    url=url,
                    snippet=normalize_persian(str(item.get("snippet", ""))),
                )
            )
    return results


# =============================================================================
# HTML fetching
# =============================================================================
def fetch_html(url: str, settings: Settings) -> str:
    """Download page HTML directly. Falls back to Firecrawl when configured."""
    if not re.match(r"^https?://", url or ""):
        raise ScraperError(f"آدرس نامعتبر است: {url}")
    headers = {
        "User-Agent": settings.scraper_user_agent,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "fa-IR,fa;q=0.9,en;q=0.6",
    }
    direct_error: Optional[str] = None
    html = ""
    try:
        with httpx.Client(
            follow_redirects=True,
            timeout=settings.scraper_timeout_seconds,
            headers=headers,
        ) as client:
            response = client.get(url)
            response.raise_for_status()
            content_type = response.headers.get("content-type", "")
            if "html" not in content_type.lower() and "<html" not in response.text[:2000].lower():
                raise ScraperError(f"پاسخ صفحه از نوع HTML نبود ({content_type}).")
            html = response.text
    except Exception as exc:
        direct_error = str(exc)

    firecrawl_key = settings.firecrawl_api_key.get_secret_value().strip()
    looks_thin = len(html) < 1500
    if firecrawl_key and (direct_error or looks_thin):
        try:
            return _firecrawl_fetch(url, firecrawl_key)
        except Exception as exc:
            if not html:
                raise ScraperError(f"دریافت صفحه ناموفق بود. مستقیم: {direct_error} | Firecrawl: {exc}") from exc
            log_warning(f"Firecrawl ناموفق بود؛ از HTML مستقیم استفاده می‌شود. ({exc})")
    if direct_error and not html:
        raise ScraperError(f"دریافت صفحه ناموفق بود: {direct_error}")
    return html


def _firecrawl_fetch(url: str, api_key: str) -> str:
    response = httpx.post(
        "https://api.firecrawl.dev/v1/scrape",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={"url": url, "formats": ["html"], "onlyMainContent": False},
        timeout=60.0,
    )
    response.raise_for_status()
    data = response.json()
    html = ((data.get("data") or {}).get("html")) or data.get("html") or ""
    if not html:
        raise ScraperError("Firecrawl محتوای HTML برنگرداند.")
    return str(html)


# =============================================================================
# HTML parsing helpers
# =============================================================================
def _extract_json_ld_nodes(soup: BeautifulSoup) -> list[dict[str, Any]]:
    """Return every top-level JSON-LD node, flattening lists and @graph."""
    nodes: list[dict[str, Any]] = []
    for script in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.IGNORECASE)}):
        raw = script.string or script.get_text() or ""
        raw = raw.strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue
        stack: list[Any] = data if isinstance(data, list) else [data]
        while stack:
            item = stack.pop(0)
            if not isinstance(item, dict):
                continue
            nodes.append(item)
            graph = item.get("@graph")
            if isinstance(graph, list):
                stack.extend(graph)
    return nodes


def _collect_types(node: Any, found: set[str]) -> None:
    if isinstance(node, dict):
        value = node.get("@type")
        if isinstance(value, str):
            found.add(value)
        elif isinstance(value, list):
            found.update(str(v) for v in value if v)
        for child in node.values():
            _collect_types(child, found)
    elif isinstance(node, list):
        for child in node:
            _collect_types(child, found)


def _extract_faqs_from_jsonld(nodes: list[dict[str, Any]]) -> list[FAQItem]:
    faqs: list[FAQItem] = []

    def visit(node: Any) -> None:
        if isinstance(node, dict):
            raw_type = node.get("@type")
            types = raw_type if isinstance(raw_type, list) else [raw_type]
            if "FAQPage" in types:
                entities = node.get("mainEntity") or []
                if isinstance(entities, dict):
                    entities = [entities]
                for entity in entities if isinstance(entities, list) else []:
                    if not isinstance(entity, dict):
                        continue
                    question = html_to_text(str(entity.get("name") or ""))
                    answer_node = entity.get("acceptedAnswer") or {}
                    if isinstance(answer_node, list):
                        answer_node = answer_node[0] if answer_node else {}
                    answer = html_to_text(str((answer_node or {}).get("text") or ""))
                    if question and answer:
                        faqs.append(FAQItem(question=question, answer=answer))
            for child in node.values():
                if isinstance(child, (dict, list)):
                    visit(child)
        elif isinstance(node, list):
            for child in node:
                visit(child)

    for node in nodes:
        visit(node)
    return faqs


def _extract_details_faqs(soup: BeautifulSoup) -> list[FAQItem]:
    faqs: list[FAQItem] = []
    for details in soup.find_all("details")[:10]:
        summary = details.find("summary")
        if not summary:
            continue
        question = normalize_persian(summary.get_text(" "))
        summary.extract()
        answer = normalize_persian(details.get_text(" "))
        if question and answer:
            faqs.append(FAQItem(question=question, answer=answer))
    return faqs


def _extract_heading_faqs(soup: BeautifulSoup) -> list[FAQItem]:
    """Find H2/H3/H4 question headings followed by an answer block."""
    faqs: list[FAQItem] = []
    for heading in soup.find_all(["h2", "h3", "h4"]):
        text = normalize_persian(heading.get_text(" "))
        if not text or len(text) < 6:
            continue
        if not (text.endswith("؟") or text.endswith("?") or text.startswith(("سوال", "پرسش"))):
            continue
        sibling = heading.find_next_sibling()
        answer_parts: list[str] = []
        while isinstance(sibling, Tag) and sibling.name in {"p", "div", "ul", "ol"} and len(answer_parts) < 2:
            chunk = normalize_persian(sibling.get_text(" "))
            if chunk:
                answer_parts.append(chunk)
            sibling = sibling.find_next_sibling()
        answer = " ".join(answer_parts).strip()
        if answer and len(answer) >= 20:
            faqs.append(FAQItem(question=text, answer=answer))
    return faqs


def _dedupe_faqs(items: list[FAQItem], limit: int = 12) -> list[FAQItem]:
    seen: set[str] = set()
    result: list[FAQItem] = []
    for item in items:
        key = re.sub(r"\s+", " ", item.question).strip()
        if key and key not in seen:
            seen.add(key)
            result.append(item)
        if len(result) >= limit:
            break
    return result


# =============================================================================
# Competitor parsing
# =============================================================================
def parse_competitor_page(html: str, url: str, max_lsi: int = 15) -> CompetitorPage:
    """Extract the SEO-relevant structure of a competitor page."""
    try:
        soup = BeautifulSoup(html, "html.parser")
        json_ld_nodes = _extract_json_ld_nodes(soup)

        title = normalize_persian(soup.title.get_text(" ")) if soup.title else ""
        meta_description = ""
        meta = soup.find("meta", attrs={"name": re.compile("^description$", re.IGNORECASE)})
        if meta and meta.get("content"):
            meta_description = normalize_persian(str(meta["content"]))
        elif soup.find("meta", attrs={"property": "og:description"}):
            og = soup.find("meta", attrs={"property": "og:description"})
            meta_description = normalize_persian(str(og.get("content") or ""))

        # Headings in document order (before removing nav/header).
        h1s: list[str] = []
        h2s: list[str] = []
        h3s: list[str] = []
        ordered: list[str] = []
        for heading in soup.find_all(["h1", "h2", "h3"]):
            text = normalize_persian(heading.get_text(" "))
            if not text or len(text) > 300:
                continue
            ordered.append(text)
            if heading.name == "h1":
                h1s.append(text)
            elif heading.name == "h2":
                h2s.append(text)
            else:
                h3s.append(text)

        # Image statistics.
        images = soup.find_all("img")
        images_without_alt = sum(1 for img in images if not str(img.get("alt") or "").strip())

        # Internal link statistics.
        host = urlparse(url).netloc.lower().removeprefix("www.")
        internal_links = 0
        for anchor in soup.find_all("a", href=True):
            href = str(anchor["href"]).strip()
            if href.startswith("#") or href.startswith("mailto:") or href.startswith("tel:"):
                continue
            absolute = urljoin(url, href)
            link_host = urlparse(absolute).netloc.lower().removeprefix("www.")
            if link_host and host and (link_host == host or link_host.endswith("." + host)):
                internal_links += 1

        # FAQ extraction (JSON-LD -> details -> question headings).
        faqs = _extract_faqs_from_jsonld(json_ld_nodes)
        faqs.extend(_extract_details_faqs(soup))
        faqs.extend(_extract_heading_faqs(soup))
        faqs = _dedupe_faqs(faqs)

        # Schema types.
        type_set: set[str] = set()
        for node in json_ld_nodes:
            _collect_types(node, type_set)
        schema_types = sorted(type_set)

        # Main text for word count and LSI.
        for tag in soup(["script", "style", "noscript", "template", "svg", "nav", "footer", "aside", "form", "iframe"]):
            tag.decompose()
        main = soup.find("main") or soup.find("article") or soup.body or soup
        text = normalize_persian(main.get_text(" "))
        word_count = count_words(text)
        lsi_pairs = extract_frequent_phrases(text, top_n=max_lsi * 2)
        lsi = [
            KeywordFrequency(
                keyword=phrase,
                count=score,
                density_percent=round(score / word_count * 100, 2) if word_count else 0.0,
            )
            for phrase, score in lsi_pairs
        ][:max_lsi]

        return CompetitorPage(
            url=url,
            title=title,
            meta_description=meta_description,
            h1=h1s,
            h2=h2s,
            h3=h3s,
            headings=ordered[:40],
            word_count=word_count,
            lsi_keywords=lsi,
            faqs=faqs,
            schema_types=schema_types,
            has_breadcrumb=any("BreadcrumbList" in t or t == "BreadcrumbList" for t in schema_types),
            internal_link_count=internal_links,
            image_count=len(images),
            images_without_alt=images_without_alt,
            status="ok",
            fetched_at=_now_iso(),
        )
    except Exception as exc:
        return CompetitorPage(url=url, status="parse_failed", error=str(exc), fetched_at=_now_iso())


def _scrape_search_result(result: SearchResult, settings: Settings) -> CompetitorPage:
    try:
        html = fetch_html(result.url, settings)
        page = parse_competitor_page(html, result.url)
        if page.status == "ok":
            if not page.title:
                page.title = result.title
            if not page.meta_description and result.snippet:
                page.meta_description = result.snippet
        return page
    except Exception as exc:
        return CompetitorPage(
            url=result.url,
            title=result.title,
            meta_description=result.snippet,
            status="fetch_failed",
            error=str(exc),
            fetched_at=_now_iso(),
        )


def collect_competitors(keyword: str, settings: Settings, exclude_domain: Optional[str] = None) -> list[CompetitorPage]:
    """Search the top results for `keyword` and extract up to N competitor pages."""
    results = search_serp(keyword, settings, max_results=settings.serp_results_per_query)
    own_domain = (exclude_domain or settings.site_domain).lower().replace("https://", "").replace("http://", "").rstrip("/").removeprefix("www.")

    filtered: list[SearchResult] = []
    seen: set[str] = set()
    for result in results:
        if not result.url.startswith(("http://", "https://")):
            continue
        host = urlparse(result.url).netloc.lower().removeprefix("www.")
        if own_domain and (host == own_domain or host.endswith("." + own_domain)):
            continue
        if result.url in seen:
            continue
        seen.add(result.url)
        filtered.append(result)
        if len(filtered) >= settings.max_competitors:
            break

    if not filtered:
        log_warning("هیچ نتیجه‌ای از رقبا پیدا نشد.")
        return []

    with ThreadPoolExecutor(max_workers=min(3, len(filtered))) as pool:
        competitors = list(pool.map(lambda r: _scrape_search_result(r, settings), filtered))

    ok_count = sum(1 for c in competitors if c.status == "ok")
    log_agent("researcher", f"استخراج رقبا کامل شد: {ok_count} از {len(competitors)} صفحه با موفقیت تحلیل شد.")
    return competitors


# =============================================================================
# Target page fallback (when the CMS API is not available)
# =============================================================================
def build_page_context_from_html(html: str, url: str, settings: Optional[Settings] = None) -> PageContext:
    """Build a `PageContext` by scraping the target page itself."""
    parsed = parse_competitor_page(html, url)
    soup = BeautifulSoup(html, "html.parser")
    json_ld_nodes = _extract_json_ld_nodes(soup)
    types = set(parsed.schema_types)

    path = urlparse(url).path.lower()
    if any(t in types for t in ("Product", "ProductGroup", "IndividualProduct")) or "/product/" in path or "/محصول/" in path:
        page_type = "product"
    elif any(t in types for t in ("CollectionPage", "ItemList", "OfferCatalog")) or any(p in path for p in ("category", "product-cat", "/دسته", "/فروشگاه")):
        page_type = "category"
    else:
        page_type = "page"

    # Price / currency / sku from Product JSON-LD if present.
    price: Optional[float] = None
    currency: Optional[str] = None
    sku: Optional[str] = None

    def visit(node: Any) -> None:
        nonlocal price, currency, sku
        if isinstance(node, dict):
            raw_type = node.get("@type")
            node_types = raw_type if isinstance(raw_type, list) else [raw_type]
            if "Product" in node_types:
                if price is None:
                    offers = node.get("offers")
                    if isinstance(offers, list):
                        offers = offers[0] if offers else None
                    if isinstance(offers, dict):
                        try:
                            price = float(str(offers.get("price") or offers.get("lowPrice") or "").replace(",", "")) if offers.get("price") or offers.get("lowPrice") else None
                        except ValueError:
                            price = None
                        currency = currency or (str(offers.get("priceCurrency")) if offers.get("priceCurrency") else None)
                sku = sku or (str(node.get("sku")) if node.get("sku") else None)
            for child in node.values():
                if isinstance(child, (dict, list)):
                    visit(child)
        elif isinstance(node, list):
            for child in node:
                visit(child)

    for node in json_ld_nodes:
        visit(node)

    # Images with absolute URLs.
    images: list[ImageAsset] = []
    seen_src: set[str] = set()
    for img in soup.find_all("img"):
        src = str(img.get("src") or img.get("data-src") or img.get("data-lazy-src") or "").strip()
        if not src or src.startswith("data:"):
            continue
        absolute = urljoin(url, src)
        if not absolute.startswith(("http://", "https://")) or absolute in seen_src:
            continue
        if re.search(r"\.(svg|gif)(\?|$)", absolute, flags=re.IGNORECASE):
            continue
        seen_src.add(absolute)
        images.append(
            ImageAsset(
                src=absolute,
                alt=normalize_persian(str(img.get("alt") or "")),
                filename=urlparse(absolute).path.rsplit("/", 1)[-1],
            )
        )
        if len(images) >= 15:
            break

    # Name and description HTML.
    name = parsed.h1[0] if parsed.h1 else (parsed.title.split("|")[0].strip() if parsed.title else "")
    main = soup.find("main") or soup.find("article") or soup.body or soup
    description_html = str(main)[:15000]

    return PageContext(
        url=url,
        page_type=page_type,  # type: ignore[arg-type]
        name=name,
        short_description=parsed.meta_description,
        description_html=description_html,
        price=price,
        currency=currency or (settings.store_currency if settings else "IRR"),
        sku=sku,
        images=images,
        meta_title=parsed.title or None,
        meta_description=parsed.meta_description or None,
        existing_schema_types=parsed.schema_types,
        source="scraped",
    )


# =============================================================================
# Autocomplete & related queries (for the autonomous keyword strategist)
# =============================================================================
def _serper_autocomplete(query: str, settings: Settings, limit: int = 8) -> list[str]:
    api_key = settings.serper_api_key.get_secret_value().strip()
    if not api_key:
        return []
    try:
        response = httpx.post(
            "https://google.serper.dev/autocomplete",
            headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
            json={"q": query, "gl": "ir", "hl": "fa"},
            timeout=20.0,
        )
        response.raise_for_status()
        data = response.json()
    except Exception as exc:
        raise ScraperError(f"دریافت پیشنهادهای خودکار Serper ناموفق بود: {exc}") from exc

    raw = data.get("suggestions") or data.get("autocomplete") or []
    suggestions: list[str] = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict):
            value = item.get("value") or item.get("query") or item.get("phrase") or ""
        else:
            value = item
        text = normalize_persian(str(value or "")).strip()
        if text:
            suggestions.append(text)
        if len(suggestions) >= limit:
            break
    return suggestions


def _serper_related_queries(query: str, settings: Settings, limit: int = 10) -> list[str]:
    api_key = settings.serper_api_key.get_secret_value().strip()
    if not api_key:
        return []
    try:
        response = httpx.post(
            "https://google.serper.dev/search",
            headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
            json={"q": query, "gl": "ir", "hl": "fa", "num": 10},
            timeout=25.0,
        )
        response.raise_for_status()
        data = response.json()
    except Exception as exc:
        raise ScraperError(f"دریافت جست‌وجوهای مرتبط Serper ناموفق بود: {exc}") from exc

    related: list[str] = []
    for bucket in ("relatedSearches", "peopleAlsoAsk"):
        for item in data.get(bucket) or []:
            if isinstance(item, dict):
                value = item.get("query") or item.get("question") or item.get("value") or ""
            else:
                value = item
            text = normalize_persian(str(value or "")).strip()
            if text and text not in related:
                related.append(text)
            if len(related) >= limit:
                return related
    return related


def _related_from_search_results(query: str, settings: Settings, limit: int = 10) -> list[str]:
    """Tavily has no autocomplete: derive candidate phrases from result titles/snippets."""
    results = search_serp(query, settings, max_results=5)
    phrases: list[str] = []
    for result in results:
        for part in re.split(r"[|–—:\-]", result.title or ""):
            candidate = normalize_persian(part).strip(" .،,»«\"'")
            if 8 <= len(candidate) <= 70 and candidate not in phrases:
                phrases.append(candidate)
        for phrase, _score in extract_frequent_phrases(result.snippet or "", top_n=4):
            if 2 <= len(phrase.split()) <= 5 and phrase not in phrases:
                phrases.append(phrase)
        if len(phrases) >= limit:
            break
    return phrases[:limit]


def get_search_suggestions(
    queries: list[str],
    settings: Settings,
    per_query: int = 8,
) -> tuple[list[str], list[str]]:
    """Collect Google autocomplete suggestions and related queries for seed phrases.

    Uses Serper autocomplete/related when a Serper key is configured, otherwise
    derives candidates from Tavily results. Raises SearchConfigError when no
    search provider is configured, ScraperError when every call fails.
    """
    seeds = [normalize_persian(query).strip() for query in queries if (query or "").strip()][:3]
    if not seeds:
        return [], []
    provider = settings.active_search_provider()
    if provider == "none":
        raise SearchConfigError(
            "هیچ سرویس جست‌جویی تنظیم نشده است. TAVILY_API_KEY یا SERPER_API_KEY را در .env قرار دهید."
        )

    has_serper = bool(settings.serper_api_key.get_secret_value().strip())
    suggestions: list[str] = []
    related: list[str] = []
    errors: list[str] = []

    def add(target: list[str], values: list[str], limit: int) -> None:
        for value in values:
            text = normalize_persian(value).strip()
            if text and text not in target:
                target.append(text)
            if len(target) >= limit:
                break

    for seed in seeds:
        if has_serper:
            try:
                add(suggestions, _serper_autocomplete(seed, settings, per_query), 15)
            except Exception as exc:
                errors.append(str(exc))
            try:
                add(related, _serper_related_queries(seed, settings, per_query), 15)
            except Exception as exc:
                errors.append(str(exc))
        else:
            try:
                add(related, _related_from_search_results(seed, settings, per_query), 15)
            except Exception as exc:
                errors.append(str(exc))

    if not suggestions and not related and errors:
        raise ScraperError(errors[0])
    return suggestions[:15], related[:15]
