import logging

from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import select

from ..db import SessionLocal
from ..models import ContentSource, utcnow
from .ingest import run_source
from .publisher import publish_due
from .github_trends import discover as github_discover
from . import hotboard

logger = logging.getLogger(__name__)
_scheduler: BackgroundScheduler | None = None


def _collect_job() -> None:
    db = SessionLocal()
    try:
        now = utcnow()
        sources = db.execute(select(ContentSource).where(ContentSource.enabled.is_(True))).scalars().all()
        for source in sources:
            interval = max(5, source.interval_minutes)
            if source.last_run_at and (now - source.last_run_at).total_seconds() < interval * 60:
                continue
            try:
                run_source(db, source)
            except Exception:
                logger.exception("定时采集失败: %s", source.name)
    finally:
        db.close()


def _publish_job() -> None:
    db = SessionLocal()
    try:
        publish_due(db)
    except Exception:
        logger.exception("定时发布任务异常")
    finally:
        db.close()


def _github_job() -> None:
    db = SessionLocal()
    try:
        github_discover(db)
    except Exception:
        logger.exception("GitHub 榜单采集异常")
    finally:
        db.close()


def _hot_job() -> None:
    db = SessionLocal()
    try:
        hotboard.refresh(db)
    except Exception:
        logger.exception("热榜刷新异常")
    finally:
        db.close()


def start() -> None:
    global _scheduler
    if _scheduler:
        return
    _scheduler = BackgroundScheduler(timezone="UTC")
    _scheduler.add_job(_collect_job, "interval", minutes=5, id="collect", max_instances=1)
    _scheduler.add_job(_publish_job, "interval", seconds=30, id="publish", max_instances=1)
    _scheduler.add_job(_github_job, "interval", hours=6, id="github", max_instances=1)
    _scheduler.add_job(_hot_job, "interval", minutes=30, id="hot", max_instances=1)
    _scheduler.start()
    logger.info("调度器已启动")


def stop() -> None:
    global _scheduler
    if _scheduler:
        _scheduler.shutdown(wait=False)
        _scheduler = None
