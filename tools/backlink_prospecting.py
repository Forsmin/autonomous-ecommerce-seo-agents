"""White-hat backlink prospecting for FashionPoosh (فشن پوش).

Discovers public backlink opportunities in the Persian web with advanced Google
operators through Tavily or Serper:

1. Unlinked brand mentions   ``"فشن پوش" OR "فشن‌پوش" OR "fashionpoosh" -site:<own>``
2. Guest post / fashion PR   ``"ارسال رپورتاژ" OR "همکاری با نویسندگان" ...``
3. Directories / roundups    store directories and "best shops" lists
4. Competitor footprint      pages that mention competitor domains/brands

Safety: this module only reads public search results and public pages. It never
sends messages, submits forms, buys links, or posts comments.
"""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from config.logging import log_agent
from config.settings import Settings
from state.offpage_state import BacklinkProspect, ProspectType
from tools.serp_scraper import SearchConfigError, SearchResult, fetch_html, search_serp
from tools.text_utils import ZWNJ, normalize_for_match, normalize_persian, tokenize, unique_preserve_order

# Social networks, marketplaces and search engines are not outreach targets.
EXCLUDED_DOMAINS: frozenset[str] = frozenset(
    {
        "instagram.com",
        "facebook.com",
        "t.me",
        "telegram.me",
        "telegram.org",
        "youtube.com",
        "youtu.be",
        "twitter.com",
        "x.com",
        "pinterest.com",
        "linkedin.com",
        "aparat.com",
        "wikipedia.org",
        "google.com",
        "google.co",
        "digikala.com",
        "torob.com",
        "basalam.com",
        "sheypoor.com",
        "divar.ir",
        "wordpress.com",
        "blogfa.com",
        "blog.ir",
        "mihanblog.com",
    }
)

SKIP_PATH_RE = re.compile(
    r"/(cart|checkout|login|signin|sign-in|register|account|wp-admin|wp-login|feed)(/|$|[?.])",
    re.IGNORECASE,
)
NON_CONTENT_EXT_RE = re.compile(
    r"\.(pdf|docx?|xlsx?|pptx?|zip|rar|jpe?g|png|gif|webp|svg|mp4|mp3)(\?|$)",
    re.IGNORECASE,
)
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
BAD_EMAIL_HINTS = ("example.", "noreply", "no-reply", "donotreply", "wordpress@", "sentry", "wixpress")

BASE_SCORES: dict[str, int] = {
    "unlinked_mention": 55,
    "guest_post": 50,
    "competitor_footprint": 42,
    "directory": 38,
}
FASHION_TOKENS = {
    "مد",
    "پوشاک",
    "لباس",
    "مانتو",
    "شومیز",
    "استایل",
    "فشن",
    "پوشیدنی",
    "مجلهمد",
    "زنانه",
    "کیف",
    "کفش",
    "fashion",
    "style",
    "clothing",
}
CONTACT_HINTS = (
    "تماس",
    "ارتباط",
    "درباره",
    "contact",
    "about",
    "advertis",
    "تبلیغات",
    "همکاری",
    "رپورتاژ",
    "collab",
    "پذیرش",
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _host(url: str) -> str:
    return urlparse(url).netloc.lower().removeprefix("www.")


def prospect_id(url: str) -> str:
    """Stable short id from a normalized URL."""
    normalized = url.strip().lower().replace("http://", "https://").rstrip("/")
    return hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:10]


def _is_excluded_domain(host: str) -> bool:
    host = host.lower().removeprefix("www.")
    return any(host == blocked or host.endswith("." + blocked) for blocked in EXCLUDED_DOMAINS)


def _is_eligible_url(url: str, settings: Settings) -> bool:
    if not re.match(r"^https?://", url or ""):
        return False
    host = _host(url)
    own = settings.site_domain.lower().removeprefix("www.")
    if not host or host == own or host.endswith("." + own):
        return False
    if _is_excluded_domain(host):
        return False
    parsed = urlparse(url)
    if SKIP_PATH_RE.search(parsed.path) or NON_CONTENT_EXT_RE.search(parsed.path):
        return False
    return True


# =============================================================================
# Google operator queries
# =============================================================================
def build_brand_queries(settings: Settings) -> list[str]:
    brand = settings.site_name.strip()
    brand_zwnj = brand.replace(" ", ZWNJ)
    brand_en = settings.site_brand_en.strip()
    variants = unique_preserve_order([f'"{brand}"', f'"{brand_zwnj}"', f'"{brand_en}"'])
    return [f'{" OR ".join(variants)} -site:{settings.site_domain}']


