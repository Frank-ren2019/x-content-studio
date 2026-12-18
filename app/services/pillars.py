"""三个固定内容栏目：GitHub 实用工具、AI 政策解读、AI 资源分享。

每个栏目有自己的选材口径和写作结构，参照用户给的真实高赞帖：
- GitHub 工具：钩子一句价值 → 它是什么 → 2-4 条编号能力（带可核对细节）→ 仓库地址
- 政策解读：结论先行 → 具体变化 → 为什么 → 实际影响 → 纠偏（"这不等于…"）
- 资源分享：钩子（能拿到什么）→ 是什么 → 编号清单（配置/额度/限制）→ 怎么拿 → 时效

统一原则：只用素材里有的信息，不编数字、不编条款、不编邀请码。
"""

import html
import logging
import re

import httpx
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..models import CollectedItem, ContentSource, GeneratedPost, GitHubRepo
from ..utils import content_hash, truncate
from .github_trends import fetch_readme_text, import_to_pool, list_trends
from .llm import chat_json

logger = logging.getLogger(__name__)

KINDS = ("github", "policy", "resource")

KIND_LABELS = {
    "github": "GitHub 工具推荐",
    "policy": "AI 政策解读",
    "resource": "AI 资源分享",
}

GOALS = ("reach", "talk")

GOAL_LABELS = {
    "reach": "传播型",
    "talk": "讨论型",
}

GOAL_BLOCKS = {
    "reach": """这次的目标是传播，让人想转发和收藏：
- 第一句直接甩最硬的数字或最反常识的结论，不要铺垫。
- 中间信息密度要高，每条都能单独截出去用。
- 结尾给获取方式、价格，或者一句明确判断。不要为了互动硬加提问。
- 不写"你怎么看""有没有人试过"这类话。""",
    "talk": """这次的目标是讨论，让人想回一句：
- 第一句给一个明确、允许被反驳的判断，不要中立。
- 中间至少有一处纠偏，用"注意别理解成…"或"很多人以为…其实…"。
- 结尾必须抛一个二选一的问题，或者问对方的具体处境（例如"你是哪一类"）。
- 允许留一个没写死的点，让人来接话。""",
}

POST_TYPES = {
    "github": "github_pick",
    "policy": "policy_take",
    "resource": "resource_share",
}

# 政策类素材：强信号词命中标题才算政策新闻，弱信号词只加分
POLICY_STRONG = [
    "政策", "监管", "法案", "立法", "合规", "备案", "新规", "条例", "办法", "细则",
    "白皮书", "治理", "出口管制", "反垄断", "征求意见", "处罚", "禁令", "许可证", "审查",
    "提案", "国会", "白宫", "欧盟", "工信部", "网信办", "数据局", "国务院", "实名", "登记",
    "司法部", "FTC", "SEC", "法院", "裁定", "诉讼", "罚款",
]
POLICY_WEAK = [
    "标准", "规定", "版权", "隐私", "数据安全", "监管沙盒",
    "AI Act", "regulation", "regulatory", "policy", "compliance", "antitrust",
    "copyright", "privacy", "executive order", "bill",
]

# 资源类素材
RESOURCE_STRONG = [
    "免费", "白嫖", "羊毛", "限免", "额度", "优惠", "领取", "赠送", "开源",
    "镜像", "清单", "合集", "awesome",
]
RESOURCE_WEAK = [
    "教程", "资源", "指南", "free tier", "free trial", "open source",
    "self-host", "tutorial", "cheatsheet", "prompt library", "credits", "coupon", "trial",
]

# 只做科技 AI 行业的选题，命中这些词才加分
AI_TERMS = [
    "AI", "人工智能", "大模型", "模型", "算法", "算力", "数据", "智能体", "芯片",
    "agent", "llm", "openai", "anthropic", "claude", "gpt", "gemini", "mcp",
]

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
# 早报 / 日报 / 周报这类聚合稿，关键词命中多但没法当选题
DIGEST_RE = re.compile(r"(早报|日报|周报|早知道|晚报|午报|Daily|Weekly|Roundup|newsletter)", re.I)
# 版本发布说明，不是资源推荐
RELEASE_RE = re.compile(r"(v?\d+\.\d+(\.\d+)?\s*发布|发布\s*v?\d+\.\d+|released?\s+v?\d)", re.I)


