"""GitHub 项目发现与 Star 增长计算。

口径说明：
- 增长榜 = 当前 Star 与目标窗口起点之前最近一次快照的差值；
- 没有足够历史快照时标记 insufficient_history，不伪造增量；
- 月榜默认按自然月起点的快照计算。
"""

import base64
import html
import logging
import re
from datetime import datetime, timedelta

import httpx
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..models import GitHubRepo, GitHubStarSnapshot, utcnow
from ..utils import parse_dt
from .app_settings import get_github_token
from .store import get_setting, set_setting

logger = logging.getLogger(__name__)

API_BASE = "https://api.github.com"
SNAPSHOT_MIN_GAP = timedelta(minutes=50)
CANDIDATE_DAYS = 45
MAX_CANDIDATES = 400
# 新项目飙升榜只看最近 120 天创建的项目，避免几年前的老项目霸榜
RISING_DAYS = 120

# 实用资源标签：看「能不能直接用」而不是只看 Star 热度
PRACTICAL_TAG = "实用资源"
PRACTICAL_THRESHOLD = 35

KEYWORD_WEIGHTS = {
    "awesome": 12, "curated": 10, "free": 10, "api": 8, "apis": 8,
    "resource": 10, "resources": 10, "list": 5, "catalog": 9, "directory": 9,
    "guide": 8, "handbook": 8, "examples": 6, "example": 5,
    "tool": 6, "tools": 6, "utility": 6, "utilities": 6,
    "cli": 5, "sdk": 6, "gateway": 7, "router": 7, "fallback": 6,
    "no card": 8, "no key": 8, "self-host": 7, "self hosted": 7,
    "openai compatible": 8, "anthropic compatible": 8,
    "rate limit": 6, "base url": 6, "dataset": 6, "datasets": 6,
    "starter": 5, "template": 5, "cheat sheet": 6, "playbook": 5,
    "reference": 5,
}

README_SIGNALS = [
    (r"```", 6, "可复制代码"),
    (r"\|.*\|", 4, "结构化表格"),
    (r"https?://", 4, "外部资源链接"),
    (r"quick\s*start|getting started|安装|使用", 5, "上手说明"),
    (r"rate limit|限额|免费额度", 6, "额度/限制"),
    (r"base.?url|base_url|endpoint|model id|模型 id", 6, "接入参数"),
    (r"no credit card|无需信用卡|no card|without card", 8, "免信用卡"),
    (r"self.?host|本地部署|自建", 5, "自建/本地"),
    (r"openai.?compatible|anthropic.?compatible", 7, "兼容主流 API"),
    (r"failover|备用|轮换", 5, "容灾/轮换"),
]

# 首批种子：以 awesome-free-ai-apis 为标杆，覆盖免费 API 目录、指南、网关与本地运行器
PRACTICAL_SEED_REPOS = [
    "RitOnchain/awesome-free-ai-apis",
    "open-free-llm-api/awesome-freellm-apis",
    "nejib1/Free-LLM",
    "12britz/awesome-free-models",
    "zebbern/no-cost-ai",
    "zukixa/cool-ai-stuff",
    "ShaikhWarsi/free-ai-tools",
    "CelaDaniel/free-ai-resources-x",
    "public-apis/public-apis",
    "awesomedata/awesome-public-datasets",
    "panxunying/ai-coding-welfare",
    "Arthur-Ficial/apfel",
    "Hannibal046/Awesome-LLM",
    "dair-ai/Prompt-Engineering-Guide",
    "BerriAI/litellm",
    "RockChinQ/free-one-api",
    "f/awesome-chatgpt-prompts",
    "ollama/ollama",
]

# 按主题轮换查询，避免一次消耗过多 Search 额度
TOPIC_GROUPS = [
    "ai-agent",
    "llm",
    "mcp",
    "ai-coding",
    "automation",
    "web-scraping",
    "rag",
    "self-hosted",
    "developer-tools",
    "fastapi",
]

WINDOW_DELTAS = {
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
}


def _headers(token: str) -> dict:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "x-content-studio",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _month_start(now: datetime) -> datetime:
    return datetime(now.year, now.month, 1)


