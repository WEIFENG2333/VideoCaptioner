"""Google 翻译器"""

import html
import re
from typing import Callable, List, Optional

import requests

from videocaptioner.core.entities import SubtitleProcessData
from videocaptioner.core.translate.base import BaseTranslator, logger
from videocaptioner.core.translate.types import TargetLanguage, get_language_code
from videocaptioner.core.utils.cache import generate_cache_key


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
        self.session = requests.Session()
        self.api_endpoint = "https://translate.googleapis.com/translate_a/single"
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
            try:
                translated = self._translate_via_gtx(text, target_lang)
                if translated:
                    data.translated_text = translated
                    continue
            except Exception as gtx_err:
                self.last_error = str(gtx_err)
                logger.debug(f"Google gtx endpoint failed {data.index}, falling back to /m: {gtx_err}")

            try:
                translated = self._translate_via_mobile(text, target_lang)
                if translated:
                    data.translated_text = translated
                else:
                    self.last_error = "无法从 Google 响应中提取翻译结果"
                    logger.warning(f"Cannot extract translation from Google response: {data.index}")
            except Exception as e:
                self.last_error = str(e)
                logger.error(f"Google translation failed {data.index}: {str(e)}")

        return subtitle_chunk

    def _get_cache_key(self, chunk: List[SubtitleProcessData]) -> str:
        """生成缓存键"""
        class_name = self.__class__.__name__
        chunk_key = generate_cache_key(chunk)
        lang = self.target_language.value
        return f"{class_name}:{chunk_key}:{lang}"
