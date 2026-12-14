"""X 帖拆解接口：读原帖、试抓评论、生成方案与帖子草稿。"""

import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import current_user
from ..models import CollectedItem, ContentSource, GeneratedPost, ThreadAnalysis
from ..serializers import item_dict, post_dict
from ..services.llm import LLMError
from ..services.sorsa import SorsaError, comments_to_lines, fetch_comments as sorsa_comments
from ..services.x_thread import (
    XThreadError,
    analyze,
    clean_comments,
    delete_record,
    fetch_replies,
    fetch_tweet,
    get_record,
    list_records,
    parse_url,
    record_dict,
    save_record,
)
from ..utils import content_hash, parse_dt, truncate

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(current_user)])


class ThreadFetchIn(BaseModel):
    url: str


class ThreadAnalyzeIn(BaseModel):
    url: str = ""
    text: str = ""
    screen_name: str = ""
    name: str = ""
    comments: str = ""
    reference: str = ""


class ThreadSaveDraftIn(BaseModel):
    """把一次拆解结果存进草稿箱。result 就是 /analyze 返回的 result。"""

    url: str = ""
    text: str = ""
    screen_name: str = ""
    name: str = ""
    comments: str = ""
    result: dict = {}
    record_id: int = 0


@router.post("/api/x-thread/fetch")
def read_thread(payload: ThreadFetchIn):
    try:
        screen_name, tweet_id = parse_url(payload.url)
        tweet = fetch_tweet(tweet_id, screen_name)
    except XThreadError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"tweet": tweet}


@router.post("/api/x-thread/replies")
def read_replies(payload: ThreadFetchIn):
    try:
        _, tweet_id = parse_url(payload.url)
    except XThreadError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    comments, reason = fetch_replies(tweet_id)
    return {"comments": comments, "error": reason, "count": len(comments)}


@router.post("/api/x-thread/scrape")
def scrape_comments(payload: ThreadFetchIn, db: Session = Depends(get_db)):
    """抓完整评论区：走 Sorsa 只读 API（纯 HTTP，不依赖浏览器登录态）。

    早期版本还有一条「借用本机浏览器 CDP + 复制 Cookie」的兜底通道，
    它需要读用户浏览器的登录态，既不可移植也有合规风险，已从开源版本移除。
    """
    try:
        parse_url(payload.url)
    except XThreadError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        rows = sorsa_comments(db, payload.url)
    except SorsaError as exc:
        raise HTTPException(status_code=400, detail=f"Sorsa：{exc}") from exc

    lines = comments_to_lines(rows)
    return {"comments": lines, "raw": rows, "count": len(lines), "source": "sorsa"}


@router.post("/api/x-thread/analyze")
def analyze_thread(payload: ThreadAnalyzeIn, db: Session = Depends(get_db)):
    text = (payload.text or "").strip()
    tweet = {
        "id": "",
        "url": payload.url,
        "text": text,
        "screen_name": payload.screen_name,
        "name": payload.name,
        "followers": 0,
        "created_at": "",
        "lang": "",
        "metrics": {},
    }
    if payload.url and not text:
        try:
            screen_name, tweet_id = parse_url(payload.url)
            tweet = fetch_tweet(tweet_id, screen_name)
        except XThreadError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not tweet.get("text", "").strip():
        raise HTTPException(status_code=400, detail="没有正文，先把链接读出来或者把帖子内容贴进来")

    comments = clean_comments(payload.comments)
    try:
        result = analyze(db, tweet, comments, payload.comments, payload.reference)
    except LLMError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # 每次拆解都留一条历史，并且把生成的帖子直接送进草稿审核，
    # 不用再点一次「存入草稿」——这一步以前最容易漏掉，结果帖子丢了
    record = save_record(db, tweet, comments, payload.comments, payload.reference, result)
    draft_payload = None
    duplicated = False
    if str(result.get("post") or "").strip():
        draft, item, duplicated = _ensure_draft(
            db,
            url=payload.url or tweet.get("url") or "",
            text=tweet.get("text") or "",
            screen_name=tweet.get("screen_name") or "",
            name=tweet.get("name") or "",
            result=result,
        )
        record.draft_id = draft.id
        record.item_id = item.id
        draft_payload = post_dict(draft, item.title)
    db.commit()
    db.refresh(record)

    return {
        "result": result,
        "tweet": tweet,
        "comments": comments,
        "record_id": record.id,
        "draft": draft_payload,
        "duplicated": duplicated,
    }


