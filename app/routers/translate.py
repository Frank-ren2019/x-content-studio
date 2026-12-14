"""译文接口：按需翻译英文标题 / 摘要 / 仓库描述，结果缓存到数据库。

默认走免费通道（Bing + MyMemory），不消耗模型额度；在设置里可切回大模型。
"""

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import current_user
from ..models import CollectedItem, GitHubRepo, Topic
from ..services.llm import LLMError
from ..services.translate import (
    PROVIDERS,
    SUMMARY_LIMIT,
    TranslateError,
    get_provider,
    needs_translation,
    translate_texts,
)

router = APIRouter(dependencies=[Depends(current_user)])

MAX_IDS = 30
FREE_SUMMARY_LIMIT = 2000  # 免费通道单条可承受更长文本
ERRORS = (LLMError, TranslateError)


class TranslateIn(BaseModel):
    target: str
    ids: list[int] = []
    with_summary: bool = False
    force: bool = False
    provider: str | None = None


def _result(rows: list[tuple[int, str, str]]) -> dict:
    """rows: [(id, 字段, 译文)]，输出 {id: {字段: 译文}}。"""
    data: dict[str, dict] = {}
    for row_id, key, value in rows:
        data.setdefault(str(row_id), {})[key] = value
    return data


@router.post("/api/translate")
def translate(payload: TranslateIn, db: Session = Depends(get_db)):
    ids = [int(i) for i in payload.ids[:MAX_IDS]]
    provider = payload.provider if payload.provider in PROVIDERS else get_provider(db)
    if not ids:
        return {"map": {}, "translated": 0, "error": "", "provider": provider}

    error = ""
    translated = 0
    output: list[tuple[int, str, str]] = []

    if payload.target == "items":
        rows = db.execute(select(CollectedItem).where(CollectedItem.id.in_(ids))).scalars().all()
        limit = SUMMARY_LIMIT if provider == "llm" else FREE_SUMMARY_LIMIT
        jobs: list[tuple[CollectedItem, str, str]] = []
        for row in rows:
            if needs_translation(row.title) and (payload.force or not (row.title_zh or "").strip()):
                jobs.append((row, "title_zh", row.title))
            if (
                payload.with_summary
                and needs_translation(row.summary)
                and (payload.force or not (row.summary_zh or "").strip())
            ):
                jobs.append((row, "summary_zh", row.summary[:limit]))
        try:
            if jobs:
                texts = translate_texts(db, [text for _, _, text in jobs], provider)
                for (row, field, _), text in zip(jobs, texts):
                    if not text:
                        continue
                    if field == "title_zh":
                        row.title_zh = text[:500]
                    else:
                        row.summary_zh = text
                    translated += 1
                    output.append((row.id, field, getattr(row, field)))
        except ERRORS as exc:
            error = str(exc)
        db.commit()

    elif payload.target == "topics":
        rows = db.execute(select(Topic).where(Topic.id.in_(ids))).scalars().all()
        pending = [
            row
            for row in rows
            if needs_translation(row.canonical_title) and (payload.force or not (row.title_zh or "").strip())
        ]
        try:
            if pending:
                for row, text in zip(pending, translate_texts(db, [row.canonical_title for row in pending], provider)):
                    if not text:
                        continue
                    row.title_zh = text[:500]
                    translated += 1
                    output.append((row.id, "title_zh", row.title_zh))
        except ERRORS as exc:
            error = str(exc)
        db.commit()

    elif payload.target == "github":
        rows = db.execute(select(GitHubRepo).where(GitHubRepo.repo_id.in_(ids))).scalars().all()
        pending = [
            row
            for row in rows
            if needs_translation(row.description) and (payload.force or not (row.description_zh or "").strip())
        ]
        try:
            if pending:
                for row, text in zip(pending, translate_texts(db, [row.description for row in pending], provider)):
                    if not text:
                        continue
                    row.description_zh = text
                    translated += 1
                    output.append((row.repo_id, "description_zh", row.description_zh))
        except ERRORS as exc:
            error = str(exc)
        db.commit()
    else:
        return {"map": {}, "translated": 0, "error": "不支持的目标类型", "provider": provider}

    return {"map": _result(output), "translated": translated, "error": error, "provider": provider}
