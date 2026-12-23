"""LangGraph state and strict Pydantic data contracts between agents.

Every agent receives a `GraphState` and returns a partial dict that is merged
into the state. Complex values are typed Pydantic models so that the data
contract between agents is validated at every step.
"""

from __future__ import annotations

import operator
import re
from typing import Annotated, Any, Literal, Optional, TypedDict

from pydantic import BaseModel, Field, field_validator

from state.offpage_state import SyndicationPack
from tools.text_utils import count_words

PageType = Literal["product", "category", "page", "unknown"]

# =============================================================================
# 1. Input / site data
# =============================================================================


class ImageAsset(BaseModel):
    """An image found on the target page."""

    src: str
    alt: str = ""
    filename: str = ""


class PageContext(BaseModel):
    """Everything we know about the target page (from CMS or from scraping)."""

    url: str
    page_type: PageType = "unknown"
    cms_entity: Optional[Literal["product", "product_cat", "page", "post"]] = None
    cms_id: Optional[int] = None
    slug: Optional[str] = None
    name: str = ""
    short_description: str = ""
    description_html: str = ""
    price: Optional[float] = None
    regular_price: Optional[float] = None
    currency: str = "IRR"
    sku: Optional[str] = None
    categories: list[str] = Field(default_factory=list)
    attributes: dict[str, list[str]] = Field(default_factory=dict)
    images: list[ImageAsset] = Field(default_factory=list)
    meta_title: Optional[str] = None
    meta_description: Optional[str] = None
    existing_schema_types: list[str] = Field(default_factory=list)
    related_links: list[str] = Field(default_factory=list)
    source: str = "manual"


# =============================================================================
# 2. Research outputs
# =============================================================================


class KeywordFrequency(BaseModel):
    keyword: str
    count: int = 0
    density_percent: float = 0.0


class FAQItem(BaseModel):
    question: str
    answer: str

    @field_validator("question", "answer")
    @classmethod
    def _strip(cls, value: str) -> str:
        return re.sub(r"\s+", " ", value or "").strip()


class CompetitorPage(BaseModel):
    """Structured extraction of one competitor SERP result."""

    url: str
    title: str = ""
    meta_description: str = ""
    h1: list[str] = Field(default_factory=list)
    h2: list[str] = Field(default_factory=list)
    h3: list[str] = Field(default_factory=list)
    headings: list[str] = Field(default_factory=list)  # ordered H1-H3
    word_count: int = 0
    lsi_keywords: list[KeywordFrequency] = Field(default_factory=list)
    faqs: list[FAQItem] = Field(default_factory=list)
    schema_types: list[str] = Field(default_factory=list)
    has_breadcrumb: bool = False
    internal_link_count: int = 0
    image_count: int = 0
    images_without_alt: int = 0
    status: Literal["ok", "fetch_failed", "parse_failed"] = "ok"
    error: Optional[str] = None
    fetched_at: Optional[str] = None


class OutlineSection(BaseModel):
    heading: str
    level: Literal[2, 3] = 2
    talking_points: list[str] = Field(default_factory=list)
    target_words: int = 80


class ContentGap(BaseModel):
    topic: str
    why_it_matters: str = ""
    recommendation: str = ""
    priority: Literal["high", "medium", "low"] = "medium"


class SEOBrief(BaseModel):
    """Structured Persian SEO brief produced by the researcher agent."""

    keyword: str
    search_intent: Literal["transactional", "commercial", "informational", "navigational", "mixed"] = "commercial"
    search_intent_fa: str = ""
    target_audience: str = ""
    content_angle: str = ""
    secondary_keywords: list[str] = Field(default_factory=list)
    lsi_keywords: list[str] = Field(default_factory=list)
    competitor_summary: str = ""
    content_gaps: list[ContentGap] = Field(default_factory=list)
    recommended_meta_title: str = ""
    recommended_meta_description: str = ""
    recommended_h1: str = ""
    outline: list[OutlineSection] = Field(default_factory=list)
    faq_questions: list[str] = Field(default_factory=list)
    recommended_word_count: int = Field(default=600, ge=150, le=5000)
    tone_guidelines: list[str] = Field(default_factory=list)
    cta: str = ""
    image_alt_guidance: str = ""
    internal_link_ideas: list[str] = Field(default_factory=list)
    generated_at: str = ""


# =============================================================================
# 3. Writer output
# =============================================================================


