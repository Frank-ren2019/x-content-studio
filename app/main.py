import logging
import mimetypes
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import RedirectResponse, Response
from starlette.datastructures import MutableHeaders
from sqlalchemy import func, inspect, select, text

from .config import STATIC_DIR, settings
from .db import SessionLocal, engine
from .models import Base, CollectedItem, ContentSource, Topic
from .routers import (
    auth,
    drafts,
    experience,
    github,
    hotboard,
    items,
    leads,
    opinions,
    pillars,
    settings as settings_router,
    sorsa,
    sources,
    stats,
    styles,
    tabbit,
    tasks,
    topics,
    translate,
    x_thread,
)
from .services import scheduler as scheduler_service
from .services.topics import cluster_unassigned

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

logger = logging.getLogger(__name__)

# Starlette 提供静态文件时会调 mimetypes.guess_type，默认首次调用要去读系统 mime.types。
# 在受限环境里这个延迟读文件会走文件代理，长时运行的服务会被拒绝（_BrokerProtocolError），
# 结果就是 /admin/ 500 而 API 全都正常。Python 内置的 types_map 已覆盖 html/js/css/png，
# 直接标记为已初始化，不再碰外部文件。
mimetypes.inited = True

CN_AI_KEYWORDS = [
    "AI",
    "人工智能",
    "大模型",
    "智能体",
    "Agent",
    "OpenAI",
    "Anthropic",
    "Claude",
    "GPT",
    "Gemini",
    "DeepSeek",
    "算力",
    "芯片",
    "英伟达",
    "机器人",
    "具身智能",
    "多模态",
    "开源模型",
]

