"""热榜与通道自检。

对应参考帖里那套「免登录 X 工具箱」的 hot / watch / status 三个能力，
只保留在这台机器上真能跑通的部分：

- hot：6 个中文平台热榜（newsnow 聚合接口）+ X 全球/美国趋势（getdaytrends 镜像）。
  两个源都必须带浏览器 UA，裸 curl 一律 403，这是踩过的坑。
- watch：关键词在热榜标题里做匹配，每次刷新顺手统计命中。
- status：每个通道的成败、耗时、条数都落库，攒着就能看出哪个源已经死了。

明确不做：search（Nitter/SearXNG/DDG/Startpage 全部 403）、账号时间线
（fxtwitter 的 profile 接口 404）、Tor 兜底（本机没装）。这些不是配置问题，
是这台机器连不出去，写进来只会变成假的绿点。
"""

import html
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from urllib.parse import quote

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import ChannelStat, CollectedItem, ContentSource, HotItem, WatchKeyword, utcnow
from . import radar

logger = logging.getLogger(__name__)

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

NEWSNOW = "https://newsnow.busiyi.world/api/s?id={id}"
GETDAYTRENDS = "https://getdaytrends.com/{slug}"

# platform -> (显示名, 抓取方式, 源标识)
PLATFORMS = {
    "weibo": ("微博热搜", "newsnow", "weibo"),
    "zhihu": ("知乎热榜", "newsnow", "zhihu"),
    "bilibili": ("B站热搜", "newsnow", "bilibili-hot-search"),
    "douyin": ("抖音热点", "newsnow", "douyin"),
    "toutiao": ("今日头条", "newsnow", "toutiao"),
    "baidu": ("百度热搜", "newsnow", "baidu"),
    "x-world": ("X 全球趋势", "getdaytrends", ""),
    "x-us": ("X 美国趋势", "getdaytrends", "united-states/"),
}

PLATFORM_ORDER = list(PLATFORMS)

# 「X 中文区」是视图，不是抓取通道：把下面这些中文榜合并去重后展示。
# 不进 PLATFORMS，避免 refresh() 把它当成一个真源去抓。
CN_KEYS = ("weibo", "zhihu", "bilibili", "douyin", "toutiao", "baidu")
X_CN_KEY = "x-cn"
X_CN_LABEL = "X 中文区"
_TITLE_NOISE_RE = re.compile(r"[\s#\[\]【】()（）:：,，。!！?？·…\-—_|｜]+")

# 热榜条目多久算「新鲜」：超过这个时间页面会提示该刷新了
STALE_MINUTES = 90
# 只看最近这段时间的条目，避免把一周前的旧榜当现在的榜
FRESH_HOURS = 12

_ROW_RE = re.compile(r"<tr>(.*?)</tr>", re.S)
_POS_RE = re.compile(r'class="pos">(\d+)<')
_MAIN_RE = re.compile(r'<td class="main">(.*?)</td>', re.S)
_LINK_RE = re.compile(r'<a[^>]*href="([^"]*)"[^>]*>(.*?)</a>', re.S)
_HEAT_RE = re.compile(r'<span class="small[^"]*">(.*?)</span>', re.S)
_TAG_RE = re.compile(r"<[^>]+>")
# getdaytrends 一个页面有 4 张表：主榜 15 条 + 展开的 35 条是同一个榜的分页，
# 另外两张是「热门推文」卡片。只取前两张，否则同一条会重复、名次还会重头开始。
_TREND_TABLE_RE = re.compile(r'<table[^>]*class="[^"]*ranking trends[^"]*"[^>]*>(.*?)</table>', re.S)

# 判断一条热榜是不是 AI/科技相关：热榜一大半是娱乐社会新闻，
# 全量堆在页面上没用，得能一眼挑出能写的。
AI_SUBSTR = [
    "人工智能", "大模型", "智能体", "算力", "芯片", "机器人", "具身智能", "多模态",
    "开源模型", "生成式", "自动驾驶", "数字人", "半导体", "光刻", "数据中心", "算法",
    "英伟达", "台积电", "openai", "claude", "gemini", "deepseek", "chatgpt", "copilot",
    "cursor", "llama", "qwen", "豆包", "文心", "通义", "kimi", "智谱", "月之暗面",
    "模型", "编程", "开发者", "程序员", "代码", "显卡", "科技", "发布会",
]
AI_LATIN = re.compile(r"(?<![A-Za-z])(AI|AIGC|AGI|GPT|LLM|GPU|API|RAG|MCP)(?![A-Za-z])", re.I)