class DraftContent(BaseModel):
    """Structured Persian SEO copy produced by the writer agent."""

    meta_title: str
    meta_description: str
    h1: str
    intro: str = ""
    category_description: str
    sizing_and_fabric_tips: str = ""
    marketplace_title: str = ""
    faq: list[FAQItem] = Field(default_factory=list)

    @field_validator("meta_title", "meta_description", "h1", "intro", "category_description", "sizing_and_fabric_tips", "marketplace_title")
    @classmethod
    def _clean_text(cls, value: str) -> str:
        return (value or "").strip()

    def body_sections(self) -> list[str]:
        """All visible body markdown, without H1/meta/CTA duplication."""
        return [self.intro, self.category_description, self.sizing_and_fabric_tips]

    def body_text(self) -> str:
        """Visible body text including FAQ (used for density and coverage)."""
        parts = self.body_sections()
        for item in self.faq:
            parts.append(item.question)
            parts.append(item.answer)
        return "\n".join(part for part in parts if part)

    def word_count(self) -> int:
        return count_words(self.body_text())

    def headings(self) -> list[str]:
        """Markdown H2-H4 headings in the body, in order."""
        found: list[str] = []
        for line in self.body_text().splitlines():
            match = re.match(r"^\s{0,3}#{2,4}\s+(.+?)\s*#*\s*$", line)
            if match:
                found.append(match.group(1).strip())
        return found


# =============================================================================
# 4. Technical SEO output
# =============================================================================


class ProductSchemaSource(BaseModel):
    """LLM-safe fields for the Product JSON-LD node. URLs/prices are fixed in code."""

    name: str
    description: str
    sku: Optional[str] = None
    brand: str = ""
    material: Optional[str] = None
    color: Optional[str] = None
    sizes: list[str] = Field(default_factory=list)
    category: Optional[str] = None
    price: Optional[float] = None
    currency: Optional[str] = None
    availability: Literal["InStock", "OutOfStock", "PreOrder"] = "InStock"
    condition: Literal["NewCondition", "UsedCondition", "RefurbishedCondition"] = "NewCondition"
    images: list[str] = Field(default_factory=list)


class CollectionPageSource(BaseModel):
    name: str
    description: str
    url: Optional[str] = None


class BreadcrumbItem(BaseModel):
    name: str
    url: Optional[str] = None


class ImageAltSuggestion(BaseModel):
    image_url: str
    current_alt: str = ""
    suggested_alt: str
    rationale: str = ""


class InternalLink(BaseModel):
    anchor_text: str
    target_url: str
    rationale: str = ""
    placement: str = ""


class TechnicalSEOOutput(BaseModel):
    """Structured output of the tech_seo agent, before deterministic assembly."""

    product_schema: Optional[ProductSchemaSource] = None
    collection_page_schema: Optional[CollectionPageSource] = None
    faq_items: list[FAQItem] = Field(default_factory=list)
    breadcrumbs: list[BreadcrumbItem] = Field(default_factory=list)
    image_alts: list[ImageAltSuggestion] = Field(default_factory=list)
    internal_links: list[InternalLink] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


# =============================================================================
# 5. Critic / audit
# =============================================================================


class RubricScore(BaseModel):
    criterion: str
    weight: float = Field(ge=0, le=100)
    score: float = Field(ge=0, le=100)
    comment: str = ""


class RuleCheckResult(BaseModel):
    """Deterministic rule checks computed before the LLM critic runs."""

    keyword_density_percent: float = 0.0
    meta_title_length: int = 0
    meta_description_length: int = 0
    body_word_count: int = 0
    faq_count: int = 0
    internal_link_count: int = 0
    json_ld_valid: bool = False
    json_ld_types: list[str] = Field(default_factory=list)
    passed: bool = False
    failures: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class AuditReport(BaseModel):
    """Structured QA report. `score`, `passed` and `rule_check` are finalized in code."""

    score: int = Field(default=0, ge=0, le=100)
    passed: bool = False
    critique_notes: list[str] = Field(default_factory=list)
    strengths: list[str] = Field(default_factory=list)
    rubric_scores: list[RubricScore] = Field(default_factory=list)
    rule_check: Optional[RuleCheckResult] = None
    revision_at_audit: int = 0
    audited_at: str = ""


# =============================================================================
# 6. Deployment
# =============================================================================


class SEOUpdatePayload(BaseModel):
    """The normalized SEO update that is sent to the CMS (or dry-run planned)."""

    meta_title: str
    meta_description: str
    h1: str
    marketplace_title: str = ""
    intro: str = ""
    content_html: str = ""
    json_ld: dict[str, Any] = Field(default_factory=dict)
    json_ld_script: str = ""
    image_alts: list[ImageAltSuggestion] = Field(default_factory=list)
    internal_links: list[InternalLink] = Field(default_factory=list)
    faq: list[FAQItem] = Field(default_factory=list)
    audit_score: int = 0
    revision_count: int = 0
    keyword: str = ""
    generated_at: str = ""


class PlannedRequest(BaseModel):
    method: str
    url: str
    payload_preview: dict[str, Any] = Field(default_factory=dict)
    description: str = ""


class DeploymentReport(BaseModel):
    status: Literal["dry_run", "deployed", "failed", "skipped", "blocked"] = "skipped"
    cms_backend: str = "none"
    target_url: str = ""
    dry_run: bool = True
    backup_path: Optional[str] = None
    diff_report_path: Optional[str] = None
    payload_path: Optional[str] = None
    output_dir: Optional[str] = None
    syndication_pack_path: Optional[str] = None
    planned_requests: list[PlannedRequest] = Field(default_factory=list)
    response_summary: dict[str, Any] = Field(default_factory=dict)
    errors: list[str] = Field(default_factory=list)
    deployed_at: str = ""


