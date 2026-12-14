from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..deps import current_user
from ..models import CollectedItem, GeneratedPost, PublishTask, TestRecord
from ..schemas import DraftUpdateIn, GenerateIn, ScheduleIn
from ..serializers import post_dict
from ..services.generator import TAKE_PLACEHOLDER, generate_post
from ..services.llm import LLMError
from ..utils import iso, parse_dt

router = APIRouter(dependencies=[Depends(current_user)])


def _post_row(db: Session, post_id: int):
    return db.execute(
        select(GeneratedPost, CollectedItem.title)
        .join(CollectedItem, GeneratedPost.item_id == CollectedItem.id, isouter=True)
        .where(GeneratedPost.id == post_id)
    ).first()


def _latest_task(db: Session, post_id: int) -> PublishTask | None:
    return db.execute(
        select(PublishTask).where(PublishTask.post_id == post_id).order_by(PublishTask.id.desc())
    ).scalars().first()


@router.get("/api/drafts")
def list_drafts(status: str = "", db: Session = Depends(get_db)):
    stmt = select(GeneratedPost, CollectedItem.title).join(
        CollectedItem, GeneratedPost.item_id == CollectedItem.id, isouter=True
    )
    if status:
        stmt = stmt.where(GeneratedPost.quality_status == status)
    rows = db.execute(stmt.order_by(GeneratedPost.id.desc()).limit(300)).all()
    post_ids = [post.id for post, _ in rows]
    task_map: dict[int, PublishTask] = {}
    if post_ids:
        tasks = db.execute(
            select(PublishTask).where(PublishTask.post_id.in_(post_ids)).order_by(PublishTask.id.desc())
        ).scalars().all()
        for task in tasks:
            task_map.setdefault(task.post_id, task)
    items = []
    for post, title in rows:
        task = task_map.get(post.id)
        items.append(
            post_dict(
                post,
                title or "",
                scheduled_at=iso(task.scheduled_at) if task else None,
                task_status=task.status if task else "",
            )
        )
    return {"items": items}


@router.get("/api/drafts/{post_id}")
def get_draft(post_id: int, db: Session = Depends(get_db)):
    row = _post_row(db, post_id)
    if not row:
        raise HTTPException(status_code=404, detail="草稿不存在")
    post, title = row
    task = _latest_task(db, post_id)
    return post_dict(
        post,
        title or "",
        scheduled_at=iso(task.scheduled_at) if task else None,
        task_status=task.status if task else "",
    )


@router.put("/api/drafts/{post_id}")
def update_draft(post_id: int, payload: DraftUpdateIn, db: Session = Depends(get_db)):
    post = db.get(GeneratedPost, post_id)
    if not post:
        raise HTTPException(status_code=404, detail="草稿不存在")
    if post.quality_status == "published":
        raise HTTPException(status_code=400, detail="已发布的草稿不能修改")
    if payload.content is not None:
        post.content = payload.content
    if payload.thread_parts is not None:
        post.thread_parts = payload.thread_parts
        if payload.thread_parts:
            post.content = "\n\n".join(payload.thread_parts)
    if payload.reviewer_note is not None:
        post.reviewer_note = payload.reviewer_note
    # 通过审核后再改动正文，需要重新审核
    if (payload.content is not None or payload.thread_parts is not None) and post.quality_status == "approved":
        post.quality_status = "pending_review"
    db.commit()
    row = _post_row(db, post_id)
    post, title = row
    return post_dict(post, title or "")


