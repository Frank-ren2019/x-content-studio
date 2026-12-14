"""X 帖子拆解：抓正文、收评论、产出一份能照着做的方案 + 一条能发的帖子。

评论来源说明：X 官方 API 与网页在本机都不可达（x.com / api.x.com 连接被拦），
各家 nitter 镜像同样不通，只有 fxtwitter / vxtwitter 这类只读镜像能拿到正文。
所以评论默认靠人工粘贴，`fetch_replies()` 保留官方 API 尝试，通了就自动用。
"""

import logging
import re
from datetime import datetime, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import ThreadAnalysis
from .llm import chat_json

logger = logging.getLogger(__name__)

FX_API = "https://api.fxtwitter.com"
VX_API = "https://api.vxtwitter.com"
TIMEOUT = 20

URL_RE = re.compile(r"(?:x|twitter)\.com/([^/]+)/status(?:es)?/(\d+)")
STATUS_RE = re.compile(r"(?:x|twitter)\.com/i(?:/web)?/status/(\d+)")
NOISE_RE = re.compile(
    r"(^\s*@\w+\s*$)|(\d+\s*(小时|分钟|秒|天)前)|(^\s*\d+[\.\s]*$)|(^\s*[·・]\s*$)|(^翻译$)|(^查看翻译$)"
)

MAX_COMMENTS = 200
MAX_COMMENT_CHARS = 400


class XThreadError(RuntimeError):
    pass


def parse_url(raw: str) -> tuple[str, str]:
    """返回 (screen_name, tweet_id)；screen_name 可能为空。"""
    text = (raw or "").strip()
    match = URL_RE.search(text)
    if match:
        return match.group(1), match.group(2)
    match = STATUS_RE.search(text)
    if match:
        return "", match.group(1)
    if text.isdigit():
        return "", text
    raise XThreadError("请粘贴完整的 X 帖子链接")


def _pick(payload: dict) -> dict | None:
    """兼容 fxtwitter v1 / v2 与 vxtwitter 三种返回结构。"""
    status = payload.get("status") or payload.get("tweet") or payload
    if not isinstance(status, dict) or not status.get("id"):
        return None
    author = payload.get("author") or status.get("author") or {}
    if isinstance(author, dict) and author.get("screen_name"):
        screen_name = author["screen_name"]
        name = author.get("name") or ""
        followers = author.get("followers") or 0
        description = author.get("description") or ""
    else:
        screen_name = status.get("user_screen_name") or status.get("screen_name") or ""
        name = status.get("user_name") or ""
        followers = status.get("user_followers") or 0
        description = status.get("user_description") or ""
    stats = status.get("stats") or {}
    created = status.get("created_timestamp")
    created_at = status.get("created_at") or ""
    if created:
        try:
            created_at = datetime.fromtimestamp(int(created), tz=timezone.utc).isoformat()
        except (TypeError, ValueError, OSError):
            pass
    metrics = {
        "likes": status.get("likes") or stats.get("likes") or 0,
        "retweets": status.get("reposts") or status.get("retweets") or stats.get("reposts") or 0,
        "replies": status.get("replies") or stats.get("replies") or 0,
        "quotes": status.get("quotes") or stats.get("quotes") or 0,
        "views": status.get("views") or 0,
    }
    return {
        "id": str(status["id"]),
        "url": status.get("url") or f"https://x.com/i/status/{status['id']}",
        "text": status.get("text") or status.get("raw_text") or "",
        "lang": status.get("lang") or "",
        "created_at": created_at,
        "screen_name": screen_name,
        "name": name,
        "followers": followers,
        "description": description,
        "metrics": metrics,
        "replying_to": status.get("replying_to"),
    }