def _remaining(resp: httpx.Response) -> int | None:
    value = resp.headers.get("x-ratelimit-remaining")
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _keyword_hits(text: str) -> tuple[int, list[str]]:
    low = text.lower()
    hits = [(kw, weight) for kw, weight in KEYWORD_WEIGHTS.items() if kw in low]
    hits.sort(key=lambda pair: -pair[1])
    return min(sum(weight for _, weight in hits[:8]), 55), [kw for kw, _ in hits[:8]]


def score_practical(repo: GitHubRepo, readme: str = "") -> tuple[int, str, list[str]]:
    """给仓库打「实用资源」分，强调可直接使用而不是 Star 数量。"""
    score = 0
    reasons: list[str] = []

    base_text = " ".join(
        [repo.full_name or "", repo.description or "", " ".join(repo.topics or [])]
    )
    kw_score, kw_hits = _keyword_hits(base_text)
    score += kw_score
    if kw_hits:
        reasons.append("关键词：" + "/".join(kw_hits[:5]))

    if readme:
        readme_score = 0
        readme_hits: list[str] = []
        for pattern, weight, label in README_SIGNALS:
            if re.search(pattern, readme, re.I):
                readme_score += weight
                readme_hits.append(label)
        score += min(readme_score, 45)
        if readme_hits:
            reasons.append("README：" + "/".join(readme_hits[:4]))
        links = len(re.findall(r"https?://", readme))
        if links >= 30:
            score += 6
            reasons.append(f"资源链接 {links}+")
        if len(readme) > 4000:
            score += 5
            reasons.append("文档详尽")

    if repo.pushed_at:
        days = (utcnow() - repo.pushed_at).days
        if days <= 90:
            score += 8
            reasons.append("近期维护")
        elif days <= 180:
            score += 4
    if repo.license_spdx:
        score += 3
    if len(repo.topics or []) >= 5:
        score += 3
        reasons.append("主题完整")

    score = max(0, min(100, score))
    return score, (PRACTICAL_TAG if score >= PRACTICAL_THRESHOLD else ""), reasons[:8]


def apply_practical(db: Session, repo: GitHubRepo, readme: str = "") -> GitHubRepo:
    score, tag, reasons = score_practical(repo, readme)
    repo.practical_score = score
    repo.practical_tag = tag
    repo.practical_reasons = reasons
    repo.practical_scored_at = utcnow()
    return repo


def _upsert_repo(db: Session, row: dict, query: str) -> tuple[GitHubRepo, bool]:
    repo_id = int(row["id"])
    repo = db.get(GitHubRepo, repo_id)
    created = False
    if not repo:
        repo = GitHubRepo(repo_id=repo_id, html_url=row.get("html_url") or "")
        db.add(repo)
        created = True

    license_info = row.get("license") or {}
    repo.full_name = row.get("full_name") or repo.full_name or ""
    repo.owner_login = (row.get("owner") or {}).get("login") or repo.owner_login or ""
    repo.name = row.get("name") or repo.name or ""
    repo.html_url = row.get("html_url") or repo.html_url
    repo.description = row.get("description") or ""
    repo.language = row.get("language") or ""
    repo.topics = row.get("topics") or []
    repo.license_spdx = (license_info.get("spdx_id") or "") if isinstance(license_info, dict) else ""
    repo.stars = int(row.get("stargazers_count") or 0)
    repo.forks = int(row.get("forks_count") or 0)
    repo.open_issues = int(row.get("open_issues_count") or 0)
    repo.archived = bool(row.get("archived"))
    repo.created_at = parse_dt(row.get("created_at"))
    repo.pushed_at = parse_dt(row.get("pushed_at"))
    repo.discovery_query = query[:200]
    repo.last_seen_at = utcnow()
    if not repo.practical_scored_at:
        apply_practical(db, repo, "")
    return repo, created


def _add_snapshot(db: Session, repo: GitHubRepo, now: datetime) -> bool:
    if repo.last_snapshot_at and now - repo.last_snapshot_at < SNAPSHOT_MIN_GAP:
        return False
    db.add(GitHubStarSnapshot(repo_id=repo.repo_id, stars=repo.stars, forks=repo.forks, captured_at=now))
    repo.last_snapshot_at = now
    return True


