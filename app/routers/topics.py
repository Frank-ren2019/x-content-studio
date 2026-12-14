from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import current_user
from ..models import CollectedItem, ContentSource, GeneratedPost, Topic
from ..serializers import item_dict
from ..services import topics as topic_service

router = APIRouter(dependencies=[Depends(current_user)])


def _topic_dict(topic: Topic, has_draft: bool = False) -> dict:
    return {
        "id": topic.id,
        "title": topic.canonical_title,
        "title_zh": topic.title_zh or "",
        "category": topic.category,
        "entities": topic.entities or [],
        "keywords": topic.keywords or [],
        "item_count": topic.item_count,
        "source_count": topic.source_count,
        "first_seen_at": topic.first_seen_at.isoformat() + "Z" if topic.first_seen_at else None,
        "last_seen_at": topic.last_seen_at.isoformat() + "Z" if topic.last_seen_at else None,
        "status": topic.status,
        "has_draft": has_draft,
    }


def _draft_topic_ids(db: Session, topic_ids: list[int]) -> set[int]:
    if not topic_ids:
        return set()
    rows = db.execute(
        select(CollectedItem.topic_id)
        .join(GeneratedPost, GeneratedPost.item_id == CollectedItem.id)
        .where(CollectedItem.topic_id.in_(topic_ids))
        .distinct()
    ).all()
    return {r[0] for r in rows if r[0]}


@router.get("/api/topics")
def list_topics(
    status: str = "active",
    q: str = "",
    limit: int = 50,
    db: Session = Depends(get_db),
):
    limit = max(1, min(200, limit))
    stmt = select(Topic)
    count_stmt = select(func.count()).select_from(Topic)
    if status:
        stmt = stmt.where(Topic.status == status)
        count_stmt = count_stmt.where(Topic.status == status)
    if q:
        like = f"%{q}%"
        cond = or_(Topic.canonical_title.ilike(like), Topic.category.ilike(like))
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)
    # 多来源、多条目的聚合话题优先显示，其次按最新时间
    topics = db.execute(
        stmt.order_by(Topic.source_count.desc(), Topic.item_count.desc(), Topic.last_seen_at.desc()).limit(limit)
    ).scalars().all()
    draft_ids = _draft_topic_ids(db, [t.id for t in topics])
    return {
        "items": [_topic_dict(t, t.id in draft_ids) for t in topics],
        "total": db.scalar(count_stmt) or 0,
        "draft_topics": len(draft_ids),
    }


@router.get("/api/topics/{topic_id}")
def get_topic(topic_id: int, db: Session = Depends(get_db)):
    topic = db.get(Topic, topic_id)
    if not topic:
        raise HTTPException(status_code=404, detail="话题不存在")
    rows = db.execute(
        select(CollectedItem, ContentSource.name)
        .join(ContentSource, CollectedItem.source_id == ContentSource.id, isouter=True)
        .where(CollectedItem.topic_id == topic_id)
        .order_by(CollectedItem.published_at.desc(), CollectedItem.id.desc())
        .limit(50)
    ).all()
    item_ids = [item.id for item, _ in rows]
    draft_ids = set()
    if item_ids:
        draft_ids = {
            r[0]
            for r in db.execute(
                select(GeneratedPost.item_id).where(GeneratedPost.item_id.in_(item_ids)).distinct()
            ).all()
        }
    items = []
    for item, source_name in rows:
        data = item_dict(item, source_name or "")
        data["has_draft"] = item.id in draft_ids
        data["cluster_score"] = item.cluster_score
        items.append(data)
    return {**_topic_dict(topic, bool(draft_ids)), "items": items}


@router.post("/api/topics/rebuild")
def rebuild_topics(db: Session = Depends(get_db)):
    return topic_service.rebuild(db)


@router.post("/api/topics/{topic_id}/ignore")
def ignore_topic(topic_id: int, db: Session = Depends(get_db)):
    topic = db.get(Topic, topic_id)
    if not topic:
        raise HTTPException(status_code=404, detail="话题不存在")
    topic.status = "ignored"
    db.commit()
    return _topic_dict(topic)


@router.post("/api/topics/{topic_id}/restore")
def restore_topic(topic_id: int, db: Session = Depends(get_db)):
    topic = db.get(Topic, topic_id)
    if not topic:
        raise HTTPException(status_code=404, detail="话题不存在")
    topic.status = "active"
    db.commit()
    return _topic_dict(topic)