def build_guest_post_queries(settings: Settings) -> list[str]:
    domain = settings.site_domain
    return [
        f'"ارسال رپورتاژ" OR "همکاری با نویسندگان" (پوشاک OR مد OR لباس) -site:{domain}',
        f'"مجله مد و پوشاک" OR "مجله مد" ("ارسال رپورتاژ" OR "همکاری با ما") -site:{domain}',
    ]


def build_directory_queries(settings: Settings) -> list[str]:
    domain = settings.site_domain
    return [
        f'("فهرست فروشگاه‌های اینترنتی پوشاک" OR "دایرکتوری فروشگاه‌های پوشاک" OR "معرفی فروشگاه اینترنتی پوشاک") -site:{domain}'
    ]


def build_footprint_query(label: str, competitor_domain: str) -> str:
    return f'"{label}" -site:{competitor_domain}'


# =============================================================================
# Classification and scoring
# =============================================================================
def classify_domain_category(title: str, snippet: str, domain: str, url: str) -> str:
    text = normalize_for_match(f"{title} {snippet} {domain} {url}")
    rules: list[tuple[tuple[str, ...], str]] = [
        (("دایرکتوری", "فهرست فروشگاه", "لیست فروشگاه", "directory", "راهنمای فروشگاه", "فهرست سایت"), "دایرکتوری / فهرست"),
        (("استارتاپ", "استارتاپها", "کسب و کار", "کسبوکار", "startup"), "رسانهٔ استارتاپی / کسب‌وکار"),
        (("انجمن", "فروم", "تالار گفتگو", "forum"), "انجمن گفتگو"),
        (("خبرگزاری", "اخبار", "news"), "رسانهٔ خبری"),
        (("مجله", "وبلاگ", "بلاگ", "blog", "magazine"), "وبلاگ / مجلهٔ مد"),
        (("فروشگاه", "خرید", "shop", "store"), "فروشگاه آنلاین"),
    ]
    for keywords, label in rules:
        if any(keyword in text for keyword in keywords):
            return label
    return "وب‌سایت محتوایی"


def _compute_priority(
    prospect_type: ProspectType,
    title: str,
    snippet: str,
    domain: str,
    links_to_us: Optional[bool],
    has_contact: bool,
) -> tuple[int, str, Optional[str]]:
    """Return (score, priority, forced_status)."""
    score = BASE_SCORES[prospect_type]
    tokens = set(tokenize(f"{title} {snippet}"))
    if tokens & FASHION_TOKENS or any(key in domain for key in ("fashion", "mod", "poush", "pushak", "libas", "style")):
        score += 12
    text = normalize_for_match(f"{title} {snippet} {domain}")
    if prospect_type == "guest_post" and any(
        keyword in text for keyword in ("رپورتاژ", "همکاری", "نویسنده", "مقاله", "تبلیغات")
    ):
        score += 12
    if prospect_type in ("competitor_footprint", "directory") and any(
        keyword in text for keyword in ("فهرست", "لیست", "دایرکتوری", "مقایسه", "بهترین", "معرفی")
    ):
        score += 10
    if links_to_us is False:
        score += 14
    if has_contact:
        score += 8
    if domain.endswith(".ir"):
        score += 3

    forced_status: Optional[str] = None
    if links_to_us is True:
        score -= 35
        forced_status = "already_linked"
    score = max(5, min(100, score))

    if forced_status == "already_linked":
        return score, "low", forced_status
    if score >= 68:
        return score, "high", None
    if score >= 45:
        return score, "medium", None
    return score, "low", None


# =============================================================================
# Page inspection (link status, public contact page, public email)
# =============================================================================
@dataclass
class ProspectInspection:
    ok: bool = False
    links_to_us: Optional[bool] = None
    contact_url: str = ""
    contact_email: str = ""


def _valid_email(candidate: str) -> bool:
    candidate = candidate.strip().lower().strip(".")
    if not EMAIL_RE.fullmatch(candidate):
        return False
    if any(hint in candidate for hint in BAD_EMAIL_HINTS):
        return False
    tld = candidate.rsplit(".", 1)[-1]
    if tld in {"png", "jpg", "jpeg", "gif", "webp", "svg", "css", "js"}:
        return False
    return True