def _build_queries(db: Session, now: datetime) -> list[tuple[str, str]]:
    cursor = int(get_setting(db, "github_query_cursor") or "0")
    month = _month_start(now).date().isoformat()
    recent = (now - timedelta(days=90)).date().isoformat()
    active = (now - timedelta(days=14)).date().isoformat()

    picks = [TOPIC_GROUPS[(cursor + i) % len(TOPIC_GROUPS)] for i in range(3)]
    queries = [
        (topic, f"topic:{topic} created:>={recent} stars:>=10 archived:false") for topic in picks[:2]
    ]
    queries.append(
        (picks[2], f"topic:{picks[2]} pushed:>={active} stars:>=200 archived:false")
    )
    # 单独覆盖本月新项目，保证“新建项目榜”有数据
    newest = TOPIC_GROUPS[(cursor + 3) % len(TOPIC_GROUPS)]
    queries.append((newest, f"topic:{newest} created:>={month} stars:>=2 archived:false"))
    # 再补一个长期热门主题，保证增长榜候选池稳定
    evergreen = TOPIC_GROUPS[(cursor + 4) % len(TOPIC_GROUPS)]
    queries.append((evergreen, f"topic:{evergreen} stars:>=300 archived:false"))
    # 跨主题搜最近 120 天创建的爆发项目，避免榜单被几年前的老项目占满
    young = (now - timedelta(days=RISING_DAYS)).date().isoformat()
    queries.append(("young", f"created:>={young} stars:>=80 archived:false"))
    # 每轮固定补一组「实用资源」搜索，不跟热门主题抢额度
    p_cursor = int(get_setting(db, "github_practical_cursor") or "0")
    p_recent = (now - timedelta(days=180)).date().isoformat()
    practical_queries = [
        f"awesome ai in:name,description pushed:>={p_recent} stars:>=20 archived:false",
        f"free api in:name,description pushed:>={p_recent} stars:>=10 archived:false",
        f"awesome tools in:name,description pushed:>={p_recent} stars:>=20 archived:false",
        f"resources guide in:name,description pushed:>={p_recent} stars:>=20 archived:false",
    ]
    queries.append(("practical", practical_queries[p_cursor % len(practical_queries)]))
    set_setting(db, "github_practical_cursor", str(p_cursor + 1))
    set_setting(db, "github_query_cursor", str((cursor + 5) % len(TOPIC_GROUPS)))
    return queries


def discover(db: Session, per_page: int = 30) -> dict:
    """执行一组轮换搜索，更新仓库元数据并写入 Star 快照。"""
    token = get_github_token(db)
    now = utcnow()
    stats = {
        "queries": 0,
        "fetched": 0,
        "new_repos": 0,
        "updated": 0,
        "snapshots": 0,
        "errors": [],
        "token_configured": bool(token),
        "rate_remaining": None,
    }
    seen: set[int] = set()
    headers = _headers(token)
    try:
        with httpx.Client(timeout=30, headers=headers) as client:
            for topic, query in _build_queries(db, now):
                if stats["rate_remaining"] is not None and stats["rate_remaining"] <= 1:
                    stats["errors"].append("Search 额度不足，本轮提前停止")
                    break
                resp = client.get(
                    f"{API_BASE}/search/repositories",
                    params={
                        "q": query,
                        "sort": "stars",
                        "order": "desc",
                        # 新项目查询多取一些，避免只看到头部大项目，遗漏快速上升的小项目
                        "per_page": 100 if topic in ("young", "practical") else per_page,
                    },
                )
                stats["queries"] += 1
                remaining = _remaining(resp)
                if remaining is not None:
                    stats["rate_remaining"] = remaining
                if resp.status_code in (403, 429):
                    stats["errors"].append(f"{topic}: 触发限流 HTTP {resp.status_code}")
                    break
                if resp.status_code != 200:
                    stats["errors"].append(f"{topic}: HTTP {resp.status_code}")
                    continue
                payload = resp.json()
                rows = payload.get("items") or []
                stats["fetched"] += len(rows)
                for row in rows:
                    repo_id = int(row.get("id") or 0)
                    if not repo_id:
                        continue
                    repo, created = _upsert_repo(db, row, query)
                    stats["new_repos" if created else "updated"] += 1
                    if repo_id not in seen:
                        if _add_snapshot(db, repo, now):
                            stats["snapshots"] += 1
                        seen.add(repo_id)
                db.commit()
    except Exception as exc:  # 网络异常要落库供后台查看
        db.rollback()
        logger.exception("GitHub 采集失败")
        stats["errors"].append(f"{type(exc).__name__}: {exc}")

    # Search 额度和 Trending 页面相互独立，Trending 抓取失败不影响上面的结果
    trending = discover_trending(db)
    stats["trending"] = trending
    stats["errors"].extend(trending["errors"])

    # 用 README 重新校准实用资源标签，失败只记提示，不影响采集结果
    try:
        stats["practical"] = enrich_practical(db, limit=20)
    except Exception as exc:  # README 抓取是加分项
        logger.info("实用资源评分失败: %s", exc)
        stats["errors"].append(f"实用资源评分: {type(exc).__name__}")
        db.rollback()

    set_setting(db, "github_last_collect_at", now.isoformat() + "Z")
    set_setting(db, "github_last_error", "; ".join(stats["errors"])[:1000])
    db.commit()
    logger.info("GitHub 采集完成: %s", stats)
    return stats