def _note_lines(title: str, values: list, numbered: bool = False) -> list[str]:
    if not values:
        return []
    lines = ["", f"{title}："]
    for index, value in enumerate(values, 1):
        lines.append(f"{index}. {value}" if numbered else f"- {value}")
    return lines


def _draft_note(result: dict) -> str:
    """把拆解结果压成一段可读记录，放进草稿的审核备注。"""
    count = result.get("comment_count") or 0
    lines = [f"【X 帖拆解记录 · 评论 {count} 条】"]
    if result.get("ask"):
        lines += ["", "他在问什么：" + str(result["ask"])]
    lines += _note_lines("已知事实", [str(x) for x in (result.get("facts") or [])])
    lines += _note_lines("评论区怎么说", [str(x) for x in (result.get("consensus") or [])])
    lines += _note_lines("吵起来的点", [str(x) for x in (result.get("disagreements") or [])])
    lines += _note_lines("坑", [str(x) for x in (result.get("traps") or [])])
    if result.get("verdict"):
        lines += ["", "结论：" + str(result["verdict"])]
    lines += _note_lines("怎么做", [str(x) for x in (result.get("steps") or [])], numbered=True)
    if result.get("cost"):
        lines += ["", "成本：" + str(result["cost"])]
    lines += _note_lines("还是会失败的地方", [str(x) for x in (result.get("risks") or [])])
    return "\n".join(lines).strip()


def _ensure_draft(
    db: Session,
    url: str,
    text: str,
    screen_name: str,
    name: str,
    result: dict,
) -> tuple[GeneratedPost, CollectedItem, bool]:
    """把拆解结果落成草稿：原帖进内容库，方案进草稿的审核备注。

    返回 (草稿, 素材, 是否已存在)。同一条内容 + 同一份草稿重复调用会返回原记录。
    """
    post_text = str(result.get("post") or "").strip()
    body = (text or "").strip()
    if not post_text:
        raise HTTPException(status_code=400, detail="这次没有生成帖子草稿，先重新生成方案再存")

    screen_name = (screen_name or "").strip()
    tweet_id = ""
    if url:
        try:
            parsed_name, parsed_id = parse_url(url)
            tweet_id = parsed_id
            screen_name = screen_name or parsed_name
        except XThreadError:
            pass

    if tweet_id:
        canonical_url = f"https://x.com/i/status/{tweet_id}"
    else:
        # 只贴了正文、没有可解析的链接时，用正文指纹做唯一标识，避免和别的帖子撞车
        canonical_url = "x-thread://" + content_hash(post_text, body)[:24]

    title_source = body or post_text
    first_line = next((line.strip() for line in title_source.splitlines() if line.strip()), "")
    fallback = f"@{screen_name} 的 X 帖子" if screen_name else "X 帖子拆解"
    title = truncate(first_line or fallback, 480)

    item = db.scalar(select(CollectedItem).where(CollectedItem.canonical_url == canonical_url))
    created_item = False
    if not item:
        source = db.scalar(select(ContentSource).where(ContentSource.source_type == "manual_x"))
        if not source:
            source = ContentSource(
                name="X 链接导入", source_type="manual_x", enabled=False, interval_minutes=60
            )
            db.add(source)
            db.flush()
        item = CollectedItem(
            source_id=source.id,
            canonical_url=canonical_url,
            title=title,
            summary=truncate(body, 4000),
            content_text=body,
            author=f"@{screen_name}" if screen_name else "",
            content_hash=content_hash(title, body),
            status="generated",
            source_meta={
                "tweet_id": tweet_id,
                "username": screen_name,
                "name": name or "",
                "url": canonical_url,
                "from": "x_thread",
            },
        )
        db.add(item)
        db.flush()
        created_item = True

    # 同一条内容、同一份草稿，重复点就返回原来那条，不重复入库
    existing = db.scalar(
        select(GeneratedPost)
        .where(GeneratedPost.item_id == item.id, GeneratedPost.content == post_text)
        .order_by(GeneratedPost.id.desc())
    )
    if existing:
        return existing, item, True

    traps = [str(x) for x in (result.get("traps") or [])]
    risks = [str(x) for x in (result.get("risks") or [])]
    draft = GeneratedPost(
        item_id=item.id,
        angle="general",
        post_type="qa",
        language="zh",
        content=post_text,
        thread_parts=[],
        source_url=canonical_url,
        model_name="x-thread",
        style_name="",
        factual_claims=[str(x) for x in (result.get("facts") or [])],
        personal_claims=[],
        suggested_takes=[str(x) for x in (result.get("consensus") or [])],
        risk_flags=[f"坑：{x}" for x in traps] + risks,
        quality_status="pending_review",
        reviewer_note=_draft_note(result),
    )
    db.add(draft)
    if not created_item and item.status in ("", "new"):
        item.status = "generated"
    db.flush()
    return draft, item, False


