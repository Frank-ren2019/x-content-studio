"""根据素材内容推荐角度、格式、文风和讨论钩子。"""

import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import CollectedItem, StyleProfile
from ..utils import truncate
from .llm import chat_json

logger = logging.getLogger(__name__)

ANGLES = ("general", "automation", "cost", "limitation", "comparison", "client")
FORMATS = (
    "tools_list",
    "tool_deep_dive",
    "tutorial",
    "workflow",
    "comparison",
    "build_log",
    "qa",
    "opinion_take",
)

PROMPT = """You are a content strategist for an X account about AI tools, AI coding and automation,
run by an independent developer. Pick the combination that gives the best chance of genuine discussion,
not just a safe summary.

Angles: general, automation, cost, limitation, comparison, client.
Formats: tools_list, tool_deep_dive, tutorial, workflow, comparison, build_log, qa, opinion_take.
Available writing styles:
{{STYLES}}

Return only a JSON object with:
angle (one of the angles above),
post_type (one of the formats above),
style_name (exact name from the style list, or "" if none fits),
discussion_score (0-100 integer: how likely this can start a real conversation),
reason (one short Chinese sentence explaining the choice),
debate_hook (one Chinese sentence stating a debatable claim or tension supported by the source),
suggested_question (one Chinese question that invites replies).

Rules:
- Base everything on the source. Never invent facts, numbers or brands.
- Prefer a real tension, trade-off or common assumption that can be challenged.
- Do not use rage-bait, fake controversy or unsupported claims.
- If the source is pure news with no tension, say so in reason and keep discussion_score below 50."""


def _material(item: CollectedItem) -> str:
    detail = item.score_detail or {}
    facts = detail.get("key_facts") or []
    lines = [
        f"Title: {item.title}",
        f"URL: {item.canonical_url}",
        f"Summary:\n{truncate(item.summary, 5000)}",
        f"Problem solved: {detail.get('problem_solved') or ''}",
        f"Reader value: {detail.get('reader_value') or ''}",
    ]
    if facts:
        lines.append("Key facts:\n" + "\n".join(f"- {truncate(str(f), 200)}" for f in facts))
    return "\n\n".join(lines)


def _match_style(styles: list[StyleProfile], name: str):
    target = (name or "").strip()
    if not target:
        return None
    for style in styles:
        if style.name.strip() == target:
            return style
    lowered = target.lower()
    for style in styles:
        if style.name.lower() in lowered or lowered in style.name.lower():
            return style
    return None


def recommend_combo(db: Session, item: CollectedItem, refresh: bool = False) -> dict:
    styles = db.execute(
        select(StyleProfile).where(StyleProfile.enabled.is_(True)).order_by(StyleProfile.id)
    ).scalars().all()
    style_ids = [style.id for style in styles]

    detail = dict(item.score_detail or {})
    cached = detail.get("recommendation")
    if cached and not refresh and cached.get("style_ids") == style_ids:
        return cached

    style_lines = "\n".join(
        f"- {style.name}: {truncate(style.description, 220)}" for style in styles
    ) or "(none)"
    system = PROMPT.replace("{{STYLES}}", style_lines)
    data = chat_json(
        db,
        system,
        _material(item) + "\n\nReturn only the JSON object.",
        temperature=0.45,
    )

    angle = str(data.get("angle") or "").strip()
    if angle not in ANGLES:
        angle = "general"
    post_type = str(data.get("post_type") or "").strip()
    if post_type not in FORMATS:
        post_type = str(detail.get("recommended_format") or "workflow")
        if post_type not in FORMATS:
            post_type = "workflow"
    style = _match_style(styles, str(data.get("style_name") or ""))

    try:
        discussion_score = max(0, min(100, int(data.get("discussion_score") or 0)))
    except (TypeError, ValueError):
        discussion_score = 0

    result = {
        "angle": angle,
        "post_type": post_type,
        "style_id": style.id if style else None,
        "style_name": style.name if style else "",
        "discussion_score": discussion_score,
        "reason": truncate(str(data.get("reason") or "").strip(), 220),
        "debate_hook": truncate(str(data.get("debate_hook") or "").strip(), 220),
        "suggested_question": truncate(str(data.get("suggested_question") or "").strip(), 220),
        "style_ids": style_ids,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    detail["recommendation"] = result
    item.score_detail = detail
    db.commit()
    return result