def enrich_practical(db: Session, limit: int = 40, full_name: str | None = None) -> dict:
    """用 README 给候选仓库补实用资源评分，不消耗 Search 额度。"""
    stmt = select(GitHubRepo).where(GitHubRepo.archived.is_(False))
    if full_name:
        stmt = stmt.where(GitHubRepo.full_name == full_name)
    else:
        stmt = stmt.where(
            or_(
                GitHubRepo.practical_tag == PRACTICAL_TAG,
                GitHubRepo.practical_score >= 12,
            )
        )
        stmt = stmt.order_by(GitHubRepo.practical_score.desc()).limit(max(1, min(200, limit)))
    repos = db.execute(stmt).scalars().all()
    stats = {"scanned": len(repos), "tagged": 0, "no_readme": 0}
    for repo in repos:
        readme = fetch_readme_text(repo.full_name, 8000)
        if not readme:
            stats["no_readme"] += 1
            continue
        apply_practical(db, repo, readme)
        if repo.practical_tag:
            stats["tagged"] += 1
    db.commit()
    return stats


def seed_practical(db: Session) -> dict:
    """把已验证的实用资源标杆仓库补进本地库并打标。"""
    token = get_github_token(db)
    now = utcnow()
    stats = {"requested": len(PRACTICAL_SEED_REPOS), "added": 0, "updated": 0, "tagged": 0, "errors": []}
    headers = _headers(token)
    try:
        with httpx.Client(timeout=30, headers=headers, follow_redirects=True) as client:
            for full_name in PRACTICAL_SEED_REPOS:
                repo = db.scalar(select(GitHubRepo).where(GitHubRepo.full_name == full_name))
                if not repo:
                    resp = client.get(f"{API_BASE}/repos/{full_name}")
                    if resp.status_code != 200:
                        stats["errors"].append(f"{full_name}: HTTP {resp.status_code}")
                        continue
                    repo, _ = _upsert_repo(db, resp.json(), "practical_seed")
                    _add_snapshot(db, repo, now)
                    stats["added"] += 1
                else:
                    stats["updated"] += 1
                readme = fetch_readme_text(full_name, 8000)
                apply_practical(db, repo, readme)
                if repo.practical_tag:
                    stats["tagged"] += 1
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception("实用资源种子导入失败")
        stats["errors"].append(f"{type(exc).__name__}: {exc}")
    return stats


def _base_snapshot(db: Session, repo_id: int, cutoff: datetime) -> GitHubStarSnapshot | None:
    return db.execute(
        select(GitHubStarSnapshot)
        .where(GitHubStarSnapshot.repo_id == repo_id, GitHubStarSnapshot.captured_at <= cutoff)
        .order_by(GitHubStarSnapshot.captured_at.desc())
        .limit(1)
    ).scalar_one_or_none()


