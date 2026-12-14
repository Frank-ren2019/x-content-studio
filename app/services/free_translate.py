"""免费翻译通道：Bing 网页接口为主，MyMemory 兜底。

两个通道都不需要 API Key、不消耗大模型额度，适合批量翻译标题与摘要。
- Bing：请求 cn.bing.com/translator 页面拿 IG 与 token，再调 ttranslatev3，令牌约 1 小时有效。
- MyMemory：单次上限 500 字符，按句子切块后拼接，匿名额度按 IP 计。
"""

import html
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

logger = logging.getLogger(__name__)

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
LATIN_RE = re.compile(r"[A-Za-z]{2,}")
SENTENCE_RE = re.compile(r"(?<=[.!?。！？；;])\s+|\n+")

BING_HOME = "https://cn.bing.com/translator"
BING_API = "https://cn.bing.com/ttranslatev3"
MYMEMORY_API = "https://api.mymemory.translated.net/get"

IG_RE = re.compile(r'IG:"([0-9A-Fa-f]+)"')
PARAMS_RE = re.compile(r'params_AbusePreventionHelper\s*=\s*\[\s*(\d+)\s*,\s*"([^"]+)"')
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

TOKEN_TTL = 55 * 60  # Bing 令牌 1 小时有效，提前 5 分钟刷新
CHUNK_LIMIT = 1200  # 单次请求的字符上限（Bing 实测 1400 可用）
MYMEMORY_LIMIT = 450  # MyMemory 硬上限 500
CACHE_MAX = 500
CACHE_TTL = 6 * 3600


class FreeTranslateError(RuntimeError):
    pass


class _RateLimited(FreeTranslateError):
    """通道限流，等一会重试即可，不需要刷新令牌。"""


def needs_translation(text: str) -> bool:
    """英文为主的内容才翻译，已含中文的原样保留。"""
    if not text or not text.strip():
        return False
    return bool(LATIN_RE.search(text)) and not CJK_RE.search(text)


def _cache_get(key: str) -> str | None:
    with _cache_lock:
        hit = _cache.get(key)
        if not hit:
            return None
        expire, value = hit
        if expire < time.time():
            _cache.pop(key, None)
            return None
        return value


def _cache_set(key: str, value: str) -> None:
    with _cache_lock:
        if len(_cache) >= CACHE_MAX:
            _cache.clear()
        _cache[key] = (time.time() + CACHE_TTL, value)


def _split_text(text: str, limit: int) -> list[str]:
    """按句子切块，单块不超过 limit；没有句读时退化为按空格切。"""
    text = text.strip()
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    buffer = ""
    for part in SENTENCE_RE.split(text):
        piece = part.strip()
        if not piece:
            continue
        while len(piece) > limit:
            cut = piece.rfind(" ", 0, limit)
            if cut <= 0:
                cut = limit
            if buffer:
                chunks.append(buffer)
                buffer = ""
            chunks.append(piece[:cut].strip())
            piece = piece[cut:].strip()
        if not piece:
            continue
        if len(buffer) + len(piece) + 1 > limit:
            chunks.append(buffer)
            buffer = piece
        else:
            buffer = f"{buffer} {piece}".strip() if buffer else piece
    if buffer:
        chunks.append(buffer)
    return [chunk for chunk in chunks if chunk]


