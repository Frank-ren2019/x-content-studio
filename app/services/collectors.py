import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import feedparser
import httpx

from ..config import settings
from ..models import ContentSource
from ..utils import parse_dt, strip_html, truncate

logger = logging.getLogger(__name__)

BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)


def _matches_keywords(text: str, keywords: list[str]) -> bool:
    """英文关键词按单词边界匹配，中文关键词按子串匹配。"""
    lowered = text.lower()
    for keyword in keywords:
        if keyword.isascii():
            if re.search(rf"(?<![a-z0-9]){re.escape(keyword)}(?![a-z0-9])", lowered):
                return True
        elif keyword in lowered:
            return True
    return False


def _entry_time(entry) -> datetime | None:
    for key in ("published_parsed", "updated_parsed"):
        value = entry.get(key)
        if value:
            return datetime(*value[:6], tzinfo=timezone.utc).replace(tzinfo=None)
    return None


def fetch_rss(source: ContentSource) -> list[dict]:
    if not source.url:
        raise RuntimeError("RSS 地址为空")
    # 用 httpx 控制超时和重定向，避免 feedparser 直接抓取时长时间挂起
    with httpx.Client(timeout=30, follow_redirects=True, headers={"User-Agent": BROWSER_UA}) as client:
        resp = client.get(source.url)
    if resp.status_code >= 400:
        raise RuntimeError(f"RSS 请求失败 {resp.status_code}")
    feed = feedparser.parse(resp.content)
    if feed.bozo and not feed.entries:
        raise RuntimeError(f"RSS 解析失败: {feed.get('bozo_exception')}")
    max_age_hours = int(source.config.get("max_age_hours") or 0)
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=max_age_hours) if max_age_hours else None
    keywords = [str(k).lower() for k in source.config.get("keywords") or []]
    items = []
    for entry in feed.entries[:60]:
        link = entry.get("link") or ""
        title = strip_html(entry.get("title") or "")
        if not link or not title:
            continue
        published_at = _entry_time(entry)
        if cutoff and published_at and published_at < cutoff:
            continue
        summary = strip_html(entry.get("summary") or entry.get("description") or "")
        if keywords and not _matches_keywords(f"{title} {summary}", keywords):
            continue
        items.append(
            {
                "url": link,
                "title": truncate(title, 480),
                "summary": truncate(summary, 4000),
                "author": strip_html(entry.get("author") or "")[:180],
                "published_at": published_at,
            }
        )
    return items


def fetch_github(source: ContentSource) -> list[dict]:
    repos = source.config.get("repos") or []
    if not repos:
        raise RuntimeError("GitHub 来源需在 config 中配置 repos 列表")
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "x-content-studio"}
    if settings.github_token:
        headers["Authorization"] = f"Bearer {settings.github_token}"
    items: list[dict] = []
    errors: list[str] = []
    with httpx.Client(timeout=25, headers=headers) as client:
        for repo in repos[:10]:
            resp = client.get(f"https://api.github.com/repos/{repo}/releases", params={"per_page": 5})
            if resp.status_code != 200:
                errors.append(f"{repo}: HTTP {resp.status_code}")
                logger.warning("GitHub %s 返回 %s", repo, resp.status_code)
                continue
            for release in resp.json():
                if release.get("draft"):
                    continue
                tag = release.get("tag_name") or ""
                name = release.get("name") or tag
                items.append(
                    {
                        "url": release.get("html_url") or "",
                        "title": truncate(f"{repo} release {name}".strip(), 480),
                        "summary": truncate(strip_html(release.get("body") or ""), 4000),
                        "author": repo,
                        "published_at": parse_dt(release.get("published_at")),
                    }
                )
    if not items and errors:
        hint = "" if settings.github_token else "（建议在 .env 配置 GITHUB_TOKEN 提高额度）"
        raise RuntimeError(f"GitHub 采集全部失败: {'; '.join(errors)}{hint}")
    return items


