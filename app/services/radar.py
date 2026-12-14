"""热点势能雷达：把「榜上第几名」升级成「现在涨得多快、跟我有没有关系」。

思路借鉴自开源扩展 XGuru 的 velocity radar（曝光流速 + 三档势能）和它的
relevance 匹配（用自己账号的历史内容自动生成关键词指纹）。XGuru 是 AGPL-3.0，
所以这里只借方法，代码按本项目的 SQLite 结构重写，没有拷贝它的实现。

两个能力：

- momentum：每次抓榜往 HotItem.extra["hist"] 追加一条（时间, 名次, 热度）快照，
  用名次变化 / 小时数算「每小时上升几名」，再合成 0-100 的势能分与四档标签。
  历史不足时退回 rank 与 best_rank 的差距判断，不会硬编一个假数字。
- relevance：把文风库样本、已通过草稿、经验库、关键词监控拼成「我的领域指纹」，
  给每条热点算相关度，解决榜单里 90% 都是跟我无关的娱乐新闻这个问题。
"""

from __future__ import annotations

import math
import re
import threading
import time
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (
    ExperienceEntry,
    GeneratedPost,
    HotItem,
    StyleProfile,
    WatchKeyword,
    utcnow,
)

# 每个条目保留的快照点数：6 个榜 × 50 条 × 14 点，JSON 也不大
HIST_LIMIT = 14
# 同一轮抓取里不重复记点（两次抓榜间隔通常 30 分钟）
HIST_MIN_GAP_MIN = 4

TIER_LABEL = {
    "blast": "核爆级",
    "rising": "起量中",
    "steady": "平稳",
    "falling": "退烧",
}
TIER_ARROW = {"blast": "▲▲", "rising": "▲", "steady": "·", "falling": "▼"}

_HEAT_RE = re.compile(r"([\d.]+)\s*([万亿千kKmM]?)")
_HEAT_UNIT = {"万": 1e4, "亿": 1e8, "千": 1e3, "k": 1e3, "K": 1e3, "m": 1e6, "M": 1e6}


# ---------------------------------------------------------------- 势能（momentum）


def parse_heat(text: str) -> float | None:
    """把「1234.5万」「1.2亿」「8.3k」解析成数字，解析不出来就返回 None。"""
    if not text:
        return None
    match = _HEAT_RE.search(str(text).replace(",", ""))
    if not match:
        return None
    try:
        value = float(match.group(1))
    except ValueError:
        return None
    return value * _HEAT_UNIT.get(match.group(2), 1.0)


def _hist_of(item: HotItem) -> list[list]:
    hist = (item.extra or {}).get("hist")
    return [p for p in hist if isinstance(p, list) and len(p) >= 3] if isinstance(hist, list) else []


def record_snapshot(item: HotItem, now: datetime | None = None) -> None:
    """往条目的 extra["hist"] 追加一个快照点。

    直接改 extra 里的 list 不会被 SQLAlchemy 的 JSON 变更检测发现，
    所以整块重建一次再赋回去。
    """
    now = now or utcnow()
    hist = _hist_of(item)
    if hist:
        try:
            last_at = datetime.fromisoformat(hist[-1][0])
        except (TypeError, ValueError):
            last_at = None
        if last_at and (now - last_at) < timedelta(minutes=HIST_MIN_GAP_MIN):
            # 同一轮抓取重复写点会把「每小时上升几名」算成 0，直接跳过
            hist[-1] = [now.isoformat(), item.rank or 0, parse_heat(item.heat) or 0]
            item.extra = {**(item.extra or {}), "hist": hist[-HIST_LIMIT:]}
            return
    hist.append([now.isoformat(), item.rank or 0, parse_heat(item.heat) or 0])
    item.extra = {**(item.extra or {}), "hist": hist[-HIST_LIMIT:]}


