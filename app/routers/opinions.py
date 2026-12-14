"""观点素材：一句观察扩写短评，或扫描社区抱怨作为观点种子。"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..deps import current_user
from ..models import CollectedItem, GeneratedPost, StyleProfile
from ..schemas import ComplaintScanIn, OpinionExpandIn, OpinionSaveIn
from ..serializers import post_dict
from ..services.llm import LLMError
from ..services.opinions import create_seed_item, expand_opinion, scan_complaints

router = APIRouter(dependencies=[Depends(current_user)])


def _x_length(text: str) -> int:
    return sum(2 if ord(char) >= 0x2E80 else 1 for char in text)


@router.post("/api/opinions/expand")
def expand(payload: OpinionExpandIn, db: Session = Depends(get_db)):
    text = (payload.text or "").strip()
    if len(text) < 10:
        raise HTTPException(status_code=400, detail="请至少写一句完整的观察或痛点")
    try:
        posts = expand_opinion(db, text, payload.language, payload.style_id, payload.count)
    except LLMError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    item = create_seed_item(db, text)
    return {
        "item_id": item.id,
        "seed": item.title,
        "posts": [{"content": content, "length": _x_length(content)} for content in posts],
    }


@router.post("/api/opinions/save")
def save(payload: OpinionSaveIn, db: Session = Depends(get_db)):
    item = db.get(CollectedItem, payload.item_id)
    if not item:
        raise HTTPException(status_code=404, detail="观点素材不存在，请重新生成")
    content = (payload.content or "").strip()
    if not content:
        raise HTTPException(status_code=400, detail="短评内容为空")

    style = db.get(StyleProfile, payload.style_id) if payload.style_id else None
    if style and not style.enabled:
        style = None
    risk_flags = []
    if _x_length(content) > 280:
        risk_flags.append("over_280_chars: 正文可能超过普通账号字数限制，请确认账号权限")

    post = GeneratedPost(
        item_id=item.id,
        angle="general",
        post_type="opinion_take",
        language=payload.language,
        content=content,
        thread_parts=[],
        source_url=item.canonical_url,
        model_name=settings.llm_model,
        style_id=style.id if style else None,
        style_name=style.name if style else "",
        factual_claims=[item.summary[:300]] if item.summary else [],
        personal_claims=[],
        suggested_takes=[],
        risk_flags=risk_flags,
        quality_status="pending_review",
    )
    db.add(post)
    db.commit()
    db.refresh(post)
    return post_dict(post, item.title)


@router.post("/api/opinions/complaints")
def complaints(payload: ComplaintScanIn, db: Session = Depends(get_db)):
    try:
        items = scan_complaints(db, payload.days, payload.limit)
    except LLMError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"items": items}
