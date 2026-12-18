from fastapi import APIRouter, Depends, HTTPException
import logging
import re

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..deps import current_user
from ..models import CollectedItem, ContentSource, GeneratedPost, TestRecord, Topic
from ..schemas import AnalyzeBatchIn, GenerateIn, ImportXIn, RecommendIn, TestRecordIn
from ..serializers import item_dict, post_dict, test_record_dict
from ..services import x_client
from ..services.analysis import analyze_item
from ..services.generator import generate_post
from ..services.llm import LLMError
from ..services.recommend import recommend_combo
from ..services.x_client import XError
from ..utils import content_hash, parse_dt, truncate

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(current_user)])


def _item_row(db: Session, item_id: int):
    return db.execute(
        select(CollectedItem, ContentSource.name)
        .join(ContentSource, CollectedItem.source_id == ContentSource.id, isouter=True)
        .where(CollectedItem.id == item_id)
    ).first()


def _require_item(db: Session, item_id: int) -> CollectedItem:
    item = db.get(CollectedItem, item_id)
    if not item:
        raise HTTPException(status_code=404, detail="内容不存在")
    return item


@router.get("/api/items")
def list_items(
    status: str = "",
    q: str = "",
    kind: str = "",
    page: int = 1,
    page_size: int = 20,
    db: Session = Depends(get_db),
):
    page = max(1, page)
    page_size = max(1, min(100, page_size))
    stmt = select(
        CollectedItem,
        ContentSource.name,
        Topic.canonical_title,
        Topic.item_count,
        Topic.id,
    ).join(ContentSource, CollectedItem.source_id == ContentSource.id, isouter=True).join(
        Topic, CollectedItem.topic_id == Topic.id, isouter=True
    )
    if status:
        stmt = stmt.where(CollectedItem.status == status)
    if kind == "deal":
        # 线报素材：采集器写入 source_meta.kind=deal（羊毛雷达 / V2EX / TG 频道）
        stmt = stmt.where(CollectedItem.source_meta["kind"].as_string() == "deal")
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(CollectedItem.title.ilike(like), CollectedItem.summary.ilike(like)))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.execute(
        stmt.order_by(CollectedItem.id.desc()).offset((page - 1) * page_size).limit(page_size)
    ).all()
    topic_ids = [row[4] for row in rows if row[4]]
    generated_topics: set[int] = set()
    if topic_ids:
        generated_topics = {
            r[0]
            for r in db.execute(
                select(CollectedItem.topic_id)
                .join(GeneratedPost, GeneratedPost.item_id == CollectedItem.id)
                .where(CollectedItem.topic_id.in_(topic_ids))
                .distinct()
            ).all()
            if r[0]
        }
    items = [
        item_dict(item, name or "", title or "", count or 0, topic_id in generated_topics)
        for item, name, title, count, topic_id in rows
    ]
    return {"total": total, "items": items}


@router.post("/api/items/import-x")
def import_x(payload: ImportXIn, db: Session = Depends(get_db)):
    """导入一条 X 帖子，用于引用评论式二次加工。"""
    raw = (payload.url or "").strip()
    match = re.search(r"(?:x|twitter)\.com/(?:[^/]+)/status(?:es)?/(\d+)", raw)
    tweet_id = match.group(1) if match else (raw if raw.isdigit() else "")
    if not tweet_id:
        raise HTTPException(status_code=400, detail="请粘贴有效的 X 帖子链接")

    canonical_url = f"https://x.com/i/status/{tweet_id}"
    existing = db.scalar(select(CollectedItem).where(CollectedItem.canonical_url == canonical_url))
    if existing:
        row = _item_row(db, existing.id)
        return {"item": item_dict(row[0], row[1] or ""), "duplicated": True}

    try:
        tweet = x_client.fetch_tweet(db, tweet_id)
    except XError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    source = db.scalar(select(ContentSource).where(ContentSource.source_type == "manual_x"))
    if not source:
        source = ContentSource(name="X 链接导入", source_type="manual_x", enabled=False, interval_minutes=60)
        db.add(source)
        db.flush()

    text = tweet["text"].strip()
    first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    title = truncate(first_line or f"X post by @{tweet['username']}", 480)
    item = CollectedItem(
        source_id=source.id,
        canonical_url=canonical_url,
        title=title,
        summary=truncate(text, 4000),
        content_text=text,
        author=f"@{tweet['username']}" if tweet["username"] else "",
        published_at=parse_dt(tweet["created_at"]),
        content_hash=content_hash(title, text),
        status="new",
        source_meta={
            "tweet_id": tweet_id,
            "username": tweet["username"],
            "name": tweet["name"],
            "lang": tweet["lang"],
            "metrics": tweet["metrics"],
            "url": canonical_url,
        },
    )
    db.add(item)
    db.commit()
    row = _item_row(db, item.id)
    return {"item": item_dict(row[0], row[1] or ""), "duplicated": False}