class PillarError(RuntimeError):
    pass


# ---------------------------------------------------------------- 选材

def _score(title: str, summary: str, strong: list[str], weak: list[str]) -> tuple[int, int]:
    """返回 (总分, 强信号词命中标题的次数)。"""
    head = (title or "").lower()
    body = f"{title}\n{summary}".lower()
    score = 0
    strong_in_title = 0
    for word in strong:
        if word.lower() in head:
            score += 4
            strong_in_title += 1
        elif word.lower() in body:
            score += 2
    for word in weak:
        if word.lower() in head:
            score += 2
        elif word.lower() in body:
            score += 1
    for word in AI_TERMS:
        if word.lower() in body:
            score += 1
            break
    if CJK_RE.search(title or ""):
        score += 1
    if DIGEST_RE.search(title or ""):
        score -= 8
    # 多条新闻用分号/竖线串在一个标题里，也是聚合稿
    if (title or "").count("；") + (title or "").count("｜") >= 2:
        score -= 6
    if RELEASE_RE.search(title or ""):
        score -= 2
    return score, strong_in_title


def _feed(
    db: Session,
    strong: list[str],
    weak: list[str],
    limit: int,
    q: str = "",
    min_score: int = 7,
) -> list[dict]:
    words = strong + weak
    conds = []
    for word in words:
        like = f"%{word}%"
        conds.append(CollectedItem.title.ilike(like))
        conds.append(CollectedItem.summary.ilike(like))
    stmt = (
        select(CollectedItem, ContentSource.name)
        .join(ContentSource, CollectedItem.source_id == ContentSource.id, isouter=True)
        .where(or_(*conds))
    )
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(CollectedItem.title.ilike(like), CollectedItem.summary.ilike(like)))
    # 多取一些再打分，避免只按时间取到一堆弱相关
    stmt = stmt.order_by(
        CollectedItem.published_at.is_(None),
        CollectedItem.published_at.desc(),
        CollectedItem.id.desc(),
    ).limit(500)

    scored = []
    for item, source_name in db.execute(stmt).all():
        score, strong_in_title = _score(item.title or "", item.summary or "", strong, weak)
        # 标题里没有强信号词的一律不算，早报类已经被扣分
        if not strong_in_title or score < min_score:
            continue
        scored.append(
            (
                score,
                item.published_at,
                {
                    "item_id": item.id,
                    "title": item.title,
                    "title_zh": item.title_zh or "",
                    "summary": truncate(item.summary or "", 300),
                    "url": item.canonical_url,
                    "author": item.author or "",
                    "source_name": source_name or "",
                    "published_at": item.published_at.isoformat() + "Z" if item.published_at else None,
                    "score": item.score,
                    "match_score": score,
                },
            )
        )
    scored.sort(key=lambda row: (-row[0], row[1] is None, -(row[1].timestamp() if row[1] else 0)))
    return [row[2] for row in scored[: max(1, min(60, limit))]]


def policy_feed(db: Session, limit: int = 20, q: str = "") -> list[dict]:
    return _feed(db, POLICY_STRONG, POLICY_WEAK, limit, q, min_score=8)


