"""Tabbit 面板读取接口：拿会话里的模型总结，补上本机抓不到的评论区信息。"""

import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import current_user
from ..services.app_settings import mask_secret
from ..services.tabbit import TabbitError, fetch_room, get_token, parse_room_id, pick_summary, save_token

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(current_user)])


class RoomIn(BaseModel):
    input: str


class TokenIn(BaseModel):
    token: str = ""


@router.get("/api/tabbit/status")
def tabbit_status(db: Session = Depends(get_db)):
    token = get_token(db)
    return {"configured": bool(token), "token_masked": mask_secret(token)}


@router.put("/api/tabbit/token")
def save_tabbit_token(payload: TokenIn, db: Session = Depends(get_db)):
    save_token(db, payload.token)
    token = get_token(db)
    return {"configured": bool(token), "token_masked": mask_secret(token)}


@router.post("/api/tabbit/room")
def read_room(payload: RoomIn, db: Session = Depends(get_db)):
    try:
        room_id = parse_room_id(payload.input)
        messages = fetch_room(room_id, get_token(db))
        picked = pick_summary(messages)
    except TabbitError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"room_id": room_id, **picked, "messages": messages}