DEFAULT_SOURCES = [
    {
        "name": "OpenAI News",
        "source_type": "rss",
        "url": "https://openai.com/news/rss.xml",
        "config": {"max_age_hours": 72},
        "interval_minutes": 20,
    },
    {
        "name": "Google DeepMind",
        "source_type": "rss",
        "url": "https://deepmind.google/blog/rss.xml",
        "config": {"max_age_hours": 120},
        "interval_minutes": 60,
    },
    {
        "name": "Google AI Blog",
        "source_type": "rss",
        "url": "https://blog.google/technology/ai/rss/",
        "config": {"max_age_hours": 120},
        "interval_minutes": 60,
    },
    {
        "name": "TechCrunch AI",
        "source_type": "rss",
        "url": "https://techcrunch.com/category/artificial-intelligence/feed/",
        "config": {"max_age_hours": 48},
        "interval_minutes": 20,
    },
    {
        "name": "The Verge AI",
        "source_type": "rss",
        "url": "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml",
        "config": {"max_age_hours": 48},
        "interval_minutes": 20,
    },
    {
        "name": "Hugging Face Blog",
        "source_type": "rss",
        "url": "https://huggingface.co/blog/feed.xml",
        "config": {"max_age_hours": 168},
    },
    {
        "name": "Simon Willison",
        "source_type": "rss",
        "url": "https://simonwillison.net/atom/everything/",
        "config": {"max_age_hours": 168},
    },
    {
        "name": "量子位",
        "source_type": "rss",
        "url": "https://www.qbitai.com/feed",
        "config": {"max_age_hours": 48},
        "interval_minutes": 20,
    },
    {
        "name": "爱范儿",
        "source_type": "rss",
        "url": "https://www.ifanr.com/feed",
        "config": {"max_age_hours": 48, "keywords": CN_AI_KEYWORDS},
        "interval_minutes": 30,
    },
    {
        "name": "极客公园",
        "source_type": "rss",
        "url": "https://www.geekpark.net/rss",
        "config": {"max_age_hours": 48, "keywords": CN_AI_KEYWORDS},
        "interval_minutes": 30,
    },
    {
        "name": "钛媒体",
        "source_type": "rss",
        "url": "https://www.tmtpost.com/rss.xml",
        "config": {"max_age_hours": 72, "keywords": CN_AI_KEYWORDS},
        "interval_minutes": 60,
    },
    {
        "name": "少数派",
        "source_type": "rss",
        "url": "https://sspai.com/feed",
        "config": {"max_age_hours": 168, "keywords": CN_AI_KEYWORDS},
        "interval_minutes": 60,
    },
    {
        "name": "开源中国",
        "source_type": "rss",
        "url": "https://www.oschina.net/news/rss",
        "config": {"max_age_hours": 72, "keywords": CN_AI_KEYWORDS},
        "interval_minutes": 60,
    },
    {
        "name": "Hacker News",
        "source_type": "hackernews",
        "url": "https://news.ycombinator.com/",
        "config": {"keywords": ["ai", "llm", "agent", "automation", "open source", "developer"], "limit": 40},
        "interval_minutes": 30,
    },
    {
        "name": "GitHub Releases",
        "source_type": "github",
        "url": "https://github.com",
        "config": {"repos": ["openai/openai-python", "modelcontextprotocol/servers", "langchain-ai/langchain"]},
        "interval_minutes": 180,
    },
    {
        "name": "n8n Releases",
        "source_type": "github",
        "url": "https://github.com",
        "config": {"repos": ["n8n-io/n8n"]},
        "interval_minutes": 360,
    },
    {
        "name": "Hacker News Ask",
        "source_type": "hackernews",
        "url": "https://news.ycombinator.com/ask",
        "config": {
            "mode": "ask",
            "keywords": ["ai", "llm", "agent", "automation", "saas", "startup", "developer", "python", "api"],
            "limit": 25,
        },
        "interval_minutes": 120,
    },
    {
        "name": "Hacker News Show",
        "source_type": "hackernews",
        "url": "https://news.ycombinator.com/show",
        "config": {
            "mode": "show",
            "keywords": ["ai", "llm", "agent", "automation", "open source", "developer", "tool"],
            "limit": 25,
        },
        "interval_minutes": 120,
    },
    {
        "name": "Hacker News 热评",
        "source_type": "hackernews",
        "url": "https://news.ycombinator.com/",
        "config": {
            "mode": "discussion",
            "min_comments": 80,
            "keywords": ["ai", "llm", "agent", "automation", "open source", "developer", "startup"],
            "limit": 20,
        },
        "interval_minutes": 180,
    },
    {
        "name": "Product Hunt",
        "source_type": "rss",
        "url": "https://www.producthunt.com/feed",
        "config": {"max_age_hours": 72},
        "interval_minutes": 180,
    },
    {
        "name": "DEV AI",
        "source_type": "rss",
        "url": "https://dev.to/feed/tag/ai",
        "config": {"max_age_hours": 96},
        "interval_minutes": 180,
    },
    {
        "name": "DEV FastAPI",
        "source_type": "rss",
        "url": "https://dev.to/feed/tag/fastapi",
        "config": {"max_age_hours": 168},
        "interval_minutes": 360,
    },
    {
        "name": "arXiv cs.AI",
        "source_type": "rss",
        "url": "http://export.arxiv.org/api/query?search_query=cat:cs.AI&sortBy=submittedDate&sortOrder=descending&max_results=20",
        "config": {"max_age_hours": 72},
        "interval_minutes": 360,
    },
    {
        "name": "Stack Overflow",
        "source_type": "stackexchange",
        "url": "https://stackoverflow.com",
        "config": {"tags": ["fastapi", "python", "docker"], "limit": 20},
        "interval_minutes": 240,
    },
    {
        "name": "GitHub Issues",
        "source_type": "github_issues",
        "url": "https://github.com",
        "config": {
            "queries": [
                "repo:n8n-io/n8n is:issue state:open",
                "repo:langchain-ai/langchain is:issue state:open",
                "repo:fastapi/fastapi is:issue state:open",
            ],
            "limit": 10,
        },
        "interval_minutes": 360,
    },
    {
        "name": "Reddit AI 创业",
        "source_type": "reddit",
        "url": "https://www.reddit.com",
        "config": {"subreddits": ["SaaS", "SideProject", "LocalLLaMA"], "limit": 10},
        "enabled": False,
        "interval_minutes": 360,
    },
]