def momentum(item: HotItem, cross: int = 1, now: datetime | None = None) -> dict:
    """算一条热点的势能：每小时上升几名、势能分、档位、箭头。

    分数构成（满分 100）：
      名次爬升 40 + 当前位次 25 + 在榜持久度 15 + 热度增速 10 + 多榜共振 10
    没有历史快照时，用 rank 与 best_rank 的差距代替爬升，标 source=fallback。
    """
    now = now or utcnow()
    hist = _hist_of(item)
    rank = item.rank or 0
    climb = None          # 每小时上升名次，正数=在涨
    heat_velocity = None  # 每小时热度增量
    hours = None
    source = "none"
    gap = max(0, rank - (item.best_rank or rank))

    if len(hist) >= 2:
        try:
            first_at = datetime.fromisoformat(hist[0][0])
            last_at = datetime.fromisoformat(hist[-1][0])
            hours = (last_at - first_at).total_seconds() / 3600
        except (TypeError, ValueError):
            hours = None
        if hours and hours >= 0.2:
            first_rank = hist[0][1] or rank
            last_rank = hist[-1][1] or rank
            climb = (first_rank - last_rank) / hours
            first_heat = float(hist[0][2] or 0)
            last_heat = float(hist[-1][2] or 0)
            if first_heat > 0 and last_heat > 0:
                heat_velocity = (last_heat - first_heat) / hours
            source = "hist"

    if climb is None:
        # 快照还不够两个点：用「首次上榜名次 ≈ 最好名次」到现在的平均速度近似，
        # 只在看过 3 次以上、且距离首次上榜超过半小时时才敢用，否则宁可不给趋势
        age_hours = (now - (item.first_seen_at or now)).total_seconds() / 3600
        if (item.seen_count or 0) >= 3 and age_hours >= 0.5:
            climb = max(-8.0, min(8.0, gap / age_hours if gap else 0.0))
            source = "approx"

    # 爬升用对数尺度：每小时 0.5 名和 5 名要能拉开差距，线性会全挤在满分
    climb_for_score = climb if climb is not None else 0.0
    climb_score = min(math.log1p(max(climb_for_score, 0)) / math.log1p(6.0), 1.0) * 40
    position_score = max(0.0, 1 - (rank - 1) / 50.0) * 25
    persist_score = min((item.seen_count or 1) / 6.0, 1.0) * 15
    heat_score = 0.0
    if heat_velocity and heat_velocity > 0:
        heat_score = min(math.log1p(heat_velocity) / math.log1p(500000), 1.0) * 10
    cross_score = min(max(cross, 1) / 3.0, 1.0) * 10

    score = round(climb_score + position_score + persist_score + heat_score + cross_score)
    score = max(0, min(100, score))

    # 退烧只在有真实速度、且确实掉下来时才判；近似速度的门槛抬高一档，防止误判
    if source == "hist" and climb is not None and climb <= -0.6 and rank > 5:
        tier = "falling"
    elif source == "approx" and climb is not None and climb <= -0.8 and gap >= 8 and rank > 15:
        tier = "falling"
    elif score >= 72:
        tier = "blast"
    elif score >= 52:
        tier = "rising"
    else:
        tier = "steady"

    return {
        "score": score,
        "tier": tier,
        "tier_label": TIER_LABEL[tier],
        "arrow": TIER_ARROW[tier],
        "climb_per_hour": round(climb, 2) if climb is not None else None,
        "heat_per_hour": int(heat_velocity) if heat_velocity is not None else None,
        "hours": round(hours, 1) if hours else None,
        "gap": gap,
        "source": source,
    }


# ---------------------------------------------------------------- 相关度（relevance）

_LATIN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_+.\-]{1,23}")
_ZH_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")

