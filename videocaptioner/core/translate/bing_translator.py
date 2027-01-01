"""Bing（必应）免费翻译器。

Bing 的免费翻译没有公开 API：早年的 ``edge.microsoft.com/translate/auth`` 取 token
方式已被微软下线（返回 404）。当前可用做法是通过浏览器 TLS 指纹（``curl_cffi``）抓取
``bing.com/translator`` 页面里的会话凭证（IG / IID / 防滥用的 key+token），再跟随实际
跳转域名以表单 POST 到 ``/ttranslatev3``（携带递增 ``IID`` 序号与
``tryFetchingGenderDebiasedTranslations=true``）。凭证过期或被拒时自动刷新重试。

站点按区域不同：国际区走 ``www.bing.com``，中国大陆区 ``www.bing.com`` 可能返回空响应、
需回退 ``cn.bing.com``。初始化时按候选站点各探一次，锁定第一个能返回有效结果的站点。
"""

import json
import re
import threading
import time
from typing import Callable, List, Optional
from urllib.parse import urlsplit

import requests

from videocaptioner.core.entities import SubtitleProcessData
from videocaptioner.core.translate.base import BaseTranslator, logger
from videocaptioner.core.translate.types import TargetLanguage, get_language_code
from videocaptioner.core.utils.cache import generate_cache_key

_HOSTS = ("www.bing.com", "cn.bing.com")
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
)
# 单条文本上限：ttranslatev3 免费端点约 1000 字符。
_MAX_TEXT_LEN = 1000

_IG_RE = re.compile(r'IG:"([^"]+)"')
_IID_RE = re.compile(r'data-iid="([^"]+)"')
_ABUSE_RE = re.compile(r"params_AbusePreventionHelper\s*=\s*(\[.*?\]);", re.DOTALL)

_ORIG_REQUESTS_SESSION = requests.Session


def _create_http_session():
    """优先用 curl_cffi 模拟 Chrome TLS 指纹（绕开微软对 Python requests 的 403 拦截）。"""
    if requests.Session is not _ORIG_REQUESTS_SESSION:
        return requests.Session()
    try:
        from curl_cffi import requests as cffi_requests

        return cffi_requests.Session(impersonate="chrome131")
    except Exception:
        return requests.Session()