def inspect_html(html: str, url: str, settings: Settings) -> ProspectInspection:
    """Pure HTML inspection: does the page link to us, and what contact info is public?"""
    soup = BeautifulSoup(html, "html.parser")
    own = settings.site_domain.lower().removeprefix("www.")

    links_to_us = False
    for anchor in soup.find_all("a", href=True):
        href = str(anchor["href"]).strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        absolute = urljoin(url, href)
        host = _host(absolute)
        if host == own or host.endswith("." + own):
            links_to_us = True
            break

    contact_url = ""
    for anchor in soup.find_all("a", href=True):
        href = str(anchor["href"]).strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        key = normalize_for_match(anchor.get_text(" ") + " " + href)
        if any(hint in key for hint in CONTACT_HINTS):
            absolute = urljoin(url, href)
            if absolute.startswith(("http://", "https://")):
                contact_url = absolute
                break
    if not contact_url:
        path = urlparse(url).path.rstrip("/").lower()
        if any(token in path for token in ("contact", "تماس", "about", "درباره", "advertis", "رپورتاژ")):
            contact_url = url

    email = ""
    for anchor in soup.find_all("a", href=re.compile(r"^mailto:", re.IGNORECASE)):
        candidate = str(anchor["href"]).split("mailto:", 1)[-1].split("?")[0].strip().lower()
        if _valid_email(candidate):
            email = candidate
            break
    if not email:
        for match in EMAIL_RE.findall(soup.get_text(" ")):
            candidate = match.lower().strip(".")
            if _valid_email(candidate):
                email = candidate
                break

    return ProspectInspection(ok=True, links_to_us=links_to_us, contact_url=contact_url, contact_email=email)


def inspect_prospect(url: str, settings: Settings, delay: float = 0.0) -> ProspectInspection:
    """Fetch one public page and inspect it. Never raises for network errors."""
    if delay > 0:
        time.sleep(delay)
    try:
        html = fetch_html(url, settings)
    except Exception:
        return ProspectInspection(ok=False)
    try:
        return inspect_html(html, url, settings)
    except Exception:
        return ProspectInspection(ok=False)


# =============================================================================
# Discovery pipeline
# =============================================================================
@dataclass
class DiscoveryResult:
    prospects: list[BacklinkProspect] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    competitor_domains: list[str] = field(default_factory=list)


def _resolve_competitor_targets(
    settings: Settings,
    focus_keyword: Optional[str],
    warnings: list[str],
) -> list[tuple[str, str]]:
    """Return (competitor_domain, label_for_query) pairs, configured or auto-detected."""
    max_competitors = max(1, settings.offpage_max_competitor_domains)
    own = settings.site_domain.lower().removeprefix("www.")
    targets: list[tuple[str, str]] = []

    def acceptable(host: str) -> bool:
        host = host.lower().removeprefix("www.")
        return bool(host and "." in host and host != own and not host.endswith("." + own) and not _is_excluded_domain(host))

    configured_domains = settings.competitor_domains()
    configured_brands = settings.competitor_brands()
    for index, domain in enumerate(configured_domains):
        if len(targets) >= max_competitors:
            break
        domain = domain.removeprefix("www.")
        if not acceptable(domain) or any(domain == existing for existing, _ in targets):
            continue
        label = configured_brands[index] if index < len(configured_brands) else domain
        targets.append((domain, label))

    seeds = unique_preserve_order(([focus_keyword] if focus_keyword else []) + settings.seed_keywords())
    if len(targets) < max_competitors and seeds:
        for seed in seeds[:2]:
            if len(targets) >= max_competitors:
                break
            try:
                results = search_serp(seed, settings, max_results=5)
            except SearchConfigError:
                raise
            except Exception as exc:
                warnings.append(f"تشخیص خودکار رقبا با کلیدواژهٔ «{seed}» ناموفق بود: {exc}")
                continue
            for result in results:
                if len(targets) >= max_competitors:
                    break
                host = _host(result.url).removeprefix("www.")
                if acceptable(host) and all(host != existing for existing, _ in targets):
                    targets.append((host, host))
    if not targets:
        warnings.append("هیچ دامنهٔ رقیبی شناسایی نشد؛ بخش «اثر انگشت بکلینک رقبا» در این اجرا خالی است.")
    return targets