def is_ai_related(title: str) -> bool:
    lowered = (title or "").lower()
    if any(term in lowered for term in AI_SUBSTR):
        return True
    return bool(AI_LATIN.search(title or ""))


class HotboardError(Exception):
    """抓取失败，调用方负责翻译成人话。"""


def _clean(text: str) -> str:
    return html.unescape(_TAG_RE.sub("", text or "")).strip()


def _client() -> httpx.Client:
    return httpx.Client(timeout=15.0, headers=HEADERS, follow_redirects=True)


def _fetch_newsnow(platform_key: str, source_id: str) -> list[dict]:
    with _client() as client:
        resp = client.get(NEWSNOW.format(id=source_id))
        resp.raise_for_status()
        payload = resp.json()
    rows = []
    for index, item in enumerate(payload.get("items") or [], start=1):
        title = _clean(str(item.get("title") or ""))
        if not title:
            continue
        rows.append(
            {
                "rank": index,
                "title": title,
                "url": str(item.get("url") or ""),
                "heat": "",
                "extra": {"source_updated": payload.get("updatedTime")},
            }
        )
    if not rows:
        raise HotboardError("接口返回空列表")
    return rows


def _fetch_getdaytrends(slug: str) -> list[dict]:
    with _client() as client:
        resp = client.get(GETDAYTRENDS.format(slug=slug))
        resp.raise_for_status()
        page = resp.text
    rows = []
    for table in _TREND_TABLE_RE.findall(page):
        for block in _ROW_RE.findall(table):
            pos = _POS_RE.search(block)
            main = _MAIN_RE.search(block)
            if not pos or not main:
                continue
            link = _LINK_RE.search(main.group(1))
            if not link:
                continue
            title = _clean(link.group(2))
            if not title:
                continue
            heat_match = _HEAT_RE.search(main.group(1))
            rows.append(
                {
                    "rank": int(pos.group(1)),
                    "title": title,
                    "url": "https://x.com/search?q=" + quote(f'"{title}"') + "&src=typed_query&f=top",
                    "heat": _clean(heat_match.group(1)) if heat_match else "",
                    "extra": {"mirror": "getdaytrends.com"},
                }
            )
    if not rows:
        raise HotboardError("页面里没解析出榜单行，镜像可能改版了")
    return rows


def fetch_platform(platform_key: str) -> list[dict]:
    if platform_key not in PLATFORMS:
        raise HotboardError(f"未知平台：{platform_key}")
    _, kind, source = PLATFORMS[platform_key]
    if kind == "newsnow":
        return _fetch_newsnow(platform_key, source)
    return _fetch_getdaytrends(source)


def _record(db: Session, channel: str, kind: str, label: str, ok: bool, latency: int, count: int, message: str) -> None:
    row = db.execute(select(ChannelStat).where(ChannelStat.channel == channel)).scalar_one_or_none()
    if row is None:
        row = ChannelStat(channel=channel)
        db.add(row)
    row.kind = kind
    row.label = label
    row.ok = ok
    row.latency_ms = latency
    row.item_count = count
    row.message = message[:300]
    row.checked_at = utcnow()


def _dedupe(rows: list[dict]) -> list[dict]:
    """同一个榜里可能重复出现同一条（镜像页有多个板块），只留名次最好的那次。"""
    best: dict[str, dict] = {}
    for row in rows:
        current = best.get(row["title"])
        if current is None or row["rank"] < current["rank"]:
            best[row["title"]] = row
    return sorted(best.values(), key=lambda r: r["rank"])


def _fetch_one(key: str) -> tuple[str, list[dict] | None, int, str]:
    """单个平台抓取，失败重试一次——并发一高代理就爱掐 SSL 握手。"""
    started = time.monotonic()
    last_error = ""
    for attempt in range(2):
        try:
            rows = _dedupe(fetch_platform(key))
            return key, rows, int((time.monotonic() - started) * 1000), ""
        except Exception as exc:  # 网络/解析都可能炸，统一记成通道失败
            last_error = str(exc) or exc.__class__.__name__
            if attempt == 0:
                time.sleep(0.8)
    return key, None, int((time.monotonic() - started) * 1000), last_error


