"""Terminal node: safe human-review queue for drafts that never passed QA.

When `revision_count >= MAX_REVISIONS` and the critic still rejects the draft,
the draft, audit history and warnings are saved under
`outputs/human_review/` and the run stops with `final_status = "human_review"`.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from config.logging import log_agent, numbered_list
from config.settings import Settings
from state.graph_state import GraphState
from tools.text_utils import safe_slug


def run_human_review(state: GraphState, settings: Settings) -> dict[str, Any]:
    keyword = state["keyword"]
    target_url = state["target_url"]
    audit = state.get("audit_report")
    draft = state.get("draft_content")
    brief = state.get("seo_brief")

    log_agent("human_review", "ممیزی پس از سقف بازنگری همچنان رد شده است؛ پیش‌نویس به صف بازبینی انسانی می‌رود.")
    if audit is not None:
        log_agent("human_review", f"آخرین امتیاز: {audit.score}/100 | تعداد بازنگری‌ها: {state.get('revision_count', 0)}")
        if audit.critique_notes:
            log_agent("human_review", "بازخوردهای باقی‌مانده برای بازبین انسانی:")
            numbered_list(audit.critique_notes)

    review_dir = settings.ensure_outputs_dir() / "human_review"
    review_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    slug = safe_slug(keyword) or safe_slug(target_url, "page")
    base = review_dir / f"{stamp}_{slug}"
    candidate = base
    counter = 2
    while candidate.with_suffix(".json").exists():
        candidate = review_dir / f"{stamp}_{slug}_{counter}"
        counter += 1

    json_path = candidate.with_suffix(".json")
    md_path = candidate.with_suffix(".md")

    record = {
        "queued_at": datetime.now().isoformat(timespec="seconds"),
        "reason": "critic_rejected_after_max_revisions",
        "target_url": target_url,
        "keyword": keyword,
        "page_type": state["page_data"].page_type if state.get("page_data") else "unknown",
        "revision_count": state.get("revision_count", 0),
        "max_revisions": settings.max_revisions,
        "pass_score": settings.pass_score,
        "audit_report": audit.model_dump() if audit else None,
        "audit_history": [item.model_dump() for item in (state.get("audit_history") or [])],
        "critique_notes": audit.critique_notes if audit else [],
        "draft_content": draft.model_dump() if draft else None,
        "seo_brief": brief.model_dump() if brief else None,
        "schema_json": state.get("schema_json"),
        "internal_links": [item.model_dump() for item in (state.get("internal_links") or [])],
        "image_alts": [item.model_dump() for item in (state.get("image_alts") or [])],
        "warnings": list(state.get("warnings") or []),
        "errors": list(state.get("errors") or []),
    }
    json_path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")

    md_lines = [
        "# پیش‌نویس در صف بازبینی انسانی — فشن پوش",
        "",
        f"- **آدرس صفحه:** {target_url}",
        f"- **کلیدواژه:** {keyword}",
        f"- **امتیاز آخرین ممیزی:** {audit.score if audit else '—'} از ۱۰۰ (آستانه: {settings.pass_score})",
        f"- **تعداد بازنگری‌ها:** {state.get('revision_count', 0)} از {settings.max_revisions}",
        "",
        "## نکات اصلاحی باقی‌مانده",
        "",
    ]
    if audit and audit.critique_notes:
        md_lines.extend(f"- {note}" for note in audit.critique_notes)
    else:
        md_lines.append("- موردی ثبت نشد.")
    md_lines.extend(["", "## پیش‌نویس تولیدشده", ""])
    if draft:
        md_lines.extend(
            [
                f"**Meta Title:** {draft.meta_title}",
                "",
                f"**Meta Description:** {draft.meta_description}",
                "",
                f"**H1:** {draft.h1}",
                "",
                "### متن بدنه",
                "",
                draft.intro,
                "",
                draft.category_description,
                "",
                draft.sizing_and_fabric_tips,
                "",
                "### پرسش‌های متداول",
                "",
            ]
        )
        for item in draft.faq:
            md_lines.append(f"**{item.question}**")
            md_lines.append("")
            md_lines.append(item.answer)
            md_lines.append("")
    else:
        md_lines.append("- پیش‌نویسی تولید نشد.")
    md_path.write_text("\n".join(md_lines), encoding="utf-8")

    log_agent("human_review", f"فایل‌های بازبینی ذخیره شد: {json_path} و {md_path}")

    return {
        "final_status": "human_review",
        "warnings": [
            f"پیش‌نویس پس از {state.get('revision_count', 0)} بازنگری قبول نشد و در صف بازبینی انسانی ذخیره شد: {json_path}"
        ],
    }