def fetch_tweet(tweet_id: str, screen_name: str = "") -> dict:
    """按 fxtwitter v2 → fxtwitter v1 → vxtwitter 依次尝试，只读，不消耗任何额度。"""
    errors: list[str] = []
    urls = [f"{FX_API}/2/status/{tweet_id}"]
    if screen_name:
        urls.append(f"{FX_API}/{screen_name}/status/{tweet_id}")
    urls.append(f"{FX_API}/status/{tweet_id}")
    urls.append(f"{VX_API}/{screen_name or 'i'}/status/{tweet_id}")

    with httpx.Client(timeout=TIMEOUT, follow_redirects=True) as client:
        for url in urls:
            try:
                resp = client.get(url, headers={"User-Agent": "Mozilla/5.0"})
            except Exception as exc:
                errors.append(f"{url.split('/')[2]}: {type(exc).__name__}")
                continue
            if resp.status_code != 200:
                errors.append(f"{url.split('/')[2]}: HTTP {resp.status_code}")
                continue
            try:
                payload = resp.json()
            except ValueError:
                errors.append(f"{url.split('/')[2]}: 返回非 JSON")
                continue
            picked = _pick(payload)
            if picked and picked["text"].strip():
                return picked
            errors.append(f"{url.split('/')[2]}: 没有正文")
    raise XThreadError("抓不到这条帖子（可能已删除、受保护或链接有误）：" + "；".join(errors[:3]))


def fetch_replies(tweet_id: str) -> tuple[list[str], str]:
    """尝试用官方 API 拉回复。拿不到就返回空列表和一句原因，不抛异常。"""
    if not settings.x_api_base:
        return [], "未配置 X API 地址"
    url = f"{settings.x_api_base}/2/tweets/search/recent"
    params = {
        "query": f"conversation_id:{tweet_id} -is:retweet",
        "max_results": 100,
        "tweet.fields": "text,author_id,created_at,public_metrics",
        "expansions": "author_id",
        "user.fields": "username,name",
    }
    try:
        from .x_client import get_valid_token

        token = None
        try:
            from ..db import SessionLocal

            with SessionLocal() as db:
                token = get_valid_token(db)
        except Exception as exc:  # 未授权 / 网络不通
            name = type(exc).__name__
            if name in ("ProxyError", "ConnectError", "ConnectTimeout", "ReadTimeout", "SSLError", "RemoteProtocolError"):
                return [], f"本机连不上 X API（{name}），只能手动粘贴评论"
            return [], f"没有可用的 X 授权（{name}），只能手动粘贴评论"
        with httpx.Client(timeout=8) as client:
            resp = client.get(url, params=params, headers={"Authorization": f"Bearer {token}"})
    except Exception as exc:
        return [], f"本机连不上 X API（{type(exc).__name__}），只能手动粘贴评论"
    if resp.status_code == 402:
        return [], "X API 额度已耗尽（402），只能手动粘贴评论"
    if resp.status_code in (401, 403):
        return [], f"当前 API 档位不支持搜索回复（{resp.status_code}），只能手动粘贴评论"
    if resp.status_code >= 400:
        return [], f"X API 返回 {resp.status_code}，只能手动粘贴评论"
    data = resp.json()
    users = {u["id"]: u.get("username") or "" for u in ((data.get("includes") or {}).get("users") or [])}
    rows: list[str] = []
    for tweet in data.get("data") or []:
        text = (tweet.get("text") or "").strip()
        if not text:
            continue
        handle = users.get(tweet.get("author_id") or "", "")
        rows.append(f"@{handle}：{text}" if handle else text)
    return rows[:MAX_COMMENTS], "" if rows else "API 没有返回回复"


def clean_comments(raw: str) -> list[str]:
    """把粘贴进来的评论区文本整理成一条条，去掉点赞数、时间、@ 之类的噪音。"""
    if not raw or not raw.strip():
        return []
    rows: list[str] = []
    for line in raw.splitlines():
        text = line.strip()
        if not text or NOISE_RE.search(text):
            continue
        if len(text) < 4:
            continue
        rows.append(text[:MAX_COMMENT_CHARS])
    return rows[:MAX_COMMENTS]