def _repo_dict(repo: GitHubRepo, gain: int | None, base_at: datetime | None, latest_at: datetime | None, insufficient: bool) -> dict:
    pct = None
    if gain is not None and repo.stars - gain > 0:
        pct = round(gain / (repo.stars - gain) * 100, 1)
    return {
        "repo_id": repo.repo_id,
        "full_name": repo.full_name,
        "html_url": repo.html_url,
        "description": repo.description,
        "description_zh": repo.description_zh or "",
        "language": repo.language,
        "topics": repo.topics or [],
        "license": repo.license_spdx,
        "stars": repo.stars,
        "forks": repo.forks,
        "open_issues": repo.open_issues,
        "archived": repo.archived,
        "created_at": repo.created_at.isoformat() + "Z" if repo.created_at else None,
        "pushed_at": repo.pushed_at.isoformat() + "Z" if repo.pushed_at else None,
        "first_seen_at": repo.first_seen_at.isoformat() + "Z" if repo.first_seen_at else None,
        "snapshot_at": latest_at.isoformat() + "Z" if latest_at else None,
        "base_snapshot_at": base_at.isoformat() + "Z" if base_at else None,
        "gain": gain,
        "gain_pct": pct,
        "insufficient_history": insufficient,
        "practical_score": repo.practical_score or 0,
        "practical_tag": repo.practical_tag or "",
        "practical_reasons": repo.practical_reasons or [],
    }