# =============================================================================
# 6b. Autonomous keyword / trend outputs
# =============================================================================


class KeywordStrategyDraft(BaseModel):
    """LLM-facing schema for the autonomous keyword & title strategist."""

    primary_keyword: str = ""
    secondary_keywords: list[str] = Field(default_factory=list)
    lsi_keywords: list[str] = Field(default_factory=list)
    search_intent: str = "commercial"
    search_intent_fa: str = ""
    optimized_h1: str = ""
    meta_title: str = ""
    marketplace_title: str = ""
    target_audience: str = ""
    title_rationale: list[str] = Field(default_factory=list)


class KeywordStrategy(BaseModel):
    """Final keyword + multi-channel title strategy (enforced deterministically in code)."""

    primary_keyword: str
    secondary_keywords: list[str] = Field(default_factory=list)
    lsi_keywords: list[str] = Field(default_factory=list)
    search_intent: str = "commercial"
    search_intent_fa: str = ""
    optimized_h1: str = ""
    meta_title: str = ""
    marketplace_title: str = ""
    model_code: str = ""
    target_audience: str = ""
    title_rationale: list[str] = Field(default_factory=list)
    serp_suggestions: list[str] = Field(default_factory=list)
    related_queries: list[str] = Field(default_factory=list)
    gsc_queries: list[str] = Field(default_factory=list)
    trend_terms: list[str] = Field(default_factory=list)
    source: Literal["llm", "fallback", "user"] = "fallback"
    generated_at: str = ""


class TrendReport(BaseModel):
    """Seasonal / rising / decaying trend intelligence for one pipeline run."""

    season: str = ""
    season_label: str = ""
    seasonal_terms: list[str] = Field(default_factory=list)
    rising_terms: list[str] = Field(default_factory=list)
    trend_terms: list[str] = Field(default_factory=list)
    gsc_rising_queries: list[str] = Field(default_factory=list)
    gsc_decaying_pages: list[dict[str, Any]] = Field(default_factory=list)
    content_refresh_recommended: bool = False
    refresh_reason: str = ""
    gsc_configured: bool = False
    gsc_error: str = ""
    live_search_used: bool = False
    trend_memory_path: str = ""
    notes: list[str] = Field(default_factory=list)
    generated_at: str = ""


# =============================================================================
# 7. LangGraph state
# =============================================================================


class GraphState(TypedDict, total=False):
    """State that flows through the cyclic LangGraph workflow.

    Additive fields (`warnings`, `errors`, `audit_history`) use list reducers so
    parallel or repeated node calls never overwrite earlier entries.
    """

    # --- inputs
    target_url: str
    keyword: str

    # --- autonomous strategy / trend / linking
    page_data: Optional[PageContext]
    keyword_strategy: Optional[KeywordStrategy]
    trend_report: Optional[TrendReport]
    internal_linker_notes: list[str]

    # --- research
    competitor_data: list[CompetitorPage]
    seo_brief: Optional[SEOBrief]

    # --- drafts and technical artifacts
    draft_content: Optional[DraftContent]
    schema_json: Optional[dict[str, Any]]
    internal_links: list[InternalLink]
    image_alts: list[ImageAltSuggestion]
    tech_seo_notes: list[str]

    # --- QA / self-correction loop
    audit_report: Optional[AuditReport]
    revision_count: int
    revision_feedback: list[str]
    audit_history: Annotated[list[AuditReport], operator.add]

    # --- deployment / terminal state
    deployment_report: Optional[DeploymentReport]
    syndication_pack: Optional[SyndicationPack]
    final_status: str  # pending | research_done | draft_ready | dry_run | deployed | failed | human_review | blocked
    warnings: Annotated[list[str], operator.add]
    errors: Annotated[list[str], operator.add]


def make_initial_state(
    target_url: str,
    keyword: Optional[str] = None,
    page_data: Optional[PageContext] = None,
    competitor_data: Optional[list[CompetitorPage]] = None,
) -> GraphState:
    """Build a fully populated initial state for one pipeline run."""
    return GraphState(
        target_url=target_url.strip(),
        keyword=(keyword or "").strip(),
        page_data=page_data,
        keyword_strategy=None,
        trend_report=None,
        internal_linker_notes=[],
        competitor_data=competitor_data or [],
        seo_brief=None,
        draft_content=None,
        schema_json=None,
        internal_links=[],
        image_alts=[],
        tech_seo_notes=[],
        audit_report=None,
        revision_count=0,
        revision_feedback=[],
        audit_history=[],
        deployment_report=None,
        syndication_pack=None,
        final_status="pending",
        warnings=[],
        errors=[],
    )