class _BingProvider:
    name = "bing"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._client = httpx.Client(
            timeout=20,
            follow_redirects=True,
            headers={
                "User-Agent": UA,
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                "Referer": BING_HOME,
                "Origin": "https://cn.bing.com",
            },
        )
        self._ig = ""
        self._key = ""
        self._token = ""
        self._expire = 0.0

    def _ensure_token(self, force: bool = False) -> None:
        with self._lock:
            if not force and self._token and time.time() < self._expire:
                return
            resp = self._client.get(BING_HOME)
            if resp.status_code != 200:
                raise FreeTranslateError(f"Bing 页面返回 {resp.status_code}")
            page = resp.text
            ig_match = IG_RE.search(page)
            params_match = PARAMS_RE.search(page)
            if not ig_match or not params_match:
                raise FreeTranslateError("Bing 页面结构变化，未取到翻译令牌")
            self._ig = ig_match.group(1)
            self._key = params_match.group(1)
            self._token = params_match.group(2)
            self._expire = time.time() + TOKEN_TTL

    def _call(self, text: str, lang: str) -> str:
        resp = self._client.post(
            f"{BING_API}?isVertical=1&IG={self._ig}&IID=translator.5028.1",
            data={
                "fromLang": "auto-detect",
                "text": text,
                "to": lang,
                "token": self._token,
                "key": self._key,
            },
        )
        if resp.status_code == 429:
            raise _RateLimited("Bing 限流")
        if resp.status_code != 200:
            raise FreeTranslateError(f"Bing 返回 {resp.status_code}")
        try:
            payload = resp.json()
        except ValueError as exc:
            raise FreeTranslateError("Bing 返回内容不是 JSON") from exc
        if not isinstance(payload, list) or not payload:
            raise FreeTranslateError("Bing 返回结构异常")
        parts: list[str] = []
        for entry in payload:
            translations = (entry or {}).get("translations") or []
            if translations and translations[0].get("text"):
                parts.append(translations[0]["text"])
        result = "".join(parts).strip()
        if not result:
            raise FreeTranslateError("Bing 未返回译文")
        return result

    def translate(self, text: str, to: str) -> str:
        lang = "zh-Hans" if to.lower().startswith("zh") else to
        for attempt in (0, 1, 2):
            self._ensure_token(force=attempt == 2)
            try:
                return self._call(text, lang)
            except _RateLimited:
                if attempt == 2:
                    raise
                time.sleep(1.2 * (attempt + 1))
            except FreeTranslateError:
                if attempt >= 1:
                    raise
        raise FreeTranslateError("Bing 翻译失败")


class _MyMemoryProvider:
    name = "mymemory"

    def __init__(self) -> None:
        self._client = httpx.Client(timeout=20, headers={"User-Agent": UA})

    def translate(self, text: str, to: str) -> str:
        lang = "zh-CN" if to.lower().startswith("zh") else to
        pieces: list[str] = []
        for chunk in _split_text(text, MYMEMORY_LIMIT):
            resp = self._client.get(
                MYMEMORY_API,
                params={"q": chunk, "langpair": f"en|{lang}"},
            )
            if resp.status_code != 200:
                raise FreeTranslateError(f"MyMemory 返回 {resp.status_code}")
            try:
                payload = resp.json()
            except ValueError as exc:
                raise FreeTranslateError("MyMemory 返回内容不是 JSON") from exc
            data = payload.get("responseData") or {}
            translated = str(data.get("translatedText") or "").strip()
            if str(payload.get("responseStatus")) != "200" or not translated:
                detail = str(payload.get("responseDetails") or "")[:120]
                raise FreeTranslateError(f"MyMemory 无有效译文 {detail}".strip())
            if "MYMEMORY WARNING" in translated.upper():
                raise FreeTranslateError("MyMemory 额度已用尽")
            pieces.append(html.unescape(translated))
        result = "".join(pieces).strip()
        if not result:
            raise FreeTranslateError("MyMemory 未返回译文")
        return result


_cache: dict[str, tuple[float, str]] = {}
_cache_lock = threading.Lock()

_bing = _BingProvider()
_mymemory = _MyMemoryProvider()


def providers() -> list:
    return [_bing, _mymemory]


def translate_text(text: str, to: str = "zh-CN") -> str:
    """单条文本翻译，按 Bing → MyMemory 依次尝试，成功结果进程内缓存。"""
    if not text or not text.strip():
        return ""
    key = f"{to}|{text}"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    errors: list[str] = []
    for provider in providers():
        try:
            result = provider.translate(text, to)
        except Exception as exc:  # 单通道失败不影响下一通道
            errors.append(f"{provider.name}: {exc}")
            logger.warning("免费翻译通道 %s 失败：%s", provider.name, exc)
            continue
        _cache_set(key, result)
        return result
    raise FreeTranslateError("；".join(errors) or "免费翻译失败")


def translate_many(texts: list[str], to: str = "zh-CN", workers: int = 4) -> tuple[list[str], list[str]]:
    """批量翻译。返回 (译文列表, 错误信息列表)；译文为空字符串表示该条失败。"""
    if not texts:
        return [], []
    errors: list[str] = []

    def run(text: str) -> str:
        try:
            return translate_text(text, to)
        except FreeTranslateError as exc:
            errors.append(str(exc))
            return ""
        except Exception as exc:  # 兜底，避免线程池抛错中断整批
            errors.append(str(exc))
            return ""

    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(texts)))) as pool:
        results = list(pool.map(run, texts))
    return results, errors
