import re

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import current_user
from ..models import StyleProfile
from ..schemas import StyleAnalyzeIn, StyleIn
from ..services import x_client
from ..services.llm import chat_json
from ..utils import truncate

router = APIRouter(dependencies=[Depends(current_user)])

ANALYZE_SYSTEM = """你在为一套 X 内容生成工具整理「文风模板」。
用户会给一段别人的 X 帖子作为示例，请提取可复用的写作风格，不要复述具体事实。
只返回 JSON 对象，字段：
name：不超过 12 个字的中文风格名，例如「清单体口语风」；
description：200-400 字的中文说明，必须覆盖：
1) 口吻与人称（第一人称/对读者说话/是否口语）；
2) 开头钩子写法；
3) 正文结构（分段、编号、箭头、对比写法）；
4) emoji 使用习惯（位置、密度、是否用数字 emoji）；
5) 句子长度和节奏；
6) 结尾行动号召或收束方式；
7) 不适合照搬的内容（事实、品牌、数字必须来自素材，不能凭空编）。
description 写成可直接作为写作指令的句子。"""


def style_dict(row: StyleProfile) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "description": row.description,
        "sample_text": row.sample_text,
        "source_url": row.source_url,
        "enabled": row.enabled,
        "created_at": row.created_at.isoformat() + "Z" if row.created_at else None,
        "updated_at": row.updated_at.isoformat() + "Z" if row.updated_at else None,
    }


def _extract_tweet_id(url: str) -> str:
    match = re.search(r"/status/(\d+)", url or "")
    if match:
        return match.group(1)
    return url.strip() if (url or "").strip().isdigit() else ""


@router.get("/api/styles")
def list_styles(q: str = "", db: Session = Depends(get_db)):
    stmt = select(StyleProfile)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(StyleProfile.name.ilike(like), StyleProfile.description.ilike(like)))
    rows = db.execute(stmt.order_by(StyleProfile.id.desc())).scalars().all()
    return {"items": [style_dict(row) for row in rows]}


@router.post("/api/styles")
def create_style(payload: StyleIn, db: Session = Depends(get_db)):
    data = payload.model_dump()
    data["name"] = data["name"].strip()
    if not data["name"]:
        raise HTTPException(400, "风格名称不能为空")
    row = StyleProfile(**data)
    db.add(row)
    db.commit()
    db.refresh(row)
    return style_dict(row)


@router.put("/api/styles/{style_id}")
def update_style(style_id: int, payload: StyleIn, db: Session = Depends(get_db)):
    row = db.get(StyleProfile, style_id)
    if not row:
        raise HTTPException(404, "风格不存在")
    data = payload.model_dump()
    data["name"] = data["name"].strip()
    if not data["name"]:
        raise HTTPException(400, "风格名称不能为空")
    for key, value in data.items():
        setattr(row, key, value)
    db.commit()
    db.refresh(row)
    return style_dict(row)


@router.delete("/api/styles/{style_id}")
def delete_style(style_id: int, db: Session = Depends(get_db)):
    row = db.get(StyleProfile, style_id)
    if not row:
        raise HTTPException(404, "风格不存在")
    db.delete(row)
    db.commit()
    return {"ok": True}


@router.post("/api/styles/analyze")
def analyze_style(payload: StyleAnalyzeIn, db: Session = Depends(get_db)):
    text = (payload.text or "").strip()
    url = (payload.url or "").strip()
    if not text and url:
        tweet_id = _extract_tweet_id(url)
        if not tweet_id:
            raise HTTPException(400, "无法识别 X 链接，请直接粘贴帖子文字")
        try:
            tweet = x_client.fetch_tweet(db, tweet_id)
        except Exception as exc:
            raise HTTPException(400, f"读取 X 原帖失败（可能需要 API 额度）：{exc}")
        text = (tweet.get("text") or "").strip()
        if not text:
            raise HTTPException(400, "原帖正文为空，请直接粘贴帖子文字")
    if len(text) < 20:
        raise HTTPException(400, "示例内容太短，请至少粘贴一段完整帖子")

    data = chat_json(
        db,
        ANALYZE_SYSTEM,
        f"示例帖子：\n{truncate(text, 3000)}\n\nReturn only the JSON object.",
        temperature=0.3,
    )
    name = str(data.get("name") or "").strip()[:30]
    description = str(data.get("description") or "").strip()
    if not description:
        raise HTTPException(500, "模型没有返回风格说明，请重试")
    return {
        "name": name or "未命名风格",
        "description": description,
        "sample_text": truncate(text, 3000),
        "source_url": url,
    }