def deal_feed(db: Session, limit: int = 20, q: str = "") -> list[dict]:
    """羊毛线报素材：候选池里 source_meta.kind=deal 的条目（羊毛雷达 / V2EX / TG 频道）。

    线报本身就是"免费 / 优惠 / 领取"类资源，不依赖关键词打分，直接按发布时间排，
    并标记 is_deal，供资源分享 / 工具发现栏目优先采纳。
    """
    stmt = (
        select(CollectedItem, ContentSource.name)
        .join(ContentSource, CollectedItem.source_id == ContentSource.id, isouter=True)
        .where(CollectedItem.source_meta["kind"].as_string() == "deal")
    )
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(CollectedItem.title.ilike(like), CollectedItem.summary.ilike(like)))
    stmt = stmt.order_by(
        CollectedItem.published_at.is_(None),
        CollectedItem.published_at.desc(),
        CollectedItem.id.desc(),
    ).limit(max(1, min(60, limit * 3)))
    rows = []
    for item, source_name in db.execute(stmt).all():
        rows.append(
            {
                "item_id": item.id,
                "title": item.title,
                "title_zh": item.title_zh or "",
                "summary": truncate(item.summary or "", 300),
                "url": item.canonical_url,
                "author": item.author or "",
                "source_name": source_name or "",
                "published_at": item.published_at.isoformat() + "Z" if item.published_at else None,
                "score": item.score,
                "match_score": 20,  # 线报直接就是资源类素材，给高相关分排在最前
                "is_deal": True,
            }
        )
    return rows[: max(1, min(60, limit))]


def resource_feed(db: Session, limit: int = 20, q: str = "") -> list[dict]:
    """资源分享素材：羊毛线报优先，其后接关键词命中的普通资源，去重。"""
    deals = deal_feed(db, limit, q)
    seen = {row["item_id"] for row in deals}
    for row in _feed(db, RESOURCE_STRONG, RESOURCE_WEAK, limit, q, min_score=6):
        if row["item_id"] in seen:
            continue
        deals.append(row)
        seen.add(row["item_id"])
        if len(deals) >= limit:
            break
    return deals[: max(1, min(60, limit))]


def github_picks(db: Session, window: str = "trending", limit: int = 20, q: str = "") -> dict:
    """直接复用 GitHub 榜的数据口径，只留写帖需要的字段。"""
    data = list_trends(db, window=window, limit=limit, q=q)
    items = []
    for row in data.get("items") or []:
        if row.get("archived"):
            continue
        items.append(
            {
                "repo_id": row.get("repo_id"),
                "full_name": row.get("full_name"),
                "url": row.get("html_url"),
                "description": row.get("description") or "",
                "description_zh": row.get("description_zh") or "",
                "language": row.get("language") or "",
                "topics": row.get("topics") or [],
                "license": row.get("license") or "",
                "stars": row.get("stars") or 0,
                "forks": row.get("forks") or 0,
                "gain": row.get("gain"),
                "gain_pct": row.get("gain_pct"),
                "created_at": row.get("created_at"),
                "pushed_at": row.get("pushed_at"),
            }
        )
    return {"window": window, "items": items}


# ---------------------------------------------------------------- 提示词

STYLE_RULES = """写作规矩（违反就算失败）：
1. 说人话。像跟同行聊天，不像写报告。
2. 禁用词：首先、其次、再次、最后、综上、总的来说、值得注意的是、赋能、闭环、生态、抓手、维度、助力、打法、范式、底层逻辑、颠覆、革命性、王炸。
3. 句子短，一句说一件事，可以只有半句。
4. 只用素材里出现过的信息。数字、版本、价格、额度、条款、日期，素材没有就不写。
5. 不客套。不要"希望对你有帮助""以上仅供参考"。
6. 第一句必须是钩子：具体数字、反常识判断、或者一句大实话。
7. 结尾给获取方式，或者抛一个具体问题。不写"大家怎么看""欢迎讨论""求大佬指点"。
8. emoji 最多 3 个，只用来分段或标重点，不许每句都挂。
9. 不要出现结构标签，例如"钩子：""要点一：""总结："。
10. 不要出现"素材""描述里""topics 里""README 里""作者提到"这类词，也不要解释信息是从哪来的，直接把结论写出来。"""

