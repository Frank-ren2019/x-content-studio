import logging

from sqlalchemy.orm import Session

from ..models import CollectedItem, utcnow
from ..utils import truncate
from .llm import LLMError, chat_json

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are a strict content analyst for an X account about AI tools,
software engineering and practical automation, run by an independent developer.

Evaluate the source material. Only use information present in the material.
Do not invent facts. Return a JSON object with exactly these keys:
relevance_score, value_score, novelty_score, source_confidence,
expressiveness_score, commercial_relevance (all 0-100 integers),
topics (array of short English tags), key_facts (array of strings,
each traceable to the source), target_audience (array), why_it_matters (string),
problem_solved (string: what problem this project or article solves),
audience_fit (string: who exactly benefits from it),
reader_value (string: what a reader can take away and use),
source_limitations (array), should_generate (boolean),
business_signal (0-100 integer: how strongly the material shows a real, unsolved need for automation,
data scraping, API integration or hands-on developer help),
business_type (one of automation, scraping, api, integration, hiring, other; empty when none),
business_need (one short sentence in Chinese describing the concrete need; empty when none),
recommended_format (one of tools_list, tool_deep_dive, tutorial, workflow, comparison, build_log, qa, opinion_take).
Use tool_deep_dive when the source is a single tool or repository with several concrete features worth a detailed thread.

Scoring guidance:
- relevance: fit with AI tools / AI coding / automation / developer tools.
- value: practical usefulness to developers or small teams.
- novelty: is this new or a meaningful update.
- source_confidence: official or reputable source vs unknown blog.
- expressiveness: can this become a clear, non-generic post.
- commercial_relevance: connection to automation or software development needs.
- business_signal: only high when someone describes a concrete problem they need built or fixed,
  not for general news or product launches."""

HEURISTIC_KEYWORDS = {
    "ai": ["ai", "llm", "model", "gpt", "claude", "gemini", "agent", "人工智能", "大模型", "智能体"],
    "automation": ["automat", "workflow", "rpa", "browser", "scrap", "自动化", "工作流", "采集", "爬虫"],
    "developer": [
        "api", "sdk", "python", "code", "coding", "developer", "github", "open source", "mcp",
        "编程", "开发者", "开源", "接口",
    ],
    "data": ["data", "rag", "vector", "extraction", "pipeline", "数据", "抽取", "多模态"],
    "business": ["saas", "customer", "business", "enterprise", "cost", "企业", "成本", "融资", "商业化"],
}


NEED_WORDS = [
    "how do i", "need help", "looking for", "recommend", "help me", "hire", "freelance",
    "求推荐", "求助", "有没有", "怎么实现", "外包", "接单", "找人做",
]
SCRAPE_WORDS = ["scrape", "scraper", "crawler", "爬虫", "采集"]
API_WORDS = ["api", "integration", "integrate", "webhook", "接口", "集成"]


def _heuristic(item: CollectedItem) -> dict:
    text = f"{item.title} {item.summary}".lower()
    hits = {group: sum(1 for k in words if k in text) for group, words in HEURISTIC_KEYWORDS.items()}
    total_hits = sum(hits.values())
    topics = [group for group, count in hits.items() if count]
    relevance = min(95, 45 + total_hits * 6)
    value = min(90, 40 + total_hits * 5)
    commercial = 70 if hits["automation"] or hits["business"] else 55

    need_hits = [word for word in NEED_WORDS if word in text]
    business_signal = min(90, 50 + len(need_hits) * 10) if need_hits else 0
    business_type = ""
    if need_hits:
        if any(word in text for word in SCRAPE_WORDS):
            business_type = "scraping"
        elif any(word in text for word in API_WORDS):
            business_type = "api"
        elif any(word in text for word in ("hire", "freelance", "外包", "接单", "找人做")):
            business_type = "hiring"
        elif hits["automation"]:
            business_type = "automation"
        else:
            business_type = "other"

    return {
        "relevance_score": relevance,
        "value_score": value,
        "novelty_score": 70,
        "source_confidence": 80,
        "expressiveness_score": 75,
        "commercial_relevance": commercial,
        "topics": topics,
        "key_facts": [],
        "target_audience": ["developers"],
        "why_it_matters": "关键词命中，尚未经过模型分析。",
        "problem_solved": "",
        "audience_fit": "",
        "reader_value": "",
        "business_signal": business_signal,
        "business_type": business_type,
        "business_need": item.title[:140] if business_signal >= 50 else "",
        "recommended_format": "qa" if business_signal >= 50 else "workflow",
        "source_limitations": ["未配置 LLM，评分为关键词启发式结果"],
        "should_generate": relevance >= 65,
    }


def _clamp(value) -> int:
    try:
        return max(0, min(100, int(value)))
    except (TypeError, ValueError):
        return 0


def analyze_item(db: Session, item: CollectedItem) -> tuple[dict, str]:
    """返回 (分析结果, 模式)。无 LLM 配置时退回关键词评分，保证流水线可跑通。"""
    source_text = truncate(f"Title: {item.title}\n\nSummary:\n{item.summary}", 6000)
    user_prompt = (
        f"Source URL: {item.canonical_url}\n"
        f"Author: {item.author or 'unknown'}\n\n"
        f"{source_text}\n\n"
        "Return only the JSON object."
    )
    try:
        data = chat_json(db, SYSTEM_PROMPT, user_prompt, temperature=0.2)
        mode = "llm"
    except LLMError as exc:
        logger.warning("LLM 分析失败，改用启发式评分: %s", exc)
        data = _heuristic(item)
        mode = "heuristic"

    scores = {key: _clamp(data.get(key)) for key in (
        "relevance_score",
        "value_score",
        "novelty_score",
        "source_confidence",
        "expressiveness_score",
        "commercial_relevance",
    )}
    # 账号主打“第一时间”，超过 3 天的内容降权，避免旧闻占用发布位
    age_hours = None
    if item.published_at:
        age_hours = round((utcnow() - item.published_at).total_seconds() / 3600, 1)
        if age_hours > 72:
            scores["novelty_score"] = int(scores["novelty_score"] * 0.4)
    total = round(
        scores["relevance_score"] * 0.25
        + scores["value_score"] * 0.25
        + scores["novelty_score"] * 0.15
        + scores["source_confidence"] * 0.15
        + scores["expressiveness_score"] * 0.10
        + scores["commercial_relevance"] * 0.10
    )
    content_analysis = {
        **scores,
        "total": total,
        "age_hours": age_hours,
        "topics": data.get("topics") or [],
        "key_facts": data.get("key_facts") or [],
        "target_audience": data.get("target_audience") or [],
        "why_it_matters": data.get("why_it_matters") or "",
        "problem_solved": str(data.get("problem_solved") or ""),
        "audience_fit": str(data.get("audience_fit") or ""),
        "reader_value": str(data.get("reader_value") or ""),
        "business_signal": _clamp(data.get("business_signal")),
        "business_type": str(data.get("business_type") or ""),
        "business_need": str(data.get("business_need") or ""),
        "recommended_format": data.get("recommended_format") or "workflow",
        "source_limitations": data.get("source_limitations") or [],
        "should_generate": bool(data.get("should_generate", total >= 65)) and total >= 65,
    }
    # 业务线索单独落到列上，便于线索页筛选，不用每次解析 JSON
    item.business_signal = content_analysis["business_signal"]
    item.business_type = truncate(content_analysis["business_type"], 30)
    item.business_need = truncate(content_analysis["business_need"], 300)
    return content_analysis, mode
