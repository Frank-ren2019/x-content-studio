import logging
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import CollectedItem, ExperienceEntry, StyleProfile, TestRecord
from ..utils import title_similarity, truncate
from .github_trends import ensure_github_readme
from .llm import chat_json

logger = logging.getLogger(__name__)

TAKE_PLACEHOLDER = "{{TAKE}}"

FOCUS = {
    "general": "Keep it factual: what happened and what changed.",
    "automation": "Explain the impact on automation, scripts or developer workflows.",
    "cost": "Explain the impact on cost or team productivity, without inventing numbers.",
    "limitation": "Point out risks, limits, or what is still unclear.",
    "comparison": "Compare with the previous version or the obvious alternative.",
    "client": "Explain what this means for companies adopting AI.",
}

LANGUAGE_RULES = {
    "en": (
        "Write everything in English. Keep each post part under 250 characters, each fact under 70 characters, "
        "the hook under 90 characters, and each suggested take under 140 characters."
    ),
    "zh": (
        "全部用简体中文写作。每条分段不超过 110 个汉字，每条事实不超过 28 个汉字，"
        "开头句不超过 40 个汉字，每条观点建议不超过 60 个汉字。"
    ),
}


FORMAT_SPECS = {
    "tools_list": {
        "thread": True,
        "instruction": (
            "Format: practical tool list as a thread of 4-6 parts. Part 1 is a hook naming the outcome. "
            "Parts 2-5 each cover one tool: name, the problem it solves, who it fits. "
            "Only list tools that actually appear in the source; if fewer than 3 tools exist, list fewer instead of inventing."
        ),
    },
    "tool_deep_dive": {
        "thread": True,
        "instruction": (
            "Format: single-tool deep dive thread of 5-7 parts. "
            "Part 1: open with the concrete pain the reader recognizes, then name the tool and what it is. "
            "Parts 2-5: exactly one capability each. Start with a numbered lead such as '1️⃣ 复制一份设计系统：' "
            "and then give one or two concrete details from the source. "
            "Use this order when the source supports it: what one file contains, how to use it, what it covers, "
            "extras or proof. "
            "Optional last part: one honest limitation or caveat. "
            "Across the thread include at least 4 specific named details from the source. "
            "Never split one idea into multiple parts and never pad with generic praise."
        ),
    },
    "tutorial": {
        "thread": True,
        "instruction": (
            "Format: hands-on tutorial thread of 4-6 parts. Part 1 hook: what the reader will be able to build or do. "
            "Parts 2-4: concrete ordered steps, commands or code-level hints grounded in the source. "
            "Last part: a common pitfall or the expected result. Do not invent code that is not supported by the source."
        ),
    },
    "workflow": {
        "thread": False,
        "instruction": (
            "Format: automation workflow. hook = the outcome. facts = input, processing and output as three short bullets "
            "(for example 'collects N sources', 'removes duplicates', 'writes summaries'). "
            "why_it_matters = time saved or failure modes, only when supported by the source."
        ),
    },
    "comparison": {
        "thread": True,
        "instruction": (
            "Format: tool comparison thread of 4-6 parts. Part 1 hook: the question being answered. "
            "Parts 2-4: one option or one dimension each, using only facts from the source or the provided test record. "
            "Last part: which option fits which situation."
        ),
    },
    "build_log": {
        "thread": False,
        "first_person": True,
        "instruction": (
            "Format: build-in-public log. hook = what was built or fixed today. facts = what was implemented, "
            "the blocker that appeared, and the result or next step. If the source has no day number, do not invent one."
        ),
    },
    "qa": {
        "thread": False,
        "instruction": (
            "Format: real problem answer. hook = the symptom or question a developer would search for. "
            "facts = reproduction context, root cause, fix steps. Keep it concrete; no generic advice."
        ),
    },
    "opinion_take": {
        "thread": False,
        "instruction": (
            "Format: short opinion take for a single post. hook = one concrete observation or contrarian claim "
            "that the source supports. facts = at most one short supporting fact. Do not add a conclusion or "
            "moral; the author's own judgment is filled in later."
        ),
    },
}

