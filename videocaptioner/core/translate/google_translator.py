"""Google 翻译器。

优先使用 ``curl_cffi``（Chrome TLS 指纹）访问 JSON 端点，按序回退：
1. ``translate.googleapis.com/translate_a/single``（``client=gtx``）
2. ``clients5.google.com/translate_a/t``（``client=dict-chrome-ex``）
3. ``translate.google.com/m``（移动端 HTML 兜底）

纯 Python ``requests`` 的 TLS 指纹在部分出口 IP 会直接收到 Google 429 Sorry 拦截页，
切换为浏览器 TLS 指纹 + 多 JSON 端点可显著提升免费翻译可用率。
"""

import html
import re
from typing import Callable, List, Optional

import requests

from videocaptioner.core.entities import SubtitleProcessData
from videocaptioner.core.translate.base import BaseTranslator, logger
from videocaptioner.core.translate.types import TargetLanguage, get_language_code
from videocaptioner.core.utils.cache import generate_cache_key

_ORIG_REQUESTS_SESSION = requests.Session


def _create_http_session():
    if requests.Session is not _ORIG_REQUESTS_SESSION:
        return requests.Session()
    try:
        from curl_cffi import requests as cffi_requests

        return cffi_requests.Session(impersonate="chrome131")
    except Exception:
        return requests.Session()


class GoogleTranslator(BaseTranslator):
    """谷歌翻译器"""

    def __init__(
        self,
        thread_num: int,
        batch_num: int,
        target_language: TargetLanguage,
        timeout: int,
        update_callback: Optional[Callable],
    ):
        super().__init__(
            thread_num=thread_num,
            batch_num=batch_num,
            target_language=target_language,
            update_callback=update_callback,
        )
        self.timeout = timeout
        self.session = _create_http_session()
        self.api_endpoint = "https://translate.googleapis.com/translate_a/single"
        self.clients5_endpoint = "https://clients5.google.com/translate_a/t"
        self.endpoint = "https://translate.google.com/m"
        self.headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            )
        }

    def _translate_via_gtx(self, text: str, target_lang: str) -> Optional[str]:
        """优先走 translate_a/single JSON 接口（无 HTML 抓取、抗 /m 429）。"""
        response = self.session.get(
            self.api_endpoint,
            params={
                "client": "gtx",
                "sl": "auto",
                "tl": target_lang,
                "dt": "t",
                "q": text,
            },
            headers=self.headers,
            timeout=self.timeout,
        )
        response.raise_for_status()
        payload = response.json()
        if isinstance(payload, list) and payload and isinstance(payload[0], list):
            translated = "".join(
                str(part[0]) for part in payload[0] if isinstance(part, list) and part and part[0]
            ).strip()
            if translated:
                return translated
        return None

    def _translate_via_clients5(self, text: str, target_lang: str) -> Optional[str]:
        """备用 JSON 接口：clients5.google.com/translate_a/t。"""
        response = self.session.get(
            self.clients5_endpoint,
            params={
                "client": "dict-chrome-ex",
                "sl": "auto",
                "tl": target_lang,
                "q": text,
            },
            headers=self.headers,
            timeout=self.timeout,
        )
        response.raise_for_status()
        payload = response.json()
        if isinstance(payload, list) and payload:
            first = payload[0]
            if isinstance(first, list) and first and isinstance(first[0], str):
                translated = first[0].strip()
                if translated:
                    return translated
            if isinstance(first, str) and first.strip():
                return first.strip()
        return None

    def _translate_via_mobile(self, text: str, target_lang: str) -> Optional[str]:
        response = self.session.get(
            self.endpoint,
            params={"tl": target_lang, "sl": "auto", "q": text},
            headers=self.headers,
            timeout=self.timeout,
        )
        if response.status_code == 400:
            return None
        response.raise_for_status()
        re_result = re.findall(
            r'(?s)class="(?:t0|result-container)">(.*?)<', response.text
        )
        if re_result:
            return html.unescape(re_result[0])
        return None

    def _translate_chunk(
        self, subtitle_chunk: List[SubtitleProcessData]
    ) -> List[SubtitleProcessData]:
        """翻译字幕块"""
        target_lang = get_language_code(self.target_language, "google")

        for data in subtitle_chunk:
            text = data.original_text[:5000]  # google translate max length
            if not text.strip():
                continue
            translated: Optional[str] = None
            for label, fn in (
                ("gtx", self._translate_via_gtx),
                ("clients5", self._translate_via_clients5),
                ("mobile", self._translate_via_mobile),
            ):
                try:
                    translated = fn(text, target_lang)
                    if translated:
                        break
                except Exception as err:
                    self.last_error = str(err)
                    logger.debug(
                        "Google %s endpoint failed for #%s: %s", label, data.index, err
                    )
            if translated:
                data.translated_text = translated
            else:
                if not self.last_error:
                    self.last_error = "无法从 Google 响应中提取翻译结果"
                logger.warning("Google translation failed #%s: %s", data.index, self.last_error)

        return subtitle_chunk

    def _get_cache_key(self, chunk: List[SubtitleProcessData]) -> str:
        """生成缓存键"""
        class_name = self.__class__.__name__
        chunk_key = generate_cache_key(chunk)
        lang = self.target_language.value
        return f"{class_name}:{chunk_key}:{lang}"
