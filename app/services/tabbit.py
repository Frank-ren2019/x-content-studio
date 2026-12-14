"""从 Tabbit 面板读模型总结。

背景：本机连不上 x.com，评论拿不到；Tabbit 能在它自己的环境里打开链接并总结页面（含评论）。
它的 join 接口是 SSE，只要登录 cookie 就能读，不需要签名头。但 web.tabbit.ai 对 curl 会返回
403（网关按 TLS/JS 指纹拦），所以用真实 Chromium 跑 `app/scripts/tabbit_fetch.py` 取数据。
"""

import json
import logging
import os
import re
import subprocess
from pathlib import Path

from sqlalchemy.orm import Session

from ..security import decrypt_secret, encrypt_secret
from .store import get_setting, set_setting

logger = logging.getLogger(__name__)

ROOM_RE = re.compile(r"/panel/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})")
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "tabbit_fetch.py"
TIMEOUT = 90
DIGEST_LIMIT = 6000


class TabbitError(RuntimeError):
    pass


def parse_room_id(raw: str) -> str:
    text = (raw or "").strip()
    match = ROOM_RE.search(text)
    if match:
        return match.group(1)
    if UUID_RE.match(text):
        return text
    raise TabbitError("请粘贴 Tabbit 面板链接（形如 https://web.tabbit.ai/panel/xxxx）或会话 ID")


def get_token(db: Session) -> str:
    return decrypt_secret(get_setting(db, "tabbit_token_enc"))


def save_token(db: Session, token: str) -> None:
    value = (token or "").strip()
    if value:
        set_setting(db, "tabbit_token_enc", encrypt_secret(value))


def _python() -> str:
    """挑一个装了 playwright 的解释器：优先环境变量，其次系统 python3。"""
    configured = os.environ.get("TABBIT_PYTHON", "").strip()
    if configured:
        return configured
    return "/usr/bin/python3"


def fetch_room(room_id: str, token: str) -> list[dict]:
    if not token:
        raise TabbitError("还没有配置 Tabbit 登录 token，先到「设置 - Tabbit」里填")
    # Playwright 会拉起 Node 驱动，NODE_OPTIONS 里注入的沙箱 shim 绑定了启动时的
    # execution attempt ID；服务跑久了那个 ID 会失效，驱动直接崩（报
    # 'PlaywrightContextManager' object has no attribute '_playwright'）。
    # 子进程不需要这层注入，去掉即可，避免每次重启服务续命。
    env = {k: v for k, v in os.environ.items() if k != "NODE_OPTIONS"}
    env["TABBIT_TOKEN"] = token
    try:
        proc = subprocess.run(
            [_python(), str(SCRIPT), room_id],
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise TabbitError("读取 Tabbit 超时，稍后再试") from exc
    except FileNotFoundError as exc:
        raise TabbitError(f"找不到 Python 解释器：{_python()}") from exc

    raw = (proc.stdout or "").strip()
    if not raw:
        detail = (proc.stderr or "").strip().splitlines()
        raise TabbitError("读取失败：" + (detail[-1] if detail else f"退出码 {proc.returncode}"))
    try:
        payload = json.loads(raw.splitlines()[-1])
    except json.JSONDecodeError as exc:
        raise TabbitError("读取结果不是 JSON：" + raw[:200]) from exc
    if not payload.get("ok"):
        raise TabbitError(str(payload.get("error") or "未知错误"))
    return payload.get("messages") or []


def pick_summary(messages: list[dict]) -> dict:
    """取最后一条助手回复当总结，另外拼一份完整证据。

    只看最后一条不够：用户常追问「再简洁些」，最后那版是压缩过的，
    早期回复里「有人觉得这个价也正常」这种对立观点会被压掉。
    所以 digest 把所有助手回复按时间倒序尽量塞进来，给模型当评论证据。
    """
    assistant: list[str] = []
    prompt = ""
    for msg in messages:
        role = (msg.get("role") or "").lower()
        content = (msg.get("content") or "").strip()
        if not content:
            continue
        if role == "user":
            prompt = content
        elif role == "assistant":
            assistant.append(content)
    if not assistant:
        raise TabbitError("这个会话里还没有模型的回复")

    seen: set[str] = set()
    kept: list[str] = []
    total = 0
    for text in reversed(assistant):  # 新的优先，超长时先丢早期的
        key = text[:120]
        if key in seen:
            continue
        seen.add(key)
        if total + len(text) > DIGEST_LIMIT:
            break
        kept.append(text)
        total += len(text)
    digest = "\n\n".join(reversed(kept))

    return {
        "summary": assistant[-1],
        "digest": digest,
        "prompt": prompt,
        "message_count": len(messages),
    }