THREAD_FORMATS = {"thread", "tools_list", "tool_deep_dive", "tutorial", "comparison"}

LEGACY_FORMATS = {"quick", "breakdown", "opinion"}


def _format_spec(post_type: str) -> dict:
    return FORMAT_SPECS.get(post_type) or FORMAT_SPECS["workflow"]


def _system_prompt(language: str, post_type: str, style: "StyleProfile | None" = None) -> str:
    spec = _format_spec(post_type)
    person_rule = (
        "Use first person only when the author supplied experience or test material; otherwise stay neutral "
        "and do not claim personal experience."
        if spec.get("first_person")
        else "Do not use first person. Do not claim any hands-on testing or personal experience."
    )
    if style:
        emoji_rule = "No links, no hashtags. Use emoji only as described by the selected writing style."
        tone_rule = (
            "Match the selected writing style. Avoid empty hype words such as game-changer or revolutionary, "
            "but keep the voice, edge and rhythm the style asks for."
        )
        style_block = (
            "\nSelected writing style (follow tone, structure and emoji habits; do NOT reuse its facts, "
            "brand names or numbers):\n"
            f"{style.description.strip()}\n"
            "Sample of the style (reference only, never copy sentences):\n"
            f"{truncate(style.sample_text, 800) or '(none)'}\n"
            "The requested format structure and specificity requirements take priority over the style's "
            "line breaks; use the style for tone and rhythm.\n"
        )
    else:
        emoji_rule = "No links, no hashtags, no emoji."
        tone_rule = "Neutral, plain tone. No hype words such as game-changer or revolutionary."
        style_block = ""
    return f"""You are a content editor for an X account about AI tools, AI coding and practical automation,
run by an independent developer. Turn one source item into a ready-to-edit post framework.
The author will add a personal opinion afterwards.

Hard rules:
1. Use only facts present in the source. Never invent versions, prices, benchmarks, dates, tools or quotes.
2. {tone_rule}
3. {person_rule}
4. Every post must give readers something to react to: one debatable claim or tension, plus at least one direct
   question that ends with a question mark. A flat summary is not acceptable. The question must be specific to
   this source and invite disagreement or a personal answer, not a generic "What do you think?".
   Keep claims grounded in the source; never invent facts or fake controversy.
   The author's personal take still goes in the placeholder.
5. {emoji_rule}
6. Write plain sentences. Never use meta labels such as "Hook:", "Fact:", "Tool:", "Step 1:" or "Part 1:".
   A concrete lead-in such as "复制一份设计系统：" is allowed.
7. Prefer specific names, categories, usage and constraints from the source. Delete any sentence that could apply
   to any tool.
8. For thread formats, at least one part must carry the debatable point or question; do not save it all for the end.
9. {LANGUAGE_RULES.get(language, LANGUAGE_RULES["en"])}

Requested format: {post_type}
Format instruction: {spec["instruction"]}
{style_block}
Return a JSON object with:
hook (one sentence),
facts (2-4 short factual bullets),
why_it_matters (one neutral sentence),
suggested_takes (exactly 3 distinct opinion options for the author, at least one framed as a contrarian question),
discussion_question (one specific question with a question mark, in the post language, answerable from the source;
  it must invite disagreement or a personal answer, never a generic "What do you think?"),
thread_parts (only for thread formats: 4-7 short parts, each self-contained),
factual_claims (array of statements traceable to the source),
risk_flags (array of strings)."""


def _x_length(text: str) -> int:
    """X 把 CJK 字符按 2 个权重计算。"""
    return sum(2 if ord(char) >= 0x2E80 else 1 for char in text)


def _experience_block(entries: list[ExperienceEntry]) -> str:
    if not entries:
        return ""
    blocks = []
    for entry in entries:
        blocks.append(
            f"[EXP-{entry.id}] {entry.title}\n"
            f"context: {truncate(entry.context, 400)}\n"
            f"what_i_did: {truncate(entry.what_i_did, 500)}\n"
            f"result: {truncate(entry.result, 400)}\n"
            f"limitation: {truncate(entry.limitation, 400)}"
        )
    return "\n\n".join(blocks)