SYSTEM_PROMPTS = {
    "github": """你在帮一个中文 AI / 自动化方向的独立开发者写 X 帖子。素材是一个 GitHub 仓库。

先判断：这仓库是不是"能直接拿来用"的工具或资源。是，就写一条推荐帖；不是（纯论文代码、纯示例、纯配置仓库、空壳项目），就把 worth_posting 设成 false 并说明原因。

帖子结构：
1. 第一句：这仓库解决了什么具体麻烦，一句话，能带数字就带。
2. 第二句：它是什么、给谁用。
3. 中间 2-4 条编号要点：每条一个具体能力，或一个可核对的细节（来自描述、README、topics）。
4. 最后：仓库地址单独一行。

不要写：star 数堆砌、项目历史、"又一个 xx"、空泛夸奖、用不上的功能罗列。
素材里细节不够支撑一条要点，就少写一条，不要编。

""" + STYLE_RULES + """

正文控制在 240 个汉字以内，写成一条能直接发的帖子（不要分段成 thread）。""",

    "policy": """你在帮一个中文 AI / 自动化方向的独立开发者写 X 帖子。素材是一条科技、AI 行业的政策、监管、标准或官方表态新闻。

只谈科技和 AI 行业。素材如果讲的是签证、教育、房地产、军事等无关领域，worth_posting 设成 false。

帖子结构：
1. 结论先行：谁、什么时候、发了什么，影响到谁。一句。
2. 具体变化：时间点、适用范围、门槛或红线。只写素材里有的。
3. 为什么这么做：动机和背景，一到两句。
4. 实际影响：对个人开发者、小团队、公司分别意味着什么。
5. 纠偏：最容易被误读的一点，用"这不等于…"或"注意别理解成…"开头。

硬约束：
- 不编条款号、文号、生效日期、部门全称。素材没写就写"等官方细则"。
- 不下"国家要完了""行业要变天"这类判断，不做宏大叙事。
- 不确定的地方直接写不确定，不要用推测填空。

""" + STYLE_RULES + """

正文控制在 360 个汉字以内，写成一条帖子。""",

    "resource": """你在帮一个中文 AI / 自动化方向的独立开发者写 X 帖子。素材是一个 AI 相关资源：免费额度、开源项目、镜像站、教程、优惠活动、工具合集等。

先判断：这东西现在还能用、而且对读者有实际价值吗。过期的活动、已经结束的优惠、纯广告，worth_posting 设成 false。

帖子结构：
1. 第一句：能拿到什么、能省多少。素材里有数字就用，没有就写清是什么。
2. 第二句：这是什么、谁做的。
3. 编号清单 2-4 条：配置、额度、限制、要不要绑卡、支持哪些地区。
4. 怎么拿：1-2 步，写清入口在哪。
5. 时效：素材里有期限才写，没有就不写。

硬约束：
- 不编邀请码、不编价格、不编额度、不编"永久免费"。素材没写免费就不要说免费。
- 不夸大。素材说"有限额"就写有限额。

""" + STYLE_RULES + """

正文控制在 240 个汉字以内，写成一条帖子。""",
}

USER_TEMPLATE = """素材类型：{label}

{material}

按这个结构输出 JSON：
{{
  "worth_posting": true 或 false,
  "reason": "worth_posting 为 false 时说明原因，20 字内；否则留空",
  "title": "内部标题，20 字内，口语，不用来发布",
  "post": "完整帖子正文，可直接发，保留换行；不要加引号包裹",
  "points": ["3-5 条要点，每条 20 字内"],
  "facts": ["可核对的事实，最多 5 条，每条 30 字内"],
  "caveats": ["需要注意的前提或风险，最多 4 条，每条 30 字内"]
}}

只输出 JSON，不要解释。"""


def _x_length(text: str) -> int:
    return sum(2 if ord(char) >= 0x2E80 else 1 for char in text or "")