def refresh(db: Session, platforms: list[str] | None = None) -> dict:
    """抓一次热榜：upsert 条目、更新名次、写通道自检、统计关键词命中。

    抓取并发跑（每个源 1-3 秒，串起来要半分钟），写库仍然串行，避免 SQLite 抢锁。
    """
    targets = [p for p in (platforms or PLATFORM_ORDER) if p in PLATFORMS] or PLATFORM_ORDER
    now = utcnow()
    summary = {"ok": [], "failed": [], "inserted": 0, "updated": 0}

    with ThreadPoolExecutor(max_workers=min(4, len(targets))) as pool:
        fetched = list(pool.map(_fetch_one, targets))

    for key, rows, latency, error in fetched:
        label = PLATFORMS[key][0]
        if rows is None:
            _record(db, f"hot:{key}", "hot", label, False, latency, 0, error)
            summary["failed"].append({"platform": key, "label": label, "error": error})
            logger.warning("热榜抓取失败 %s: %s", key, error)
            continue

        titles = [row["title"] for row in rows]
        existing = {
            item.title: item
            for item in db.execute(
                select(HotItem).where(HotItem.platform == key, HotItem.title.in_(titles))
            ).scalars()
        }
        for row in rows:
            item = existing.get(row["title"])
            if item is None:
                item = HotItem(
                    platform=key,
                    title=row["title"],
                    url=row["url"][:600],
                    heat=row["heat"][:80],
                    rank=row["rank"],
                    best_rank=row["rank"],
                    seen_count=1,
                    first_seen_at=now,
                    last_seen_at=now,
                    extra=row.get("extra") or {},
                )
                db.add(item)
                summary["inserted"] += 1
            else:
                item.rank = row["rank"]
                item.best_rank = min(item.best_rank or row["rank"], row["rank"])
                item.seen_count = (item.seen_count or 0) + 1
                item.last_seen_at = now
                if row["url"]:
                    item.url = row["url"][:600]
                if row["heat"]:
                    item.heat = row["heat"][:80]
                summary["updated"] += 1
            # 每条在榜条目留一个（时间, 名次, 热度）快照，势能雷达靠它算爬升速度
            radar.record_snapshot(item, now)
        _record(db, f"hot:{key}", "hot", label, True, latency, len(rows), f"{len(rows)} 条")
        summary["ok"].append({"platform": key, "label": label, "count": len(rows), "latency_ms": latency})

    db.commit()
    summary["watch"] = _refresh_watch(db)
    db.commit()
    return summary


def _match(title: str, keyword: str) -> bool:
    if not keyword:
        return False
    return keyword.lower() in (title or "").lower()


def _refresh_watch(db: Session) -> dict:
    """把每个关键词在最近 FRESH_HOURS 的条目里重新数一遍。"""
    since = utcnow() - timedelta(hours=FRESH_HOURS)
    keywords = db.execute(select(WatchKeyword).where(WatchKeyword.enabled.is_(True))).scalars().all()
    recent = db.execute(select(HotItem).where(HotItem.last_seen_at >= since)).scalars().all()
    total = 0
    for keyword in keywords:
        hits = [item for item in recent if _match(item.title, keyword.keyword)]
        keyword.hit_count = len(hits)
        keyword.last_hit_at = utcnow() if hits else keyword.last_hit_at
        total += len(hits)
    return {"keywords": len(keywords), "hits": total}


def _norm_title(title: str) -> str:
    """把标题里不影响语义的符号去掉，用来跨榜认同一件事。"""
    return _TITLE_NOISE_RE.sub("", title or "").lower()