def ensure_schema() -> None:
    """给已有数据库补新列，避免升级后必须删库。"""
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    with engine.begin() as conn:
        if "generated_posts" in tables:
            columns = {column["name"] for column in inspector.get_columns("generated_posts")}
            if "suggested_takes" not in columns:
                conn.execute(text("ALTER TABLE generated_posts ADD COLUMN suggested_takes JSON DEFAULT '[]'"))
            if "language" not in columns:
                conn.execute(text("ALTER TABLE generated_posts ADD COLUMN language VARCHAR(8) DEFAULT 'en'"))
            if "style_id" not in columns:
                conn.execute(text("ALTER TABLE generated_posts ADD COLUMN style_id INTEGER"))
            if "style_name" not in columns:
                conn.execute(text("ALTER TABLE generated_posts ADD COLUMN style_name VARCHAR(100) DEFAULT ''"))
        if "collected_items" in tables:
            columns = {column["name"] for column in inspector.get_columns("collected_items")}
            if "source_meta" not in columns:
                conn.execute(text("ALTER TABLE collected_items ADD COLUMN source_meta JSON DEFAULT '{}'"))
            if "topic_id" not in columns:
                conn.execute(text("ALTER TABLE collected_items ADD COLUMN topic_id INTEGER"))
            if "cluster_score" not in columns:
                conn.execute(text("ALTER TABLE collected_items ADD COLUMN cluster_score FLOAT DEFAULT 0"))
            if "title_zh" not in columns:
                conn.execute(text("ALTER TABLE collected_items ADD COLUMN title_zh VARCHAR(500) DEFAULT ''"))
            if "summary_zh" not in columns:
                conn.execute(text("ALTER TABLE collected_items ADD COLUMN summary_zh TEXT DEFAULT ''"))
            if "business_signal" not in columns:
                conn.execute(text("ALTER TABLE collected_items ADD COLUMN business_signal INTEGER DEFAULT 0"))
            if "business_type" not in columns:
                conn.execute(text("ALTER TABLE collected_items ADD COLUMN business_type VARCHAR(30) DEFAULT ''"))
            if "business_need" not in columns:
                conn.execute(text("ALTER TABLE collected_items ADD COLUMN business_need VARCHAR(300) DEFAULT ''"))
        if "topics" in tables:
            columns = {column["name"] for column in inspector.get_columns("topics")}
            if "title_zh" not in columns:
                conn.execute(text("ALTER TABLE topics ADD COLUMN title_zh VARCHAR(500) DEFAULT ''"))
        if "github_repositories" in tables:
            columns = {column["name"] for column in inspector.get_columns("github_repositories")}
            if "description_zh" not in columns:
                conn.execute(text("ALTER TABLE github_repositories ADD COLUMN description_zh TEXT DEFAULT ''"))
            if "trend_gain" not in columns:
                conn.execute(text("ALTER TABLE github_repositories ADD COLUMN trend_gain INTEGER DEFAULT 0"))
            if "trend_window" not in columns:
                conn.execute(text("ALTER TABLE github_repositories ADD COLUMN trend_window VARCHAR(20) DEFAULT ''"))
            if "trend_at" not in columns:
                conn.execute(text("ALTER TABLE github_repositories ADD COLUMN trend_at DATETIME"))
            if "practical_score" not in columns:
                conn.execute(text("ALTER TABLE github_repositories ADD COLUMN practical_score INTEGER DEFAULT 0"))
            if "practical_tag" not in columns:
                conn.execute(text("ALTER TABLE github_repositories ADD COLUMN practical_tag VARCHAR(30) DEFAULT ''"))
            if "practical_reasons" not in columns:
                conn.execute(text("ALTER TABLE github_repositories ADD COLUMN practical_reasons JSON DEFAULT '[]'"))
            if "practical_scored_at" not in columns:
                conn.execute(text("ALTER TABLE github_repositories ADD COLUMN practical_scored_at DATETIME"))


def ensure_default_sources() -> None:
    """只补充缺失的默认来源，不覆盖用户已修改的配置。"""
    with SessionLocal() as db:
        existing = {name for (name,) in db.execute(select(ContentSource.name)).all()}
        for item in DEFAULT_SOURCES:
            if item["name"] not in existing:
                db.add(ContentSource(**item))
        db.commit()


WEAK_SECRETS = {"", "dev-secret-change-me", "please-change-this-to-a-long-random-string"}
WEAK_PASSWORDS = {"", "admin123", "change-me"}