@router.post("/api/drafts/{post_id}/regenerate")
def regenerate_draft(post_id: int, payload: GenerateIn, db: Session = Depends(get_db)):
    post = db.get(GeneratedPost, post_id)
    if not post:
        raise HTTPException(status_code=404, detail="草稿不存在")
    if post.quality_status == "published":
        raise HTTPException(status_code=400, detail="已发布的草稿不能重新生成")
    item = db.get(CollectedItem, post.item_id)
    if not item:
        raise HTTPException(status_code=404, detail="关联内容不存在，无法重新生成")
    test_record = None
    if payload.test_record_id:
        test_record = db.get(TestRecord, payload.test_record_id)
        if not test_record or test_record.item_id != item.id:
            raise HTTPException(status_code=400, detail="实测记录不存在")
    try:
        data = generate_post(
            db,
            item,
            angle=payload.angle,
            post_type=payload.post_type,
            experience_ids=payload.experience_ids,
            test_record=test_record,
            language=payload.language,
            style_id=payload.style_id,
        )
    except LLMError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    post.angle = payload.angle
    post.post_type = data["post_type"]
    post.language = payload.language
    post.content = data["content"]
    post.thread_parts = data["thread_parts"]
    post.source_url = item.canonical_url
    post.model_name = settings.llm_model
    post.style_id = data.get("style_id")
    post.style_name = data.get("style_name") or ""
    post.factual_claims = data["factual_claims"]
    post.personal_claims = data["personal_claims"]
    post.suggested_takes = data["suggested_takes"]
    post.risk_flags = data["risk_flags"]
    post.quality_status = "pending_review"
    db.commit()
    db.refresh(post)
    return post_dict(post, item.title or "")


@router.post("/api/drafts/{post_id}/approve")
def approve_draft(post_id: int, db: Session = Depends(get_db)):
    post = db.get(GeneratedPost, post_id)
    if not post:
        raise HTTPException(status_code=404, detail="草稿不存在")
    if not (post.content or "").strip():
        raise HTTPException(status_code=400, detail="正文为空，不能通过审核")
    if TAKE_PLACEHOLDER in (post.content or "") or any(
        TAKE_PLACEHOLDER in part for part in (post.thread_parts or [])
    ):
        raise HTTPException(status_code=400, detail="请先把 {{TAKE}} 替换成你自己的观点，再通过审核")
    post.quality_status = "approved"
    db.commit()
    return {"ok": True}


@router.post("/api/drafts/{post_id}/reject")
def reject_draft(post_id: int, db: Session = Depends(get_db)):
    post = db.get(GeneratedPost, post_id)
    if not post:
        raise HTTPException(status_code=404, detail="草稿不存在")
    post.quality_status = "rejected"
    db.commit()
    return {"ok": True}


@router.post("/api/drafts/{post_id}/schedule")
def schedule_draft(post_id: int, payload: ScheduleIn, db: Session = Depends(get_db)):
    post = db.get(GeneratedPost, post_id)
    if not post:
        raise HTTPException(status_code=404, detail="草稿不存在")
    if post.quality_status not in ("approved", "published"):
        raise HTTPException(status_code=400, detail="草稿未通过审核，不能排期")
    scheduled_at = parse_dt(payload.scheduled_at)
    if not scheduled_at:
        raise HTTPException(status_code=400, detail="发布时间格式不正确")

    published = db.execute(
        select(PublishTask).where(PublishTask.post_id == post_id, PublishTask.status == "success")
    ).scalars().first()
    if published:
        raise HTTPException(status_code=400, detail="该草稿已发布")

    existing = db.execute(
        select(PublishTask).where(
            PublishTask.post_id == post_id,
            PublishTask.status.in_(["pending", "failed", "canceled"]),
        )
    ).scalars().first()
    if existing:
        existing.scheduled_at = scheduled_at
        existing.status = "pending"
        existing.error_message = ""
        db.commit()
        return {"ok": True, "task_id": existing.id}

    task = PublishTask(post_id=post_id, scheduled_at=scheduled_at, status="pending")
    db.add(task)
    db.commit()
    return {"ok": True, "task_id": task.id}


@router.delete("/api/drafts/{post_id}")
def delete_draft(post_id: int, db: Session = Depends(get_db)):
    post = db.get(GeneratedPost, post_id)
    if not post:
        raise HTTPException(status_code=404, detail="草稿不存在")
    task = _latest_task(db, post_id)
    if task and task.status == "success":
        raise HTTPException(status_code=400, detail="已发布的草稿不能删除")
    if task:
        db.delete(task)
    db.delete(post)
    db.commit()
    return {"ok": True}