def list_trends(
    db: Session,
    window: str = "7d",
    limit: int = 30,
    q: str = "",
    language: str = "",
    include_archived: bool = False,
    max_age_days: int = 730,
) -> dict:
    now = utcnow()
    if window == "practical":
        stmt = select(GitHubRepo).where(
            GitHubRepo.archived.is_(False),
            GitHubRepo.practical_tag == PRACTICAL_TAG,
        )
        if q:
            like = f"%{q}%"
            stmt = stmt.where(or_(GitHubRepo.full_name.ilike(like), GitHubRepo.description.ilike(like)))
        if language:
            stmt = stmt.where(GitHubRepo.language == language)
        repos = db.execute(
            stmt.order_by(GitHubRepo.practical_score.desc(), GitHubRepo.stars.desc())
            .limit(max(1, min(100, limit)))
        ).scalars().all()
        newest_snapshot = db.scalar(select(func.max(GitHubStarSnapshot.captured_at)))
        items = []
        for repo in repos:
            row = _repo_dict(repo, None, None, repo.last_snapshot_at or newest_snapshot, False)
            row["practical_note"] = "按实用性排序，不按 Star 热度"
            items.append(row)
        month_new = db.scalar(
            select(func.count()).select_from(GitHubRepo).where(GitHubRepo.created_at >= _month_start(now))
        )
        return {
            "window": window,
            "items": items,
            "total_repos": db.scalar(select(func.count()).select_from(GitHubRepo)) or 0,
            "month_new_repos": month_new or 0,
            "snapshot_count": db.scalar(select(func.count()).select_from(GitHubStarSnapshot)) or 0,
            "latest_snapshot_at": newest_snapshot.isoformat() + "Z" if newest_snapshot else None,
        }

    stmt = select(GitHubRepo)
    if not include_archived:
        stmt = stmt.where(GitHubRepo.archived.is_(False))
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(GitHubRepo.full_name.ilike(like), GitHubRepo.description.ilike(like)))
    if language:
        stmt = stmt.where(GitHubRepo.language == language)

    if window == "new":
        stmt = stmt.where(GitHubRepo.created_at >= _month_start(now))
        stmt = stmt.order_by(GitHubRepo.stars.desc()).limit(max(limit * 3, 60))
    elif window == "trending":
        stmt = stmt.where(GitHubRepo.trend_at >= now - timedelta(days=3))
        if max_age_days > 0:
            stmt = stmt.where(
                or_(
                    GitHubRepo.created_at.is_(None),
                    GitHubRepo.created_at >= now - timedelta(days=max_age_days),
                )
            )
        stmt = stmt.order_by(GitHubRepo.trend_gain.desc()).limit(200)
    elif window == "rising":
        stmt = stmt.where(GitHubRepo.created_at >= now - timedelta(days=RISING_DAYS))
        stmt = stmt.where(GitHubRepo.stars >= 20)
        stmt = stmt.order_by(GitHubRepo.stars.desc()).limit(MAX_CANDIDATES)
    else:
        stmt = stmt.where(GitHubRepo.last_seen_at >= now - timedelta(days=CANDIDATE_DAYS))
        stmt = stmt.order_by(GitHubRepo.stars.desc()).limit(MAX_CANDIDATES)

    repos = db.execute(stmt).scalars().all()
    delta = WINDOW_DELTAS.get(window)
    # 本月增长按自然月起点计算，和固定 30 天窗口是两种口径
    window_start: datetime | None = None
    window_span: timedelta | None = None
    if window == "month":
        window_start = _month_start(now)
        window_span = now - window_start
    elif delta is not None:
        window_start = now - delta
        window_span = delta
    items = []
    newest_snapshot = db.scalar(select(func.max(GitHubStarSnapshot.captured_at)))

    for repo in repos:
        gain = None
        base_at = None
        insufficient = False
        if window == "trending":
            gain = repo.trend_gain or 0
            latest_at = repo.trend_at or repo.last_snapshot_at
            items.append(_repo_dict(repo, gain, None, latest_at, False))
            continue
        if window_start is not None and window_span is not None:
            base = _base_snapshot(db, repo.repo_id, window_start)
            if not base:
                insufficient = True
            else:
                gap = window_start - base.captured_at
                # 起点快照偏离窗口太远，说明历史不完整
                if gap > window_span * 0.8:
                    insufficient = True
                else:
                    gain = repo.stars - base.stars
                    base_at = base.captured_at
        latest_at = repo.last_snapshot_at or newest_snapshot
        if window == "new" and repo.stars:
            insufficient = False
        row = _repo_dict(repo, gain, base_at, latest_at, insufficient)
        if window == "rising":
            age_days = 1.0
            if repo.created_at:
                age_days = max(1.0, (now - repo.created_at).total_seconds() / 86400)
            row["age_days"] = round(age_days)
            row["stars_per_day"] = round(repo.stars / age_days, 1)
        items.append(row)

    if window == "trending":
        items.sort(key=lambda r: -(r.get("gain") or 0))
    elif window == "rising":
        items.sort(key=lambda r: (-(r.get("stars_per_day") or 0), -r["stars"]))
    elif window_start is not None:
        items.sort(key=lambda r: (r["insufficient_history"], -(r["gain"] if r["gain"] is not None else -1), -r["stars"]))
    else:
        items.sort(key=lambda r: -r["stars"])
    items = items[: max(1, min(100, limit))]

    month_new = db.scalar(
        select(func.count()).select_from(GitHubRepo).where(GitHubRepo.created_at >= _month_start(now))
    )
    return {
        "window": window,
        "items": items,
        "total_repos": db.scalar(select(func.count()).select_from(GitHubRepo)) or 0,
        "month_new_repos": month_new or 0,
        "snapshot_count": db.scalar(select(func.count()).select_from(GitHubStarSnapshot)) or 0,
        "latest_snapshot_at": newest_snapshot.isoformat() + "Z" if newest_snapshot else None,
    }


def get_status(db: Session) -> dict:
    now = utcnow()
    last_snapshot = db.scalar(select(func.max(GitHubStarSnapshot.captured_at)))
    last_collect_raw = get_setting(db, "github_last_collect_at") or ""
    last_error = get_setting(db, "github_last_error") or ""
    total = db.scalar(select(func.count()).select_from(GitHubRepo)) or 0
    month_new = db.scalar(
        select(func.count()).select_from(GitHubRepo).where(GitHubRepo.created_at >= _month_start(now))
    ) or 0
    return {
        "repo_count": total,
        "month_new_repos": month_new,
        "practical_repos": db.scalar(
            select(func.count()).select_from(GitHubRepo).where(GitHubRepo.practical_tag == PRACTICAL_TAG)
        ) or 0,
        "snapshot_count": db.scalar(select(func.count()).select_from(GitHubStarSnapshot)) or 0,
        "latest_snapshot_at": last_snapshot.isoformat() + "Z" if last_snapshot else None,
        "last_collect_at": last_collect_raw or None,
        "last_error": last_error,
        "token_configured": bool(get_github_token(db)),
    }