def _fetch_hn_item(client: httpx.Client, item_id: int) -> dict | None:
    resp = client.get(f"https://hacker-news.firebaseio.com/v0/item/{item_id}.json")
    if resp.status_code != 200:
        return None
    return resp.json()


HN_ALGOLIA_URL = "https://hn.algolia.com/api/v1/search_by_date"


def _hn_item_url(story: dict) -> str:
    return story.get("url") or f"https://news.ycombinator.com/item?id={story.get('id') or story.get('objectID')}"


def _fetch_hn_top(keywords: list[str], limit: int) -> list[dict]:
    with httpx.Client(timeout=20) as client:
        ids = client.get("https://hacker-news.firebaseio.com/v0/topstories.json").json()[:limit]
        with ThreadPoolExecutor(max_workers=8) as pool:
            stories = [s for s in pool.map(lambda i: _fetch_hn_item(client, i), ids) if s]
    items = []
    for story in stories:
        if story.get("type") != "story" or not story.get("title"):
            continue
        title = story["title"]
        text = strip_html(story.get("text") or "")
        if keywords and not _matches_keywords(f"{title} {text}", keywords):
            continue
        items.append(
            {
                "url": _hn_item_url(story),
                "title": truncate(title, 480),
                "summary": truncate(
                    f"{text}\n\nHN score: {story.get('score', 0)}, comments: {story.get('descendants', 0)}".strip(),
                    4000,
                ),
                "author": story.get("by") or "",
                "published_at": datetime.fromtimestamp(story.get("time", 0), tz=timezone.utc).replace(tzinfo=None),
            }
        )
    return items


def _fetch_hn_algolia(mode: str, keywords: list[str], limit: int, min_comments: int) -> list[dict]:
    """Ask HN / Show HN / 高评论讨论：用 Algolia 搜索接口按时间倒序拉取。"""
    tags = {"ask": "ask_hn", "show": "show_hn"}.get(mode, "story")
    params = {"tags": tags, "hitsPerPage": min(max(limit * 2, 20), 100)}
    if mode == "discussion":
        params["numericFilters"] = f"num_comments>{min_comments or 40}"
    with httpx.Client(timeout=20) as client:
        resp = client.get(HN_ALGOLIA_URL, params=params)
    if resp.status_code != 200:
        raise RuntimeError(f"Hacker News 搜索失败 {resp.status_code}")
    items = []
    for hit in resp.json().get("hits", []):
        title = strip_html(hit.get("title") or "")
        if not title:
            continue
        text = strip_html(hit.get("story_text") or "")
        if keywords and not _matches_keywords(f"{title} {text}", keywords):
            continue
        items.append(
            {
                "url": hit.get("url") or f"https://news.ycombinator.com/item?id={hit.get('objectID')}",
                "title": truncate(title, 480),
                "summary": truncate(
                    f"{text}\n\nHN points: {hit.get('points', 0)}, comments: {hit.get('num_comments', 0)}".strip(),
                    4000,
                ),
                "author": hit.get("author") or "",
                "published_at": parse_dt(hit.get("created_at")),
            }
        )
        if len(items) >= limit:
            break
    return items


def fetch_hackernews(source: ContentSource) -> list[dict]:
    config = source.config or {}
    mode = str(config.get("mode") or "top").lower()
    keywords = [str(k).lower() for k in config.get("keywords") or []]
    limit = int(config.get("limit") or 30)
    if mode == "top":
        return _fetch_hn_top(keywords, limit)
    return _fetch_hn_algolia(mode, keywords, limit, int(config.get("min_comments") or 0))


