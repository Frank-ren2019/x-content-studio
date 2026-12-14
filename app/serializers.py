from .models import CollectedItem, ContentSource, ExperienceEntry, GeneratedPost, PublishTask, TestRecord
from .utils import iso


def source_dict(row: ContentSource) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "source_type": row.source_type,
        "url": row.url,
        "config": row.config or {},
        "enabled": row.enabled,
        "interval_minutes": row.interval_minutes,
        "last_run_at": iso(row.last_run_at),
        "last_error": row.last_error,
    }


def item_dict(
    row: CollectedItem,
    source_name: str = "",
    topic_title: str = "",
    topic_item_count: int = 0,
    topic_generated: bool = False,
) -> dict:
    return {
        "id": row.id,
        "source_id": row.source_id,
        "source_name": source_name,
        "topic_id": row.topic_id,
        "topic_title": topic_title,
        "topic_item_count": topic_item_count,
        "topic_generated": topic_generated,
        "canonical_url": row.canonical_url,
        "title": row.title,
        "title_zh": row.title_zh or "",
        "summary": row.summary,
        "summary_zh": row.summary_zh or "",
        "author": row.author,
        "published_at": iso(row.published_at),
        "fetched_at": iso(row.fetched_at),
        "status": row.status,
        "score": row.score,
        "score_detail": row.score_detail or {},
        "business_signal": row.business_signal or 0,
        "business_type": row.business_type or "",
        "business_need": row.business_need or "",
        "source_meta": row.source_meta or {},
        "analysis_mode": row.analysis_mode,
        "last_error": row.last_error,
    }


def post_dict(row: GeneratedPost, item_title: str = "", scheduled_at: str | None = None, task_status: str = "") -> dict:
    return {
        "id": row.id,
        "item_id": row.item_id,
        "item_title": item_title,
        "angle": row.angle,
        "post_type": row.post_type,
        "language": row.language or "en",
        "content": row.content,
        "thread_parts": row.thread_parts or [],
        "source_url": row.source_url,
        "model_name": row.model_name,
        "style_id": row.style_id,
        "style_name": row.style_name,
        "factual_claims": row.factual_claims or [],
        "personal_claims": row.personal_claims or [],
        "suggested_takes": row.suggested_takes or [],
        "risk_flags": row.risk_flags or [],
        "quality_status": row.quality_status,
        "reviewer_note": row.reviewer_note,
        "created_at": iso(row.created_at),
        "updated_at": iso(row.updated_at),
        "scheduled_at": scheduled_at,
        "task_status": task_status,
    }


def task_dict(row: PublishTask, post_preview: str = "") -> dict:
    return {
        "id": row.id,
        "post_id": row.post_id,
        "post_preview": post_preview,
        "scheduled_at": iso(row.scheduled_at),
        "status": row.status,
        "external_post_id": row.external_post_id,
        "external_ids": row.external_ids or [],
        "retry_count": row.retry_count,
        "error_message": row.error_message,
        "published_at": iso(row.published_at),
    }


def experience_dict(row: ExperienceEntry) -> dict:
    return {
        "id": row.id,
        "category": row.category,
        "title": row.title,
        "context": row.context,
        "what_i_did": row.what_i_did,
        "result": row.result,
        "limitation": row.limitation,
        "snippet": row.snippet,
        "tags": row.tags or [],
        "enabled": row.enabled,
        "created_at": iso(row.created_at),
    }


def test_record_dict(row: TestRecord) -> dict:
    return {
        "id": row.id,
        "item_id": row.item_id,
        "tool_name": row.tool_name,
        "task": row.task,
        "setup_minutes": row.setup_minutes,
        "steps": row.steps,
        "output_quality": row.output_quality,
        "failure_modes": row.failure_modes,
        "cost": row.cost,
        "verdict": row.verdict,
        "created_at": iso(row.created_at),
    }
