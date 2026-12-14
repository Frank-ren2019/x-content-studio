import logging
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx
from sqlalchemy.orm import Session

from ..config import settings
from ..models import OAuthState, utcnow
from ..security import code_challenge, decrypt_secret, encrypt_secret, new_state
from ..utils import iso
from .app_settings import get_x_config
from .store import delete_setting, get_setting, set_setting

logger = logging.getLogger(__name__)

SCOPES = "tweet.read tweet.write users.read offline.access"
TOKEN_KEYS = ("x_access_token", "x_refresh_token", "x_expires_at", "x_user_id", "x_username")


class XError(RuntimeError):
    pass


def build_authorize_url(db: Session) -> str:
    config = get_x_config(db)
    if not config["client_id"]:
        raise XError("未配置 X Client ID，请先在「设置」页填写")
    state, verifier = new_state()
    db.query(OAuthState).filter(OAuthState.created_at < utcnow() - timedelta(hours=1)).delete()
    db.add(OAuthState(state=state, code_verifier=verifier))
    db.commit()

    params = {
        "response_type": "code",
        "client_id": config["client_id"],
        "redirect_uri": config["redirect_uri"],
        "scope": SCOPES,
        "state": state,
        "code_challenge": code_challenge(verifier),
        "code_challenge_method": "S256",
    }
    return f"{settings.x_authorize_url}?{urlencode(params)}"


def _token_request(db: Session, data: dict) -> dict:
    config = get_x_config(db)
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    auth = None
    if config["client_secret"]:
        auth = (config["client_id"], config["client_secret"])
    else:
        data = {**data, "client_id": config["client_id"]}
    with httpx.Client(timeout=40) as client:
        resp = client.post(f"{settings.x_api_base}/2/oauth2/token", data=data, headers=headers, auth=auth)
    if resp.status_code >= 400:
        raise XError(f"获取 Token 失败 {resp.status_code}: {resp.text[:300]}")
    return resp.json()


def _store_tokens(db: Session, payload: dict) -> None:
    set_setting(db, "x_access_token", encrypt_secret(payload["access_token"]))
    if payload.get("refresh_token"):
        set_setting(db, "x_refresh_token", encrypt_secret(payload["refresh_token"]))
    expires_at = int(time.time()) + int(payload.get("expires_in") or 7200)
    set_setting(db, "x_expires_at", str(expires_at))


def exchange_code(db: Session, state: str, code: str) -> None:
    row = db.get(OAuthState, state)
    if not row:
        raise XError("授权 state 无效或已过期，请重新发起授权")
    payload = _token_request(
        db,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": get_x_config(db)["redirect_uri"],
            "code_verifier": row.code_verifier,
        },
    )
    db.delete(row)
    db.commit()
    _store_tokens(db, payload)
    me = _api_get(db, "/2/users/me")
    data = me.get("data") or {}
    set_setting(db, "x_user_id", str(data.get("id") or ""))
    set_setting(db, "x_username", str(data.get("username") or ""))


def get_valid_token(db: Session) -> str:
    access = decrypt_secret(get_setting(db, "x_access_token"))
    if not access:
        raise XError("X 账号未授权")
    expires_at = int(get_setting(db, "x_expires_at") or 0)
    if expires_at and time.time() > expires_at - 120:
        refresh = decrypt_secret(get_setting(db, "x_refresh_token"))
        if not refresh:
            raise XError("Token 已过期且没有 refresh_token，请重新授权")
        payload = _token_request(db, {"grant_type": "refresh_token", "refresh_token": refresh})
        _store_tokens(db, payload)
        access = payload["access_token"]
        logger.info("X token 已刷新")
    return access


def _api_get(db: Session, path: str, params: dict | None = None) -> dict:
    token = get_valid_token(db)
    with httpx.Client(timeout=40) as client:
        resp = client.get(
            f"{settings.x_api_base}{path}",
            params=params or {},
            headers={"Authorization": f"Bearer {token}"},
        )
    if resp.status_code >= 400:
        raise XError(f"X API 请求失败 {resp.status_code}: {resp.text[:300]}")
    return resp.json()


def fetch_tweet(db: Session, tweet_id: str) -> dict:
    """读取单条帖子，用于链接导入。每次消耗一次 X 读取额度。"""
    token = get_valid_token(db)
    params = {
        "tweet.fields": "public_metrics,created_at,author_id,lang,note_tweet",
        "expansions": "author_id",
        "user.fields": "username,name",
    }
    with httpx.Client(timeout=40) as client:
        resp = client.get(
            f"{settings.x_api_base}/2/tweets/{tweet_id}",
            params=params,
            headers={"Authorization": f"Bearer {token}"},
        )
    if resp.status_code >= 400:
        raise XError(f"读取帖子失败 {resp.status_code}: {resp.text[:300]}")
    payload = resp.json()
    data = payload.get("data") or {}
    if not data.get("id"):
        raise XError("X 未返回帖子内容，可能已被删除或不可见")
    user = ((payload.get("includes") or {}).get("users") or [{}])[0]
    text = (data.get("note_tweet") or {}).get("text") or data.get("text") or ""
    return {
        "id": str(data["id"]),
        "text": text,
        "created_at": data.get("created_at"),
        "lang": data.get("lang") or "",
        "username": user.get("username") or "",
        "name": user.get("name") or "",
        "metrics": data.get("public_metrics") or {},
    }


def publish_thread(db: Session, texts: list[str], quote_tweet_id: str | None = None) -> list[str]:
    token = get_valid_token(db)
    ids: list[str] = []
    reply_to: str | None = None
    with httpx.Client(timeout=40) as client:
        for text in texts:
            body: dict = {"text": text}
            if quote_tweet_id and not reply_to:
                body["quote_tweet_id"] = quote_tweet_id
            if reply_to:
                body["reply"] = {"in_reply_to_tweet_id": reply_to}
            resp = client.post(
                f"{settings.x_api_base}/2/tweets",
                json=body,
                headers={"Authorization": f"Bearer {token}"},
            )
            if resp.status_code >= 400:
                raise XError(f"发布失败 {resp.status_code}: {resp.text[:300]}")
            data = resp.json().get("data") or {}
            tweet_id = str(data.get("id") or "")
            if not tweet_id:
                raise XError(f"发布返回缺少帖子 ID: {resp.text[:200]}")
            ids.append(tweet_id)
            reply_to = tweet_id
    return ids


def status(db: Session) -> dict:
    access = decrypt_secret(get_setting(db, "x_access_token"))
    expires_at = int(get_setting(db, "x_expires_at") or 0)
    config = get_x_config(db)
    return {
        "connected": bool(access),
        "username": get_setting(db, "x_username"),
        "expires_at": iso(
            None
            if not expires_at
            else datetime.fromtimestamp(expires_at, tz=timezone.utc).replace(tzinfo=None)
        ),
        "client_configured": bool(config["client_id"]),
        "client_id": config["client_id"],
        "client_secret_configured": bool(config["client_secret"]),
        "redirect_uri": config["redirect_uri"],
    }


def disconnect(db: Session) -> None:
    for key in TOKEN_KEYS:
        delete_setting(db, key)