TRENDING_URL = "https://github.com/trending"
TRENDING_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
)


def _parse_trending(page: str) -> list[dict]:
    """解析 GitHub Trending 页面：仓库名、描述、语言、总 Star、本周新增 Star。"""
    rows: list[dict] = []
    for block in re.findall(r'<article class="Box-row">(.*?)</article>', page, re.S):
        match = re.search(r'<h2[^>]*>.*?href="/([^"/]+/[^"/]+)"', block, re.S)
        if not match:
            continue
        full_name = match.group(1)
        desc_match = re.search(r'<p class="[^"]*color-fg-muted[^"]*"[^>]*>\s*(.*?)\s*</p>', block, re.S)
        lang_match = re.search(r'itemprop="programmingLanguage"[^>]*>([^<]+)<', block)
        gain_match = re.search(r'([\d,]+)\s+stars this week', block)
        stars_match = re.search(
            r'href="/[^"]+/stargazers"[^>]*>.*?</svg>\s*([\d,]+)', block, re.S
        )
        id_match = re.search(r"repository_id(?:&quot;|\")\s*:\s*(\d+)", block)
        description = ""
        if desc_match:
            description = html.unescape(re.sub(r"<[^>]+>", "", desc_match.group(1)))
            description = re.sub(r"\s+", " ", description).strip()
        rows.append(
            {
                "full_name": full_name,
                "repo_id": int(id_match.group(1)) if id_match else 0,
                "description": description,
                "language": lang_match.group(1).strip() if lang_match else "",
                "stars": int(stars_match.group(1).replace(",", "")) if stars_match else 0,
                "gain": int(gain_match.group(1).replace(",", "")) if gain_match else 0,
            }
        )
    return rows


def discover_trending(db: Session, since: str = "weekly", limit: int = 25) -> dict:
    """抓取 GitHub Trending，记录第三方口径的窗口 Star 增量，不依赖本地快照历史。"""
    stats = {"fetched": 0, "updated": 0, "errors": []}
    try:
        with httpx.Client(timeout=40, headers={"User-Agent": TRENDING_UA}) as client:
            resp = client.get(TRENDING_URL, params={"since": since})
        if resp.status_code != 200:
            stats["errors"].append(f"Trending 页面 HTTP {resp.status_code}")
            return stats
        rows = _parse_trending(resp.text)[:limit]
        stats["fetched"] = len(rows)
        if not rows:
            stats["errors"].append("Trending 页面没有解析到仓库")
            return stats
        now = utcnow()
        for row in rows:
            repo = db.scalar(select(GitHubRepo).where(GitHubRepo.full_name == row["full_name"]))
            if not repo and row["repo_id"]:
                repo = db.get(GitHubRepo, row["repo_id"])
            if not repo:
                if not row["repo_id"]:
                    stats["errors"].append(f"{row['full_name']}: 页面未解析到 repository_id")
                    continue
                # 不调用 API 补详情，避免消耗限额；元数据后续由搜索采集补齐
                repo = GitHubRepo(
                    repo_id=row["repo_id"],
                    full_name=row["full_name"],
                    owner_login=row["full_name"].split("/")[0],
                    name=row["full_name"].split("/")[-1],
                    html_url=f"https://github.com/{row['full_name']}",
                    description=row["description"],
                    language=row["language"],
                    stars=row["stars"],
                    discovery_query="trending",
                )
                db.add(repo)
            repo.trend_gain = row["gain"]
            repo.trend_window = since
            repo.trend_at = now
            repo.last_seen_at = now
            if row["stars"]:
                repo.stars = row["stars"]
            if row["description"]:
                repo.description = row["description"]
            if row["language"]:
                repo.language = row["language"]
            stats["updated"] += 1
            db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception("抓取 GitHub Trending 失败")
        stats["errors"].append(f"{type(exc).__name__}: {exc}")
    return stats


def _clean_readme(text: str, limit: int) -> str:
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()[:limit]


