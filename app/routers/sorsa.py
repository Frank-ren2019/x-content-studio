"""Sorsa 评论接口：配置 API Key、查状态、查用量、兜底抓评论。"""

import logging

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import current_user
from ..services.app_settings import mask_secret
from ..services.sorsa import (
    BASE,
    SorsaError,
    comments_to_lines,
    fetch_comments,
    get_key,
    save_key,
)

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(current_user)])


class KeyIn(BaseModel):
    key: str = ""


class UrlIn(BaseModel):
    url: str


@router.get("/api/sorsa/status")
def sorsa_status(db: Session = Depends(get_db)):
    key = get_key(db)
    return {"configured": bool(key), "key_masked": mask_secret(key)}


@router.put("/api/sorsa/key")
def save_sorsa_key(payload: KeyIn, db: Session = Depends(get_db)):
    save_key(db, payload.key)
    key = get_key(db)
    return {"configured": bool(key), "key_masked": mask_secret(key)}


@router.get("/api/sorsa/usage")
def sorsa_usage(db: Session = Depends(get_db)):
    key = get_key(db)
    if not key:
        raise HTTPException(status_code=400, detail="还没有配置 Sorsa API Key")
    try:
        resp = httpx.get(f"{BASE}/key-usage-info", headers={"ApiKey": key}, timeout=20)
    except httpx.RequestError as exc:
        raise HTTPException(status_code=400, detail=f"查询用量失败：{exc}") from exc
    if resp.status_code in (401, 403):
        raise HTTPException(status_code=400, detail="Sorsa API Key 无效或已过期")
    if resp.status_code != 200:
        raise HTTPException(status_code=400, detail=f"Sorsa 返回 {resp.status_code}")
    try:
        data = resp.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Sorsa 用量响应不是 JSON") from exc
    return {
        "key_requests": data.get("key_requests"),
        "remaining_requests": data.get("remaining_requests"),
        "total_requests": data.get("total_requests"),
        "valid_until": data.get("valid_until"),
    }


@router.post("/api/sorsa/comments")
def sorsa_comments(payload: UrlIn, db: Session = Depends(get_db)):
    """直接用 Sorsa 抓评论（设置页调试用；自动抓评论主链路在 x-thread/scrape）。"""
    try:
        rows = fetch_comments(db, payload.url)
    except SorsaError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    lines = comments_to_lines(rows)
    return {"comments": lines, "raw": rows, "count": len(lines), "source": "sorsa"}
