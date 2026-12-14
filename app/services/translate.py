"""中文译文：按需批量翻译并落库缓存，避免重复请求。

两条通道：
- free：Bing 网页接口 + MyMemory 兜底，不需要 Key，不消耗模型额度（默认）。
- llm：调用配置的大模型，质量更好但会计费。

通道由设置项 translate_provider 控制，可在「设置 - 翻译通道」切换。
"""

import json
import logging

from sqlalchemy.orm import Session

from .free_translate import FreeTranslateError, needs_translation
from .free_translate import translate_many as free_translate_many
from .llm import LLMError, chat_json
from .store import get_setting

logger = logging.getLogger(__name__)

BATCH_SIZE = 10
SUMMARY_LIMIT = 700
PROVIDERS = ("free", "llm")
DEFAULT_PROVIDER = "free"

SYSTEM_PROMPT = (
    "你是技术内容翻译。把用户给出的 JSON 字符串数组逐条翻译成简体中文，"
    "产品名、模型名、代码、命令、版本号保持原文。"
    '只返回 JSON：{"items": ["译文1", "译文2", ...]}，数量与顺序必须和输入完全一致，不要解释。'
)

__all__ = [
    "BATCH_SIZE",
    "SUMMARY_LIMIT",
    "PROVIDERS",
    "TranslateError",
    "get_provider",
    "needs_translation",
    "translate_texts",
]


class TranslateError(RuntimeError):
    """翻译失败，通道不限（免费通道与模型通道共用）。"""


def get_provider(db: Session) -> str:
    value = (get_setting(db, "translate_provider", DEFAULT_PROVIDER) or DEFAULT_PROVIDER).strip().lower()
    return value if value in PROVIDERS else DEFAULT_PROVIDER


def _call_llm(db: Session, texts: list[str]) -> list[str]:
    data = chat_json(db, SYSTEM_PROMPT, json.dumps(texts, ensure_ascii=False), temperature=0.1)
    items = data.get("items")
    if not isinstance(items, list) or len(items) != len(texts):
        raise LLMError("模型返回的译文数量与原文不一致")
    return [str(item).strip() for item in items]


def _call_llm_batch(db: Session, texts: list[str]) -> list[str]:
    results: list[str] = []
    for start in range(0, len(texts), BATCH_SIZE):
        results.extend(_call_llm(db, texts[start : start + BATCH_SIZE]))
    return results


def _call_free(texts: list[str]) -> list[str]:
    results, errors = free_translate_many(texts)
    if errors and not any(results):
        raise TranslateError(errors[0])
    if errors:
        logger.warning("免费翻译有 %s 条失败：%s", len(errors), errors[0])
    return results


def translate_texts(db: Session, texts: list[str], provider: str | None = None) -> list[str]:
    """按通道批量翻译；provider 为空时读设置。失败抛 TranslateError / LLMError。"""
    if not texts:
        return []
    chosen = provider if provider in PROVIDERS else get_provider(db)
    if chosen == "llm":
        return _call_llm_batch(db, texts)
    try:
        return _call_free(texts)
    except FreeTranslateError as exc:
        raise TranslateError(str(exc)) from exc
