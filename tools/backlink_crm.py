"""Backlink CRM (CSV) and weekly action-plan report (Markdown).

The CSV is the single source of truth for outreach status. Human-managed fields
(`status`, `notes`, sent messages) are preserved across weekly runs; only new
prospects or empty drafts are filled in automatically.
"""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from config.logging import log_warning
from config.settings import Settings
from state.offpage_state import (
    ASSET_FORMAT_LABELS,
    OUTREACH_CHANNEL_LABELS,
    PRIORITY_LABELS,
    PROSPECT_TYPE_LABELS,
    STATUS_LABELS,
    BacklinkProspect,
    LinkableAssetIdea,
    OutreachDraft,
)
from tools.backlink_prospecting import prospect_id
from tools.text_utils import normalize_persian, to_persian_digits

CRM_COLUMNS: list[str] = [
    "id",
    "discovered_at",
    "last_seen_at",
    "prospect_type",
    "prospect_type_label",
    "status",
    "status_label",
    "priority",
    "priority_score",
    "domain",
    "url",
    "title",
    "snippet",
    "domain_category",
    "source_query",
    "contact_url",
    "contact_email",
    "links_to_us",
    "outreach_channel",
    "outreach_subject",
    "outreach_message",
    "notes",
]

VALID_PROSPECT_TYPES = set(PROSPECT_TYPE_LABELS)
VALID_STATUSES = set(STATUS_LABELS)
VALID_PRIORITIES = set(PRIORITY_LABELS)
VALID_CHANNELS = set(OUTREACH_CHANNEL_LABELS)

# Fields owned by the human who sends outreach; never overwritten by automation.
HUMAN_OWNED_STATUSES = {"contacted", "won", "rejected", "already_linked"}


def crm_path(settings: Settings) -> Path:
    return settings.ensure_data_dir() / "backlink_opportunities.csv"


def _bool_to_csv(value: Optional[bool]) -> str:
    if value is True:
        return "true"
    if value is False:
        return "false"
    return "unknown"


def _csv_to_bool(value: Any) -> Optional[bool]:
    text = str(value or "").strip().lower()
    if text == "true":
        return True
    if text == "false":
        return False
    return None


def _row_from_prospect(prospect: BacklinkProspect) -> dict[str, str]:
    return {
        "id": prospect.id,
        "discovered_at": prospect.discovered_at,
        "last_seen_at": prospect.last_seen_at,
        "prospect_type": prospect.prospect_type,
        "prospect_type_label": PROSPECT_TYPE_LABELS.get(prospect.prospect_type, prospect.prospect_type),
        "status": prospect.status,
        "status_label": STATUS_LABELS.get(prospect.status, prospect.status),
        "priority": prospect.priority,
        "priority_score": str(prospect.priority_score),
        "domain": prospect.domain,
        "url": prospect.url,
        "title": prospect.title,
        "snippet": prospect.snippet,
        "domain_category": prospect.domain_category,
        "source_query": prospect.source_query,
        "contact_url": prospect.contact_url,
        "contact_email": prospect.contact_email,
        "links_to_us": _bool_to_csv(prospect.links_to_us),
        "outreach_channel": prospect.outreach_channel,
        "outreach_subject": prospect.outreach_subject,
        "outreach_message": prospect.outreach_message,
        "notes": prospect.notes,
    }