SYSTEM_PROMPT = """你在帮一个中文内容创作者干活。他扔给你一条 X 帖子，可能还带评论区。
你要交两样东西：这人到底想要什么、一个能照着做的答案；再写一条能发出去、有人愿意接话的帖子。

写作规矩（违反就算失败）：
1. 说人话。像跟朋友聊天，不像写报告。
2. 禁用词：首先、其次、再次、最后、综上、总的来说、值得注意的是、赋能、闭环、生态、抓手、维度、助力、打法、范式、底层逻辑。
3. 句子短。一句说一件事，可以有半句话。
4. 有数字、有条件再下结论。给不出就写"看情况"，并说清看什么情况。
5. 不确定就写不确定。绝不编数据、编案例、编人名。
6. 不客套。不要"希望对你有帮助""以上仅供参考"。
7. 结论要敢下。他要的是"该怎么办"，不是"各种可能都有"。
8. 不编政策名、机构名、条款号。帖子里没提的，最多说"去官网查"，不要点名具体计划。真要提，后面必须跟一句"自己去官网核一遍"。
9. steps 写不出"找谁、在哪办、花多少钱"的就删掉。宁可三步，不要凑五步。
10. 帖子草稿第一句必须是钩子：具体数字、反常识判断、或者一句大实话。结尾抛一个二选一或具体问题。
11. 草稿里不要出现：求大佬指点、求真实经历、有没有过来人、大家怎么看、欢迎讨论、说说你的看法。

关于评论区：只写评论区里真实出现过的观点，没看到就留空数组，不要替网友想象。
评论和正文打架的时候，把矛盾点指出来。
如果拿到的是第三方工具对评论区的总结、而不是原始评论，总结里提到的观点照样算"网友说过"，
consensus / disagreements / traps 要按它填，不要因为没看到一条条原始评论就留空。
但总结没提到的东西，一样不许补。

只输出 JSON，不要任何解释。"""

USER_TEMPLATE = """帖子作者：@{screen_name}（{name}，粉丝 {followers}）
发布时间：{created_at}
互动：赞 {likes} / 转 {retweets} / 回 {replies}
原帖语言：{lang}

正文：
{text}

{comment_section}

按这个结构输出 JSON：
{{
  "title": "一句话说清这帖在问什么，20 字内，口语",
  "ask": "他真正想要的答案，1-2 句，别复述原文",
  "facts": ["帖子里给出的硬信息：身份、预算、时间、地点、已经做了什么"],
  "consensus": ["评论区多数人怎么说，带上数字或条件"],
  "disagreements": ["评论区明显对立的说法，各一句"],
  "traps": ["评论里提到的坑、骗局信号、隐藏成本"],
  "verdict": "一句话结论，带数字或条件：该不该、值不值、先做哪一步",
  "steps": ["能直接照做的步骤，3-5 步，每步写清找谁/在哪/多少钱"],
  "cost": "真实成本区间，钱和时间都要",
  "risks": ["照做之后仍可能失败的点"],
  "post": "能直接发的帖子，120 字以内：钩子 + 一个可核对的事实 + 一个具体问题，不要话题标签"
}}"""


