"""热榜接口：抓榜、看榜、关键词监控、通道自检、转选题。"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import current_user
from ..models import HotItem
from ..services import radar
from ..services.hotboard import (
    PLATFORMS,
    HotboardError,
    add_watch,
    boards,
    delete_watch,
    ignore,
    refresh,
    status,
    to_pillar_item,
    toggle_watch,
    watch_list,
)
from ..services.pillars import KINDS

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(current_user)])


class RefreshIn(BaseModel):
    platforms: list[str] = []


class WatchIn(BaseModel):
    keyword: str
    note: str = ""


class WatchToggleIn(BaseModel):
    enabled: bool = True


class HotUseIn(BaseModel):
    id: int
    kind: str = "policy"


class HotIdIn(BaseModel):
    id: int


@router.get("/api/hot/boards")
def get_boards(
    only_ai: bool = False,
    sort: str = Query(default="rank", pattern="^(rank|momentum|relevance)$"),
    only_relevant: bool = False,
    db: Session = Depends(get_db),
):
    return boards(db, only_ai=only_ai, sort=sort, only_relevant=only_relevant)


@router.get("/api/hot/radar")
def get_radar(refresh: bool = False, db: Session = Depends(get_db)):
    """看雷达现在用的是什么指纹，以及各档势能分布。

    指纹是从关键词监控、已通过草稿、文风库、经验库现算的，改了这些内容后
    可以点一下重建，不用等缓存过期。
    """
    fingerprint = radar.build_fingerprint(db, force=refresh)
    rows = [
        {"title": item.title, "platform": item.platform, "rank": item.rank}
        for item in db.execute(
            select(HotItem).order_by(HotItem.last_seen_at.desc()).limit(600)
        ).scalars()
    ]
    matched = [row for row in rows if radar.score_title(row["title"], fingerprint)["relevant"]]
    return {
        "fingerprint": {
            "lang": fingerprint["lang"],
            "corpus": fingerprint["corpus"],
            "token_count": fingerprint["token_count"],
            "empty": fingerprint["empty"],
            "built_at": fingerprint["built_at"],
            "top_terms": [
                {"term": term, "weight": weight}
                for term, weight in list(fingerprint["weights"].items())[:40]
            ],
        },
        "sample_hits": matched[:20],
        "hit_ratio": round(len(matched) / len(rows), 3) if rows else 0,
    }


@router.post("/api/hot/refresh")
def do_refresh(payload: RefreshIn | None = None, db: Session = Depends(get_db)):
    platforms = payload.platforms if payload else []
    unknown = [p for p in platforms if p not in PLATFORMS]
    if unknown:
        raise HTTPException(status_code=400, detail=f"未知平台：{','.join(unknown)}")
    summary = refresh(db, platforms or None)
    logger.info(
        "热榜刷新：成功 %s 个，失败 %s 个，新增 %s，更新 %s",
        len(summary["ok"]),
        len(summary["failed"]),
        summary["inserted"],
        summary["updated"],
    )
    return summary


@router.get("/api/hot/watch")
def get_watch(db: Session = Depends(get_db)):
    return watch_list(db)


@router.post("/api/hot/watch")
def create_watch(payload: WatchIn, db: Session = Depends(get_db)):
    try:
        row = add_watch(db, payload.keyword, payload.note)
    except HotboardError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"id": row.id, "keyword": row.keyword, "note": row.note, "enabled": row.enabled}


@router.patch("/api/hot/watch/{watch_id}")
def patch_watch(watch_id: int, payload: WatchToggleIn, db: Session = Depends(get_db)):
    try:
        row = toggle_watch(db, watch_id, payload.enabled)
    except HotboardError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"id": row.id, "enabled": row.enabled}


@router.delete("/api/hot/watch/{watch_id}")
def remove_watch(watch_id: int, db: Session = Depends(get_db)):
    delete_watch(db, watch_id)
    return {"ok": True}


@router.get("/api/hot/status")
def get_status(db: Session = Depends(get_db)):
    return status(db)


@router.post("/api/hot/use")
def use_as_material(payload: HotUseIn, db: Session = Depends(get_db)):
    """把热榜条目转成候选池素材，返回 item_id 供栏目生成直接使用。"""
    if payload.kind not in KINDS:
        raise HTTPException(status_code=400, detail="未知的栏目")
    try:
        hot, item, reused = to_pillar_item(db, payload.id, payload.kind)
    except HotboardError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "item_id": item.id,
        "title": item.title,
        "kind": payload.kind,
        "hot_id": hot.id,
        "reused": reused,
    }


@router.post("/api/hot/ignore")
def ignore_item(payload: HotIdIn, db: Session = Depends(get_db)):
    try:
        ignore(db, payload.id)
    except HotboardError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"ok": True}