def _prospect_from_row(row: dict[str, Any]) -> Optional[BacklinkProspect]:
    try:
        url = str(row.get("url") or "").strip()
        domain = str(row.get("domain") or "").strip()
        if not url or not domain:
            return None
        prospect_type = str(row.get("prospect_type") or "").strip()
        status = str(row.get("status") or "new").strip()
        priority = str(row.get("priority") or "low").strip()
        channel = str(row.get("outreach_channel") or "manual").strip()
        if prospect_type not in VALID_PROSPECT_TYPES:
            prospect_type = "competitor_footprint"
        if status not in VALID_STATUSES:
            status = "new"
        if priority not in VALID_PRIORITIES:
            priority = "low"
        if channel not in VALID_CHANNELS:
            channel = "manual"
        try:
            score = int(float(str(row.get("priority_score") or 0)))
        except ValueError:
            score = 0
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        discovered_at = str(row.get("discovered_at") or "").strip() or now
        return BacklinkProspect(
            id=str(row.get("id") or "").strip() or prospect_id(url),
            discovered_at=discovered_at,
            last_seen_at=str(row.get("last_seen_at") or "").strip() or discovered_at,
            prospect_type=prospect_type,  # type: ignore[arg-type]
            status=status,  # type: ignore[arg-type]
            domain=domain,
            url=url,
            title=str(row.get("title") or ""),
            snippet=str(row.get("snippet") or ""),
            domain_category=str(row.get("domain_category") or ""),
            source_query=str(row.get("source_query") or ""),
            contact_url=str(row.get("contact_url") or ""),
            contact_email=str(row.get("contact_email") or ""),
            links_to_us=_csv_to_bool(row.get("links_to_us")),
            priority_score=max(0, min(100, score)),
            priority=priority,  # type: ignore[arg-type]
            outreach_subject=str(row.get("outreach_subject") or ""),
            outreach_message=str(row.get("outreach_message") or ""),
            outreach_channel=channel,  # type: ignore[arg-type]
            notes=str(row.get("notes") or ""),
        )
    except Exception as exc:  # malformed row: skip but keep the rest of the CRM usable
        log_warning(f"یک سطر CSV بکلینک نامعتبر بود و نادیده گرفته شد: {exc}")
        return None


def load_crm(path: Path) -> list[BacklinkProspect]:
    """Load existing CRM rows. Returns an empty list when the file does not exist."""
    if not path.exists():
        return []
    rows: list[BacklinkProspect] = []
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            if not reader.fieldnames:
                return []
            lower_map = {name.strip().lower(): name for name in reader.fieldnames if name}
            for raw_row in reader:
                row = {key.strip().lower(): raw_row.get(original) for key, original in lower_map.items()}
                if not any(str(value or "").strip() for value in row.values()):
                    continue
                prospect = _prospect_from_row(row)
                if prospect is not None:
                    rows.append(prospect)
    except Exception as exc:
        log_warning(f"خواندن فایل CRM ناموفق بود ({path}): {exc}")
        return []
    return rows


def upsert_prospects(
    existing: list[BacklinkProspect],
    discovered: list[BacklinkProspect],
    now_iso: str,
) -> tuple[list[BacklinkProspect], list[str]]:
    """Merge discovered prospects into the CRM, preserving human-owned fields.

    Returns (merged_rows, new_ids).
    """
    merged: list[BacklinkProspect] = list(existing)
    index_by_id: dict[str, int] = {p.id: index for index, p in enumerate(merged)}
    new_ids: list[str] = []

    for item in discovered:
        if item.id not in index_by_id:
            index_by_id[item.id] = len(merged)
            merged.append(item)
            new_ids.append(item.id)
            continue

        position = index_by_id[item.id]
        old = merged[position]
        status = old.status
        priority = item.priority
        score = item.priority_score
        if old.status in ("new", "drafted") and item.links_to_us is True:
            status = "already_linked"
        if status == "already_linked":
            priority = "low"
            score = min(score, 30)
        updated = old.model_copy(
            update={
                "last_seen_at": now_iso,
                "title": item.title or old.title,
                "snippet": item.snippet or old.snippet,
                "domain_category": item.domain_category or old.domain_category,
                "source_query": item.source_query or old.source_query,
                "contact_url": item.contact_url or old.contact_url,
                "contact_email": item.contact_email or old.contact_email,
                "links_to_us": item.links_to_us if item.links_to_us is not None else old.links_to_us,
                "prospect_type": item.prospect_type,
                "priority_score": score,
                "priority": priority,
                "status": status,
            }
        )
        merged[position] = updated

    return merged, new_ids