def _test_block(record: TestRecord | None) -> str:
    if not record:
        return ""
    return (
        f"tool: {record.tool_name}\ntask: {record.task}\nsetup_minutes: {record.setup_minutes}\n"
        f"steps: {truncate(record.steps, 600)}\noutput_quality: {record.output_quality}/5\n"
        f"failure_modes: {record.failure_modes}\ncost: {record.cost}\nverdict: {record.verdict}"
    )


def _clean_list(values, limit: int, item_limit: int = 300) -> list[str]:
    result = []
    for value in values or []:
        text = str(value).strip()
        if text:
            result.append(truncate(text, item_limit))
        if len(result) >= limit:
            break
    return result


LABEL_PATTERN = re.compile(r"^\s*(hook|fact\s*\d*|tool\s*\d*|step\s*\d*|part\s*\d*|why\s*it\s*matters)\s*[:：\-–—]\s*", re.I)


def _strip_label(text: str) -> str:
    """去掉模型爱加的结构标签，例如 Hook: / Part 1: / Tool:。"""
    return LABEL_PATTERN.sub("", text or "").strip()


def _assemble(post_type: str, data: dict) -> tuple[str, list[str]]:
    hook = _strip_label(str(data.get("hook") or ""))
    short_post = post_type in ("workflow", "build_log", "qa", "opinion_take")
    facts = [_strip_label(fact) for fact in _clean_list(data.get("facts"), 4, 70 if short_post else 90)]
    why = _strip_label(str(data.get("why_it_matters") or ""))
    question = _strip_label(str(data.get("discussion_question") or ""))
    if question and "?" not in question and "？" not in question:
        question += "？" if any(ord(ch) >= 0x2E80 for ch in question) else "?"

    if post_type in THREAD_FORMATS:
        max_parts = 7 if post_type == "tool_deep_dive" else 6
        parts = [_strip_label(part) for part in _clean_list(data.get("thread_parts"), max_parts, 250)]
        if not parts:
            raise ValueError("模型没有返回 thread 分段")
        if question and not any("?" in part or "？" in part for part in parts):
            last = parts[-1]
            if TAKE_PLACEHOLDER in last:
                parts[-1] = last.replace(TAKE_PLACEHOLDER, f"{question}\n\n{TAKE_PLACEHOLDER}", 1)
            else:
                parts[-1] = f"{last}\n\n{question}"
        if TAKE_PLACEHOLDER not in parts[-1]:
            parts[-1] = f"{parts[-1]}\n\n{TAKE_PLACEHOLDER}"
        return "\n\n".join(parts), parts

    if not hook:
        hook = facts[0] if facts else ""
    if not hook:
        raise ValueError("模型返回的正文为空")

    blocks = [hook]
    if post_type == "quick":
        blocks.append("\n".join(f"- {fact}" for fact in facts[:2]))
    elif post_type == "opinion":
        blocks.append(facts[0] if facts else "")
    elif post_type == "opinion_take":
        blocks.append(facts[0] if facts else "")
    elif short_post:
        blocks.append("\n".join(f"- {fact}" for fact in facts[:2]))
    else:
        blocks.append("\n".join(f"- {fact}" for fact in facts[:3]))
        blocks.append(why)

    body = "\n\n".join(block for block in blocks if block).strip()
    if question and "?" not in body and "？" not in body:
        body = f"{body}\n\n{question}"
    return f"{body}\n\n{TAKE_PLACEHOLDER}", []


