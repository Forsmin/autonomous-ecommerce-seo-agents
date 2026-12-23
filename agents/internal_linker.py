"""Autonomous internal linking agent (`internal_linker`) + site knowledge graph.

Maintains `data/site_knowledge_graph.json` (categories, products, posts, pages
on the site). Before every publish it:
1. Refreshes the graph from WooCommerce/WordPress (cached up to 24h).
2. Selects 2-4 natural contextual internal links for the current page
   (blog guides -> categories, categories -> top products, related products ->
   each other) and prefers orphan pages (pages with no inbound links).
3. Injects a short contextual paragraph with 2-4 real links into the draft.
   The draft body is Markdown; the deployer converts each `[anchor](url)` to
   `<a href="url">anchor</a>` in the final Persian HTML body.
   so every generated text carries internal links and orphan pages get linked.

Also keeps `data/site_catalog.json` (categories, products, posts, pages) in sync
for the daily scheduler job and the autopilot.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import unquote, urlparse

from pydantic import BaseModel, Field

from config.logging import log_agent, log_warning
from config.settings import Settings
from state.graph_state import (
    DraftContent,
    GraphState,
    InternalLink,
    KeywordStrategy,
    PageContext,
)
from tools.cms_connector import get_connector
from tools.text_utils import normalize_persian, tokenize, truncate_at_word, unique_preserve_order

LINKS_MARKER = "**پیشنهاد مطالعه از فشن پوش:**"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class SiteLink(BaseModel):
    source: str
    target: str
    added_at: str = ""


class SiteNode(BaseModel):
    url: str
    title: str = ""
    node_type: str = "page"  # product | category | post | page
    slug: str = ""
    keywords: list[str] = Field(default_factory=list)
    updated_at: str = ""


class SiteKnowledgeGraph(BaseModel):
    site_domain: str = ""
    updated_at: str = ""
    nodes: list[SiteNode] = Field(default_factory=list)
    links: list[SiteLink] = Field(default_factory=list)


# -----------------------------------------------------------------------------
# Persistence
# -----------------------------------------------------------------------------
def graph_path(settings: Settings):
    return settings.ensure_data_dir() / "site_knowledge_graph.json"


def normalize_url(url: str) -> str:
    return (url or "").strip().split("#")[0].rstrip("/")


def load_site_graph(settings: Settings) -> SiteKnowledgeGraph:
    path = graph_path(settings)
    if not path.exists():
        return SiteKnowledgeGraph(site_domain=settings.site_domain)
    try:
        import json

        data = json.loads(path.read_text(encoding="utf-8"))
        graph = SiteKnowledgeGraph.model_validate(data)
        graph.site_domain = graph.site_domain or settings.site_domain
        return graph
    except Exception:
        return SiteKnowledgeGraph(site_domain=settings.site_domain)


def catalog_path(settings: Settings):
    return settings.ensure_data_dir() / "site_catalog.json"


def site_index_path(settings: Settings):
    return settings.ensure_data_dir() / "site_index.json"


def load_site_index(settings: Settings) -> list[dict[str, Any]]:
    """Load the lightweight local index `data/site_index.json`."""
    import json

    path = site_index_path(settings)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        items = data.get("items") if isinstance(data, dict) else data
        return [item for item in (items or []) if isinstance(item, dict) and item.get("url")]
    except Exception:
        return []


def save_site_index(settings: Settings, items: list[dict[str, Any]]) -> str:
    """Write `data/site_index.json` with url, title, keyword, entity_type per page."""
    import json

    clean: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        url = normalize_url(str(item.get("url") or ""))
        if not url or url in seen:
            continue
        seen.add(url)
        clean.append(
            {
                "url": url,
                "title": str(item.get("title") or ""),
                "keyword": str(item.get("keyword") or ""),
                "entity_type": str(item.get("entity_type") or "page"),
            }
        )
    payload = {
        "site_domain": settings.site_domain,
        "updated_at": _now_iso(),
        "count": len(clean),
        "items": clean,
    }
    path = site_index_path(settings)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(path)


def register_page_in_index(
    settings: Settings,
    *,
    url: str,
    title: str = "",
    keyword: str = "",
    entity_type: str = "page",
) -> str:
    """Insert or update one page in `data/site_index.json` (called by deployer)."""
    key = normalize_url(url)
    if not key:
        return ""
    items = load_site_index(settings)
    updated = False
    for item in items:
        if normalize_url(str(item.get("url") or "")) == key:
            if title:
                item["title"] = normalize_persian(title)
            if keyword:
                item["keyword"] = normalize_persian(keyword)
            if entity_type:
                item["entity_type"] = entity_type
            updated = True
            break
    if not updated:
        items.append(
            {
                "url": key,
                "title": normalize_persian(title),
                "keyword": normalize_persian(keyword),
                "entity_type": entity_type or "page",
            }
        )
    return save_site_index(settings, items)


def save_site_catalog(settings: Settings, graph: SiteKnowledgeGraph) -> str:
    """Write the lightweight local catalog index `data/site_catalog.json`."""
    import json

    buckets: dict[str, list[dict[str, Any]]] = {"categories": [], "products": [], "posts": [], "pages": []}
    key_for = {"category": "categories", "product": "products", "post": "posts", "page": "pages"}
    for node in graph.nodes:
        buckets[key_for.get(node.node_type, "pages")].append(
            {
                "url": node.url,
                "title": node.title,
                "slug": node.slug,
                "keywords": list(node.keywords),
                "updated_at": node.updated_at,
            }
        )
    payload = {
        "site_domain": settings.site_domain,
        "updated_at": _now_iso(),
        "counts": {name: len(items) for name, items in buckets.items()},
        **buckets,
    }
    path = catalog_path(settings)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        save_site_index(
            settings,
            [
                {
                    "url": node.url,
                    "title": node.title,
                    "keyword": node.keywords[0] if node.keywords else "",
                    "entity_type": node.node_type,
                }
                for node in graph.nodes
            ],
        )
    except Exception as exc:  # pragma: no cover - defensive
        log_warning(f"نوشتن ایندکس سایت ناموفق بود: {exc}")
    return str(path)


def sync_site_catalog(settings: Settings, *, warnings: Optional[list[str]] = None) -> dict[str, Any]:
    """Refresh `data/site_catalog.json` from WooCommerce/WordPress (daily job)."""
    warnings = warnings if warnings is not None else []
    graph = refresh_site_graph(settings, force=True, warnings=warnings)
    path = save_site_catalog(settings, graph)
    counts: dict[str, int] = {"categories": 0, "products": 0, "posts": 0, "pages": 0}
    key_for = {"category": "categories", "product": "products", "post": "posts", "page": "pages"}
    for node in graph.nodes:
        counts[key_for.get(node.node_type, "pages")] += 1
    return {
        "path": path,
        "index_path": str(site_index_path(settings)),
        "counts": counts,
        "total": len(graph.nodes),
    }


def save_site_graph(settings: Settings, graph: SiteKnowledgeGraph) -> str:
    path = graph_path(settings)
    graph.site_domain = settings.site_domain
    graph.updated_at = _now_iso()
    path.write_text(graph.model_dump_json(indent=2), encoding="utf-8")
    try:
        save_site_catalog(settings, graph)
    except Exception as exc:  # pragma: no cover - defensive
        log_warning(f"نوشتن کاتالوگ سایت ناموفق بود: {exc}")
    return str(path)


def _parse_iso(value: str) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat((value or "").replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except Exception:
        return None


# -----------------------------------------------------------------------------
# Graph building
# -----------------------------------------------------------------------------
def _node_type_from_page(page: PageContext) -> str:
    if page.page_type in ("product", "category"):
        return page.page_type
    if page.cms_entity == "post":
        return "post"
    if page.cms_entity == "product":
        return "product"
    if page.cms_entity == "product_cat":
        return "category"
    return "page"


def _page_url_guess(settings: Settings, page_type: str, slug: str, cms_id: Optional[int]) -> str:
    root = settings.site_root
    if page_type == "product":
        return f"{root}/product/{slug}/" if slug else f"{root}/?p={cms_id or ''}"
    if page_type == "category":
        return f"{root}/product-category/{slug}/" if slug else f"{root}/?cat={cms_id or ''}"
    return f"{root}/{slug}/" if slug else f"{root}/?p={cms_id or ''}"


def _upsert_node(graph: SiteKnowledgeGraph, node: SiteNode, keywords: Optional[list[str]] = None) -> SiteNode:
    key = normalize_url(node.url)
    merged_keywords = unique_preserve_order(list(node.keywords) + list(keywords or []))[:15]
    for existing in graph.nodes:
        if normalize_url(existing.url) == key:
            if node.title:
                existing.title = node.title
            if node.node_type and node.node_type != "page":
                existing.node_type = node.node_type
            if node.slug:
                existing.slug = node.slug
            existing.keywords = unique_preserve_order(list(existing.keywords) + merged_keywords)[:15]
            existing.updated_at = _now_iso()
            return existing
    fresh = node.model_copy(update={"keywords": merged_keywords, "updated_at": _now_iso()})
    graph.nodes.append(fresh)
    return fresh


def _catalog_nodes(settings: Settings, warnings: list[str]) -> list[SiteNode]:
    """Read real site pages from the CMS connector (WooCommerce / WordPress)."""
    connector = None
    try:
        connector = get_connector(settings)
    except Exception as exc:
        warnings.append(f"خواندن فهرست صفحات سایت برای گراف دانش ناموفق بود: {exc}")
        return []
    if connector is None:
        return []
    nodes: list[SiteNode] = []
    try:
        pages = connector.list_site_pages()
        for page in pages:
            url = normalize_url(page.url)
            if not url.startswith(("http://", "https://")):
                continue
            nodes.append(
                SiteNode(
                    url=url,
                    title=normalize_persian(page.name or ""),
                    node_type=_node_type_from_page(page),
                    slug=page.slug or "",
                    keywords=unique_preserve_order(list(page.categories) + [page.name or ""]),
                )
            )
    except Exception as exc:
        warnings.append(f"دریافت فهرست صفحات سایت ناموفق بود: {exc}")
    finally:
        connector.close()
    return nodes


def _strategy_keywords(strategy: Optional[KeywordStrategy]) -> list[str]:
    if strategy is None:
        return []
    return list(
        dict.fromkeys(
            [strategy.primary_keyword]
            + list(strategy.secondary_keywords)
            + list(strategy.lsi_keywords[:8])
        )
    )


def refresh_site_graph(
    settings: Settings,
    *,
    page: Optional[PageContext] = None,
    strategy: Optional[KeywordStrategy] = None,
    force: bool = False,
    max_age_hours: float = 24.0,
    warnings: Optional[list[str]] = None,
) -> SiteKnowledgeGraph:
    """Load the site graph, refresh it from CMS when stale, and upsert the current page."""
    warnings = warnings if warnings is not None else []
    graph = load_site_graph(settings)
    updated = _parse_iso(graph.updated_at)
    stale = (
        force
        or not graph.nodes
        or updated is None
        or (datetime.now(timezone.utc) - updated).total_seconds() > max_age_hours * 3600
    )
    if stale:
        catalog = _catalog_nodes(settings, warnings)
        for node in catalog:
            _upsert_node(graph, node)
        if catalog:
            log_agent("internal_linker", f"گراف دانش سایت از CMS بازسازی شد: {len(graph.nodes)} صفحه.")

    if page is not None:
        url = normalize_url(page.url)
        if url.startswith(("http://", "https://")):
            keywords = _strategy_keywords(strategy)
            keywords.extend([page.name or ""] + list(page.categories or []))
            if not page.name and not graph.nodes:
                keywords.append(settings.site_name)
            node = SiteNode(
                url=url,
                title=normalize_persian(page.name or ""),
                node_type=_node_type_from_page(page),
                slug=page.slug or "",
                keywords=[keyword for keyword in keywords if keyword],
            )
            _upsert_node(graph, node)

        # Fallback: when the graph is still empty, use the page's own related links.
        if len(graph.nodes) <= 1 and page.related_links:
            for related in page.related_links[:10]:
                if normalize_url(related) == normalize_url(page.url) or not related.startswith(("http://", "https://", "/")):
                    continue
                absolute = related if related.startswith("http") else settings.site_root + related
                slug = unquote(urlparse(absolute).path.rstrip("/").rsplit("/", 1)[-1]).replace("-", " ")
                _upsert_node(
                    graph,
                    SiteNode(
                        url=normalize_url(absolute),
                        title=normalize_persian(slug) or "صفحهٔ مرتبط",
                        node_type="page",
                        slug=slug,
                    ),
                )

    save_site_graph(settings, graph)
    return graph


# -----------------------------------------------------------------------------
# Link selection
# -----------------------------------------------------------------------------
def _detect_gender_group(text: str) -> str:
    t = normalize_persian(text or "").casefold()
    if any(w in t for w in ("مردانه","آقایان","پسرانه","men-clothing","men-")): return "men"
    if any(w in t for w in ("زنانه","بانوان","دخترانه","women-clothing","woman-","girls-")): return "women"
    if any(w in t for w in ("بچگانه","کودک","نوزاد","kids-clothing","kids")): return "kids"
    return "general"

def _detect_gender_group(text: str) -> str:
    t = normalize_persian(text or "").casefold()
    if any(w in t for w in ("مردانه","آقایان","پسرانه","men-clothing","men-")): return "men"
    if any(w in t for w in ("زنانه","بانوان","دخترانه","women-clothing","woman-","girls-")): return "women"
    if any(w in t for w in ("بچگانه","کودک","نوزاد","kids-clothing","kids")): return "kids"
    return "general"

def _score_candidate(
    node: SiteNode,
    *,
    page: PageContext,
    page_type: str,
    query_tokens: set[str],
    inbound: Counter[str],
) -> float:
    score = 0.0
    node_norm = normalize_url(node.url)
    if inbound.get(node_norm, 0) == 0:
        score += 3.0  # orphan page: link to it to eliminate orphan pages
    if page_type == "category":
        if node.node_type == "product":
            score += 2.5
        elif node.node_type in ("post", "page"):
            score += 1.5
    elif page_type == "product":
        if node.node_type == "category":
            score += 3.0
        elif node.node_type == "product":
            score += 1.5
        elif node.node_type == "post":
            score += 1.0
    else:  # post / page (blog guides)
        if node.node_type == "category":
            score += 3.0
        elif node.node_type in ("post", "page"):
            score += 1.0

    node_text = " ".join([node.title, " ".join(node.keywords)])
    node_tokens = {token for token in tokenize(node_text) if len(token) >= 3}
    overlap = len(node_tokens & query_tokens)
    score += min(overlap, 6) * 0.5

    category_names = [normalize_persian(cat) for cat in (page.categories or []) if cat]
    for category in category_names:
        category_key = category.casefold()
        if category_key and (category_key in node.title.casefold() or category_key in " ".join(node.keywords).casefold()):
            score += 2.0
            break
    if node.title and page.name and page.name.casefold() == node.title.casefold():
        score -= 1.0
    sg = _detect_gender_group(f"{page.url} {page.name} {page.categories}")
    dg = _detect_gender_group(f"{node.url} {node.title} {node.keywords}")
    if sg in ("men","women","kids") and dg in ("men","women","kids") and sg != dg:
        return -9999.0
    sg = _detect_gender_group(f"{page.url} {page.name} {page.categories}")
    dg = _detect_gender_group(f"{node.url} {node.title} {node.keywords}")
    if sg in ("men","women","kids") and dg in ("men","women","kids") and sg != dg:
        score -= 50.0
    return score


def select_internal_links(
    graph: SiteKnowledgeGraph,
    *,
    page: PageContext,
    strategy: Optional[KeywordStrategy],
    settings: Settings,
) -> list[InternalLink]:
    """Pick 2-4 natural internal links, preferring orphan and related pages."""
    target_norm = normalize_url(page.url)
    page_type = _node_type_from_page(page)
    keywords_text = " ".join(
        [strategy.primary_keyword if strategy else ""]
        + (strategy.secondary_keywords if strategy else [])
        + [page.name or ""]
        + list(page.categories or [])
    )
    query_tokens = {token for token in tokenize(keywords_text) if len(token) >= 3}
    inbound = Counter(normalize_url(link.target) for link in graph.links)

    candidates: list[tuple[float, SiteNode]] = []
    for node in graph.nodes:
        node_url = normalize_url(node.url)
        if not node_url or node_url == target_norm:
            continue
        if not node_url.startswith(("http://", "https://")):
            continue
        score = _score_candidate(
            node, page=page, page_type=page_type, query_tokens=query_tokens, inbound=inbound
        )
        if score <= -1000:
            continue
        candidates.append((score, node))

    candidates.sort(key=lambda pair: (-pair[0], pair[1].title or pair[1].url))
    desired = min(4, max(2, settings.min_internal_links + 1))
    links: list[InternalLink] = []
    seen: set[str] = {target_norm}
    for score, node in candidates:
        if score < 1.5:
            continue
        node_url = normalize_url(node.url)
        if node_url in seen:
            continue
        anchor = normalize_persian(node.title or unquote(urlparse(node_url).path.rstrip("/").rsplit("/", 1)[-1]).replace("-", " "))
        anchor = truncate_at_word(anchor or "مشاهدهٔ صفحهٔ مرتبط", 45)
        orphan = inbound.get(node_url, 0) == 0
        rationale = "لینک داخلی خودکار از گراف دانش سایت"
        if orphan:
            rationale += " — صفحهٔ بدون لینک ورودی (رفع یتیمی)"
        elif score >= 3:
            rationale += " — صفحهٔ مرتبط و اولویت‌دار"
        links.append(
            InternalLink(
                anchor_text=anchor,
                target_url=node.url if node.url.startswith("http") else settings.site_root + node.url,
                rationale=rationale,
                placement="پایان بخش توضیحات — پاراگراف پیشنهاد مطالعه",
            )
        )
        seen.add(node_url)
        if len(links) >= desired:
            break

    # Last resort: real related links already present on the target page.
    if len(links) < settings.min_internal_links:
        for related in page.related_links:
            raw = (related or "").strip()
            if not raw or raw.startswith(("#", "mailto:", "tel:")):
                continue
            absolute = raw if raw.startswith(("http://", "https://")) else settings.site_root + "/" + raw.lstrip("/")
            node_url = normalize_url(absolute)
            if node_url in seen:
                continue
            slug = unquote(urlparse(absolute).path.rstrip("/").rsplit("/", 1)[-1]).replace("-", " ")
            anchor = truncate_at_word(normalize_persian(slug) or "مشاهدهٔ صفحهٔ مرتبط", 45)
            links.append(
                InternalLink(
                    anchor_text=anchor,
                    target_url=absolute,
                    rationale="لینک داخلی از صفحات مرتبط همین صفحه",
                    placement="پایان بخش توضیحات — پاراگراف پیشنهاد مطالعه",
                )
            )
            seen.add(node_url)
            if len(links) >= desired:
                break
    return links


def inject_links_into_draft(draft: DraftContent, links: list[InternalLink]) -> DraftContent:
    """Append a natural contextual paragraph with Markdown links (idempotent)."""
    body = (draft.category_description or "").rstrip()
    lines = [line for line in body.splitlines() if LINKS_MARKER not in line]
    cleaned = "\n".join(lines).rstrip()
    if not links:
        return draft.model_copy(update={"category_description": cleaned})
    parts = [f"[{link.anchor_text}]({link.target_url})" for link in links]
    if len(parts) == 1:
        sentence = f"{LINKS_MARKER} {parts[0]} را ببینید."
    else:
        sentence = f"{LINKS_MARKER} {('، '.join(parts[:-1]))} و {parts[-1]} را ببینید."
    updated = f"{cleaned}\n\n{sentence}".strip()
    return draft.model_copy(update={"category_description": updated})


def run_internal_linker(state: GraphState, settings: Settings) -> dict[str, Any]:
    """LangGraph node: refresh site graph, pick links, inject them into the draft."""
    draft = state.get("draft_content")
    if draft is None:
        raise RuntimeError("پیش‌نویس محتوا در وضعیت موجود نیست؛ لینک‌ساز داخلی نمی‌تواند اجرا شود.")
    page = state.get("page_data")
    target_url = state["target_url"]
    if page is None:
        page = PageContext(url=target_url)
    strategy = state.get("keyword_strategy")
    warnings: list[str] = []

    graph = refresh_site_graph(settings, page=page, strategy=strategy, warnings=warnings)
    links = select_internal_links(graph, page=page, strategy=strategy, settings=settings)
    updated_draft = inject_links_into_draft(draft, links)

    # Remember injected edges so orphan detection improves over time.
    added = 0
    existing_edges = {(normalize_url(edge.source), normalize_url(edge.target)) for edge in graph.links}
    for link in links:
        edge = (normalize_url(target_url), normalize_url(link.target_url))
        if edge not in existing_edges:
            graph.links.append(SiteLink(source=target_url, target=link.target_url, added_at=_now_iso()))
            existing_edges.add(edge)
            added += 1
    graph.links = graph.links[-500:]
    save_site_graph(settings, graph)

    notes = [
        f"گراف دانش سایت: {len(graph.nodes)} صفحه | {len(links)} لینک داخلی متنی در متن تزریق شد"
        + (f" ({added} یال جدید ثبت شد)." if added else ".")
    ]
    if len(links) < settings.min_internal_links:
        message = (
            "گراف دانش سایت به‌اندازهٔ کافی صفحهٔ مرتبط ندارد؛ "
            "برای لینک‌سازی کامل، CMS ووکامرس/وردپرس را تنظیم کنید تا گراف ساخته شود."
        )
        notes.append(message)
        warnings.append(message)
        log_warning(message)

    log_agent(
        "internal_linker",
        f"لینک‌های داخلی انتخاب‌شده ({len(links)}): "
        + (" | ".join(f"«{link.anchor_text}» ← {link.target_url}" for link in links) or "—"),
    )
    return {
        "draft_content": updated_draft,
        "internal_links": links,
        "internal_linker_notes": notes,
        "warnings": warnings,
    }