def fetch_stackexchange(source: ContentSource) -> list[dict]:
    """Stack Overflow 等问题站点：官方 API，无 Key 每天 300 次额度。"""
    config = source.config or {}
    tags = [str(t) for t in config.get("tags") or []]
    if not tags:
        raise RuntimeError("Stack Exchange 来源需在 config 中配置 tags")
    site = str(config.get("site") or "stackoverflow")
    limit = min(int(config.get("limit") or 20), 50)
    min_score = int(config.get("min_score") or 0)
    params = {
        "site": site,
        "tagged": ";".join(tags),
        "sort": "creation",
        "order": "desc",
        "pagesize": limit,
        "filter": "withbody",
    }
    with httpx.Client(timeout=25) as client:
        resp = client.get("https://api.stackexchange.com/2.3/questions", params=params)
    if resp.status_code != 200:
        raise RuntimeError(f"Stack Exchange 请求失败 {resp.status_code}")
    items = []
    for row in resp.json().get("items", []):
        if int(row.get("score") or 0) < min_score:
            continue
        body = strip_html(row.get("body") or "")
        items.append(
            {
                "url": row.get("link") or "",
                "title": truncate(strip_html(row.get("title") or ""), 480),
                "summary": truncate(
                    f"{body}\n\ntags: {', '.join(row.get('tags') or [])} · score: {row.get('score', 0)} "
                    f"· answers: {row.get('answer_count', 0)}",
                    4000,
                ),
                "author": (row.get("owner") or {}).get("display_name") or "",
                "published_at": datetime.fromtimestamp(
                    int(row.get("creation_date") or 0), tz=timezone.utc
                ).replace(tzinfo=None),
            }
        )
    return items


def fetch_github_issues(source: ContentSource) -> list[dict]:
    """GitHub Issues：检索开发者高频问题与功能请求。"""
    config = source.config or {}
    queries = [str(q) for q in config.get("queries") or []]
    if not queries:
        repos = config.get("repos") or []
        queries = [f"repo:{repo} is:issue state:open" for repo in repos]
    if not queries:
        raise RuntimeError("GitHub Issues 来源需在 config 中配置 queries 或 repos")
    limit = min(int(config.get("limit") or 15), 30)
    sort = str(config.get("sort") or "created")
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "x-content-studio"}
    if settings.github_token:
        headers["Authorization"] = f"Bearer {settings.github_token}"
    items: list[dict] = []
    errors: list[str] = []
    with httpx.Client(timeout=25, headers=headers) as client:
        for query in queries[:5]:
            resp = client.get(
                "https://api.github.com/search/issues",
                params={"q": query, "sort": sort, "order": "desc", "per_page": limit},
            )
            if resp.status_code != 200:
                errors.append(f"{query}: HTTP {resp.status_code}")
                continue
            for issue in resp.json().get("items", []):
                if issue.get("pull_request") or not issue.get("html_url"):
                    continue
                repo = "/".join((issue.get("repository_url") or "").rsplit("/", 2)[-2:])
                body = strip_html(issue.get("body") or "")
                items.append(
                    {
                        "url": issue.get("html_url"),
                        "title": truncate(f"[{repo}] {issue.get('title') or ''}".strip(), 480),
                        "summary": truncate(
                            f"{body}\n\ncomments: {issue.get('comments', 0)} · label: "
                            f"{', '.join(x.get('name') for x in issue.get('labels') or [] if isinstance(x, dict))}",
                            4000,
                        ),
                        "author": (issue.get("user") or {}).get("login") or "",
                        "published_at": parse_dt(issue.get("created_at")),
                    }
                )
    if not items and errors:
        raise RuntimeError(f"GitHub Issues 采集失败: {'; '.join(errors)}")
    return items


def _fetch_reddit_comments(client: httpx.Client, permalink: str, limit: int = 2) -> list[str]:
    """抓帖子下的高赞评论，用于提取真实抱怨。失败时静默返回空。"""
    if not permalink:
        return []
    try:
        resp = client.get(
            f"https://www.reddit.com{permalink}.json",
            params={"limit": 20, "sort": "top", "raw_json": 1},
            timeout=10,
        )
        if resp.status_code != 200:
            return []
        listings = resp.json()
    except (httpx.HTTPError, ValueError):
        return []
    comments: list[str] = []
    try:
        children = listings[1].get("data", {}).get("children", [])
    except (IndexError, AttributeError):
        return []
    for child in children:
        data = child.get("data") or {}
        body = strip_html(data.get("body") or "").strip()
        if not body or data.get("author") in ("AutoModerator", "[deleted]"):
            continue
        comments.append(truncate(body, 400))
        if len(comments) >= limit:
            break
    return comments