def _material_block(kind: str, material: dict) -> str:
    if kind == "github":
        topics = "、".join(material.get("topics") or []) or "无"
        return (
            f"仓库：{material.get('full_name') or ''}\n"
            f"地址：{material.get('url') or ''}\n"
            f"描述：{material.get('description') or '无'}\n"
            f"中文描述：{material.get('description_zh') or '无'}\n"
            f"语言：{material.get('language') or '未知'}｜License：{material.get('license') or '未知'}\n"
            f"Star：{material.get('stars') or 0}｜Fork：{material.get('forks') or 0}"
            f"｜近期增长：{material.get('gain') if material.get('gain') is not None else '未知'}\n"
            f"Topics：{topics}\n"
            f"创建：{material.get('created_at') or '未知'}｜最近推送：{material.get('pushed_at') or '未知'}\n"
            f"\n仓库说明与 README：\n{truncate(material.get('readme') or '', 6000) or '（没有抓到 README，只能依据上面的描述）'}"
        )
    return (
        f"标题：{material.get('title') or ''}\n"
        f"来源：{material.get('source_name') or material.get('author') or '未知'}\n"
        f"链接：{material.get('url') or '无'}\n"
        f"发布时间：{material.get('published_at') or '未知'}\n"
        f"\n正文：\n{truncate(material.get('text') or material.get('summary') or '', 6000)}"
    )


def generate(db: Session, kind: str, material: dict, goal: str = "reach") -> dict:
    if kind not in KINDS:
        raise PillarError("未知的栏目")
    if goal not in GOALS:
        goal = "reach"
    system = SYSTEM_PROMPTS[kind] + "\n\n" + GOAL_BLOCKS[goal]
    user = USER_TEMPLATE.format(label=KIND_LABELS[kind], material=_material_block(kind, material))
    data = chat_json(db, system, user, temperature=0.6)

    post = str(data.get("post") or "").strip()
    worth = data.get("worth_posting")
    worth_posting = True if worth is None else bool(worth)
    if not post and worth_posting:
        raise PillarError("模型没有返回帖子正文，再试一次")

    caveats = [str(x).strip() for x in (data.get("caveats") or []) if str(x).strip()][:4]
    weight = _x_length(post)
    if weight > 280:
        caveats.append(f"正文约 {weight} 权重（CJK 按 2 算），超过普通账号 280 上限，确认账号支持长帖")

    return {
        "kind": kind,
        "label": KIND_LABELS[kind],
        "goal": goal,
        "goal_label": GOAL_LABELS[goal],
        "worth_posting": worth_posting,
        "reason": str(data.get("reason") or "").strip(),
        "title": str(data.get("title") or "").strip() or KIND_LABELS[kind],
        "post": post,
        "points": [str(x).strip() for x in (data.get("points") or []) if str(x).strip()][:5],
        "facts": [str(x).strip() for x in (data.get("facts") or []) if str(x).strip()][:5],
        "caveats": caveats,
        "weight": weight,
    }


# ---------------------------------------------------------------- 素材准备

def material_from_repo(db: Session, repo_id: int) -> tuple[dict, CollectedItem]:
    """仓库素材：导入候选池（会顺带抓 README），拿到最完整的描述。"""
    repo = db.get(GitHubRepo, repo_id)
    if not repo:
        raise PillarError("仓库不存在，先刷新榜单")
    item, _ = import_to_pool(db, repo)
    material = {
        "full_name": repo.full_name,
        "url": repo.html_url,
        "description": repo.description or "",
        "description_zh": repo.description_zh or "",
        "language": repo.language or "",
        "license": repo.license_spdx or "",
        "topics": repo.topics or [],
        "stars": repo.stars,
        "forks": repo.forks,
        "gain": repo.trend_gain,
        "created_at": repo.created_at.isoformat() if repo.created_at else "",
        "pushed_at": repo.pushed_at.isoformat() if repo.pushed_at else "",
        "readme": (item.content_text or "").strip(),
    }
    if not material["readme"]:
        # import_to_pool 会把 README 拼进 summary，这里兜一层
        match = re.search(r"README:\s*(.+)", item.summary or "", re.S)
        if match:
            material["readme"] = match.group(1).strip()
    if not material["readme"]:
        # 还拿不到就直接读 raw README，不消耗 GitHub API 额度
        text = fetch_readme_text(repo.full_name, 6000)
        if text:
            material["readme"] = text
            item.content_text = text
            db.commit()
    return material, item


_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_PARA_RE = re.compile(r"<p[^>]*>(.*?)</p>", re.S | re.I)
_SCRIPT_RE = re.compile(r"<script.*?</script>|<style.*?</style>", re.S)
_TAG_RE = re.compile(r"<[^>]+>")


