from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import current_user
from ..models import ExperienceEntry
from ..schemas import ExperienceIn
from ..serializers import experience_dict

router = APIRouter(dependencies=[Depends(current_user)])


@router.get("/api/experience")
def list_experience(q: str = "", db: Session = Depends(get_db)):
    stmt = select(ExperienceEntry)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(
            or_(
                ExperienceEntry.title.ilike(like),
                ExperienceEntry.snippet.ilike(like),
                ExperienceEntry.category.ilike(like),
            )
        )
    rows = db.execute(stmt.order_by(ExperienceEntry.id.desc())).scalars().all()
    return {"items": [experience_dict(row) for row in rows]}


@router.post("/api/experience")
def create_experience(payload: ExperienceIn, db: Session = Depends(get_db)):
    row = ExperienceEntry(**payload.model_dump())
    db.add(row)
    db.commit()
    return experience_dict(row)


@router.put("/api/experience/{entry_id}")
def update_experience(entry_id: int, payload: ExperienceIn, db: Session = Depends(get_db)):
    row = db.get(ExperienceEntry, entry_id)
    if not row:
        raise HTTPException(status_code=404, detail="素材不存在")
    for key, value in payload.model_dump().items():
        setattr(row, key, value)
    db.commit()
    return experience_dict(row)


@router.delete("/api/experience/{entry_id}")
def delete_experience(entry_id: int, db: Session = Depends(get_db)):
    row = db.get(ExperienceEntry, entry_id)
    if not row:
        raise HTTPException(status_code=404, detail="素材不存在")
    db.delete(row)
    db.commit()
    return {"ok": True}
