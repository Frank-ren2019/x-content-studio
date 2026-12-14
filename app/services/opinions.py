"""观点素材：把一句观察扩写成短观点，或从社区讨论里提取抱怨句。"""

import logging
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import CollectedItem, ContentSource, StyleProfile
from ..utils import content_hash, truncate
from .llm import chat_json

logger = logging.getLogger(__name__)

COMPLAINT_SOURCE_TYPES = ("reddit", "hackernews", "stackexchange", "github_issues")

OPINION_SYSTEM = """You write short X posts for an independent developer's account about AI tools, coding and automation.
The user gives one seed: a concrete observation, pain point or small incident. Turn it into {count} distinct short posts.

Hard rules:
1. Use only facts in the seed. Never invent numbers, prices, brand names, dates, benchmarks or test results.
2. Each post has 2-5 short lines, with a blank line between blocks. No hashtags, no links, no "1/", no thread numbering.
3. Open with a concrete scene, a contrarian claim or a direct question. At least half of the posts must be built
   around a question or a claim someone could disagree with. Never end with a neutral summary.
   End with a question, a challenge, or a line that invites replies.
4. Do not use phrases like "I think", "in my opinion", "game changer", "总结", "总的来说", "可以看出" or generic motivation.
5. Each post must take a different angle: observation, contrarian, self-mockery, practical tip, open question.
   At least one post must be a pure question or rhetorical question that invites readers to answer.
6. {length_rule}
7. {style_rule}

Return only a JSON object: {{"posts": ["post 1", "post 2"]}}."""

COMPLAINT_SYSTEM = """You scan recent developer community posts for reusable opinion seeds for an X account.
The input is a numbered list of posts with title and snippet.
Pick items that contain a real complaint, frustration, controversy or counter-intuitive observation that could become a short post.
Skip pure launch announcements, tutorials and posts without tension. Never invent evidence.

For each pick return:
- idea: one short Chinese sentence making a debatable claim that someone could argue against; not a summary
- question: one Chinese question or rhetorical question that opens a real discussion
- evidence: a direct quote or close paraphrase from the post, keep the original language, max 200 characters
- source_index: the input number

Every pick must have a clear tension: a trade-off, a broken promise, a cost nobody mentions, or a common
assumption being challenged. If an item only announces something, skip it.

Return only a JSON object: {"complaints": [{"idea": "...", "question": "...", "evidence": "...", "source_index": 0}]}"""


def _style_block(style: StyleProfile | None) -> tuple[str, str]:
    """返回 (长度约束, 风格约束)。"""
    if not style:
        return (
            "Write in English. Keep the whole post under 250 characters.",
            "No emoji.",
        )
    block = (
        "Follow this writing style for tone, line breaks and emoji habits. "
        "Never reuse its facts, brands or numbers. "
        f"Style: {style.description.strip()}. "
        f"Reference sample: {truncate(style.sample_text, 500) or '(none)'}"
    )
    return (
        "Write in English. Keep the whole post under 250 characters.",
        block,
    )


def _clean_posts(values, count: int) -> list[str]:
    posts: list[str] = []
    for value in values or []:
        text = str(value).strip().strip('"').strip()
        if not text or text in posts:
            continue
        posts.append(truncate(text, 700))
        if len(posts) >= count:
            break
    return posts


def expand_opinion(
    db: Session,
    text: str,
    language: str,
    style_id: int | None,
    count: int,
) -> list[str]:
    style = db.get(StyleProfile, style_id) if style_id else None
    if style and not style.enabled:
        style = None
    count = max(1, min(5, count))
    length_rule, style_rule = _style_block(style)
    if language == "zh":
        length_rule = "全部用简体中文写作。每行不超过 40 个汉字，整条不超过 130 个汉字，短句，口语化。"
        if not style:
            style_rule = "不要使用 emoji。"
    system = OPINION_SYSTEM.format(
        count=count,
        length_rule=length_rule,
        style_rule=style_rule,
    )
    data = chat_json(db, system, f"Seed:\n{truncate(text, 2000)}\n\nReturn only the JSON object.", temperature=0.7)
    posts = _clean_posts(data.get("posts"), count)
    if not posts:
        raise ValueError("模型没有返回可用的短评，请重试或把观察写得更具体")
    return posts


def create_seed_item(db: Session, text: str) -> CollectedItem:
    """把一句观察存成候选素材，供草稿引用 item_id。"""
    source = db.scalar(select(ContentSource).where(ContentSource.source_type == "manual_opinion"))
    if not source:
        source = ContentSource(
            name="观点素材",
            source_type="manual_opinion",
            url="",
            enabled=False,
            interval_minutes=1440,
        )
        db.add(source)
        db.flush()
    digest = content_hash(text)
    canonical_url = f"https://opinion.local/{digest[:20]}"
    existing = db.scalar(select(CollectedItem).where(CollectedItem.canonical_url == canonical_url))
    if existing:
        return existing
    first_line = next((line.strip() for line in text.splitlines() if line.strip()), text)
    item = CollectedItem(
        source_id=source.id,
        canonical_url=canonical_url,
        title=truncate(first_line, 200),
        summary=truncate(text, 4000),
        content_text=text,
        content_hash=digest,
        status="analyzed",
        score=50,
        source_meta={"opinion_seed": True},
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def scan_complaints(db: Session, days: int, limit: int) -> list[dict]:
    from datetime import datetime, timedelta, timezone

    limit = max(1, min(20, limit))
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=max(1, days))
    rows = db.execute(
        select(CollectedItem, ContentSource.name, ContentSource.source_type)
        .join(ContentSource, CollectedItem.source_id == ContentSource.id)
        .where(CollectedItem.fetched_at >= cutoff)
        .where(ContentSource.source_type.in_(COMPLAINT_SOURCE_TYPES))
        .order_by(CollectedItem.id.desc())
        .limit(60)
    ).all()
    if not rows:
        return []

    lines = []
    for index, (item, source_name, source_type) in enumerate(rows):
        snippet = re.sub(r"\s+", " ", item.summary or "")[:400]
        lines.append(f"[{index}] ({source_name} / {source_type}) {item.title}\n{snippet}")
    data = chat_json(
        db,
        COMPLAINT_SYSTEM,
        f"Number of picks requested: {limit}\n\n" + "\n\n".join(lines) + "\n\nReturn only the JSON object.",
        temperature=0.3,
    )
    results: list[dict] = []
    seen: set[str] = set()
    for row in data.get("complaints") or []:
        if not isinstance(row, dict):
            continue
        idea = str(row.get("idea") or "").strip()
        if not idea or idea in seen:
            continue
        try:
            index = int(row.get("source_index"))
        except (TypeError, ValueError):
            continue
        if index < 0 or index >= len(rows):
            continue
        item, source_name, source_type = rows[index]
        seen.add(idea)
        results.append(
            {
                "idea": truncate(idea, 200),
                "question": truncate(str(row.get("question") or "").strip(), 200),
                "evidence": truncate(str(row.get("evidence") or "").strip(), 300),
                "source_url": item.canonical_url,
                "source_name": source_name,
                "source_type": source_type,
                "item_title": item.title,
            }
        )
        if len(results) >= limit:
            break
    return results
