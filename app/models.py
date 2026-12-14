from datetime import datetime, timezone

from sqlalchemy import DateTime, Float, ForeignKey, Index, Integer, JSON, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    """统一存储 naive UTC，避免 SQLite 时区不一致。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class ContentSource(Base):
    __tablename__ = "content_sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    source_type: Mapped[str] = mapped_column(String(20))  # rss / github / hackernews
    url: Mapped[str] = mapped_column(String(500), default="")
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    enabled: Mapped[bool] = mapped_column(default=True)
    interval_minutes: Mapped[int] = mapped_column(Integer, default=60)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Topic(Base):
    __tablename__ = "topics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    canonical_title: Mapped[str] = mapped_column(String(500))
    title_zh: Mapped[str] = mapped_column(String(500), default="")
    normalized_title: Mapped[str] = mapped_column(String(500), index=True, default="")
    category: Mapped[str] = mapped_column(String(40), default="OTHER")
    entities: Mapped[list] = mapped_column(JSON, default=list)
    keywords: Mapped[list] = mapped_column(JSON, default=list)
    item_count: Mapped[int] = mapped_column(Integer, default=0)
    source_count: Mapped[int] = mapped_column(Integer, default=0)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    status: Mapped[str] = mapped_column(String(20), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class CollectedItem(Base):
    __tablename__ = "collected_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("content_sources.id"))
    topic_id: Mapped[int | None] = mapped_column(ForeignKey("topics.id"), nullable=True, index=True)
    cluster_score: Mapped[float] = mapped_column(Float, default=0.0)
    canonical_url: Mapped[str] = mapped_column(String(600), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(500))
    title_zh: Mapped[str] = mapped_column(String(500), default="")
    summary: Mapped[str] = mapped_column(Text, default="")
    summary_zh: Mapped[str] = mapped_column(Text, default="")
    content_text: Mapped[str] = mapped_column(Text, default="")
    author: Mapped[str] = mapped_column(String(200), default="")
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    content_hash: Mapped[str] = mapped_column(String(64), index=True, default="")
    status: Mapped[str] = mapped_column(String(20), default="new")  # new/analyzed/ignored/generated
    score: Mapped[int] = mapped_column(Integer, default=0)
    score_detail: Mapped[dict] = mapped_column(JSON, default=dict)
    source_meta: Mapped[dict] = mapped_column(JSON, default=dict)
    analysis_mode: Mapped[str] = mapped_column(String(20), default="")
    last_error: Mapped[str] = mapped_column(Text, default="")
    business_signal: Mapped[int] = mapped_column(Integer, default=0, index=True)
    business_type: Mapped[str] = mapped_column(String(30), default="")
    business_need: Mapped[str] = mapped_column(String(300), default="")


Index("ix_items_status_score", CollectedItem.status, CollectedItem.score)


class GeneratedPost(Base):
    __tablename__ = "generated_posts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("collected_items.id"))
    angle: Mapped[str] = mapped_column(String(40), default="")
    post_type: Mapped[str] = mapped_column(String(30), default="quick")
    language: Mapped[str] = mapped_column(String(8), default="en")
    content: Mapped[str] = mapped_column(Text)
    thread_parts: Mapped[list] = mapped_column(JSON, default=list)
    source_url: Mapped[str] = mapped_column(String(600), default="")
    model_name: Mapped[str] = mapped_column(String(100), default="")
    style_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    style_name: Mapped[str] = mapped_column(String(100), default="")
    factual_claims: Mapped[list] = mapped_column(JSON, default=list)
    personal_claims: Mapped[list] = mapped_column(JSON, default=list)
    suggested_takes: Mapped[list] = mapped_column(JSON, default=list)
    risk_flags: Mapped[list] = mapped_column(JSON, default=list)
    quality_status: Mapped[str] = mapped_column(String(20), default="pending_review")
    reviewer_note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class PublishTask(Base):
    __tablename__ = "publish_tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    post_id: Mapped[int] = mapped_column(ForeignKey("generated_posts.id"))
    scheduled_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending/publishing/success/failed/canceled
    external_post_id: Mapped[str] = mapped_column(String(100), default="")
    external_ids: Mapped[list] = mapped_column(JSON, default=list)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str] = mapped_column(Text, default="")
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ExperienceEntry(Base):
    __tablename__ = "experience_bank"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    category: Mapped[str] = mapped_column(String(60), default="")
    title: Mapped[str] = mapped_column(String(200))
    context: Mapped[str] = mapped_column(Text, default="")
    what_i_did: Mapped[str] = mapped_column(Text, default="")
    result: Mapped[str] = mapped_column(Text, default="")
    limitation: Mapped[str] = mapped_column(Text, default="")
    snippet: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[list] = mapped_column(JSON, default=list)
    enabled: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class StyleProfile(Base):
    """文风库：从示例内容提取口吻、结构、emoji 和排版习惯，生成草稿时可选套用。"""

    __tablename__ = "style_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(Text, default="")
    sample_text: Mapped[str] = mapped_column(Text, default="")
    source_url: Mapped[str] = mapped_column(String(600), default="")
    enabled: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class TestRecord(Base):
    __tablename__ = "test_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("collected_items.id"), index=True)
    tool_name: Mapped[str] = mapped_column(String(200), default="")
    task: Mapped[str] = mapped_column(Text, default="")
    setup_minutes: Mapped[int] = mapped_column(Integer, default=0)
    steps: Mapped[str] = mapped_column(Text, default="")
    output_quality: Mapped[int] = mapped_column(Integer, default=0)
    failure_modes: Mapped[str] = mapped_column(Text, default="")
    cost: Mapped[str] = mapped_column(String(100), default="")
    verdict: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class GitHubRepo(Base):
    __tablename__ = "github_repositories"

    repo_id: Mapped[int] = mapped_column(Integer, primary_key=True)  # GitHub numeric ID
    full_name: Mapped[str] = mapped_column(String(200), index=True)
    owner_login: Mapped[str] = mapped_column(String(120), default="")
    name: Mapped[str] = mapped_column(String(160), default="")
    html_url: Mapped[str] = mapped_column(String(400), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    description_zh: Mapped[str] = mapped_column(Text, default="")
    language: Mapped[str] = mapped_column(String(80), default="")
    topics: Mapped[list] = mapped_column(JSON, default=list)
    license_spdx: Mapped[str] = mapped_column(String(60), default="")
    stars: Mapped[int] = mapped_column(Integer, default=0)
    forks: Mapped[int] = mapped_column(Integer, default=0)
    open_issues: Mapped[int] = mapped_column(Integer, default=0)
    archived: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    pushed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    discovery_query: Mapped[str] = mapped_column(String(200), default="")
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_snapshot_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    trend_gain: Mapped[int] = mapped_column(Integer, default=0)
    trend_window: Mapped[str] = mapped_column(String(20), default="")
    trend_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    practical_score: Mapped[int] = mapped_column(Integer, default=0)
    practical_tag: Mapped[str] = mapped_column(String(30), default="")
    practical_reasons: Mapped[list] = mapped_column(JSON, default=list)
    practical_scored_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


Index("ix_github_repo_stars", GitHubRepo.stars)
Index("ix_github_repo_practical", GitHubRepo.practical_tag, GitHubRepo.practical_score)
Index("ix_github_repo_created", GitHubRepo.created_at)


class GitHubStarSnapshot(Base):
    __tablename__ = "github_star_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    repo_id: Mapped[int] = mapped_column(ForeignKey("github_repositories.repo_id"), index=True)
    stars: Mapped[int] = mapped_column(Integer, default=0)
    forks: Mapped[int] = mapped_column(Integer, default=0)
    captured_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


Index("ix_github_snapshot_repo_time", GitHubStarSnapshot.repo_id, GitHubStarSnapshot.captured_at)


class HotItem(Base):
    """热榜条目：按 (platform, title) 去重长期跟踪，记名次变化而不是每次重建。"""

    __tablename__ = "hot_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    platform: Mapped[str] = mapped_column(String(40), index=True)
    title: Mapped[str] = mapped_column(String(300))
    url: Mapped[str] = mapped_column(String(600), default="")
    heat: Mapped[str] = mapped_column(String(80), default="")
    rank: Mapped[int] = mapped_column(Integer, default=0)
    best_rank: Mapped[int] = mapped_column(Integer, default=0)
    seen_count: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20), default="new")  # new / used / ignored
    item_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    extra: Mapped[dict] = mapped_column(JSON, default=dict)


Index("ix_hot_platform_title", HotItem.platform, HotItem.title, unique=True)


class WatchKeyword(Base):
    """关键词监控：每次抓热榜后统计命中，命中的条目在页面上直接列出来。"""

    __tablename__ = "watch_keywords"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    keyword: Mapped[str] = mapped_column(String(80), unique=True)
    note: Mapped[str] = mapped_column(String(200), default="")
    enabled: Mapped[bool] = mapped_column(default=True)
    hit_count: Mapped[int] = mapped_column(Integer, default=0)
    last_hit_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ChannelStat(Base):
    """通道自检结果：每次抓取留一行，长期累积就能看出哪个源已经死了。"""

    __tablename__ = "channel_stats"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    channel: Mapped[str] = mapped_column(String(80), unique=True)
    kind: Mapped[str] = mapped_column(String(20), default="hot")  # hot / source / internal
    label: Mapped[str] = mapped_column(String(120), default="")
    ok: Mapped[bool] = mapped_column(default=False)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    item_count: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str] = mapped_column(String(300), default="")
    checked_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class ThreadAnalysis(Base):
    """一次 X 帖拆解的存档：原帖 + 评论 + 模型产出 + 关联草稿。

    每次点「生成方案」都会存一条，所以同一帖子反复拆会有多条历史；
    生成出来的帖子同时进草稿箱，draft_id 指回去，方便从记录直接跳审核。
    """

    __tablename__ = "thread_analyses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tweet_id: Mapped[str] = mapped_column(String(40), default="", index=True)
    url: Mapped[str] = mapped_column(String(600), default="")
    screen_name: Mapped[str] = mapped_column(String(80), default="")
    name: Mapped[str] = mapped_column(String(120), default="")
    title: Mapped[str] = mapped_column(String(200), default="")
    text: Mapped[str] = mapped_column(Text, default="")
    comments_raw: Mapped[str] = mapped_column(Text, default="")
    comments: Mapped[list] = mapped_column(JSON, default=list)
    reference: Mapped[str] = mapped_column(Text, default="")
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    comment_count: Mapped[int] = mapped_column(Integer, default=0)
    draft_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    item_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class OAuthState(Base):
    __tablename__ = "oauth_states"

    state: Mapped[str] = mapped_column(String(100), primary_key=True)
    code_verifier: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