def fetch_reddit(source: ContentSource) -> list[dict]:
    """Reddit：公开 JSON 接口。部分网络会被 Cloudflare 拦截，需海外网络。"""
    config = source.config or {}
    subreddits = [str(s).strip().lstrip("r/") for s in config.get("subreddits") or []]
    if not subreddits:
        raise RuntimeError("Reddit 来源需在 config 中配置 subreddits")
    limit = min(int(config.get("limit") or 15), 50)
    include_comments = config.get("include_comments", True)
    comment_limit = max(1, min(int(config.get("comment_limit") or 2), 5))
    comment_budget = max(1, min(int(config.get("comment_posts") or 5), limit))
    headers = {"User-Agent": "x-content-studio/1.0"}
    items: list[dict] = []
    errors: list[str] = []
    with httpx.Client(timeout=20, headers=headers, follow_redirects=True) as client:
        for sub in subreddits[:5]:
            resp = client.get(
                f"https://www.reddit.com/r/{sub}/new.json", params={"limit": limit, "raw_json": 1}
            )
            if resp.status_code != 200:
                errors.append(f"r/{sub}: HTTP {resp.status_code}")
                continue
            used_comments = 0
            for data in (child.get("data") or {} for child in resp.json().get("data", {}).get("children", [])):
                if data.get("stickied") or not data.get("title"):
                    continue
                permalink = data.get("permalink") or ""
                comments: list[str] = []
                if (
                    include_comments
                    and used_comments < comment_budget
                    and int(data.get("num_comments") or 0) > 0
                ):
                    comments = _fetch_reddit_comments(client, permalink, comment_limit)
                    used_comments += 1
                comment_text = "\n".join(f"- {comment}" for comment in comments)
                summary = (
                    f"{strip_html(data.get('selftext') or '')}\n\nr/{sub} "
                    f"· upvotes: {data.get('ups', 0)} · comments: {data.get('num_comments', 0)}"
                )
                if comment_text:
                    summary = f"{summary}\n\nTop comments:\n{comment_text}"
                items.append(
                    {
                        "url": "https://www.reddit.com" + permalink,
                        "title": truncate(data["title"], 480),
                        "summary": truncate(summary, 4000),
                        "author": data.get("author") or "",
                        "published_at": datetime.fromtimestamp(
                            int(data.get("created_utc") or 0), tz=timezone.utc
                        ).replace(tzinfo=None),
                    }
                )
    if not items and errors:
        raise RuntimeError(f"Reddit 采集失败: {'; '.join(errors)}（当前网络可能被 Cloudflare 拦截，需海外网络）")
    return items


def fetch_v2ex(source: ContentSource) -> list[dict]:
    """V2EX 免费赠送节点：官方 JSON 接口，免登录。
    可在 config.node 指定节点（默认 free），config.limit 控制条数。"""
    config = source.config or {}
    node = str(config.get("node") or "free")
    limit = min(max(int(config.get("limit") or 30), 1), 100)
    keywords = [str(k).lower() for k in config.get("keywords") or []]
    with httpx.Client(
        timeout=25, follow_redirects=True, headers={"User-Agent": BROWSER_UA}
    ) as client:
        resp = client.get(
            "https://v2ex.com/api/topics/show.json", params={"node_name": node}
        )
    if resp.status_code != 200:
        raise RuntimeError(f"V2EX 请求失败 {resp.status_code}")
    try:
        rows = resp.json()
    except ValueError:
        raise RuntimeError("V2EX 返回的不是合法 JSON")
    if not isinstance(rows, list):
        raise RuntimeError("V2EX 返回结构异常")
    items: list[dict] = []
    for row in rows[:limit]:
        title = strip_html(row.get("title") or "")
        url = row.get("url") or ""
        if not title or not url:
            continue
        content = strip_html(row.get("content") or "")
        if keywords and not _matches_keywords(f"{title} {content}", keywords):
            continue
        created = row.get("created")
        published_at = (
            datetime.fromtimestamp(int(created), tz=timezone.utc).replace(tzinfo=None)
            if created
            else None
        )
        author = (row.get("member") or {}).get("username") or ""
        items.append(
            {
                "url": url,
                "title": truncate(title, 480),
                "summary": truncate(
                    f"{content}\n\n回复: {row.get('replies', 0)} · V2EX/{node}", 4000
                ),
                "author": author,
                "published_at": published_at,
                "source_meta": {"kind": "deal", "deal_node": node, "deal_source": "v2ex"},
            }
        )
    return items


