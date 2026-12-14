"""运行时配置：优先读数据库设置，未设置时回退到 .env。"""

from sqlalchemy.orm import Session

from ..config import settings
from ..security import decrypt_secret, encrypt_secret
from .store import get_setting, set_setting


def mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "****"
    return f"{value[:4]}****{value[-4:]}"


def get_llm_config(db: Session) -> dict:
    return {
        "base_url": get_setting(db, "llm_base_url") or settings.llm_base_url,
        "model": get_setting(db, "llm_model") or settings.llm_model,
        "api_key": decrypt_secret(get_setting(db, "llm_api_key_enc")) or settings.llm_api_key,
    }


def save_llm_config(
    db: Session,
    base_url: str | None = None,
    model: str | None = None,
    api_key: str | None = None,
) -> None:
    if base_url is not None and base_url.strip():
        set_setting(db, "llm_base_url", base_url.strip())
    if model is not None and model.strip():
        set_setting(db, "llm_model", model.strip())
    if api_key is not None and api_key.strip():
        set_setting(db, "llm_api_key_enc", encrypt_secret(api_key.strip()))


def get_github_token(db: Session) -> str:
    return decrypt_secret(get_setting(db, "github_token_enc")) or settings.github_token


def save_github_token(db: Session, token: str | None = None) -> None:
    if token is not None and token.strip():
        set_setting(db, "github_token_enc", encrypt_secret(token.strip()))


def get_x_config(db: Session) -> dict:
    return {
        "client_id": get_setting(db, "x_client_id") or settings.x_client_id,
        "client_secret": decrypt_secret(get_setting(db, "x_client_secret_enc")) or settings.x_client_secret,
        "redirect_uri": get_setting(db, "x_redirect_uri") or settings.x_redirect_uri,
    }


def save_x_config(
    db: Session,
    client_id: str | None = None,
    client_secret: str | None = None,
    redirect_uri: str | None = None,
) -> None:
    if client_id is not None and client_id.strip():
        set_setting(db, "x_client_id", client_id.strip())
    if client_secret is not None and client_secret.strip():
        set_setting(db, "x_client_secret_enc", encrypt_secret(client_secret.strip()))
    if redirect_uri is not None and redirect_uri.strip():
        set_setting(db, "x_redirect_uri", redirect_uri.strip())