def fetch_readme_text(full_name: str, limit: int = 6000) -> str:
    """不消耗 GitHub API 额度读取 README，失败返回空。"""
    for name in ("README.md", "readme.md", "README.MD", "Readme.md"):
        try:
            resp = httpx.get(
                f"https://raw.githubusercontent.com/{full_name}/HEAD/{name}",
                timeout=15,
                follow_redirects=True,
            )
        except httpx.HTTPError:
            continue
        if resp.status_code == 200 and resp.text.strip():
            return _clean_readme(resp.text, limit)
    return ""


def _readme_snippet(db: Session, full_name: str, limit: int = 2000) -> str:
    """读取仓库 README 前 2000 字符，供内容价值分析使用；失败不影响导入。"""
    token = get_github_token(db)
    try:
        with httpx.Client(timeout=20, headers=_headers(token)) as client:
            resp = client.get(f"{API_BASE}/repos/{full_name}/readme")
        if resp.status_code == 200:
            encoded = resp.json().get("content") or ""
            text = base64.b64decode(encoded).decode("utf-8", errors="ignore")
            cleaned = _clean_readme(text, limit)
            if cleaned:
                return cleaned
    except Exception as exc:  # README 只是加分项
        logger.info("读取 README 失败 %s: %s", full_name, exc)
    return fetch_readme_text(full_name, limit)


def ensure_github_readme(db: Session, item) -> str:
    """生成前补齐仓库 README，写入 content_text，避免只有一句仓库描述可用。"""
    meta = item.source_meta or {}
    if meta.get("kind") != "github_repo":
        return ""
    existing = (item.content_text or "").strip()
    if existing:
        return existing
    if "README:" in (item.summary or ""):
        return ""
    full_name = str(meta.get("full_name") or "").strip()
    if not full_name:
        full_name = (item.canonical_url or "").replace("https://github.com/", "").strip("/")
    if "/" not in full_name:
        return ""
    text = fetch_readme_text(full_name, 6000)
    if text:
        item.content_text = text
        db.commit()
    return text


def import_to_pool(db: Session, repo: GitHubRepo):
    """把仓库导入候选池，进入现有的分析与草稿流程。"""
    from ..models import CollectedItem, ContentSource
    from ..utils import content_hash

    source = db.scalar(select(ContentSource).where(ContentSource.source_type == "manual_github"))
    if not source:
        source = ContentSource(
            name="GitHub 增长榜",
            source_type="manual_github",
            url="https://github.com",
            enabled=False,
            interval_minutes=360,
        )
        db.add(source)
        db.flush()

    existing = db.scalar(select(CollectedItem).where(CollectedItem.canonical_url == repo.html_url))
    if existing:
        return existing, True

    readme = _readme_snippet(db, repo.full_name, limit=6000)
    summary = (
        f"{repo.description or '无描述'}\n\n"
        f"Stars: {repo.stars} · Forks: {repo.forks} · Language: {repo.language or '-'}\n"
        f"License: {repo.license_spdx or '-'} · Topics: {', '.join(repo.topics or []) or '-'}\n"
        f"Created: {repo.created_at.date() if repo.created_at else '-'} · "
        f"Last push: {repo.pushed_at.date() if repo.pushed_at else '-'}\n"
        f"Repo: {repo.html_url}"
        + (f"\n\nREADME:\n{readme}" if readme else "")
    )
    item = CollectedItem(
        source_id=source.id,
        canonical_url=repo.html_url,
        title=f"{repo.full_name}: {repo.description or 'GitHub project'}",
        summary=summary[:4000],
        content_text=readme,
        author=repo.owner_login,
        published_at=repo.created_at,
        content_hash=content_hash(repo.full_name, repo.description or ""),
        status="new",
        source_meta={
            "kind": "github_repo",
            "full_name": repo.full_name,
            "repo_id": repo.repo_id,
            "stars": repo.stars,
            "forks": repo.forks,
            "language": repo.language,
            "topics": repo.topics or [],
            "license": repo.license_spdx,
            "pushed_at": repo.pushed_at.isoformat() + "Z" if repo.pushed_at else None,
        },
    )
    db.add(item)
    db.commit()
    return item, False