# 中文虚词组合，做 2-gram 时会大量出现，留着只会把相关度算成噪声
_ZH_STOP = {
    "我们", "你们", "他们", "可以", "一个", "这个", "那个", "什么", "怎么", "为什么",
    "现在", "今天", "已经", "就是", "但是", "因为", "所以", "如果", "这样", "那样",
    "没有", "不是", "还是", "以及", "并且", "然后", "其实", "问题", "方法", "东西",
    "时候", "自己", "知道", "觉得", "真的", "有点", "一直", "开始", "最后", "第一",
    "之后", "之前", "同时", "而且", "或者", "不过", "虽然", "这种", "那种", "一些",
    "这些", "那些", "多少", "几个", "看看", "来说", "方面", "情况", "内容", "文章",
    # 泛用动词/形容词：几乎每条标题里都能凑出一两个，留着只会把相关度刷成噪声
    "不要", "直接", "时间", "突破", "系统", "方式", "感觉", "需要", "可能", "一定",
    "非常", "特别", "更加", "通过", "进行", "出现", "发生", "认为", "表示", "目前",
    "大家", "很多", "更多", "部分", "相关", "影响", "提供", "支持", "使用", "完成",
    "实现", "提升", "增加", "减少", "变成", "成为", "包括", "属于", "基本", "主要",
    "重要", "简单", "复杂", "容易", "困难", "东西", "地方", "工作", "生活", "世界",
}
_LATIN_STOP = {
    "the", "and", "for", "with", "you", "your", "that", "this", "from", "have",
    "are", "was", "will", "can", "not", "but", "how", "what", "why", "when",
    "http", "https", "www", "com", "html", "amp", "via", "new", "now",
}

_FP_TTL_SECONDS = 300
_fp_cache: dict[str, object] = {"at": 0.0, "data": None}
_fp_lock = threading.Lock()


def _tokens(text: str) -> list[str]:
    """切词：英文按词，中文按 2-gram + 整段短词。"""
    text = text or ""
    out: list[str] = []
    for word in _LATIN_RE.findall(text):
        low = word.lower()
        if len(low) >= 2 and low not in _LATIN_STOP:
            out.append(low)
    for run in _ZH_RUN_RE.findall(text):
        # 整段也要过停用词表，否则「不要」这种两字整段会绕过 2-gram 过滤
        if len(run) <= 6 and run not in _ZH_STOP:
            out.append(run)
        for i in range(len(run) - 1):
            gram = run[i : i + 2]
            if gram not in _ZH_STOP:
                out.append(gram)
    return out


def _add_weight(bag: dict[str, float], text: str, weight: float) -> None:
    for token in _tokens(text):
        bag[token] = bag.get(token, 0.0) + weight


def build_fingerprint(db: Session, force: bool = False) -> dict:
    """从「我自己的内容」拼出领域指纹：{词: 权重} + 语种 + 语料规模。

    权重来源（越靠前越像我的选题线）：
      关键词监控 ×3.0 / 已通过或已发布的草稿 ×2.0 / 文风库样本 ×1.5 / 经验库 ×1.0
    """
    now = time.time()
    with _fp_lock:
        cached = _fp_cache.get("data")
        if cached and not force and now - float(_fp_cache.get("at") or 0) < _FP_TTL_SECONDS:
            return cached  # type: ignore[return-value]

    bag: dict[str, float] = {}
    corpus = {"watch": 0, "posts": 0, "styles": 0, "experiences": 0}

    for kw in db.execute(select(WatchKeyword).where(WatchKeyword.enabled.is_(True))).scalars():
        _add_weight(bag, kw.keyword, 3.0)
        _add_weight(bag, kw.note, 0.5)
        corpus["watch"] += 1

    posts = db.execute(
        select(GeneratedPost)
        .where(GeneratedPost.quality_status.in_(("approved", "published")))
        .order_by(GeneratedPost.id.desc())
        .limit(80)
    ).scalars().all()
    for post in posts:
        _add_weight(bag, post.content, 2.0)
        corpus["posts"] += 1

    for style in db.execute(select(StyleProfile).where(StyleProfile.enabled.is_(True))).scalars():
        _add_weight(bag, style.sample_text, 1.5)
        _add_weight(bag, style.description, 0.8)
        corpus["styles"] += 1

    for entry in db.execute(select(ExperienceEntry).where(ExperienceEntry.enabled.is_(True))).scalars():
        _add_weight(bag, entry.title, 1.0)
        _add_weight(bag, " ".join(entry.tags or []), 1.2)
        corpus["experiences"] += 1

    # 长尾压一压：出现一次的偶发词不该和反复出现的词同权
    weights = {
        token: round(math.log1p(value) * 1.6, 3)
        for token, value in bag.items()
        if value >= 1.5
    }
    top = dict(sorted(weights.items(), key=lambda kv: -kv[1])[:400])

    zh = sum(1 for t in top if _ZH_RUN_RE.match(t))
    data = {
        "weights": top,
        "lang": "zh" if zh >= len(top) * 0.4 else "en",
        "corpus": corpus,
        "token_count": len(top),
        "built_at": utcnow().isoformat(),
        "empty": not top,
    }
    with _fp_lock:
        _fp_cache["at"] = now
        _fp_cache["data"] = data
    return data