class _BingSession:
    """某个 Bing 站点的免费翻译会话（抓取并缓存凭证，过期自动刷新，线程安全）。"""

    def __init__(self, session, timeout: int, host: str):
        self.session = session
        self.timeout = timeout
        self.host = host
        self.page = f"https://{host}/translator"
        self.api_base = f"https://{host}"
        self.page_url = self.page
        self._lock = threading.Lock()
        self.ig = ""
        self.iid = ""
        self.key = ""
        self.token = ""
        self._expires_at = 0.0
        self._req_count = 0
        self.refresh(force=True)

    def refresh(self, force: bool = False) -> None:
        with self._lock:
            # 双检：可能已被其他线程刷新
            if not force and time.time() < self._expires_at - 5:
                return
            resp = self.session.get(
                self.page, headers={"User-Agent": _USER_AGENT}, timeout=self.timeout
            )
            resp.raise_for_status()
            # 跟随重定向后的真实域（如 cn.bing.com -> www.bing.com），保证 Origin/Referer/Cookie 一致
            final_url = str(getattr(resp, "url", "") or "")
            if final_url.startswith(("http://", "https://")):
                parts = urlsplit(final_url)
                if parts.scheme and parts.netloc:
                    self.api_base = f"{parts.scheme}://{parts.netloc}"
                    self.page_url = final_url
            html = resp.text
            ig, iid, abuse = (
                _IG_RE.search(html),
                _IID_RE.search(html),
                _ABUSE_RE.search(html),
            )
            if not (ig and iid and abuse):
                raise RuntimeError(
                    "无法从 Bing 翻译页解析会话凭证（页面结构可能已变或被风控）"
                )
            key, token, expiry_ms = json.loads(abuse.group(1))[:3]
            self.ig, self.iid = ig.group(1), iid.group(1)
            self.key, self.token = str(key), str(token)
            self._expires_at = time.time() + int(expiry_ms) / 1000.0
            self._req_count = 0

    def translate_once(self, text: str, target_lang: str) -> Optional[str]:
        """翻译单条文本；被风控/凭证失效时返回 None（触发上层刷新重试）。"""
        with self._lock:
            self._req_count += 1
            seq = self._req_count
            ig = self.ig
            iid = self.iid
            key = self.key
            token = self.token
            api_base = self.api_base
            page_url = self.page_url

        url = f"{api_base}/ttranslatev3?isVertical=1&IG={ig}&IID={iid}.{seq}"
        resp = self.session.post(
            url,
            data={
                "fromLang": "auto-detect",
                "to": target_lang,
                "text": text[:_MAX_TEXT_LEN],
                "tryFetchingGenderDebiasedTranslations": "true",
                "token": token,
                "key": key,
            },
            headers={
                "User-Agent": _USER_AGENT,
                "Referer": page_url,
                "Origin": api_base,
                "Content-Type": "application/x-www-form-urlencoded",
            },
            timeout=self.timeout,
        )
        if getattr(resp, "status_code", 200) in (401, 403):
            return None
        resp.raise_for_status()
        if not resp.text.strip():
            return None
        payload = resp.json()
        if isinstance(payload, list) and payload:
            return payload[0]["translations"][0]["text"]
        return None

    def translate(self, text: str, target_lang: str) -> str:
        """翻译单条文本，token 过期或被拒时刷新一次后重试。"""
        for attempt in range(2):
            self._ensure_fresh()
            out = self.translate_once(text, target_lang)
            if out is not None:
                return out
            if attempt == 0:
                self.refresh(force=True)
        raise RuntimeError("Bing 返回空响应或拒绝访问（可能被风控或凭证失效）")

    def _ensure_fresh(self) -> None:
        if time.time() >= self._expires_at - 5:
            self.refresh()


class BingTranslator(BaseTranslator):
    """必应免费翻译器。"""

    def __init__(
        self,
        thread_num: int,
        batch_num: int,
        target_language: TargetLanguage,
        update_callback: Optional[Callable],
    ):
        super().__init__(
            thread_num=thread_num,
            batch_num=batch_num,
            target_language=target_language,
            update_callback=update_callback,
        )
        self.timeout = 20
        self.session = _create_http_session()
        self._init_session()

    def _init_session(self) -> None:
        """按候选站点各探一次，锁定第一个能返回有效结果的站点。"""
        target_lang = get_language_code(self.target_language, "bing")
        last_error: Optional[str] = None
        for host in _HOSTS:
            try:
                candidate = _BingSession(self.session, self.timeout, host)
                if candidate.translate_once("hello", target_lang):
                    self._bing = candidate
                    logger.debug(f"Bing translator using host: {host}")
                    return
                last_error = f"{host} 返回空响应或被拒"
            except Exception as e:
                last_error = f"{host}: {e}"
                logger.debug(f"Bing host {host} unavailable: {e}")
        raise RuntimeError(f"Failed to init Bing session: {last_error}")

    def _translate_chunk(
        self, subtitle_chunk: List[SubtitleProcessData]
    ) -> List[SubtitleProcessData]:
        """逐条翻译一个批次（并发由基类在 chunk 层提供）。"""
        target_lang = get_language_code(self.target_language, "bing")
        for data in subtitle_chunk:
            try:
                data.translated_text = self._bing.translate(
                    data.original_text, target_lang
                )
            except Exception as e:
                self.last_error = str(e)
                logger.error(f"Bing translation failed: {str(e)}")
        return subtitle_chunk

    def _get_cache_key(self, chunk: List[SubtitleProcessData]) -> str:
        """生成缓存键"""
        class_name = self.__class__.__name__
        chunk_key = generate_cache_key(chunk)
        lang = self.target_language.value
        return f"{class_name}:{chunk_key}:{lang}"