def apply_outreach_drafts(
    prospects: list[BacklinkProspect],
    drafts: list[OutreachDraft],
    settings: Settings,
) -> int:
    """Attach drafts to prospects that are new/drafted and have no message yet."""
    by_id = {draft.prospect_id: draft for draft in drafts if draft.prospect_id}
    by_domain = {
        draft.prospect_domain.lower().removeprefix("www."): draft for draft in drafts if draft.prospect_domain
    }
    updated = 0
    for index, prospect in enumerate(prospects):
        if prospect.status not in ("new", "drafted"):
            continue
        if prospect.outreach_message.strip():
            if prospect.status == "new":
                prospect.status = "drafted"  # type: ignore[assignment]
            continue
        draft = by_id.get(prospect.id) or by_domain.get(prospect.domain)
        if draft is None:
            continue
        subject = normalize_persian(draft.subject)[:150]
        message = draft.message.strip().replace("```", "'''")
        if not subject or len(message) < 40:
            continue
        channel = draft.channel if draft.channel in VALID_CHANNELS else "manual"
        if channel == "email" and not prospect.contact_email:
            channel = "contact_page" if prospect.contact_url else "manual"
        if channel == "contact_page" and not prospect.contact_url and prospect.contact_email:
            channel = "email"
        prospects[index] = prospect.model_copy(
            update={
                "outreach_subject": subject,
                "outreach_message": message,
                "outreach_channel": channel,
                "status": "drafted" if prospect.status == "new" else prospect.status,
            }
        )
        updated += 1
    return updated


