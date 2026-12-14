import json
import logging
import re

import httpx
from sqlalchemy.orm import Session

from .app_settings import get_llm_config

logger = logging.getLogger(__name__)


class LLMError(RuntimeError):
    pass


def _strip_fences(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _parse_json(text: str) -> dict:
    cleaned = _strip_fences(text)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, re.S)
        if not match:
            raise LLMError(f"模型未返回 JSON: {cleaned[:300]}")
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError as exc:
            raise LLMError(f"模型返回的 JSON 不完整: {cleaned[:300]}") from exc
    if not isinstance(data, dict):
        raise LLMError("模型返回的 JSON 不是对象")
    return data


def chat_json(db: Session, system: str, user: str, temperature: float = 0.4) -> dict:
    config = get_llm_config(db)
    if not config["api_key"]:
        raise LLMError("未配置模型密钥，请到「设置」页填写")

    url = config["base_url"].rstrip("/") + "/chat/completions"
    headers = {
        "Authorization": f"Bearer {config['api_key']}",
        "Content-Type": "application/json",
    }
    base_payload = {
        "model": config["model"],
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": temperature,
    }

    with httpx.Client(timeout=120) as client:
        resp = client.post(url, headers=headers, json={**base_payload, "response_format": {"type": "json_object"}})
        if resp.status_code == 400:
            # 部分兼容服务不支持 response_format，去掉后重试一次
            resp = client.post(url, headers=headers, json=base_payload)
    if resp.status_code >= 400:
        raise LLMError(f"LLM 请求失败 {resp.status_code}: {resp.text[:300]}")

    try:
        content = resp.json()["choices"][0]["message"]["content"]
    except (KeyError, IndexError, ValueError) as exc:
        raise LLMError(f"LLM 响应格式异常: {exc}") from exc
    return _parse_json(content)