def fetch_tg_channel(source: ContentSource) -> list[dict]:
    """Telegram 公开频道网页版（t.me/s/<channel>），免登录抓取。
    在 config.channel 指定频道名（默认 baipiaotg）。用 data-post 切分消息，
    解析消息文本、时间与链接。网页版不稳定时抛错并落库，由后台查看。"""
    config = source.config or {}
    channel = str(config.get("channel") or "baipiaotg").strip().lstrip("@")
    if not channel:
        raise RuntimeError("TG 频道来源需在 config 中配置 channel")
    limit = min(max(int(config.get("limit") or 30), 1), 100)
    keywords = [str(k).lower() for k in config.get("keywords") or []]
    with httpx.Client(
        timeout=25, follow_redirects=True, headers={"User-Agent": BROWSER_UA}
    ) as client:
        resp = client.get(f"https://t.me/s/{channel}")
    if resp.status_code != 200:
        raise RuntimeError(f"TG 频道请求失败 {resp.status_code}")
    html = resp.text
    # 每条消息容器带 data-post="<channel>/<id>"（在 tgme_widget_message 上）
    blocks = html.split('data-post="')
    items: list[dict] = []
    for block in blocks[1:]:
        post_id = block.split('"', 1)[0]
        if not post_id or "/" not in post_id or not post_id.startswith(channel + "/"):
            continue
        # 消息正文：取 tgme_widget_message_text 到下一个标签之间的 HTML，去标签
        text_match = re.search(
            r'tgme_widget_message_text[^>]*>(.*?)</div>', block, re.DOTALL
        )
        if not text_match:
            continue
        raw_text = text_match.group(1)
        # 保留换行：把 <br> 换成换行，再剥离其余标签
        text = strip_html(re.sub(r"<br\s*/?>", "\n", raw_text)).strip()
        if not text:
            continue
        title = truncate(text.split("\n", 1)[0], 480)
        if keywords and not _matches_keywords(text, keywords):
            continue
        # 时间
        time_match = re.search(r'<time datetime="([^"]+)"', block)
        published_at = parse_dt(time_match.group(1)) if time_match else None
        link = f"https://t.me/{post_id}"
        items.append(
            {
                "url": link,
                "title": title,
                "summary": truncate(text, 4000),
                "author": channel,
                "published_at": published_at,
                "source_meta": {
                    "kind": "deal",
                    "deal_source": "telegram",
                    "deal_channel": channel,
                },
            }
        )
        if len(items) >= limit:
            break
    if not items:
        raise RuntimeError("TG 频道没解析到消息（页面结构可能变了或需要登录）")
    return items


FETCHERS = {
    "rss": fetch_rss,
    "github": fetch_github,
    "github_issues": fetch_github_issues,
    "hackernews": fetch_hackernews,
    "stackexchange": fetch_stackexchange,
    "reddit": fetch_reddit,
    "v2ex": fetch_v2ex,
    "tg_channel": fetch_tg_channel,
}


def fetch_source(source: ContentSource) -> list[dict]:
    # manual_* 是导入型来源（X 帖子 / GitHub 榜单），没有自动采集逻辑
    if source.source_type.startswith("manual"):
        return []
    fetcher = FETCHERS.get(source.source_type)
    if not fetcher:
        raise RuntimeError(f"不支持的来源类型: {source.source_type}")
    return fetcher(source)