def merged_cn_board(
    db: Session,
    grouped: dict[str, list],
    only_ai: bool = False,
    sort: str = "rank",
    only_relevant: bool = False,
) -> dict:
    """把 6 个中文榜合并成一个「X 中文区」视图。

    同一个话题常同时上几个榜，按标题归一后聚成一条：多榜同题的说明传播面广，
    排在前面；其次是各榜里的最好名次。条目 id 仍是原始 HotItem 的 id，
    所以「转选题」「忽略」照常能用。
    """
    buckets: dict[str, dict] = {}
    now = utcnow()
    for key in CN_KEYS:
        for item in grouped.get(key, []):
            if only_ai and not is_ai_related(item.title):
                continue
            norm = _norm_title(item.title)
            if not norm:
                continue
            bucket = buckets.setdefault(norm, {"items": [], "sources": []})
            bucket["items"].append(item)
            bucket["sources"].append(
                {
                    "platform": key,
                    "platform_label": PLATFORMS[key][0],
                    "rank": item.rank,
                }
            )

    merged = []
    for bucket in buckets.values():
        # 代表条目取名次最好的那条，链接/热度也用它；新上榜只要任一榜是新上就算
        rep = min(bucket["items"], key=lambda i: (i.rank or 999, i.id))
        best_rank = min((i.rank or 999) for i in bucket["items"])
        merged.append(
            {
                "rep": rep,
                "sources": sorted(bucket["sources"], key=lambda s: (s["rank"] or 999)),
                "best_rank": best_rank,
                "cross": len(bucket["items"]),
            }
        )
    merged.sort(
        key=lambda m: (
            -m["cross"],
            m["best_rank"],
            -(m["rep"].seen_count or 0),
            m["rep"].id,
        )
    )

    checked = []
    for key in CN_KEYS:
        if grouped.get(key):
            checked.append(min((i.last_seen_at for i in grouped[key]), default=now))
    items = [
        {
            "id": m["rep"].id,
            "rank": idx,
            "title": m["rep"].title,
            "url": m["rep"].url,
            "heat": m["rep"].heat,
            "seen_count": m["rep"].seen_count,
            "best_rank": m["rep"].best_rank,
            "status": m["rep"].status,
            "item_id": m["rep"].item_id,
            "ai": is_ai_related(m["rep"].title),
            "is_new": bool((m["rep"].seen_count or 0) <= 1),
            "cross": m["cross"],
            "sources": m["sources"],
            "_item": m["rep"],
        }
        for idx, m in enumerate(merged, 1)
    ]
    # 多榜同题本身就是一种势能，喂给 momentum 一起算分
    items = radar.annotate(db, items, cross_map={str(i["id"]): i["cross"] for i in items})
    if only_relevant:
        items = [item for item in items if item.get("relevant")]
    items = _order(items, sort)
    return {
        "key": X_CN_KEY,
        "label": X_CN_LABEL,
        "count": len(items),
        "shown": len(items),
        "ai_count": sum(1 for item in items if item["ai"]),
        "radar": radar.summarize(items),
        "ok": None,
        "message": "6 个中文榜合并去重，多榜同题排在前面",
        "latency_ms": 0,
        "checked_at": max(checked).isoformat() if checked else None,
        "items": items,
        "virtual": True,
    }


def _order(items: list[dict], sort: str) -> list[dict]:
    """三种排序：榜序（默认）/ 势能 / 相关度。名次字段保持平台原始名次不动。"""
    if sort == "momentum":
        items.sort(key=lambda i: (-((i.get("momentum") or {}).get("score") or 0), i.get("rank") or 999))
    elif sort == "relevance":
        items.sort(
            key=lambda i: (
                -(i.get("relevance") or 0),
                -((i.get("momentum") or {}).get("score") or 0),
            )
        )
    else:
        items.sort(key=lambda i: (i.get("rank") or 999, -(i.get("seen_count") or 0)))
    return items