def _as_list(value) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def analyze(db: Session, tweet: dict, comments: list[str], raw_comments: str = "", reference: str = "") -> dict:
    ref_text = (reference or "").strip()[:4000]
    if comments:
        comment_section = "评论区（%d 条）：\n%s" % (
            len(comments),
            "\n".join(f"{i + 1}. {c}" for i, c in enumerate(comments)),
        )
        if ref_text:
            comment_section += (
                "\n\n第三方工具读完原帖和评论区后的总结（当评论证据用，不要照抄它的措辞）：\n" + ref_text
            )
    elif ref_text:
        comment_section = (
            "评论区：没抓到一条条原始评论，只有下面这份第三方工具读完评论区后的总结。\n"
            "这份总结里提到的网友观点，就当成评论区里说过的话来用。\n\n" + ref_text
        )
    else:
        comment_section = "评论区（0 条）：（没有评论，只有正文）"

    user = USER_TEMPLATE.format(
        screen_name=tweet.get("screen_name") or "unknown",
        name=tweet.get("name") or "",
        followers=tweet.get("followers") or 0,
        created_at=tweet.get("created_at") or "",
        likes=(tweet.get("metrics") or {}).get("likes", 0),
        retweets=(tweet.get("metrics") or {}).get("retweets", 0),
        replies=(tweet.get("metrics") or {}).get("replies", 0),
        lang=tweet.get("lang") or "",
        text=(tweet.get("text") or "").strip(),
        comment_section=comment_section,
    )
    data = chat_json(db, SYSTEM_PROMPT, user, temperature=0.6)

    return {
        "title": str(data.get("title") or "").strip(),
        "ask": str(data.get("ask") or "").strip(),
        "facts": _as_list(data.get("facts")),
        "consensus": _as_list(data.get("consensus")),
        "disagreements": _as_list(data.get("disagreements")),
        "traps": _as_list(data.get("traps")),
        "verdict": str(data.get("verdict") or "").strip(),
        "steps": _as_list(data.get("steps")),
        "cost": str(data.get("cost") or "").strip(),
        "risks": _as_list(data.get("risks")),
        "post": str(data.get("post") or "").strip(),
        "comment_count": len(comments),
        "reference_used": bool(ref_text),
    }


# ---------------------------------------------------------------- 拆解记录

def record_dict(row: ThreadAnalysis, with_detail: bool = False) -> dict:
    """记录列表/详情共用的序列化。列表不带正文和完整结果，省流量。"""
    data = {
        "id": row.id,
        "tweet_id": row.tweet_id,
        "url": row.url,
        "screen_name": row.screen_name,
        "name": row.name,
        "title": row.title,
        "comment_count": row.comment_count,
        "draft_id": row.draft_id,
        "item_id": row.item_id,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "has_post": bool((row.result or {}).get("post")),
    }
    if with_detail:
        data.update(
            {
                "text": row.text,
                "comments_raw": row.comments_raw,
                "comments": row.comments or [],
                "reference": row.reference,
                "result": row.result or {},
            }
        )
    return data


def save_record(
    db: Session,
    tweet: dict,
    comments: list[str],
    raw_comments: str,
    reference: str,
    result: dict,
) -> ThreadAnalysis:
    """把一次拆解存成历史记录。不提交事务，由调用方统一 commit。"""
    row = ThreadAnalysis(
        tweet_id=str(tweet.get("id") or ""),
        url=str(tweet.get("url") or "")[:600],
        screen_name=str(tweet.get("screen_name") or "")[:80],
        name=str(tweet.get("name") or "")[:120],
        title=str(result.get("title") or "")[:200],
        text=str(tweet.get("text") or ""),
        comments_raw=str(raw_comments or ""),
        comments=list(comments or []),
        reference=str(reference or ""),
        result=dict(result or {}),
        comment_count=len(comments or []),
    )
    db.add(row)
    db.flush()
    return row


def list_records(db: Session, limit: int = 60, keyword: str = "") -> list[ThreadAnalysis]:
    stmt = select(ThreadAnalysis).order_by(ThreadAnalysis.id.desc()).limit(limit)
    if keyword:
        like = f"%{keyword}%"
        stmt = (
            select(ThreadAnalysis)
            .where(
                (ThreadAnalysis.title.like(like))
                | (ThreadAnalysis.screen_name.like(like))
                | (ThreadAnalysis.text.like(like))
            )
            .order_by(ThreadAnalysis.id.desc())
            .limit(limit)
        )
    return list(db.execute(stmt).scalars())


def get_record(db: Session, record_id: int) -> ThreadAnalysis:
    row = db.get(ThreadAnalysis, record_id)
    if row is None:
        raise XThreadError("拆解记录不存在")
    return row


def delete_record(db: Session, record_id: int) -> None:
    row = db.get(ThreadAnalysis, record_id)
    if row is not None:
        db.delete(row)
        db.commit()
