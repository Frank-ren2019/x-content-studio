from datetime import timedelta

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import current_user
from ..models import CollectedItem, ContentSource, GeneratedPost, PublishTask, utcnow
from ..serializers import item_dict, post_dict
from ..services.publisher import posts_today

router = APIRouter(dependencies=[Depends(current_user)])


@router.get("/api/stats/overview")
def overview(db: Session = Depends(get_db)):
    def count(model, *conditions) -> int:
        return int(db.scalar(select(func.count(model.id)).where(*conditions)) or 0)

    today = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    series = []
    for offset in range(6, -1, -1):
        day = today - timedelta(days=offset)
        next_day = day + timedelta(days=1)
        series.append(
            {
                "date": day.strftime("%Y-%m-%d"),
                "count": count(
                    PublishTask,
                    PublishTask.status == "success",
                    PublishTask.published_at >= day,
                    PublishTask.published_at < next_day,
                ),
            }
        )

    recent_items = db.execute(
        select(CollectedItem, ContentSource.name)
        .join(ContentSource, CollectedItem.source_id == ContentSource.id, isouter=True)
        .order_by(CollectedItem.id.desc())
        .limit(8)
    ).all()
    recent_posts = db.execute(
        select(GeneratedPost, CollectedItem.title)
        .join(CollectedItem, GeneratedPost.item_id == CollectedItem.id, isouter=True)
        .order_by(GeneratedPost.id.desc())
        .limit(5)
    ).all()

    return {
        "items": {
            "total": count(CollectedItem),
            "new": count(CollectedItem, CollectedItem.status == "new"),
            "analyzed": count(CollectedItem, CollectedItem.status == "analyzed"),
            "generated": count(CollectedItem, CollectedItem.status == "generated"),
            "ignored": count(CollectedItem, CollectedItem.status == "ignored"),
        },
        "drafts": {
            "pending_review": count(GeneratedPost, GeneratedPost.quality_status == "pending_review"),
            "approved": count(GeneratedPost, GeneratedPost.quality_status == "approved"),
            "published": count(GeneratedPost, GeneratedPost.quality_status == "published"),
            "rejected": count(GeneratedPost, GeneratedPost.quality_status == "rejected"),
        },
        "tasks": {
            "pending": count(PublishTask, PublishTask.status == "pending"),
            "success": count(PublishTask, PublishTask.status == "success"),
            "failed": count(PublishTask, PublishTask.status == "failed"),
            "today_published": posts_today(db),
        },
        "sources": {
            "total": count(ContentSource),
            "enabled": count(ContentSource, ContentSource.enabled.is_(True)),
        },
        "series": series,
        "recent_items": [item_dict(item, name or "") for item, name in recent_items],
        "recent_posts": [post_dict(post, title or "") for post, title in recent_posts],
    }
