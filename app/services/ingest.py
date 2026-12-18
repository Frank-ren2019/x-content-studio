import logging

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..models import CollectedItem, ContentSource, utcnow
from ..utils import content_hash, normalize_url, title_similarity
from .collectors import fetch_source

logger = logging.getLogger(__name__)

TITLE_DUP_THRESHOLD = 0.92
# 标题相似度只和最近窗口比，控制耗时；URL / 哈希必须查全库
TITLE_WINDOW = 400
QUERY_CHUNK = 400


def _existing_urls(db: Session, urls: set[str]) -> set[str]:
    """按 URL 查全库，避免老文章重新出现在 feed 时撞唯一约束。"""
    found: set[str] = set()
    values = [u for u in urls if u]
    for start in range(0, len(values), QUERY_CHUNK):
        chunk = values[start : start + QUERY_CHUNK]
        rows = db.execute(
            select(CollectedItem.canonical_url).where(CollectedItem.canonical_url.in_(chunk))
        ).all()
        found.update(row[0] for row in rows)
    return found


def _existing_hashes(db: Session, digests: set[str]) -> set[str]:
    found: set[str] = set()
    values = [d for d in digests if d]
    for start in range(0, len(values), QUERY_CHUNK):
        chunk = values[start : start + QUERY_CHUNK]
        rows = db.execute(
            select(CollectedItem.content_hash).where(CollectedItem.content_hash.in_(chunk))
        ).all()
        found.update(row[0] for row in rows)
    return found


def _infer_deal_meta(source: ContentSource) -> dict:
    """根据来源类型给条目打线报标签，便于候选池/栏目识别。"""
    cfg = source.config or {}
    if source.source_type == "v2ex":
        return {"kind": "deal", "deal_source": "v2ex", "deal_node": cfg.get("node") or "free"}
    if source.source_type == "tg_channel":
        return {"kind": "deal", "deal_source": "telegram", "deal_channel": cfg.get("channel") or "baipiaotg"}
    # 名称/地址含「羊毛」「线报」的 RSS 源（如羊毛雷达）也视为线报
    marker = f"{source.name or ''} {source.url or ''}"
    if "羊毛" in marker or "线报" in marker or "xianbao" in marker.lower():
        return {"kind": "deal", "deal_source": "rss", "deal_name": source.name or ""}
    return {}


def save_items(db: Session, source: ContentSource, raw_items: list[dict]) -> dict:
    stats = {
        "fetched": len(raw_items),
        "inserted": 0,
        "dup_url": 0,
        "dup_hash": 0,
        "dup_title": 0,
        "invalid": 0,
    }

    recent = db.execute(
        select(CollectedItem.canonical_url, CollectedItem.title, CollectedItem.content_hash)
        .order_by(CollectedItem.id.desc())
        .limit(TITLE_WINDOW)
    ).all()
    known_urls = {row[0] for row in recent}
    known_hashes = {row[2] for row in recent if row[2]}
    titles = [row[1] for row in recent if row[1]]

    prepared: list[tuple[str, str, dict, str]] = []
    for raw in raw_items:
        url = normalize_url(raw.get("url") or "")
        title = (raw.get("title") or "").strip()
        if not url or not title:
            stats["invalid"] += 1
            continue
        digest = content_hash(title, raw.get("summary") or "")
        prepared.append((url, title, raw, digest))

    # 这一批的 URL / 哈希统一查一次全库，补齐最近窗口之外的重复
    known_urls |= _existing_urls(db, {p[0] for p in prepared})
    known_hashes |= _existing_hashes(db, {p[3] for p in prepared})

    for url, title, raw, digest in prepared:
        if url in known_urls:
            stats["dup_url"] += 1
            logger.info("跳过重复 URL: %s | %s", title, url)
            continue
        if digest in known_hashes:
            stats["dup_hash"] += 1
            continue
        if any(title_similarity(title, t) >= TITLE_DUP_THRESHOLD for t in titles):
            stats["dup_title"] += 1
            logger.info("跳过相似标题: %s", title)
            continue

        item = CollectedItem(
            source_id=source.id,
            canonical_url=url,
            title=title,
            summary=(raw.get("summary") or "").strip(),
            author=(raw.get("author") or "").strip(),
                published_at=raw.get("published_at"),
                content_hash=digest,
                status="new",
                source_meta=raw.get("source_meta")
                or _infer_deal_meta(source),
            )
        try:
            # 每条单独用 SAVEPOINT：定时采集和手动采集同时写库时，
            # 撞唯一约束只丢这一条，不会把整批回滚掉。
            with db.begin_nested():
                db.add(item)
        except IntegrityError:
            logger.info("并发写入撞唯一约束，跳过: %s | %s", title, url)
            if item in db:
                db.expunge(item)
            stats["dup_url"] += 1
            known_urls.add(url)
            continue

        known_urls.add(url)
        known_hashes.add(digest)
        titles.append(title)
        stats["inserted"] += 1

    db.commit()
    try:
        from .topics import cluster_unassigned

        cluster_unassigned(db, limit=120)
    except Exception:
        logger.exception("话题聚合失败")
    return stats


def run_source(db: Session, source: ContentSource) -> dict:
    source.last_run_at = utcnow()
    try:
        raw_items = fetch_source(source)
        stats = save_items(db, source, raw_items)
        source.last_error = ""
        db.commit()
        logger.info("采集完成 %s: %s", source.name, stats)
        return stats
    except Exception as exc:  # 采集失败要落库，供后台查看
        db.rollback()
        source.last_error = f"{type(exc).__name__}: {exc}"[:1000]
        source.last_run_at = utcnow()
        db.commit()
        logger.exception("采集失败 %s", source.name)
        raise
