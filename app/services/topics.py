"""跨源话题聚合。

目标：把不同来源报道的同一事件归到一个 Topic，避免同一发布生成多条帖子。
规则优先，不调用模型，控制成本；聚类结果只用于选题提示，不替代人工判断。
"""

import logging
import re
from datetime import timedelta
from difflib import SequenceMatcher

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from ..models import CollectedItem, Topic, utcnow
from ..utils import strip_html

logger = logging.getLogger(__name__)

MATCH_THRESHOLD = 0.55
RECENT_DAYS = 7
MAX_COMPARE_TOPICS = 400

STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "into", "your", "you",
    "new", "now", "how", "why", "what", "when", "here", "just", "more", "most",
    "launch", "launches", "launched", "release", "releases", "released", "update",
    "updates", "updated", "introducing", "introduces", "announcing", "announces",
    "available", "using", "build", "building", "built", "guide", "tutorial",
}

GENERIC_WORDS = {
    "ai", "model", "models", "tool", "tools", "app", "apps", "api", "startup",
    "developer", "developers", "code", "coding", "open", "source", "开源", "模型",
    "工具", "发布", "推出", "更新", "上线", "版本", "支持", "功能", "如何", "一个",
    "可以", "现在", "我们", "他们", "这个", "那个", "已经", "进行", "通过", "以及",
}

COMPANY_WORDS = {
    "openai", "anthropic", "google", "deepmind", "microsoft", "meta", "apple",
    "amazon", "nvidia", "xai", "mistral", "hugging", "face", "github", "vercel",
    "cloudflare", "databricks", "perplexity", "cursor", "replit", "阿里", "腾讯",
    "字节", "百度", "华为", "小米", "智谱", "月之暗面", "深度求索", "商汤",
}

PROPER_STOPWORDS = {
    "welcome", "introducing", "announcing", "cutting", "edge", "cutting-edge",
    "performance", "local", "setup", "intelligence", "device", "day", "part",
    "episode", "the", "this", "that", "new", "how", "why", "what", "when",
    "here", "just", "more", "most", "does", "your", "look", "it", "up", "and",
    "for", "with", "from", "you", "we", "our", "my", "a", "an", "on", "in",
    "is", "are", "was", "were", "be", "of", "to", "at", "by", "as", "or",
}

ENTITY_HINTS = {
    "openai", "anthropic", "claude", "gpt", "chatgpt", "gemini", "deepseek",
    "llama", "qwen", "mistral", "grok", "sora", "midjourney", "perplexity",
    "cursor", "copilot", "n8n", "langchain", "llamaindex", "mcp", "hugging face",
    "github", "supabase", "vercel", "docker", "fastapi", "playwright", "selenium",
    "chrome", "figma", "notion", "slack", "aws", "azure", "cloudflare",
}


def clean_title(title: str) -> str:
    text = strip_html(title)
    text = re.sub(r"^\s*(show hn|ask hn|github|hacker news|开源中国)\s*[:：\-]\s*", "", text, flags=re.I)
    text = re.sub(r"^\s*\[[^\]]{1,20}\]\s*", "", text)
    return re.sub(r"\s+", " ", text).strip()


def normalize(title: str) -> str:
    text = clean_title(title).lower()
    text = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def tokenize(norm: str) -> set[str]:
    tokens = {w for w in re.findall(r"[a-z0-9][a-z0-9\.\-]{2,}", norm) if w not in STOPWORDS}
    for seg in re.findall(r"[\u4e00-\u9fff]{2,}", norm):
        if len(seg) <= 4:
            tokens.add(seg)
        else:
            tokens.update(seg[i : i + 2] for i in range(len(seg) - 1))
    return tokens


def extract_entities(norm: str, tokens: set[str]) -> set[str]:
    entities = {hint for hint in ENTITY_HINTS if hint in norm}
    entities.update(t for t in tokens if re.fullmatch(r"[a-z]+[-\s]?\d+(\.\d+)?", t))
    return entities


VERSION_PATTERN = re.compile(r"\d+(?:\.\d+)+(?:[a-z]+\d*)?|\bv\d+(?:\.\d+)*\b")
PROPER_PATTERN = re.compile(r"\b[A-Z][A-Za-z0-9\-\.]{1,}\b")