def boards(
    db: Session,
    only_ai: bool = False,
    sort: str = "rank",
    only_relevant: bool = False,
) -> dict:
    """按平台返回最新一版榜单，只取最近 FRESH_HOURS 还在榜上的。

    sort / only_relevant 在补完势能与相关度之后才生效，所以过滤和排序都放在最后。
    """
    since = utcnow() - timedelta(hours=FRESH_HOURS)
    rows = db.execute(
        select(HotItem).where(HotItem.last_seen_at >= since).order_by(HotItem.rank.asc())
    ).scalars().all()
    grouped: dict[str, list[HotItem]] = {key: [] for key in PLATFORM_ORDER}
    for item in rows:
        grouped.setdefault(item.platform, []).append(item)

    stats = {
        stat.channel: stat
        for stat in db.execute(select(ChannelStat).where(ChannelStat.kind == "hot")).scalars()
    }
    now = utcnow()
    platforms = []
    for key in PLATFORM_ORDER:
        label = PLATFORMS[key][0]
        stat = stats.get(f"hot:{key}")
        all_items = sorted(grouped.get(key, []), key=lambda i: (i.rank or 999, -i.seen_count))
        ai_count = sum(1 for item in all_items if is_ai_related(item.title))
        shown = [item for item in all_items if is_ai_related(item.title)] if only_ai else all_items
        # 「新上榜」只在有历史可比的榜上标：第一次抓全是新的，标了等于没标
        oldest = min((item.first_seen_at for item in all_items), default=None)
        rows = [
            {
                "id": item.id,
                "rank": item.rank,
                "title": item.title,
                "url": item.url,
                "heat": item.heat,
                "seen_count": item.seen_count,
                "best_rank": item.best_rank,
                "status": item.status,
                "item_id": item.item_id,
                "ai": is_ai_related(item.title),
                "is_new": bool(
                    (item.seen_count or 0) <= 1
                    and oldest is not None
                    and item.first_seen_at > oldest
                ),
                "_item": item,
            }
            for item in shown
        ]
        rows = radar.annotate(db, rows)
        if only_relevant:
            rows = [row for row in rows if row.get("relevant")]
        rows = _order(rows, sort)
        platforms.append(
            {
                "key": key,
                "label": label,
                # count 是榜上真实条数（不受筛选影响），shown 才是当前筛选后的条数
                "count": len(all_items),
                "shown": len(rows),
                "ai_count": ai_count,
                "radar": radar.summarize(rows),
                "ok": bool(stat.ok) if stat else None,
                "message": stat.message if stat else "",
                "latency_ms": stat.latency_ms if stat else 0,
                "checked_at": stat.checked_at.isoformat() if stat else None,
                "items": rows,
            }
        )

    # 「X 中文区」放最前面，它是上面 6 个中文榜的合并视图，不是新抓取通道
    platforms.insert(
        0,
        merged_cn_board(db, grouped, only_ai=only_ai, sort=sort, only_relevant=only_relevant),
    )

    latest = max((p["checked_at"] for p in platforms if p["checked_at"]), default=None)
    age_minutes = None
    if latest:
        age_minutes = int((now - datetime.fromisoformat(latest)).total_seconds() // 60)
    real = [p for p in platforms if not p.get("virtual")]
    return {
        "platforms": platforms,
        # 聚合视图是 6 个榜的重排，不能算进总数，否则条数翻倍
        "total": sum(p["count"] for p in real),
        "ai_total": sum(p["ai_count"] for p in real),
        "only_ai": only_ai,
        "checked_at": latest,
        "age_minutes": age_minutes,
        "stale": age_minutes is None or age_minutes > STALE_MINUTES,
        "empty": not any(p["count"] for p in platforms),
    }


def watch_list(db: Session) -> dict:
    """关键词 + 每个关键词当前命中的条目。"""
    since = utcnow() - timedelta(hours=FRESH_HOURS)
    recent = db.execute(
        select(HotItem).where(HotItem.last_seen_at >= since).order_by(HotItem.rank.asc())
    ).scalars().all()
    keywords = db.execute(select(WatchKeyword).order_by(WatchKeyword.id.asc())).scalars().all()
    out = []
    for keyword in keywords:
        hits = [item for item in recent if _match(item.title, keyword.keyword)]
        out.append(
            {
                "id": keyword.id,
                "keyword": keyword.keyword,
                "note": keyword.note,
                "enabled": keyword.enabled,
                "hit_count": len(hits),
                "last_hit_at": keyword.last_hit_at.isoformat() if keyword.last_hit_at else None,
                "hits": [
                    {
                        "id": item.id,
                        "platform": item.platform,
                        "platform_label": PLATFORMS.get(item.platform, (item.platform,))[0],
                        "rank": item.rank,
                        "title": item.title,
                        "url": item.url,
                        "heat": item.heat,
                    }
                    for item in hits[:10]
                ],
            }
        )
    return {"keywords": out, "hits": sum(k["hit_count"] for k in out)}


def status(db: Session) -> dict:
    """通道自检：热榜通道用落库结果，内容源看 last_error，再补两条内部检查。"""
    now = utcnow()
    channels = []

    stats = {
        stat.channel: stat
        for stat in db.execute(select(ChannelStat).where(ChannelStat.kind == "hot")).scalars()
    }
    for key in PLATFORM_ORDER:
        stat = stats.get(f"hot:{key}")
        channels.append(
            {
                "channel": f"hot:{key}",
                "kind": "hot",
                "label": PLATFORMS[key][0],
                "ok": bool(stat.ok) if stat else False,
                "latency_ms": stat.latency_ms if stat else 0,
                "item_count": stat.item_count if stat else 0,
                "message": stat.message if stat else "还没抓过",
                "checked_at": stat.checked_at.isoformat() if stat else None,
            }
        )

    for source in db.execute(select(ContentSource).where(ContentSource.enabled.is_(True))).scalars():
        channels.append(
            {
                "channel": f"source:{source.id}",
                "kind": "source",
                "label": source.name,
                "ok": not source.last_error,
                "latency_ms": 0,
                "item_count": 0,
                "message": (source.last_error or "最近一次采集正常")[:300],
                "checked_at": source.last_run_at.isoformat() if source.last_run_at else None,
            }
        )

    recent_items = db.scalar(
        select(func.count()).select_from(CollectedItem).where(CollectedItem.fetched_at >= now - timedelta(hours=24))
    ) or 0
    channels.append(
        {
            "channel": "internal:pool",
            "kind": "internal",
            "label": "候选池 24 小时新增",
            "ok": recent_items > 0,
            "latency_ms": 0,
            "item_count": recent_items,
            "message": f"最近 24 小时入库 {recent_items} 条",
            "checked_at": now.isoformat(),
        }
    )
    hot_total = db.scalar(select(func.count()).select_from(HotItem)) or 0
    channels.append(
        {
            "channel": "internal:hot",
            "kind": "internal",
            "label": "热榜累计条目",
            "ok": hot_total > 0,
            "latency_ms": 0,
            "item_count": hot_total,
            "message": f"库里共 {hot_total} 条",
            "checked_at": now.isoformat(),
        }
    )

    return {
        "channels": channels,
        "ok_count": sum(1 for c in channels if c["ok"]),
        "total": len(channels),
    }


def to_pillar_item(db: Session, hot_id: int, kind: str) -> tuple[HotItem, CollectedItem, bool]:
    """把热榜条目转成候选池素材，之后就能直接走栏目生成。

    返回 (热榜条目, 素材, 是否复用)——同一热榜条目重复点「转选题」不该重复建素材。
    """
    from .pillars import item_from_raw  # 延迟导入，避免循环依赖

    hot = db.get(HotItem, hot_id)
    if hot is None:
        raise HotboardError("热榜条目不存在")
    was_used = hot.status == "used"
    if hot.item_id:
        item = db.get(CollectedItem, hot.item_id)
        if item is not None:
            return hot, item, True

    raw = {
        "title": hot.title,
        "url": hot.url,
        "text": f"{PLATFORMS.get(hot.platform, (hot.platform,))[0]} 第 {hot.rank} 位：{hot.title}"
        + (f"（热度 {hot.heat}）" if hot.heat else ""),
        "source_name": f"热榜 · {PLATFORMS.get(hot.platform, (hot.platform,))[0]}",
    }
    item = item_from_raw(db, kind, raw)
    hot.item_id = item.id
    hot.status = "used"
    db.commit()
    db.refresh(item)
    return hot, item, was_used


def ignore(db: Session, hot_id: int) -> HotItem:
    hot = db.get(HotItem, hot_id)
    if hot is None:
        raise HotboardError("热榜条目不存在")
    hot.status = "ignored"
    db.commit()
    return hot


def add_watch(db: Session, keyword: str, note: str = "") -> WatchKeyword:
    keyword = (keyword or "").strip()
    if not keyword:
        raise HotboardError("关键词不能为空")
    if len(keyword) > 40:
        raise HotboardError("关键词太长，40 字以内")
    existing = db.execute(select(WatchKeyword).where(WatchKeyword.keyword == keyword)).scalar_one_or_none()
    if existing:
        existing.enabled = True
        existing.note = note or existing.note
        db.commit()
        radar.invalidate_fingerprint()
        return existing
    row = WatchKeyword(keyword=keyword, note=note)
    db.add(row)
    db.commit()
    db.refresh(row)
    _refresh_watch(db)
    db.commit()
    radar.invalidate_fingerprint()  # 关键词是相关度指纹里权重最高的一档
    return row


def delete_watch(db: Session, watch_id: int) -> None:
    row = db.get(WatchKeyword, watch_id)
    if row is not None:
        db.delete(row)
        db.commit()
        radar.invalidate_fingerprint()


def toggle_watch(db: Session, watch_id: int, enabled: bool) -> WatchKeyword:
    row = db.get(WatchKeyword, watch_id)
    if row is None:
        raise HotboardError("关键词不存在")
    row.enabled = enabled
    db.commit()
    radar.invalidate_fingerprint()
    return row
