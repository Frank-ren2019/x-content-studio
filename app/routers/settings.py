from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..deps import current_user
from ..schemas import GeneralSettingsIn
from ..services.app_settings import (
    get_github_token,
    get_llm_config,
    get_x_config,
    mask_secret,
    save_github_token,
    save_llm_config,
    save_x_config,
)
from ..services.store import get_max_posts_per_day, set_setting
from ..services.translate import PROVIDERS, get_provider

router = APIRouter(dependencies=[Depends(current_user)])


@router.get("/api/settings")
def read_settings(db: Session = Depends(get_db)):
    llm = get_llm_config(db)
    x = get_x_config(db)
    github_token = get_github_token(db)
    return {
        "llm_configured": bool(llm["api_key"]),
        "llm_model": llm["model"],
        "llm_base_url": llm["base_url"],
        "llm_key_masked": mask_secret(llm["api_key"]),
        "x_client_id": x["client_id"],
        "x_client_secret_configured": bool(x["client_secret"]),
        "x_redirect_uri": x["redirect_uri"],
        "github_token_configured": bool(github_token),
        "github_token_masked": mask_secret(github_token),
        "max_posts_per_day": get_max_posts_per_day(db, settings.max_posts_per_day),
        "scheduler_enabled": settings.scheduler_enabled,
        "translate_provider": get_provider(db),
    }


@router.put("/api/settings")
def update_settings(payload: GeneralSettingsIn, db: Session = Depends(get_db)):
    if payload.max_posts_per_day is not None:
        value = max(1, min(20, payload.max_posts_per_day))
        set_setting(db, "max_posts_per_day", str(value))
    if payload.translate_provider in PROVIDERS:
        set_setting(db, "translate_provider", payload.translate_provider)
    save_llm_config(
        db,
        base_url=payload.llm_base_url,
        model=payload.llm_model,
        api_key=payload.llm_api_key,
    )
    save_x_config(
        db,
        client_id=payload.x_client_id,
        client_secret=payload.x_client_secret,
        redirect_uri=payload.x_redirect_uri,
    )
    save_github_token(db, payload.github_token)
    return read_settings(db)
