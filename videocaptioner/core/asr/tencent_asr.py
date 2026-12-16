import base64
import hashlib
import hmac
import time
from typing import Any, Callable, List, Optional
from urllib.parse import quote

import requests

from ..utils.logger import setup_logger
from .asr_data import ASRDataSeg
from .base import BaseASR

logger = setup_logger("asr")


class TencentASR(BaseASR):
    """腾讯云录音文件识别极速版实现。

    支持本地音频直传(≤100MB / ≤2小时),同步返回识别结果。
    文档: https://cloud.tencent.com/document/product/1093
    """

    # 极速版本地直传大小上限 100MB
    MAX_FILE_SIZE = 100 * 1024 * 1024

    def __init__(
        self,
        audio_input: Optional[str] = None,
        use_cache: bool = False,
        need_word_time_stamp: bool = False,
        secret_id: str = "",
        secret_key: str = "",
        appid: str = "",
        engine: str = "16k_zh_en",
    ):
        """初始化腾讯云 ASR 引擎。

        Args:
            audio_input: 音频文件路径或原始音频字节
            use_cache: 是否缓存识别结果
            need_word_time_stamp: 是否返回词级时间戳
            secret_id: 腾讯云 API 密钥 SecretId
            secret_key: 腾讯云 API 密钥 SecretKey
            appid: 腾讯云账号 AppID
            engine: 引擎类型,默认 16k_zh_en(中英文)
        """
        self.secret_id = secret_id.strip()
        self.secret_key = secret_key.strip()
        self.appid = appid.strip()
        self.engine = engine
        self.need_word_time_stamp = need_word_time_stamp

        if not self.secret_id or not self.secret_key or not self.appid:
            raise RuntimeError(
                "腾讯云密钥不完整: 请前往腾讯云控制台获取 SecretId/SecretKey"
                "(API 密钥管理)、开通语音识别服务,并使用账号 AppID"
            )

        super().__init__(audio_input, use_cache, need_word_time_stamp)

    def _run(
        self, callback: Optional[Callable[[int, str], None]] = None, **kwargs: Any
    ) -> dict:
        """调用腾讯云极速版识别接口。

        Returns:
            {"segments": [{"text": ..., "start_time": ms, "end_time": ms}, ...]}
        """
        if self.file_binary is None:
            raise RuntimeError("无音频数据可供识别")
        if len(self.file_binary) > self.MAX_FILE_SIZE:
            raise RuntimeError(
                f"音频文件超过 100MB 直传上限"
                f"(当前 {len(self.file_binary) / 1024 / 1024:.1f}MB),"
                "请改用标准版 + 公网 URL 方式提交"
            )

        url, sig = self._build_request_url()
        headers = {
            "Authorization": sig,
            "Content-Type": "application/octet-stream",
        }

        if callback:
            callback(10, "正在提交腾讯云识别请求...")
        try:
            resp = requests.post(
                url, data=self.file_binary, headers=headers, timeout=300
            )
            result = resp.json()
        except requests.RequestException as e:
            logger.exception("TencentASR failed")
            raise RuntimeError(f"腾讯云识别请求失败: {e}") from e

        self._check_error_code(result)

        if callback:
            callback(90, "解析识别结果...")
        return self._parse_result(result)

    def _make_segments(self, resp_data: dict) -> List[ASRDataSeg]:
        """将识别结果转为 ASRDataSeg 列表。"""
        return [
            ASRDataSeg(
                text=seg["text"],
                start_time=seg["start_time"],
                end_time=seg["end_time"],
            )
            for seg in resp_data["segments"]
        ]

    def _get_key(self) -> str:
        """缓存 key = 文件 crc32 + 引擎类型。"""
        return f"{self.crc32_hex}-{self.engine}"

    def _build_request_url(self) -> tuple[str, str]:
        """构造请求 URL 与签名。

        签名原文 = "POSTasr.cloud.tencent.com/asr/flash/v1/<appid>?" + 字典序参数串,
        参数串与实际 URL 必须逐字符一致。

        Returns:
            (完整 URL, Authorization 签名值)
        """
        params = {
            "appid": self.appid,
            "secretid": self.secret_id,
            "engine_type": self.engine,
            "voice_format": self._get_voice_format(),
            "timestamp": str(int(time.time())),
            # 3 = 标点分段 + 词级时间戳(字幕模式)
            "word_info": "3",
            # 仅识别第一声道
            "first_channel_only": "1",
            # 保留标点
            "filter_punc": "0",
        }
        # 字典序排序后 urlencode 拼串
        sorted_keys = sorted(params.keys())
        param_str = "&".join(
            f"{k}={quote(str(params[k]), safe='')}" for k in sorted_keys
        )

        path = f"/asr/flash/v1/{self.appid}"
        sign_str = f"POSTasr.cloud.tencent.com{path}?{param_str}"
        signature = base64.b64encode(
            hmac.new(
                self.secret_key.encode("utf-8"),
                sign_str.encode("utf-8"),
                hashlib.sha1,
            ).digest()
        ).decode("utf-8")

        url = f"https://asr.cloud.tencent.com{path}?{param_str}"
        return url, signature

    def _get_voice_format(self) -> str:
        """按文件扩展名推断 voice_format,默认 wav。"""
        if isinstance(self.audio_input, str):
            ext = self.audio_input.rsplit(".", 1)[-1].lower()
            if ext in ("wav", "mp3", "m4a", "flac", "ogg", "opus", "aac", "amr", "wma"):
                return ext
        return "wav"

    @staticmethod
    def _check_error_code(result: dict) -> None:
        """校验响应 code,非 0 给出中文提示。"""
        code = result.get("code", -1)
        if code == 0:
            return

        message = result.get("message", "")
        if code == 4002:
            raise RuntimeError(
                f"腾讯云鉴权失败(4002): 请检查 SecretId/SecretKey 是否正确 ({message})"
            )
        if code == 4003:
            raise RuntimeError(
                "腾讯云语音识别未开通(4003): 请前往腾讯云控制台开通语音识别服务"
            )
        if code == 4011:
            raise RuntimeError(
                "音频文件过大(4011, >100MB): 请改用标准版 + 公网 URL 方式提交"
            )
        raise RuntimeError(f"腾讯云识别失败(code={code}): {message}")

    @staticmethod
    def _parse_result(result: dict) -> dict:
        """从极速版响应中提取 sentence_list 并统一为 segments 结构。"""
        flash_result = result.get("flash_result", [])
        segments: List[dict] = []
        for item in flash_result:
            for sentence in item.get("sentence_list", []):
                segments.append(
                    {
                        "text": sentence.get("text", ""),
                        "start_time": int(sentence.get("start_time", 0)),
                        "end_time": int(sentence.get("end_time", 0)),
                    }
                )
        # 按起始时间排序,保证多分片结果有序
        segments.sort(key=lambda x: x["start_time"])
        return {"segments": segments}
