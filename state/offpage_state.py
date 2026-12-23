"""Pydantic data contracts for off-page SEO, digital PR and syndication.

These models are independent of the LangGraph pipeline state so the off-page
job and the syndication pack generator can be used standalone.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

ProspectType = Literal["unlinked_mention", "guest_post", "competitor_footprint", "directory"]
ProspectStatus = Literal["new", "drafted", "contacted", "won", "rejected", "already_linked"]
Priority = Literal["high", "medium", "low"]

PROSPECT_TYPE_LABELS: dict[str, str] = {
    "unlinked_mention": "اشارهٔ بدون لینک به برند",
    "guest_post": "مقالهٔ مهمان / رپورتاژ",
    "competitor_footprint": "اثر انگشت بکلینک رقبا",
    "directory": "دایرکتوری / فهرست فروشگاه‌ها",
}

STATUS_LABELS: dict[str, str] = {
    "new": "جدید",
    "drafted": "پیش‌نویس پیام آماده",
    "contacted": "تماس گرفته شد",
    "won": "لینک گرفته شد",
    "rejected": "رد شده",
    "already_linked": "از قبل لینک دارد",
}

PRIORITY_LABELS: dict[str, str] = {
    "high": "بالا",
    "medium": "متوسط",
    "low": "کم",
}

ASSET_FORMAT_LABELS: dict[str, str] = {
    "guide": "راهنمای جامع",
    "infographic": "اینفوگرافیک",
    "data_study": "داده‌نگاری / پژوهش",
    "checklist": "چک‌لیست",
    "calculator": "ابزار محاسبه‌گر",
    "roundup": "فهرست گردآوری‌شده",
}

OUTREACH_CHANNEL_LABELS: dict[str, str] = {
    "email": "ایمیل",
    "contact_page": "فرم / صفحهٔ تماس",
    "manual": "تماس دستی (شبکه‌های اجتماعی یا فرم سایت)",
}


class BacklinkProspect(BaseModel):
    """One white-hat backlink opportunity (also one row of the CRM CSV)."""

    id: str
    discovered_at: str
    last_seen_at: str
    prospect_type: ProspectType
    status: ProspectStatus = "new"
    domain: str
    url: str
    title: str = ""
    snippet: str = ""
    domain_category: str = ""
    source_query: str = ""
    contact_url: str = ""
    contact_email: str = ""
    links_to_us: Optional[bool] = None
    priority_score: int = 0
    priority: Priority = "low"
    outreach_subject: str = ""
    outreach_message: str = ""
    outreach_channel: Literal["email", "contact_page", "manual"] = "manual"
    notes: str = ""


class OutreachDraft(BaseModel):
    prospect_id: str
    prospect_domain: str = ""
    subject: str
    message: str
    channel: Literal["email", "contact_page", "manual"] = "email"


class OutreachDraftBatch(BaseModel):
    drafts: list[OutreachDraft] = Field(default_factory=list)


class LinkableAssetIdea(BaseModel):
    title: str
    format: Literal["guide", "infographic", "data_study", "checklist", "calculator", "roundup"] = "guide"
    target_keyword: str = ""
    summary: str = ""
    why_linkable: str = ""
    outreach_angle: str = ""
    data_needed: list[str] = Field(default_factory=list)
    priority: Priority = "medium"


class LinkableAssetBatch(BaseModel):
    assets: list[LinkableAssetIdea] = Field(default_factory=list)


# -----------------------------------------------------------------------------
# Syndication (Virgool / Pinterest)
# -----------------------------------------------------------------------------
class VirgoolPost(BaseModel):
    title: str
    excerpt: str = ""
    body_markdown: str
    tags: list[str] = Field(default_factory=list)
    canonical_url: str = ""
    canonical_note: str = ""


class PinterestPin(BaseModel):
    title: str
    description: str
    image_url: str = ""
    destination_url: str
    alt_text: str = ""
    board_suggestion: str = ""


class SyndicationPack(BaseModel):
    """Canonical-safe Virgool summary + Pinterest pins for one published page."""

    source_url: str
    source_title: str = ""
    source_kind: Literal["blog_post", "category", "other"] = "other"
    mode: Literal["published", "dry_run_preview"] = "dry_run_preview"
    generated_at: str = ""
    canonical_url: str = ""
    virgool: VirgoolPost
    pinterest_pins: list[PinterestPin] = Field(default_factory=list)
    compliance_notes: list[str] = Field(default_factory=list)


# LLM-facing draft schemas (ids/URLs/limits are enforced in code afterwards)
class VirgoolDraft(BaseModel):
    title: str
    excerpt: str = ""
    body_markdown: str
    tags: list[str] = Field(default_factory=list)


class PinterestPinDraft(BaseModel):
    title: str
    description: str
    image_url: str = ""
    alt_text: str = ""
    board_suggestion: str = ""


class SyndicationDraft(BaseModel):
    virgool: VirgoolDraft
    pinterest_pins: list[PinterestPinDraft] = Field(default_factory=list)


class OffPageRunResult(BaseModel):
    """Summary of one off-page job run (returned to the CLI / scheduler)."""

    run_at: str
    crm_path: str = ""
    report_path: str = ""
    archive_path: str = ""
    discovered_count: int = 0
    new_count: int = 0
    total_in_crm: int = 0
    drafts_generated: int = 0
    assets_generated: int = 0
    queries: list[str] = Field(default_factory=list)
    assets: list[LinkableAssetIdea] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