@router.post("/api/x-thread/save-draft")
def save_thread_draft(payload: ThreadSaveDraftIn, db: Session = Depends(get_db)):
    """手动补存：分析时已经自动存过，这个接口留给「草稿被删了要重存」的情况。"""
    draft, item, duplicated = _ensure_draft(
        db,
        url=payload.url,
        text=payload.text,
        screen_name=payload.screen_name,
        name=payload.name,
        result=payload.result or {},
    )
    if payload.record_id:
        record = db.get(ThreadAnalysis, payload.record_id)
        if record is not None:
            record.draft_id = draft.id
            record.item_id = item.id
    db.commit()
    db.refresh(draft)
    logger.info("X 帖拆解存入草稿：item=%s draft=%s", item.id, draft.id)
    return {"draft": post_dict(draft, item.title), "item_id": item.id, "duplicated": duplicated}


@router.get("/api/x-thread/records")
def get_records(limit: int = 60, keyword: str = "", db: Session = Depends(get_db)):
    """拆解历史：按时间倒序，可按标题/作者/正文搜。"""
    rows = list_records(db, limit=max(1, min(limit, 200)), keyword=keyword.strip())
    return {
        "records": [record_dict(row) for row in rows],
        "total": len(rows),
    }


@router.get("/api/x-thread/records/{record_id}")
def get_record_detail(record_id: int, db: Session = Depends(get_db)):
    """打开一条历史记录：还原原帖、评论、Tabbit 总结和整份方案。"""
    try:
        row = get_record(db, record_id)
    except XThreadError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    data = record_dict(row, with_detail=True)
    data["draft_exists"] = False
    if row.draft_id:
        draft = db.get(GeneratedPost, row.draft_id)
        data["draft_exists"] = draft is not None
        if draft is not None:
            data["draft_status"] = draft.quality_status
    return data


@router.delete("/api/x-thread/records/{record_id}")
def remove_record(record_id: int, db: Session = Depends(get_db)):
    delete_record(db, record_id)
    return {"ok": True}


@router.post("/api/x-thread/records/{record_id}/draft")
def record_to_draft(record_id: int, db: Session = Depends(get_db)):
    """从历史记录再生成一次草稿（草稿被删或当初没生成时用）。"""
    try:
        row = get_record(db, record_id)
    except XThreadError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    draft, item, duplicated = _ensure_draft(
        db,
        url=row.url,
        text=row.text,
        screen_name=row.screen_name,
        name=row.name,
        result=row.result or {},
    )
    row.draft_id = draft.id
    row.item_id = item.id
    db.commit()
    db.refresh(draft)
    return {"draft": post_dict(draft, item.title), "duplicated": duplicated}
