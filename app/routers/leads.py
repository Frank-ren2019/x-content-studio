"""需求线索：把社区里明确的自动化 / 采集 / API 集成需求单独列出来。"""

from fastapi import APIRouter, Depends, Query
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import current_user
from ..models import CollectedItem, ContentSource
from ..serializers import item_dict

router = APIRouter(dependencies=[Depends(current_user)])


@router.get("/api/leads")
def list_leads(
    min_signal: int = Query(default=50, ge=0, le=100),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    rows = db.execute(
        select(CollectedItem, ContentSource.name)
        .join(ContentSource, ContentSource.id == CollectedItem.source_id)
        .where(CollectedItem.business_signal >= min_signal)
        .where(CollectedItem.status != "ignored")
        .order_by(desc(CollectedItem.business_signal), desc(CollectedItem.published_at), desc(CollectedItem.id))
        .limit(limit)
    ).all()
    return {
        "items": [item_dict(item, source_name) for item, source_name in rows],
        "total": len(rows),
        "min_signal": min_signal,
    }