def extract_versions(text: str) -> frozenset[str]:
    """提取标题中的版本号，用于区分同一项目的不同版本发布。"""
    return frozenset(VERSION_PATTERN.findall(clean_title(text)))


def extract_names(title: str) -> frozenset[str]:
    """提取标题中的人名/产品名等专有名词，用于判断是否在讲同一对象。"""
    names = set()
    for word in PROPER_PATTERN.findall(clean_title(title)):
        lowered = word.lower().strip(".")
        if len(lowered) < 2 or lowered in PROPER_STOPWORDS:
            continue
        names.add(lowered)
    return frozenset(names)


def signature(title: str) -> dict:
    norm = normalize(title)
    tokens = tokenize(norm)
    return {
        "norm": norm,
        "tokens": tokens,
        "entities": extract_entities(norm, tokens),
        "versions": extract_versions(title),
        "names": extract_names(title),
    }


def similarity(a: dict, b: dict) -> float:
    if not a["norm"] or not b["norm"]:
        return 0.0
    # 版本号不同：同一项目的不同版本发布，不合并
    if a["versions"] and b["versions"] and a["versions"] != b["versions"]:
        return 0.0
    # 专有名词完全无交集：大概率在讲不同对象，不合并
    if a["names"] and b["names"] and not (a["names"] & b["names"]):
        return 0.0
    seq = SequenceMatcher(None, a["norm"], b["norm"]).ratio()
    distinct_a = a["tokens"] - GENERIC_WORDS - COMPANY_WORDS
    distinct_b = b["tokens"] - GENERIC_WORDS - COMPANY_WORDS
    shared = distinct_a & distinct_b
    entities = a["entities"] & b["entities"]
    base = min(len(distinct_a), len(distinct_b)) or 1
    containment = len(shared) / base
    if seq >= 0.85:
        return seq
    if len(shared) >= 2 and containment >= 0.5 and seq >= 0.4:
        return max(seq, 0.6)
    if len(shared) >= 1 and entities and containment >= 0.3 and seq >= 0.55:
        return max(seq, 0.56)
    return 0.0


DIGEST_PATTERN = re.compile(r"(早报|晚报|日报|周报|快讯|简报|汇总|roundup|weekly|daily digest)", re.I)
SERIES_PATTERN = re.compile(
    r"(\bday\s*\d+\b|\bpart\s*\d+\b|\bepisode\s*\d+\b|\bep\.?\s*\d+\b|第\s*[一二三四五六七八九十百\d]+\s*[期篇章节讲])",
    re.I,
)


def is_digest(title: str) -> bool:
    """聚合类资讯不适合按单一事件合并，单独成话题。"""
    return bool(DIGEST_PATTERN.search(clean_title(title)))


def is_series(title: str) -> bool:
    """系列文章（Day N / Part N / 第 N 期）各自独立，避免整组被合并成一个话题。"""
    return bool(SERIES_PATTERN.search(clean_title(title)))


def is_singleton(title: str) -> bool:
    return is_digest(title) or is_series(title)


def classify(text: str) -> str:
    lowered = text.lower()
    if any(k in lowered for k in ("agent", "智能体", "mcp", "multi-agent")):
        return "AI_AGENT"
    if any(k in lowered for k in ("coding", "code", "编程", "cursor", "copilot", "ide")):
        return "AI_CODING"
    if any(k in lowered for k in ("model", "gpt", "claude", "llama", "qwen", "gemini", "deepseek", "模型", "推理")):
        return "AI_MODEL"
    if any(k in lowered for k in ("open source", "开源", "github")):
        return "OPEN_SOURCE"
    if any(k in lowered for k in ("funding", "revenue", "pricing", "融资", "定价", "估值", "商业")):
        return "BUSINESS"
    if any(k in lowered for k in ("tool", "工具", "saas", "product", "产品", "插件")):
        return "TOOL"
    return "NEWS"


def _keywords(sig: dict) -> list[str]:
    words = [t for t in sig["tokens"] if t not in GENERIC_WORDS and t not in COMPANY_WORDS and len(t) >= 3]
    return sorted(words, key=lambda w: (-len(w), w))[:8]


