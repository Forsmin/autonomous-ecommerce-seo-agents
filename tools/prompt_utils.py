"""Shared prompt-building helpers: compact JSON digests of state objects."""

from __future__ import annotations

import json
from typing import Any, Optional

from state.graph_state import CompetitorPage, DraftContent, PageContext, SEOBrief
from tools.text_utils import html_to_text, normalize_persian


def to_json(data: Any, max_chars: Optional[int] = None) -> str:
    """Compact, Persian-safe JSON for prompts."""
    text = json.dumps(data, ensure_ascii=False, indent=1, default=str)
    if max_chars and len(text) > max_chars:
        text = text[:max_chars].rsplit("\n", 1)[0] + "\n... (ادامه کوتاه شد)"
    return text


def page_digest(page: Optional[PageContext], *, max_images: int = 12) -> dict[str, Any]:
    if page is None:
        return {}
    return {
        "url": page.url,
        "page_type": page.page_type,
        "name": normalize_persian(page.name),
        "short_description": html_to_text(page.short_description)[:500],
        "current_description_excerpt": html_to_text(page.description_html)[:1200],
        "price": page.price,
        "regular_price": page.regular_price,
        "currency": page.currency,
        "sku": page.sku,
        "categories": page.categories,
        "attributes": page.attributes,
        "images": [
            {"src": image.src, "alt": image.alt, "filename": image.filename}
            for image in page.images[:max_images]
        ],
        "current_meta_title": page.meta_title,
        "current_meta_description": page.meta_description,
        "existing_schema_types": page.existing_schema_types,
        "related_links": page.related_links[:10],
    }


def competitor_digest(competitors: list[CompetitorPage]) -> list[dict[str, Any]]:
    digest: list[dict[str, Any]] = []
    for rank, competitor in enumerate(competitors, start=1):
        digest.append(
            {
                "rank": rank,
                "url": competitor.url,
                "status": competitor.status,
                "title": competitor.title,
                "meta_description": competitor.meta_description,
                "h1": competitor.h1,
                "h2": competitor.h2[:15],
                "h3": competitor.h3[:15],
                "word_count": competitor.word_count,
                "lsi_keywords": [item.keyword for item in competitor.lsi_keywords[:12]],
                "faq_questions": [item.question for item in competitor.faqs[:8]],
                "schema_types": competitor.schema_types,
                "has_breadcrumb": competitor.has_breadcrumb,
                "internal_link_count": competitor.internal_link_count,
                "image_count": competitor.image_count,
                "images_without_alt": competitor.images_without_alt,
                "error": competitor.error,
            }
        )
    return digest


def draft_digest(draft: DraftContent) -> dict[str, Any]:
    return {
        "meta_title": draft.meta_title,
        "meta_description": draft.meta_description,
        "h1": draft.h1,
        "intro": draft.intro,
        "category_description": draft.category_description,
        "sizing_and_fabric_tips": draft.sizing_and_fabric_tips,
        "faq": [item.model_dump() for item in draft.faq],
    }


def brief_digest(brief: Optional[SEOBrief]) -> dict[str, Any]:
    if brief is None:
        return {}
    return brief.model_dump()


def format_feedback(feedback: list[str]) -> str:
    return "\n".join(f"{index}. {note}" for index, note in enumerate(feedback, start=1))
