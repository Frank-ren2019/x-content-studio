from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import current_user
from ..models import ContentSource
from ..schemas import SourceIn
from ..serializers import source_dict
from ..services.ingest import run_source

router = APIRouter(dependencies=[Depends(current_user)])


def _validate(payload: SourceIn) -> None:
    if payload.source_type == "rss" and not payload.url:
        raise HTTPException(status_code=400, detail="RSS 来源必须填写地址")
    if payload.source_type == "github" and not payload.config.get("repos"):
        raise HTTPException(status_code=400, detail="GitHub 来源必须在 config 中配置 repos")
    if payload.source_type == "github_issues" and not (
        payload.config.get("queries") or payload.config.get("repos")
    ):
        raise HTTPException(status_code=400, detail="GitHub Issues 来源必须在 config 中配置 queries 或 repos")
    if payload.source_type == "stackexchange" and not payload.config.get("tags"):
        raise HTTPException(status_code=400, detail="Stack Overflow 来源必须在 config 中配置 tags")
    if payload.source_type == "reddit" and not payload.config.get("subreddits"):
        raise HTTPException(status_code=400, detail="Reddit 来源必须在 config 中配置 subreddits")
    if payload.source_type == "tg_channel" and not payload.config.get("channel"):
        raise HTTPException(status_code=400, detail="TG 频道来源必须在 config 中配置 channel，如 baipiaotg")


@router.get("/api/sources")
def list_sources(db: Session = Depends(get_db)):
    rows = db.execute(select(ContentSource).order_by(ContentSource.id)).scalars().all()
    return {"items": [source_dict(row) for row in rows]}


@router.post("/api/sources")
def create_source(payload: SourceIn, db: Session = Depends(get_db)):
    _validate(payload)
    row = ContentSource(
        name=payload.name,
        source_type=payload.source_type,
        url=payload.url,
        config=payload.config,
        enabled=payload.enabled,
        interval_minutes=payload.interval_minutes,
    )
    db.add(row)
    db.commit()
    return source_dict(row)


@router.put("/api/sources/{source_id}")
def update_source(source_id: int, payload: SourceIn, db: Session = Depends(get_db)):
    _validate(payload)
    row = db.get(ContentSource, source_id)
    if not row:
        raise HTTPException(status_code=404, detail="来源不存在")
    row.name = payload.name
    row.source_type = payload.source_type
    row.url = payload.url
    row.config = payload.config
    row.enabled = payload.enabled
    row.interval_minutes = payload.interval_minutes
    db.commit()
    return source_dict(row)


@router.delete("/api/sources/{source_id}")
def delete_source(source_id: int, db: Session = Depends(get_db)):
    row = db.get(ContentSource, source_id)
    if not row:
        raise HTTPException(status_code=404, detail="来源不存在")
    db.delete(row)
    db.commit()
    return {"ok": True}


@router.post("/api/sources/{source_id}/run")
def run_source_now(source_id: int, db: Session = Depends(get_db)):
    row = db.get(ContentSource, source_id)
    if not row:
        raise HTTPException(status_code=404, detail="来源不存在")
    try:
        stats = run_source(db, row)
        return {"ok": True, "stats": stats}
    except Exception as exc:
        return {"ok": False, "stats": {}, "error": f"{type(exc).__name__}: {exc}"}