def warn_insecure_defaults() -> None:
    """开源版默认口令必须改，否则一旦挂到公网就是敞开的后台。

    这里只在启动时吼一嗓子，不阻断启动——本地跑起来先看效果也是合理需求。
    """
    problems: list[str] = []
    if settings.secret_key in WEAK_SECRETS or len(settings.secret_key) < 32:
        problems.append("SECRET_KEY 还是默认值或太短（会话签名和 Token 加密都靠它）")
    if settings.admin_password in WEAK_PASSWORDS or len(settings.admin_password) < 8:
        problems.append("ADMIN_PASSWORD 还是默认值或太短")
    if not problems:
        return
    bar = "!" * 72
    logger.warning(bar)
    logger.warning("检测到不安全的默认配置，部署到公网前请务必修改 app/.env：")
    for line in problems:
        logger.warning("  - %s", line)
    logger.warning("生成随机密钥：python -c \"import secrets;print(secrets.token_urlsafe(48))\"")
    logger.warning(bar)


@asynccontextmanager
async def lifespan(app: FastAPI):
    warn_insecure_defaults()
    Base.metadata.create_all(engine)
    ensure_schema()
    ensure_default_sources()
    with SessionLocal() as db:
        topic_count = db.scalar(select(func.count()).select_from(Topic)) or 0
        item_count = db.scalar(select(func.count()).select_from(CollectedItem)) or 0
        if topic_count == 0 and item_count > 0:
            for _ in range(10):
                if cluster_unassigned(db, limit=300) == 0:
                    break
    if settings.scheduler_enabled:
        scheduler_service.start()
    yield
    scheduler_service.stop()


app = FastAPI(title=settings.app_name, lifespan=lifespan)


class NoCacheAdminMiddleware:
    """纯 ASGI 中间件：只改响应头，不读/不重写响应体。

    不要用 @app.middleware("http")（BaseHTTPMiddleware）：它会把 FileResponse
    的流式响应读进内存再转发，在本沙箱下会触发
    "Response content shorter than Content-Length"，浏览器按长度等待直接超时。
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope.get("path", "").startswith("/admin"):
            await self.app(scope, receive, send)
            return

        async def send_no_cache(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "no-store, max-age=0"
            await send(message)

        await self.app(scope, receive, send_no_cache)


app.add_middleware(NoCacheAdminMiddleware)

for router in (
    auth.router,
    sources.router,
    github.router,
    items.router,
    drafts.router,
    tasks.router,
    experience.router,
    styles.router,
    opinions.router,
    settings_router.router,
    stats.router,
    topics.router,
    leads.router,
    translate.router,
    tabbit.router,
    sorsa.router,
    x_thread.router,
    pillars.router,
    hotboard.router,
):
    app.include_router(router)


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse(url="/admin/")


ADMIN_DIR = STATIC_DIR / "admin"


def _load_admin_assets() -> dict[str, tuple[bytes, str]]:
    """启动时把后台静态文件一次性读进内存。

    不能用 StaticFiles：它每次请求都去磁盘读，本沙箱的文件代理对长驻进程
    读外部卷（/Volumes/EXTERNAL）会在一段时间后拒绝，表现是 /admin/ 返回
    200 但 body 为空、浏览器白屏，而 API 全都正常。启动时读一次就绕开了。
    代价：改完静态文件要重启进程才生效——开发时重启一下即可。
    """
    assets: dict[str, tuple[bytes, str]] = {}
    if not ADMIN_DIR.exists():
        return assets
    for path in ADMIN_DIR.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(ADMIN_DIR).as_posix()
        try:
            data = path.read_bytes()
        except Exception as exc:
            logger.warning("后台静态文件读入内存失败 %s: %s", rel, exc)
            continue
        media, _ = mimetypes.guess_type(rel)
        assets[rel] = (data, media or "application/octet-stream")
    return assets


_ADMIN_ASSETS = _load_admin_assets()


@app.get("/admin/{asset_path:path}", include_in_schema=False)
def admin_asset(asset_path: str):
    key = asset_path or "index.html"
    entry = _ADMIN_ASSETS.get(key)
    if entry is None:
        return Response("Not Found", status_code=404)
    data, media = entry
    return Response(content=data, media_type=media)


@app.get("/admin", include_in_schema=False)
def admin_root():
    entry = _ADMIN_ASSETS.get("index.html")
    if entry is None:
        return Response("Not Found", status_code=404)
    return Response(content=entry[0], media_type=entry[1])