def _topic_signature(topic: Topic) -> dict:
    sig = signature(topic.canonical_title)
    sig["entities"] = set(topic.entities or [])
    return sig


def _attach(db: Session, item: CollectedItem, topic: Topic, score: float) -> None:
    item.topic_id = topic.id
    item.cluster_score = round(score, 3)
    topic.last_seen_at = max(topic.last_seen_at, item.published_at or utcnow())
    topic.item_count = (topic.item_count or 0) + 1


def _create_topic(db: Session, item: CollectedItem) -> Topic:
    sig = signature(item.title)
    title = clean_title(item.title)
    topic = Topic(
        canonical_title=title[:480],
        normalized_title=sig["norm"][:480],
        category=classify(title),
        entities=sorted(sig["entities"])[:12],
        keywords=_keywords(sig),
        item_count=1,
        source_count=1,
        first_seen_at=item.published_at or utcnow(),
        last_seen_at=item.published_at or utcnow(),
        status="active",
    )
    db.add(topic)
    db.flush()
    item.topic_id = topic.id
    item.cluster_score = 1.0
    return topic


def _recount(db: Session, topic_ids: set[int]) -> None:
    for topic_id in topic_ids:
        row = db.execute(
            select(
                func.count(CollectedItem.id),
                func.count(func.distinct(CollectedItem.source_id)),
            ).where(CollectedItem.topic_id == topic_id)
        ).one()
        topic = db.get(Topic, topic_id)
        if topic:
            topic.item_count = int(row[0] or 0)
            topic.source_count = int(row[1] or 0)


def cluster_unassigned(db: Session, limit: int = 300) -> int:
    """把尚未归类的条目分配到最近话题，或创建新话题。返回处理条数。"""
    cutoff = utcnow() - timedelta(days=RECENT_DAYS)
    items = db.execute(
        select(CollectedItem)
        .where(CollectedItem.topic_id.is_(None))
        .order_by(CollectedItem.id.desc())
        .limit(limit)
    ).scalars().all()
    if not items:
        return 0

    topics = db.execute(
        select(Topic)
        .where(Topic.last_seen_at >= cutoff, Topic.status == "active")
        .order_by(Topic.last_seen_at.desc())
        .limit(MAX_COMPARE_TOPICS)
    ).scalars().all()
    cache = [(topic, _topic_signature(topic)) for topic in topics]
    touched: set[int] = set()
    processed = 0

    for item in items:
        sig = signature(item.title)
        if not sig["norm"]:
            continue
        if is_singleton(item.title):
            topic = _create_topic(db, item)
            cache.append((topic, signature(topic.canonical_title)))
            touched.add(item.topic_id)
            processed += 1
            continue
        best_topic = None
        best_score = 0.0
        for topic, topic_sig in cache:
            score = similarity(sig, topic_sig)
            if score > best_score:
                best_score = score
                best_topic = topic
        if best_topic is not None and best_score >= MATCH_THRESHOLD:
            _attach(db, item, best_topic, best_score)
            # 合并实体和关键词，便于后续匹配
            merged_entities = sorted(set(best_topic.entities or []) | sig["entities"])[:12]
            best_topic.entities = merged_entities
            topic_sig = _topic_signature(best_topic)
            topic_sig["entities"] = set(merged_entities)
            cache = [(t, topic_sig if t.id == best_topic.id else s) for t, s in cache]
        else:
            topic = _create_topic(db, item)
            cache.append((topic, signature(topic.canonical_title)))
        touched.add(item.topic_id)
        processed += 1

    db.commit()
    _recount(db, touched)
    db.commit()
    logger.info("话题聚合完成: 处理 %s 条，涉及 %s 个话题", processed, len(touched))
    return processed


def rebuild(db: Session) -> dict:
    """清空并重建全部聚合，适合规则调整后使用。"""
    db.execute(update(CollectedItem).values(topic_id=None, cluster_score=0))
    db.execute(delete(Topic))
    db.commit()
    total = 0
    while True:
        count = cluster_unassigned(db, limit=300)
        total += count
        if count == 0:
            break
    topics = db.scalar(select(func.count()).select_from(Topic)) or 0
    return {"clustered": total, "topics": topics}