def discover_prospects(settings: Settings, focus_keyword: Optional[str] = None) -> DiscoveryResult:
    """Run all prospecting queries and return scored, deduplicated prospects."""
    warnings: list[str] = []
    queries_used: list[str] = []
    now = _now_iso()

    competitor_targets = _resolve_competitor_targets(settings, focus_keyword, warnings)
    if competitor_targets:
        log_agent(
            "offpage",
            "دامنه‌های رقیب برای تحلیل اثر انگشت بکلینک: " + "، ".join(domain for domain, _ in competitor_targets),
        )

    search_tasks: list[tuple[str, ProspectType]] = []
    search_tasks.extend((query, "unlinked_mention") for query in build_brand_queries(settings))
    search_tasks.extend((query, "guest_post") for query in build_guest_post_queries(settings))
    search_tasks.extend((query, "directory") for query in build_directory_queries(settings))
    for domain, label in competitor_targets:
        search_tasks.append((build_footprint_query(label, domain), "competitor_footprint"))

    seen_domains: dict[str, BacklinkProspect] = {}
    for query, prospect_type in search_tasks:
        queries_used.append(query)
        try:
            results: list[SearchResult] = search_serp(query, settings, max_results=settings.offpage_results_per_query)
        except SearchConfigError:
            raise
        except Exception as exc:
            warnings.append(f"جست‌وجوی «{query}» ناموفق بود: {exc}")
            continue

        for result in results:
            if not _is_eligible_url(result.url, settings):
                continue
            host = _host(result.url)
            if host in seen_domains:
                # Keep the first (higher-value) task result per domain.
                continue
            title = normalize_persian(result.title)[:250]
            snippet = normalize_persian(result.snippet)[:500]
            score, priority, forced_status = _compute_priority(prospect_type, title, snippet, host, None, False)
            prospect = BacklinkProspect(
                id=prospect_id(result.url),
                discovered_at=now,
                last_seen_at=now,
                prospect_type=prospect_type,
                status="new",
                domain=host,
                url=result.url,
                title=title,
                snippet=snippet,
                domain_category=classify_domain_category(title, snippet, host, result.url),
                source_query=query,
                priority_score=score,
                priority=priority,
            )
            if forced_status:
                prospect.status = forced_status  # type: ignore[assignment]
            seen_domains[host] = prospect
            if len(seen_domains) >= settings.offpage_max_prospects:
                break
        if len(seen_domains) >= settings.offpage_max_prospects:
            break

    prospects = sorted(seen_domains.values(), key=lambda p: (-p.priority_score, p.domain))
    log_agent(
        "offpage",
        f"پژوهش SERP تمام شد: {len(prospects)} دامنهٔ کاندید از {len(queries_used)} عبارت جست‌وجو.",
    )

    # Inspect pages (bounded, polite): link status + public contact info.
    budget = settings.offpage_max_lookups if settings.offpage_lookup_enabled else 0
    if budget > 0 and prospects:
        log_agent("offpage", f"بررسی صفحات کاندید برای یافتن صفحهٔ تماس، ایمیل عمومی و وضعیت لینک (سقف: {budget} صفحه)...")
        delay = max(0.0, settings.offpage_lookup_delay_seconds)
        fetched_any = False
        for prospect in prospects:
            if budget <= 0:
                break
            inspection = inspect_prospect(prospect.url, settings, delay=delay if fetched_any else 0.0)
            fetched_any = True
            budget -= 1

            links_to_us = inspection.links_to_us if inspection.ok else None
            contact_url = inspection.contact_url if inspection.ok else ""
            contact_email = inspection.contact_email if inspection.ok else ""

            # One extra polite fetch for a public email if still missing.
            homepage = f"{urlparse(prospect.url).scheme}://{urlparse(prospect.url).netloc}/"
            second_url = contact_url or homepage
            if inspection.ok and not contact_email and budget > 0 and second_url.rstrip("/") != prospect.url.rstrip("/"):
                second = inspect_prospect(second_url, settings, delay=delay)
                budget -= 1
                if second.ok:
                    contact_email = second.contact_email or contact_email
                    contact_url = contact_url or second.contact_url

            has_contact = bool(contact_email or contact_url)
            score, priority, forced_status = _compute_priority(
                prospect.prospect_type,
                prospect.title,
                prospect.snippet,
                prospect.domain,
                links_to_us,
                has_contact,
            )
            prospect.links_to_us = links_to_us
            prospect.contact_url = contact_url[:500]
            prospect.contact_email = contact_email
            prospect.priority_score = score
            prospect.priority = priority  # type: ignore[assignment]
            if forced_status == "already_linked" and prospect.status in ("new", "drafted"):
                prospect.status = "already_linked"
            if has_contact:
                prospect.outreach_channel = "email" if contact_email else "contact_page"

        prospects.sort(key=lambda p: (-p.priority_score, p.domain))
        log_agent(
            "offpage",
            "نتیجهٔ بررسی صفحات: "
            + f"{sum(1 for p in prospects if p.contact_email)} ایمیل عمومی، "
            + f"{sum(1 for p in prospects if p.links_to_us is True)} صفحهٔ دارای لینک به ما، "
            + f"{sum(1 for p in prospects if p.links_to_us is False)} اشارهٔ تأییدشدهٔ بدون لینک.",
        )

    return DiscoveryResult(
        prospects=prospects,
        queries=queries_used,
        warnings=warnings,
        competitor_domains=[domain for domain, _ in competitor_targets],
    )
