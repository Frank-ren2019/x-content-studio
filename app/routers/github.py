from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import current_user
from ..models import GitHubRepo
from ..services import github_trends
from ..services.analysis import analyze_item
from ..serializers import item_dict

router = APIRouter(dependencies=[Depends(current_user)])


@router.get("/api/github/trends")
def trends(
    window: str = Query(default="7d", pattern="^(24h|7d|30d|month|trending|rising|new|practical)$"),
    limit: int = 30,
    q: str = "",
    language: str = "",
    include_archived: bool = False,
    max_age_days: int = 730,
    db: Session = Depends(get_db),
):
    return github_trends.list_trends(
        db,
        window=window,
        limit=max(1, min(100, limit)),
        q=q.strip(),
        language=language.strip(),
        include_archived=include_archived,
        max_age_days=max(0, min(3650, max_age_days)),
    )


@router.get("/api/github/status")
def status(db: Session = Depends(get_db)):
    return github_trends.get_status(db)


@router.post("/api/github/collect")
def collect(db: Session = Depends(get_db)):
    return github_trends.discover(db)


@router.post("/api/github/practical/seed")
def seed_practical(db: Session = Depends(get_db)):
    """导入一批已验证的实用资源标杆仓库并打标。"""
    return github_trends.seed_practical(db)


@router.post("/api/github/practical/enrich")
def enrich_practical(limit: int = 60, db: Session = Depends(get_db)):
    """用 README 重新评估已有仓库的实用性标签。"""
    return github_trends.enrich_practical(db, limit=max(1, min(200, limit)))


@router.post("/api/github/repos/{repo_id}/import")
def import_repo(repo_id: int, db: Session = Depends(get_db)):
    repo = db.get(GitHubRepo, repo_id)
    if not repo:
        raise HTTPException(status_code=404, detail="项目不存在")
    item, duplicated = github_trends.import_to_pool(db, repo)
    if not duplicated:
        try:
            result, mode = analyze_item(db, item)
            item.score = result["total"]
            item.score_detail = result
            item.analysis_mode = mode
            if item.status == "new":
                item.status = "analyzed"
            db.commit()
        except Exception:  # 评分失败不影响导入
            db.rollback()
    return {"item": item_dict(item, "GitHub 增长榜"), "duplicated": duplicated}