@router.post("/api/items/analyze-batch")
def analyze_batch(payload: AnalyzeBatchIn, db: Session = Depends(get_db)):
    """批量分析候选内容。

    单次最多 20 条，由前端循环调用，既能显示进度，也不会让一个请求跑太久。
    单条失败只记失败数，不影响整批。
    """
    limit = max(1, min(20, payload.limit))
    stmt = select(CollectedItem)
    if payload.status == "new":
        stmt = stmt.where(CollectedItem.status == "new")
    elif payload.status == "analyzed":
        stmt = stmt.where(CollectedItem.status == "analyzed")
    # 先分析新发布的：无发布时间的排后面
    stmt = (
        stmt.order_by(
            CollectedItem.published_at.is_(None),
            CollectedItem.published_at.desc(),
            CollectedItem.id.desc(),
        )
        .limit(limit)
    )
    items = db.execute(stmt).scalars().all()

    done = 0
    failed = 0
    results: list[dict] = []
    for item in items:
        try:
            result, mode = analyze_item(db, item)
            item.score = result["total"]
            item.score_detail = result
            item.analysis_mode = mode
            if item.status == "new":
                item.status = "analyzed"
            item.last_error = ""
            db.commit()
            done += 1
            results.append({"id": item.id, "score": item.score, "mode": mode, "error": ""})
        except Exception as exc:  # 单条失败不拖累整批
            db.rollback()
            failed += 1
            logger.exception("批量分析失败 item=%s", item.id)
            results.append({"id": item.id, "score": 0, "mode": "", "error": str(exc)[:200]})

    remaining = (
        db.scalar(
            select(func.count()).select_from(CollectedItem).where(CollectedItem.status == "new")
        )
        or 0
    )
    return {"analyzed": done, "failed": failed, "remaining": remaining, "items": results}


@router.get("/api/items/{item_id}")
def get_item(item_id: int, db: Session = Depends(get_db)):
    row = _item_row(db, item_id)
    if not row:
        raise HTTPException(status_code=404, detail="内容不存在")
    item, source_name = row
    tests = db.execute(
        select(TestRecord).where(TestRecord.item_id == item_id).order_by(TestRecord.id.desc())
    ).scalars().all()
    drafts = db.execute(
        select(GeneratedPost).where(GeneratedPost.item_id == item_id).order_by(GeneratedPost.id.desc())
    ).scalars().all()
    return {
        **item_dict(item, source_name or ""),
        "test_records": [test_record_dict(t) for t in tests],
        "drafts": [post_dict(d, item.title) for d in drafts],
    }


@router.post("/api/items/{item_id}/ignore")
def ignore_item(item_id: int, db: Session = Depends(get_db)):
    item = _require_item(db, item_id)
    item.status = "ignored"
    db.commit()
    return {"ok": True}


@router.post("/api/items/{item_id}/analyze")
def analyze(item_id: int, db: Session = Depends(get_db)):
    item = _require_item(db, item_id)
    result, mode = analyze_item(db, item)
    item.score = result["total"]
    item.score_detail = result
    item.analysis_mode = mode
    if item.status == "new":
        item.status = "analyzed"
    item.last_error = ""
    db.commit()
    row = _item_row(db, item_id)
    item, source_name = row
    return item_dict(item, source_name or "")


@router.post("/api/items/{item_id}/recommend")
def recommend_item(item_id: int, payload: RecommendIn, db: Session = Depends(get_db)):
    item = _require_item(db, item_id)
    try:
        return recommend_combo(db, item, refresh=payload.refresh)
    except LLMError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/api/items/{item_id}/generate")
def generate(item_id: int, payload: GenerateIn, db: Session = Depends(get_db)):
    item = _require_item(db, item_id)
    if not item.summary and not item.title:
        raise HTTPException(status_code=400, detail="内容为空，无法生成")
    test_record = None
    if payload.test_record_id:
        test_record = db.get(TestRecord, payload.test_record_id)
        if not test_record or test_record.item_id != item_id:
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

    post = GeneratedPost(
        item_id=item.id,
        angle=payload.angle,
        post_type=data["post_type"],
        language=payload.language,
        content=data["content"],
        thread_parts=data["thread_parts"],
        source_url=item.canonical_url,
        model_name=settings.llm_model,
        style_id=data.get("style_id"),
        style_name=data.get("style_name") or "",
        factual_claims=data["factual_claims"],
        personal_claims=data["personal_claims"],
        suggested_takes=data["suggested_takes"],
        risk_flags=data["risk_flags"],
        quality_status="pending_review",
    )
    db.add(post)
    item.status = "generated"
    db.commit()
    return post_dict(post, item.title)


@router.get("/api/items/{item_id}/test-records")
def list_test_records(item_id: int, db: Session = Depends(get_db)):
    rows = db.execute(
        select(TestRecord).where(TestRecord.item_id == item_id).order_by(TestRecord.id.desc())
    ).scalars().all()
    return {"items": [test_record_dict(r) for r in rows]}


@router.post("/api/items/{item_id}/test-records")
def create_test_record(item_id: int, payload: TestRecordIn, db: Session = Depends(get_db)):
    _require_item(db, item_id)
    row = TestRecord(item_id=item_id, **payload.model_dump())
    db.add(row)
    db.commit()
    return test_record_dict(row)


@router.delete("/api/test-records/{record_id}")
def delete_test_record(record_id: int, db: Session = Depends(get_db)):
    row = db.get(TestRecord, record_id)
    if not row:
        raise HTTPException(status_code=404, detail="记录不存在")
    db.delete(row)
    db.commit()
    return {"ok": True}
