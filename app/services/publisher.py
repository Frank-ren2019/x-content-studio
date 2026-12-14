import logging
from datetime import timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import CollectedItem, GeneratedPost, PublishTask, utcnow
from . import x_client
from .store import get_max_posts_per_day

logger = logging.getLogger(__name__)


def posts_today(db: Session) -> int:
    start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    return int(
        db.scalar(
            select(func.count(PublishTask.id)).where(
                PublishTask.status == "success",
                PublishTask.published_at.is_not(None),
                PublishTask.published_at >= start,
            )
        )
        or 0
    )


def publish_task(db: Session, task: PublishTask) -> None:
    post = db.get(GeneratedPost, task.post_id)
    if not post:
        raise RuntimeError("关联的草稿不存在")
    if post.quality_status not in ("approved", "published"):
        raise RuntimeError("草稿未审核通过，禁止发布")

    texts = post.thread_parts if post.thread_parts else [post.content]
    texts = [t.strip() for t in texts if t and t.strip()]
    if not texts:
        raise RuntimeError("草稿正文为空")

    item = db.get(CollectedItem, post.item_id)
    quote_tweet_id = str((item.source_meta or {}).get("tweet_id") or "") if item else ""
    ids = x_client.publish_thread(db, texts, quote_tweet_id=quote_tweet_id or None)
    task.external_ids = ids
    task.external_post_id = ids[0]
    task.status = "success"
    task.published_at = utcnow()
    task.error_message = ""
    post.quality_status = "published"
    db.commit()
    logger.info("发布成功 task=%s ids=%s", task.id, ids)


def publish_due(db: Session) -> None:
    now = utcnow()
    # 进程中断后遗留的 publishing 任务，标记为待人工核对，避免重复发帖
    stale = db.execute(
        select(PublishTask).where(
            PublishTask.status == "publishing",
            PublishTask.scheduled_at < now - timedelta(minutes=10),
        )
    ).scalars().all()
    for task in stale:
        task.status = "failed"
        task.error_message = "发布状态未知（进程中断），请到 X 核对后手动重试"
    if stale:
        db.commit()

    remaining = get_max_posts_per_day(db, settings.max_posts_per_day) - posts_today(db)
    if remaining <= 0:
        return

    tasks = db.execute(
        select(PublishTask)
        .where(
            PublishTask.status == "pending",
            PublishTask.scheduled_at <= now,
            or_(PublishTask.retry_count < 2, PublishTask.retry_count.is_(None)),
        )
        .order_by(PublishTask.scheduled_at)
        .limit(min(10, remaining))
    ).scalars().all()

    for task in tasks:
        task.status = "publishing"
        db.commit()
        try:
            publish_task(db, task)
        except Exception as exc:
            db.rollback()
            failed = db.get(PublishTask, task.id)
            if failed:
                failed.status = "failed"
                failed.error_message = f"{type(exc).__name__}: {exc}"[:1000]
                db.commit()
            logger.exception("发布失败 task=%s", task.id)
