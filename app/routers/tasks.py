from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import current_user
from ..models import GeneratedPost, PublishTask, utcnow
from ..serializers import task_dict
from ..utils import parse_dt, truncate

router = APIRouter(dependencies=[Depends(current_user)])


@router.get("/api/tasks")
def list_tasks(
    status: str = "",
    start: str = "",
    end: str = "",
    db: Session = Depends(get_db),
):
    stmt = select(PublishTask, GeneratedPost.content).join(
        GeneratedPost, PublishTask.post_id == GeneratedPost.id, isouter=True
    )
    if status:
        stmt = stmt.where(PublishTask.status == status)
    start_dt = parse_dt(start)
    end_dt = parse_dt(end)
    if start_dt:
        stmt = stmt.where(PublishTask.scheduled_at >= start_dt)
    if end_dt:
        stmt = stmt.where(PublishTask.scheduled_at <= end_dt)
    rows = db.execute(stmt.order_by(PublishTask.scheduled_at.desc()).limit(300)).all()
    return {"items": [task_dict(task, truncate(content or "", 120)) for task, content in rows]}


@router.post("/api/tasks/{task_id}/retry")
def retry_task(task_id: int, db: Session = Depends(get_db)):
    task = db.get(PublishTask, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.status not in ("failed", "canceled"):
        raise HTTPException(status_code=400, detail="只有失败或已取消的任务可以重试")
    if task.external_post_id:
        raise HTTPException(status_code=400, detail="该任务已有发布 ID，请到 X 核对，避免重复发布")
    if task.retry_count >= 3:
        raise HTTPException(status_code=400, detail="重试次数已达上限，请人工处理")
    task.status = "pending"
    task.scheduled_at = utcnow()
    task.retry_count += 1
    task.error_message = ""
    db.commit()
    return {"ok": True}


@router.post("/api/tasks/{task_id}/cancel")
def cancel_task(task_id: int, db: Session = Depends(get_db)):
    task = db.get(PublishTask, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.status != "pending":
        raise HTTPException(status_code=400, detail="只有待发布任务可以取消")
    task.status = "canceled"
    db.commit()
    return {"ok": True}