def fetch_article_text(url: str, limit: int = 6000) -> str:
    """正文兜底：候选池里不少条目只存了标题和一句摘要，直接写帖会被模型判「无可用信息」。

    抓原文取 <p> 段落，够长才认。带浏览器 UA（本机裸请求会被 403）；
    抓不到就返回空，调用方照用原来的摘要，不让网络问题挡住写帖。
    """
    if not url or not url.startswith(("http://", "https://")):
        return ""
    try:
        resp = httpx.get(
            url,
            headers={"User-Agent": _UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
            timeout=15,
            follow_redirects=True,
        )
        resp.raise_for_status()
    except Exception as exc:
        logger.info("抓原文正文失败 %s: %s", url[:80], exc)
        return ""

    paras = []
    for block in _PARA_RE.findall(resp.text):
        block = _SCRIPT_RE.sub("", block)
        text = re.sub(r"\s+", " ", html.unescape(_TAG_RE.sub("", block))).strip()
        if len(text) >= 12:
            paras.append(text)
    article = "\n".join(paras)
    if len(article) < 80:
        return ""
    return truncate(article, limit)


def material_from_item(db: Session, item_id: int) -> tuple[dict, CollectedItem]:
    item = db.get(CollectedItem, item_id)
    if not item:
        raise PillarError("素材不存在，先刷新列表")
    source = db.get(ContentSource, item.source_id)
    text = item.content_text or ""
    # 候选池条目常常只有标题 + 一句摘要，模型没东西可写就判「不建议发」。
    # 正文太短时抓一次原文；抓到就回填，之后这条素材都能直接用。
    if len(text) < 120 and item.canonical_url:
        fetched = fetch_article_text(item.canonical_url)
        if fetched:
            text = fetched
            item.content_text = fetched
            db.commit()
    material = {
        "title": item.title,
        "url": item.canonical_url,
        "source_name": source.name if source else "",
        "published_at": item.published_at.isoformat() if item.published_at else "",
        "summary": item.summary or "",
        "text": text or item.summary or "",
    }
    return material, item


def item_from_raw(db: Session, kind: str, raw: dict) -> CollectedItem:
    """手动贴进来的素材：建一条内容记录，便于之后追溯。"""
    text = (raw.get("text") or "").strip()
    title = (raw.get("title") or "").strip() or truncate(text.splitlines()[0] if text else "", 200)
    url = (raw.get("url") or "").strip()
    if not title and not text:
        raise PillarError("先贴点素材进来")

    canonical = url or f"pillar://{kind}/{content_hash(title, text)[:24]}"
    existing = db.scalar(select(CollectedItem).where(CollectedItem.canonical_url == canonical))
    if existing:
        return existing

    source_type = "manual_pillar"
    source = db.scalar(select(ContentSource).where(ContentSource.source_type == source_type))
    if not source:
        source = ContentSource(
            name="栏目手动选题", source_type=source_type, enabled=False, interval_minutes=1440
        )
        db.add(source)
        db.flush()

    item = CollectedItem(
        source_id=source.id,
        canonical_url=canonical,
        title=truncate(title or KIND_LABELS[kind], 480),
        summary=truncate(text, 4000),
        content_text=text,
        author=(raw.get("source_name") or "").strip(),
        content_hash=content_hash(title, text),
        status="generated",
        source_meta={"kind": f"pillar_{kind}", "from": "pillars"},
    )
    db.add(item)
    db.flush()
    return item


def save_draft(db: Session, kind: str, item: CollectedItem, result: dict) -> tuple[GeneratedPost, bool]:
    """把生成结果存成草稿；同内容重复保存返回原记录。"""
    post = (result.get("post") or "").strip()
    if not post:
        raise PillarError("没有正文可存")

    existing = db.scalar(
        select(GeneratedPost)
        .where(GeneratedPost.item_id == item.id, GeneratedPost.content == post)
        .order_by(GeneratedPost.id.desc())
    )
    if existing:
        return existing, True

    caveats = [str(x) for x in (result.get("caveats") or [])]
    goal_label = GOAL_LABELS.get(str(result.get("goal") or ""), "")
    note_head = f"【{KIND_LABELS[kind]}"
    if goal_label:
        note_head += f" · {goal_label}"
    note_head += f"】{result.get('title') or ''}"
    draft = GeneratedPost(
        item_id=item.id,
        angle="general",
        post_type=POST_TYPES.get(kind, "opinion_take"),
        language="zh",
        content=post,
        thread_parts=[],
        source_url=item.canonical_url,
        model_name=f"pillar:{kind}",
        style_name="",
        factual_claims=[str(x) for x in (result.get("facts") or [])],
        personal_claims=[],
        suggested_takes=[str(x) for x in (result.get("points") or [])],
        risk_flags=caveats,
        quality_status="pending_review",
        reviewer_note=note_head,
    )
    db.add(draft)
    if item.status in ("", "new"):
        item.status = "generated"
    db.flush()
    return draft, False


# ---------------------------------------------------------------- 一周排期

# 6 条正稿 + 周日复盘，按 40/25/20/15 配比：实测 2 / 发现 2 / 政策 1 / 资源 1
WEEK_SLOTS = [
    {"day": "周一", "kind": "github", "goal": "reach", "slot": "实测对比", "pick": "tested"},
    {"day": "周二", "kind": "policy", "goal": "talk", "slot": "政策判断", "pick": "feed"},
    {"day": "周三", "kind": "resource", "goal": "reach", "slot": "资源分享", "pick": "feed"},
    {"day": "周四", "kind": "github", "goal": "reach", "slot": "工具发现", "pick": "fresh"},
    {"day": "周五", "kind": "github", "goal": "talk", "slot": "实测对比", "pick": "tested"},
    {"day": "周六", "kind": "github", "goal": "reach", "slot": "工具发现", "pick": "fresh"},
    {"day": "周日", "kind": "", "goal": "", "slot": "复盘 / 休息", "pick": ""},
]


def week_plan(
    db: Session,
    window: str = "trending",
    exclude_repo_ids: list[int] | None = None,
    exclude_item_ids: list[int] | None = None,
) -> dict:
    """按配比排一周选题，只选材不调模型。"""
    exclude_repo_ids = set(exclude_repo_ids or [])
    exclude_item_ids = set(exclude_item_ids or [])

    # 已经生成过草稿的仓库不再重复排
    drafted_urls = {
        row[0]
        for row in db.execute(
            select(GeneratedPost.source_url).where(GeneratedPost.source_url != "")
        ).all()
    }
    repos = [
        row
        for row in github_picks(db, window=window, limit=50)["items"]
        if row.get("repo_id") not in exclude_repo_ids and row.get("url") not in drafted_urls
    ]
    # 增长高的排前面；同样增长看 star
    repos.sort(key=lambda r: (-(r.get("gain") or 0), -(r.get("stars") or 0)))
    tested = repos[:2]
    fresh = repos[2:4]

    # 政策和资源候选本来就少，门槛卡严一点：宁可留空让用户手贴，也不拿聚合稿凑数
    policy_items = [
        row
        for row in policy_feed(db, 8)
        if row.get("item_id") not in exclude_item_ids and (row.get("match_score") or 0) >= 8
    ]
    resource_items = [
        row
        for row in resource_feed(db, 8)
        if row.get("item_id") not in exclude_item_ids
        and not row.get("is_deal")  # 线报已预分配给工具发现/资源分享专用池，普通路径不再重复占用
        and (row.get("match_score") or 0) >= 7
    ]
    # 羊毛线报：工具发现优先采纳，资源分享用剩余的；都用 resource 写作模板成稿。
    # 按周计划顺序，周三「资源分享」排在周四/周六「工具发现」前面，若只有一个池子
    # 会被资源分享先取走。这里按槽位数量预分配，确保工具发现的线报份额不被抢。
    deal_items = [row for row in deal_feed(db, 8) if row.get("item_id") not in exclude_item_ids]
    fresh_slot_count = sum(1 for s in WEEK_SLOTS if s["pick"] == "fresh")
    fresh_deals = deal_items[:fresh_slot_count]
    resource_deals = deal_items[fresh_slot_count:]
    used_item_ids: set[int] = set()

    days = []
    for slot in WEEK_SLOTS:
        day = {
            "day": slot["day"],
            "slot": slot["slot"],
            "kind": slot["kind"],
            "gen_kind": slot["kind"],  # 实际写作模板：线报条目用 resource，不用仓库模板
            "kind_label": KIND_LABELS.get(slot["kind"], ""),
            "goal": slot["goal"],
            "goal_label": GOAL_LABELS.get(slot["goal"], ""),
            "ready": False,
            "repo_id": None,
            "item_id": None,
            "is_deal": False,
            "title": "",
            "desc": "",
            "meta": "",
        }

        def take_deal(target_day, pool):
            """从指定线报池塞一条；线报素材按 resource 模板成稿。"""
            deal = next((row for row in pool if row["item_id"] not in used_item_ids), None)
            if not deal:
                return False
            pool.remove(deal)
            used_item_ids.add(deal["item_id"])
            target_day.update(
                ready=True,
                item_id=deal["item_id"],
                gen_kind="resource",
                is_deal=True,
                title=deal["title"],
                desc=deal.get("summary") or "",
                meta="羊毛线报 · " + (deal.get("source_name") or "线报源"),
            )
            return True

        pick = slot["pick"]
        if pick in ("tested", "fresh"):
            # 「工具发现」(fresh) 优先采纳羊毛线报，线报不够再用 GitHub 仓库补位；
            # 「实测对比」(tested) 保持 GitHub 仓库，不动。
            if pick == "fresh" and take_deal(day, fresh_deals):
                days.append(day)
                continue
            pool = tested if pick == "tested" else fresh
            if pool:
                repo = pool.pop(0)
                day.update(
                    ready=True,
                    repo_id=repo.get("repo_id"),
                    title=repo.get("full_name") or "",
                    desc=repo.get("description_zh") or repo.get("description") or "",
                    meta=f"★{repo.get('stars') or 0} · +{repo.get('gain') or 0} · {repo.get('language') or '-'}",
                )
        elif pick == "feed" and slot["kind"] == "policy" and policy_items:
            item = policy_items.pop(0)
            used_item_ids.add(item["item_id"])
            day.update(
                ready=True,
                item_id=item["item_id"],
                title=item["title"],
                desc=item.get("summary") or "",
                meta=item.get("source_name") or "",
            )
        elif pick == "feed" and slot["kind"] == "resource":
            # 「资源分享」用剩余的羊毛线报；没有线报再退回到关键词命中的普通资源
            if not take_deal(day, resource_deals):
                item = next(
                    (row for row in resource_items if row["item_id"] not in used_item_ids), None
                )
                if item:
                    resource_items.remove(item)
                    used_item_ids.add(item["item_id"])
                    day.update(
                        ready=True,
                        item_id=item["item_id"],
                        title=item["title"],
                        desc=item.get("summary") or "",
                        meta=item.get("source_name") or "",
                    )
        if slot["kind"] and not day["ready"]:
            day["title"] = "缺素材"
            day["desc"] = "候选不够，这天手动贴一条"
        days.append(day)

    ready = [d for d in days if d["ready"]]
    return {
        "days": days,
        "ready_count": len(ready),
        "mix": {
            "实测对比": sum(1 for d in ready if d["slot"] == "实测对比"),
            "工具发现": sum(1 for d in ready if d["slot"] == "工具发现"),
            "政策判断": sum(1 for d in ready if d["slot"] == "政策判断"),
            "资源分享": sum(1 for d in ready if d["slot"] == "资源分享"),
        },
        "note": "40% 实测对比 / 25% 工具发现 / 20% 政策判断 / 15% 资源分享，周日复盘。工具发现和资源分享优先采纳羊毛线报，线报不足才用 GitHub 仓库 / 普通资源补位；政策候选少时会留空，那天手动贴一条更稳。",
    }