def invalidate_fingerprint() -> None:
    with _fp_lock:
        _fp_cache["at"] = 0.0
        _fp_cache["data"] = None


def score_title(title: str, fingerprint: dict) -> dict:
    """给一条热点标题算相关度 0-100，并给出命中的词。"""
    weights: dict[str, float] = (fingerprint or {}).get("weights") or {}
    if not weights or not title:
        return {"score": 0, "relevant": False, "matched": []}

    # 先按切词命中，再补一轮「长词整串出现」：标题里的「大模型」要能命中
    # 指纹里的「大模型」，不能只靠 2-gram 拼出来
    hits: set[str] = {token for token in _tokens(title) if token in weights}
    lowered = title.lower()
    for token in weights:
        if len(token) >= 3 and token in lowered:
            hits.add(token)

    # 长的优先：命中「大模型」就不再重复计「大模」「模型」，否则一个词能刷出 70 分
    kept: list[str] = []
    for token in sorted(hits, key=len, reverse=True):
        if not any(token in longer for longer in kept):
            kept.append(token)

    total = sum(weights[token] for token in kept)
    # 指数映射：两个中等权重词约 45 分，命中一堆核心词才逼近 100
    score = round(100 * (1 - math.exp(-total / 8.0)))
    if len(kept) == 1:
        # 单个词最多给 50 分：命中一个「画面」「对手」这种泛词不该判成相关
        score = min(score, 50)
    score = max(0, min(100, score))
    strong_single = len(kept) == 1 and weights[kept[0]] >= 4.0
    return {
        "score": score,
        "relevant": bool(len(kept) >= 2 or strong_single),
        "matched": kept[:6],
    }


# ---------------------------------------------------------------- 组装


def annotate(
    db: Session,
    rows: list[dict],
    cross_map: dict[str, int] | None = None,
) -> list[dict]:
    """给 boards() 输出的条目补上 momentum / relevance 字段。

    rows 里的 dict 直接原地加字段，调用方不用改结构。
    """
    fingerprint = build_fingerprint(db)
    now = utcnow()
    for row in rows:
        item = row.get("_item")
        cross = (cross_map or {}).get(str(row.get("id"))) or row.get("cross") or 1
        if item is not None:
            row["momentum"] = momentum(item, cross=cross, now=now)
        rel = score_title(row.get("title") or "", fingerprint)
        row["relevance"] = rel["score"]
        row["relevant"] = rel["relevant"]
        row["matched_terms"] = rel["matched"]
        row.pop("_item", None)
    return rows


def summarize(rows: list[dict]) -> dict:
    """给前端一行摘要：几条在冲、几条核爆、几条跟我相关。"""
    tiers = {"blast": 0, "rising": 0, "steady": 0, "falling": 0}
    relevant = 0
    for row in rows:
        mom = row.get("momentum") or {}
        tier = mom.get("tier")
        if tier in tiers:
            tiers[tier] += 1
        if row.get("relevant"):
            relevant += 1
    return {
        "total": len(rows),
        "tiers": tiers,
        "relevant": relevant,
        "hot_now": tiers["blast"] + tiers["rising"],
    }