def generate_post(
    db: Session,
    item: CollectedItem,
    angle: str,
    post_type: str,
    experience_ids: list[int] | None = None,
    test_record: TestRecord | None = None,
    language: str = "en",
    style_id: int | None = None,
) -> dict:
    style = db.get(StyleProfile, style_id) if style_id else None
    if style and not style.enabled:
        style = None
    entries: list[ExperienceEntry] = []
    if experience_ids:
        entries = db.execute(
            select(ExperienceEntry).where(ExperienceEntry.id.in_(experience_ids), ExperienceEntry.enabled.is_(True))
        ).scalars().all()

    extra = ""
    if entries or test_record:
        extra = (
            "\n\nThe author selected the following material. You may use at most one short first-person "
            "sentence that is directly supported by it. Keep the rest neutral.\n"
            f"Test record:\n{_test_block(test_record) or '(none)'}\n"
            f"Experience notes:\n{_experience_block(entries) or '(none)'}"
        )

    quote_meta = (item.source_meta or {}).get("tweet_id")
    quote_note = ""
    if quote_meta:
        quote_note = (
            "\n\nThis item is an X post that will be published as a quote tweet. "
            "Restate the core claim in your own words in at most one short sentence. "
            "Do not copy sentences from the original post. Do not summarize the whole post; "
            "focus on the author's take that the author will fill in later."
        )

    extra_material = (item.content_text or "").strip()
    if (item.source_meta or {}).get("kind") == "github_repo":
        extra_material = ensure_github_readme(db, item) or extra_material
    material = item.summary or ""
    if extra_material and "README:" not in material:
        material = f"{material}\n\nFull content:\n{extra_material}"

    detail = item.score_detail or {}
    notes = []
    for key, label in (
        ("problem_solved", "problem solved"),
        ("reader_value", "reader value"),
        ("why_it_matters", "why it matters"),
    ):
        value = str(detail.get(key) or "").strip()
        if value:
            notes.append(f"{label}: {truncate(value, 300)}")
    notes_block = ""
    if notes:
        notes_block = (
            "\n\nEditorial notes already derived from this source (use for framing only, never as new facts):\n"
            + "\n".join(notes)
        )

    user_prompt = f"""Source title: {item.title}
Source URL: {item.canonical_url}
Source summary:
{truncate(material, 9000)}

Editorial focus: {FOCUS.get(angle, FOCUS["general"])}
Requested format: {post_type}.{extra}{quote_note}{notes_block}

Return only the JSON object."""

    data = chat_json(
        db,
        _system_prompt(language, post_type, style),
        user_prompt,
        temperature=0.55 if style else 0.4,
    )
    content, parts = _assemble(post_type, data)

    is_github = (item.source_meta or {}).get("kind") == "github_repo" or "github.com/" in (item.canonical_url or "")
    if is_github and item.canonical_url:
        repo_link = item.canonical_url
        link_line = f"项目地址：{repo_link}" if language == "zh" else f"Repo: {repo_link}"
        if parts:
            last = parts[-1]
            if repo_link in last:
                last = last.replace(TAKE_PLACEHOLDER, "").rstrip()
            else:
                last = last.replace(TAKE_PLACEHOLDER, link_line)
            parts[-1] = last
            content = "\n\n".join(part for part in parts if part)
        else:
            if repo_link in content:
                content = content.replace(TAKE_PLACEHOLDER, "").rstrip()
            else:
                content = content.replace(TAKE_PLACEHOLDER, link_line)

    risk_flags = _clean_list(data.get("risk_flags"), 8, 200)
    if post_type not in THREAD_FORMATS and _x_length(content) > 280:
        risk_flags.append("over_280_chars: 正文可能超过普通账号字数限制，请确认账号权限")
    if parts and any(_x_length(part) > 280 for part in parts):
        risk_flags.append("thread_part_over_280: 有分段超过 280 字符，发布前请检查")
    if re.search(r"https?://", content) and not is_github:
        risk_flags.append("link_in_body: 正文包含链接")
    if quote_meta and item.summary:
        similarity = title_similarity(content.replace(TAKE_PLACEHOLDER, ""), item.summary)
        if similarity > 0.45:
            risk_flags.append("high_similarity: 与原帖相似度较高，建议改写后再发")

    return {
        "post_type": post_type,
        "content": content,
        "thread_parts": parts,
        "factual_claims": _clean_list(data.get("factual_claims"), 6, 300),
        "personal_claims": [],
        "suggested_takes": _clean_list(data.get("suggested_takes"), 3, 160),
        "risk_flags": risk_flags,
        "style_id": style.id if style else None,
        "style_name": style.name if style else "",
    }
