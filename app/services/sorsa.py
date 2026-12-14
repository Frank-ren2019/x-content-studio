"""Sorsa API：通过第三方只读接口拿 X 帖子的完整评论区。

Sorsa 提供 POST /comments（每页 20 条，next_cursor 翻页），无需 X 开发者账号，
只要一个 ApiKey。新账号送 100 次免费请求，用量可在设置页看。
这是「自动抓评论」的唯一通道：纯 HTTP，不依赖浏览器，部署到服务器也能跑。
"""

import logging
import re

import httpx
from sqlalchemy.orm import Session

from ..security import decrypt_secret, encrypt_secret
from .store import get_setting, set_setting

logger = logging.getLogger(__name__)

BASE = "https://api.sorsa.io/v3"
COMMENTS_PATH = "/comments"
TIMEOUT = 30
MAX_PAGES = 15  # 15 页 × 20 条 = 最多 300 条，够拆一条帖子
STATUS_RE = re.compile(r"/status/(\d+)")


class SorsaError(RuntimeError):
    pass


def get_key(db: Session) -> str:
    return decrypt_secret(get_setting(db, "sorsa_api_key_enc"))


def save_key(db: Session, key: str) -> None:
    value = (key or "").strip()
    if value:
        set_setting(db, "sorsa_api_key_enc", encrypt_secret(value))


def _tweet_id(url: str) -> str:
    text = (url or "").strip()
    match = STATUS_RE.search(text)
    if match:
        return match.group(1)
    if text.isdigit():
        return text
    raise SorsaError("请提供 X 帖子链接或推文 ID")


def fetch_comments(db: Session, url: str, max_pages: int = MAX_PAGES) -> list[dict]:
    """返回 [{'handle':..., 'text':...}, ...]，供 x_thread 直接复用。"""
    key = get_key(db)
    if not key:
        raise SorsaError("还没有配置 Sorsa API Key，先到「设置 - 评论接口」里填")
    tweet_id = _tweet_id(url)
    link = f"https://x.com/i/status/{tweet_id}"

    results: list[dict] = []
    cursor = ""
    seen: set[str] = set()
    headers = {"ApiKey": key, "Content-Type": "application/json"}

    with httpx.Client(timeout=TIMEOUT, headers=headers) as client:
        for _ in range(max_pages):
            body = {"tweet_link": link, "order_by": "Relevance"}
            if cursor:
                body["next_cursor"] = cursor
            try:
                resp = client.post(f"{BASE}{COMMENTS_PATH}", json=body)
            except httpx.RequestError as exc:
                raise SorsaError(f"请求 Sorsa 失败：{exc}") from exc
            if resp.status_code in (401, 403):
                raise SorsaError("Sorsa API Key 无效或已过期，去设置页换一个")
            if resp.status_code == 429:
                raise SorsaError("Sorsa 免费额度用完了或请求太快，稍后再试")
            if resp.status_code != 200:
                raise SorsaError(f"Sorsa 返回 {resp.status_code}：{resp.text[:120]}")
            try:
                data = resp.json()
            except ValueError as exc:
                raise SorsaError("Sorsa 返回的不是 JSON") from exc

            for tweet in data.get("tweets") or []:
                text = (tweet.get("full_text") or "").strip()
                if not text:
                    continue
                tweet_id_str = str(tweet.get("id") or "")
                if tweet_id_str and tweet_id_str in seen:
                    continue
                if tweet_id_str:
                    seen.add(tweet_id_str)
                handle = ((tweet.get("user") or {}).get("username") or "").strip()
                results.append({"handle": handle, "text": text})

            cursor = data.get("next_cursor") or ""
            if not cursor:
                break

    if not results:
        raise SorsaError("这条帖子在 Sorsa 里没有读到评论")
    logger.info("Sorsa 抓到 %d 条评论（tweet %s）", len(results), tweet_id)
    return results


def comments_to_lines(comments: list[dict]) -> list[str]:
    """把 [{'handle','text'}] 拍平成「@handle：正文」的行，供拆解链路使用。"""
    rows: list[str] = []
    for item in comments:
        handle = (item.get("handle") or "").strip()
        text = " ".join((item.get("text") or "").split())
        if not text:
            continue
        rows.append(f"@{handle}：{text}" if handle else text)
    return rows
