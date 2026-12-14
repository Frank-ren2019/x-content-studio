"""内容栏目接口：GitHub 工具、AI 政策、AI 资源三类选题的选材与成稿。"""

import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import current_user
from ..serializers import post_dict
from ..services.llm import LLMError
from ..services.pillars import (
    GOALS,
    KINDS,
    PillarError,
    generate,
    github_picks,
    item_from_raw,
    material_from_item,
    material_from_repo,
    policy_feed,
    resource_feed,
    save_draft,
    week_plan,
)

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(current_user)])


class RawMaterial(BaseModel):
    title: str = ""
    url: str = ""
    text: str = ""
    source_name: str = ""


class PillarGenerateIn(BaseModel):
    kind: str
    goal: str = "reach"
    repo_id: int | None = None
    item_id: int | None = None
    raw: RawMaterial | None = None


class WeekPlanIn(BaseModel):
    window: str = "trending"
    exclude_repo_ids: list[int] = []
    exclude_item_ids: list[int] = []


class PillarSaveIn(BaseModel):
    kind: str
    item_id: int | None = None
    raw: RawMaterial | None = None
    result: dict = {}


def _require_kind(kind: str) -> str:
    if kind not in KINDS:
        raise HTTPException(status_code=400, detail="未知的栏目")
    return kind


@router.get("/api/pillars/github")
def github_candidates(
    window: str = "trending",
    limit: int = 20,
    q: str = "",
    db: Session = Depends(get_db),
):
    if window not in ("trending", "rising", "24h", "7d", "30d", "month", "new"):
        window = "trending"
    return github_picks(db, window=window, limit=max(1, min(50, limit)), q=q.strip())


@router.get("/api/pillars/feed")
def feed(kind: str, limit: int = 20, q: str = "", db: Session = Depends(get_db)):
    kind = _require_kind(kind)
    if kind == "github":
        raise HTTPException(status_code=400, detail="GitHub 栏目请用 /api/pillars/github")
    rows = policy_feed(db, limit, q.strip()) if kind == "policy" else resource_feed(db, limit, q.strip())
    return {"kind": kind, "items": rows}


@router.post("/api/pillars/generate")
def generate_post(payload: PillarGenerateIn, db: Session = Depends(get_db)):
    kind = _require_kind(payload.kind)
    goal = payload.goal if payload.goal in GOALS else "reach"
    item_id = payload.item_id

    try:
        if payload.repo_id:
            material, item = material_from_repo(db, payload.repo_id)
            item_id = item.id
        elif payload.item_id:
            material, item = material_from_item(db, payload.item_id)
        elif payload.raw and (payload.raw.text or payload.raw.title):
            material = {
                "title": payload.raw.title,
                "url": payload.raw.url,
                "source_name": payload.raw.source_name,
                "text": payload.raw.text,
                "summary": payload.raw.text,
            }
        else:
            raise HTTPException(status_code=400, detail="先选一条素材，或者把内容贴进来")
        result = generate(db, kind, material, goal)
    except PillarError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LLMError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {"result": result, "item_id": item_id}


@router.post("/api/pillars/save")
def save(payload: PillarSaveIn, db: Session = Depends(get_db)):
    kind = _require_kind(payload.kind)
    post = str((payload.result or {}).get("post") or "").strip()
    if not post:
        raise HTTPException(status_code=400, detail="没有正文可存，先生成")

    try:
        if payload.item_id:
            _, item = material_from_item(db, payload.item_id)
        elif payload.raw and (payload.raw.text or payload.raw.title):
            item = item_from_raw(db, kind, payload.raw.model_dump())
        else:
            raise HTTPException(status_code=400, detail="找不到对应的素材")
        draft, duplicated = save_draft(db, kind, item, payload.result)
        db.commit()
        db.refresh(draft)
    except PillarError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    logger.info("栏目草稿入库：kind=%s item=%s draft=%s dup=%s", kind, item.id, draft.id, duplicated)
    return {"draft": post_dict(draft, item.title), "item_id": item.id, "duplicated": duplicated}


@router.post("/api/pillars/week/plan")
def plan_week(payload: WeekPlanIn, db: Session = Depends(get_db)):
    """按 40/25/20/15 配比排一周选题，只选材，不调模型。"""
    window = payload.window if payload.window else "trending"
    try:
        return week_plan(
            db,
            window=window,
            exclude_repo_ids=payload.exclude_repo_ids,
            exclude_item_ids=payload.exclude_item_ids,
        )
    except PillarError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