def save_crm(path: Path, prospects: list[BacklinkProspect]) -> None:
    """Write the CRM CSV (UTF-8 with BOM so Excel shows Persian correctly)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CRM_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for prospect in prospects:
            writer.writerow(_row_from_prospect(prospect))


# =============================================================================
# Weekly Markdown report
# =============================================================================
def _fa(value: Any) -> str:
    return to_persian_digits(str(value))


def _md_cell(value: Any) -> str:
    text = str(value if value is not None else "").replace("\r", " ").replace("\n", " ").replace("|", "\\|").strip()
    return text if text else "—"


def _md_text(value: Any) -> str:
    """Collapse whitespace for normal Markdown lines (pipes stay readable)."""
    text = " ".join(str(value if value is not None else "").split())
    return text if text else "—"


def _md_link_label(value: Any) -> str:
    return _md_text(value).replace("[", "(").replace("]", ")")


def _link_status_label(prospect: BacklinkProspect) -> str:
    if prospect.links_to_us is True:
        return "بله، از قبل به ما لینک داده"
    if prospect.links_to_us is False:
        return "خیر، اشارهٔ تأییدشده بدون لینک"
    return "نامشخص (صفحه بررسی نشد یا در دسترس نبود)"


def _prospect_full_block(index: int, prospect: BacklinkProspect) -> list[str]:
    lines: list[str] = []
    lines.append(f"### {_fa(index)}. {prospect.domain} — {PROSPECT_TYPE_LABELS.get(prospect.prospect_type, prospect.prospect_type)}")
    lines.append("")
    lines.append(f"- **صفحهٔ هدف:** [{_md_link_label(prospect.title or prospect.url)}]({prospect.url})")
    lines.append(f"- **دستهٔ دامنه:** {prospect.domain_category or '—'}")
    lines.append(f"- **اولویت:** {PRIORITY_LABELS.get(prospect.priority, prospect.priority)} (امتیاز {_fa(prospect.priority_score)} از ۱۰۰)")
    lines.append(f"- **وضعیت در CRM:** {STATUS_LABELS.get(prospect.status, prospect.status)}")
    lines.append(f"- **وضعیت لینک به ما:** {_link_status_label(prospect)}")
    lines.append(f"- **صفحهٔ تماس:** {prospect.contact_url or '—'}")
    lines.append(f"- **ایمیل عمومی:** {prospect.contact_email or '—'}")
    lines.append(f"- **کانال پیشنهادی:** {OUTREACH_CHANNEL_LABELS.get(prospect.outreach_channel, prospect.outreach_channel)}")
    if prospect.snippet:
        lines.append(f"- **چکیدهٔ نتیجهٔ جست‌وجو:** {prospect.snippet}")
    if prospect.notes:
        lines.append(f"- **یادداشت شما:** {prospect.notes}")
    if prospect.outreach_message.strip():
        lines.append("")
        lines.append(f"**موضوع:** {prospect.outreach_subject or '—'}")
        lines.append("")
        lines.append("```text")
        lines.append(prospect.outreach_message.strip())
        lines.append("```")
    else:
        lines.append("- **پیام آماده:** هنوز پیامی برای این فرصت نوشته نشده است.")
    lines.append("")
    return lines


def _others_table(prospects: list[BacklinkProspect]) -> list[str]:
    lines = [
        "| دامنه | نوع | دستهٔ دامنه | اولویت | امتیاز | وضعیت | صفحهٔ تماس | ایمیل |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for p in prospects:
        contact = p.contact_url or "—"
        lines.append(
            "| {domain} | {ptype} | {category} | {priority} | {score} | {status} | {contact} | {email} |".format(
                domain=_md_cell(p.domain),
                ptype=_md_cell(PROSPECT_TYPE_LABELS.get(p.prospect_type, p.prospect_type)),
                category=_md_cell(p.domain_category),
                priority=_md_cell(PRIORITY_LABELS.get(p.priority, p.priority)),
                score=_fa(p.priority_score),
                status=_md_cell(STATUS_LABELS.get(p.status, p.status)),
                contact=_md_cell(contact),
                email=_md_cell(p.contact_email or "—"),
            )
        )
    return lines


def _asset_block(index: int, asset: LinkableAssetIdea) -> list[str]:
    return [
        f"### {_fa(index)}. {asset.title}",
        "",
        f"- **قالب:** {ASSET_FORMAT_LABELS.get(asset.format, asset.format)}",
        f"- **کلیدواژهٔ هدف:** {asset.target_keyword or '—'}",
        f"- **خلاصه:** {asset.summary or '—'}",
        f"- **چرا لینک‌ساز است:** {asset.why_linkable or '—'}",
        f"- **زاویهٔ معرفی به وبلاگ‌نویس‌ها:** {asset.outreach_angle or '—'}",
        "- **داده‌ها و منابع لازم:** " + ("؛ ".join(asset.data_needed) if asset.data_needed else "—"),
        f"- **اولویت:** {PRIORITY_LABELS.get(asset.priority, asset.priority)}",
        "",
    ]


def build_action_plan_markdown(
    prospects: list[BacklinkProspect],
    assets: list[LinkableAssetIdea],
    settings: Settings,
    run_info: dict[str, Any],
) -> str:
    """Build the weekly Persian action plan report."""
    run_at = str(run_info.get("run_at") or datetime.now().isoformat(timespec="seconds"))
    new_count = int(run_info.get("new_count") or 0)
    focus_keyword = str(run_info.get("focus_keyword") or "")
    queries: list[str] = list(run_info.get("queries") or [])
    warnings: list[str] = list(run_info.get("warnings") or [])

    total = len(prospects)
    high = sum(1 for p in prospects if p.priority == "high")
    drafted = [p for p in prospects if p.outreach_message.strip() and p.status in ("new", "drafted")]
    contacted = sum(1 for p in prospects if p.status == "contacted")
    won = sum(1 for p in prospects if p.status == "won")
    already = sum(1 for p in prospects if p.status == "already_linked")

    drafted_high = [p for p in drafted if p.priority == "high"]
    drafted_other = [p for p in drafted if p.priority != "high"]
    shown_ids = {p.id for p in drafted_high} | {p.id for p in drafted_other}
    others = [p for p in prospects if p.id not in shown_ids]

    lines: list[str] = []
    lines.append(f"# برنامهٔ اقدام هفتگی سئوی خارج از صفحه و دیجیتال‌پی‌آر — {settings.site_name}")
    lines.append("")
    lines.append(f"- **تاریخ اجرای گزارش:** {_fa(run_at)}")
    lines.append(f"- **دامنهٔ سایت:** {settings.site_domain}")
    if focus_keyword:
        lines.append(f"- **کلیدواژهٔ تمرکز:** {focus_keyword}")
    lines.append("- **فایل CRM:** `data/backlink_opportunities.csv`")
    lines.append(
        f"- **خلاصه:** {_fa(total)} فرصت در CRM | {_fa(new_count)} فرصت جدید در این اجرا | {_fa(high)} اولویت بالا | "
        f"{_fa(len(drafted))} پیام آماده | {_fa(contacted)} تماس‌گرفته | {_fa(won)} لینک‌گرفته | {_fa(already)} از قبل لینک‌دار"
    )
    lines.append("")
    lines.append(
        "> **قاعدهٔ ایمنی:** این گزارش فقط پیش‌نویس و برنامهٔ کار است. هیچ پیامی به‌صورت خودکار ارسال نمی‌شود، "
        "هیچ فرمی پر نمی‌شود و هیچ لینکی خریداری نمی‌شود. پیام‌ها را خودتان از ایمیل رسمی برند ارسال کنید."
    )
    lines.append("")

    # ---- 1) status summary ---------------------------------------------------
    lines.append("## ۱) خلاصهٔ وضعیت فرصت‌ها")
    lines.append("")
    lines.append("| نوع فرصت | تعداد کل | اولویت بالا | پیام آماده | تماس‌گرفته | لینک‌گرفته |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for ptype, label in PROSPECT_TYPE_LABELS.items():
        group = [p for p in prospects if p.prospect_type == ptype]
        lines.append(
            f"| {label} | {_fa(len(group))} | {_fa(sum(1 for p in group if p.priority == 'high'))} | "
            f"{_fa(sum(1 for p in group if p.outreach_message.strip() and p.status in ('new', 'drafted')))} | "
            f"{_fa(sum(1 for p in group if p.status == 'contacted'))} | {_fa(sum(1 for p in group if p.status == 'won'))} |"
        )
    lines.append("")

    # ---- 2) urgent actions ---------------------------------------------------
    lines.append("## ۲) اقدام‌های فوری این هفته (اولویت بالا، پیام آماده)")
    lines.append("")
    if drafted_high:
        lines.append("ابتدا این موارد را انجام دهید؛ بالاترین شانس دریافت لینک را دارند:")
        lines.append("")
        for index, prospect in enumerate(drafted_high, start=1):
            lines.extend(_prospect_full_block(index, prospect))
    else:
        lines.append("- در حال حاضر فرصت اولویت‌بالای بدون تماس با پیام آماده وجود ندارد. بخش‌های ۳ و ۴ را ببینید.")
        lines.append("")

    # ---- 3) other ready drafts ----------------------------------------------
    lines.append("## ۳) دیگر فرصت‌های دارای پیام آماده")
    lines.append("")
    if drafted_other:
        for index, prospect in enumerate(drafted_other, start=1):
            lines.extend(_prospect_full_block(index, prospect))
    else:
        lines.append("- موردی نیست.")
        lines.append("")

    # ---- 4) remaining prospects ---------------------------------------------
    lines.append("## ۴) دیگر فرصت‌ها (بدون پیام آماده، در حال پیگیری، یا از قبل لینک‌دار)")
    lines.append("")
    if others:
        lines.extend(_others_table(others))
        lines.append("")
        lines.append(
            "برای ساخت پیام برای فرصت‌های «جدید» بدون پیام، کافی است ستون `outreach_message` آن‌ها در CSV خالی باشد و "
            "کار هفتگی را دوباره اجرا کنید (یا در صورت نیاز پیام را دستی بنویسید)."
        )
        lines.append("")
    else:
        lines.append("- موردی نیست.")
        lines.append("")

    # ---- 5) linkable assets --------------------------------------------------
    lines.append("## ۵) ایده‌های دارایی لینک‌ساز (Linkable Assets)")
    lines.append("")
    lines.append(
        "این ایده‌ها را به‌صورت راهنما، اینفوگرافیک یا داده‌نگاری در وبلاگ فشن پوش منتشر کنید تا وبلاگ‌نویس‌ها و "
        "مجله‌های مد به‌صورت طبیعی به آن‌ها لینک بدهند. در پیام‌های مقالهٔ مهمان به همین ایده‌ها ارجاع دهید."
    )
    lines.append("")
    if assets:
        for index, asset in enumerate(assets, start=1):
            lines.extend(_asset_block(index, asset))
    else:
        lines.append("- ایده‌ای ثبت نشد.")
        lines.append("")

    # ---- 6) how to execute ---------------------------------------------------
    lines.append("## ۶) روش اجرا در چند دقیقه")
    lines.append("")
    lines.append("۱. پیام یکی از موارد بخش ۲ یا ۳ را کپی کنید و از ایمیل رسمی برند برای آدرس ایمیل یا صفحهٔ تماس همان سایت بفرستید.")
    lines.append("۲. در صورت نبود ایمیل، از صفحهٔ تماس سایت استفاده کنید و همان متن را با اندکی کوتاه‌سازی بفرستید.")
    lines.append("۳. بعد از ارسال، در فایل `data/backlink_opportunities.csv` وضعیت آن ردیف را از `drafted` به `contacted` تغییر دهید و در ستون `notes` تاریخ پیگیری را بنویسید.")
    lines.append("۴. اگر لینک اضافه شد، وضعیت را `won` کنید؛ اگر پاسخ منفی بود یا نامرتبط بود، `rejected` بگذارید.")
    lines.append("۵. هفتهٔ بعد همین گزارش را دوباره مرور کنید؛ ردیف‌های `contacted` قدیمی را پیگیری کنید و فرصت‌های تازه را انجام دهید.")
    lines.append("۶. برای ساخت پیام برای فرصت جدید، کار هفتگی (`python scheduler.py --run-now` یا `python main.py --offpage`) را دوباره اجرا کنید.")
    lines.append("")
    lines.append("| وضعیت در CSV | معنی |")
    lines.append("| --- | --- |")
    for status in ("new", "drafted", "contacted", "won", "rejected", "already_linked"):
        lines.append(f"| `{status}` | {STATUS_LABELS[status]} |")
    lines.append("")

    # ---- 7) white-hat rules --------------------------------------------------
    lines.append("## ۷) اصول لینک‌سازی سفید (White-Hat)")
    lines.append("")
    lines.append("- هرگز لینک فالو نخرید و برای لینک فالو پول پیشنهاد ندهید. اگر همکاری پرداختی (رپورتاژ آگهی) انجام می‌شود، باید با برچسب تبلیغات و ویژگی `sponsored`/`nofollow` باشد.")
    lines.append("- از تبادل لینک انبوه، شبکه‌های وبلاگ خصوصی (PBN) و کامنت اسپم در وبلاگ‌ها و شبکه‌های اجتماعی پرهیز کنید.")
    lines.append("- پیام‌ها را فقط برای سایت‌هایی بفرستید که موضوعشان با مد و پوشاک مرتبط است و به‌صورت واقعی به آن‌ها علاقه دارید.")
    lines.append("- هر پیام باید شخصی‌سازی‌شده و محترمانه باشد؛ از ارسال متن یکسان به صدها سایت خودداری کنید و در صورت درخواست عدم تماس، آن را رعایت کنید.")
    lines.append("- پس از هر پاسخ یا لینک، وضعیت را در CRM ثبت کنید تا سابقهٔ تماس‌ها شفاف بماند.")
    lines.append("")

    # ---- 8) queries & warnings ----------------------------------------------
    lines.append("## ۸) عبارت‌های جست‌وجوی اجراشده و هشدارها")
    lines.append("")
    if queries:
        lines.append("**عبارت‌های جست‌وجو (Google operators):**")
        lines.append("")
        for query in queries:
            lines.append(f"- `{query}`")
        lines.append("")
    if warnings:
        lines.append("**هشدارهای این اجرا:**")
        lines.append("")
        for warning in warnings:
            lines.append(f"- {warning}")
        lines.append("")
    if not queries and not warnings:
        lines.append("- موردی ثبت نشد.")
        lines.append("")
    lines.append("---")
    lines.append("")
    lines.append(
        f"این گزارش به‌صورت خودکار توسط ایجنت سئوی خارج از صفحهٔ «{settings.site_name}» ساخته شده است. "
        "بازبینی هفتگی و اجرای دستی پیام‌ها با صاحب سایت است."
    )
    lines.append("")
    return "\n".join(lines)
