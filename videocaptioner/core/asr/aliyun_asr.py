import os
import time
from typing import Any, Callable, List, Optional, Union

import requests

from ..utils.logger import setup_logger
from .asr_data import ASRDataSeg
from .base import BaseASR

logger = setup_logger("asr")

# 上传策略/提交任务超时(秒)
_REQUEST_TIMEOUT = 60
# 轮询总超时(秒): 30 分钟
_POLL_TIMEOUT = 30 * 60
# 轮询间隔(秒)
_POLL_INTERVAL = 3


class AliyunASR(BaseASR):
    """阿里云百炼 DashScope 录音文件识别(paraformer 系列)实现。

    流程: 获取上传凭证 -> OSS 表单上传得到 oss:// URL -> 提交异步转写任务
    -> 轮询任务状态 -> 下载转写结果 JSON。
    """

    BASE_URL = "https://dashscope.aliyuncs.com/api/v1"

    def __init__(
        self,
        audio_input: Optional[Union[str, bytes]] = None,
        use_cache: bool = False,
        need_word_time_stamp: bool = False,
        api_key: str = "",
        model: str = "paraformer-v2",
        language: str = "",
    ):
        """初始化阿里云百炼 ASR。

        Args:
            audio_input: 音频文件路径或原始字节
            use_cache: 是否缓存识别结果
            need_word_time_stamp: 是否返回词级时间戳
            api_key: DashScope API Key
            model: 模型名称(如 paraformer-v2)
            language: 语言提示(如 zh/en), 为空表示自动检测
        """
        super().__init__(audio_input, use_cache, need_word_time_stamp)

        self.api_key = api_key.strip()
        if not self.api_key:
            raise RuntimeError(
                "未配置阿里百炼 API Key，请前往阿里云百炼控制台 "
                "(https://bailian.console.aliyun.com/) 创建 API-KEY 后填写"
            )
        self.model = model
        self.language = language

    def _run(
        self, callback: Optional[Callable[[int, str], None]] = None, **kwargs: Any
    ) -> dict:
        """执行转写并返回 {"segments": [...]}。"""
        if callback:
            callback(5, "正在上传音频文件...")

        oss_url = self._upload_file()

        if callback:
            callback(20, "正在提交转写任务...")
        task_id = self._submit_task(oss_url)

        result = self._wait_task(task_id, callback)

        transcription_url = self._get_transcription_url(result)
        data = self._download_json(transcription_url)

        if callback:
            callback(100, "转写完成")

        segments: List[dict] = []
        transcripts = data.get("transcripts") or []
        if transcripts:
            for sentence in transcripts[0].get("sentences") or []:
                segments.append(
                    {
                        "text": (sentence.get("text") or "").strip(),
                        "start_time": int(sentence.get("begin_time", 0)),
                        "end_time": int(sentence.get("end_time", 0)),
                    }
                )
        return {"segments": segments}

    def _make_segments(self, resp_data: dict) -> List[ASRDataSeg]:
        """将 _run 返回结果转换为 ASRDataSeg 列表。"""
        return [
            ASRDataSeg(
                text=seg["text"],
                start_time=seg["start_time"],
                end_time=seg["end_time"],
            )
            for seg in resp_data["segments"]
        ]

    def _get_key(self) -> str:
        """缓存键: 文件 CRC32 + 模型 + 语言。"""
        return f"{self.crc32_hex}-{self.model}-{self.language}"

    # ------------------------------------------------------------------
    # 内部实现
    # ------------------------------------------------------------------

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"}

    def _file_name(self) -> str:
        if isinstance(self.audio_input, str):
            return os.path.basename(self.audio_input)
        return "audio.mp3"

    def _raise_for_status(self, resp: requests.Response, action: str) -> None:
        if not resp.ok:
            raise RuntimeError(f"阿里云 ASR {action}失败: HTTP {resp.status_code}, {resp.text}")

    def _upload_file(self) -> str:
        """上传本地音频到 DashScope 临时存储, 返回 oss:// URL。"""
        params = {"action": "getPolicy", "model": self.model}
        resp = requests.get(
            f"{self.BASE_URL}/uploads",
            headers=self._auth_headers(),
            params=params,
            timeout=_REQUEST_TIMEOUT,
        )
        self._raise_for_status(resp, "获取上传凭证")
        data = resp.json().get("data") or {}
        required = ("upload_host", "upload_dir", "oss_access_key_id", "signature", "policy")
        missing = [k for k in required if not data.get(k)]
        if missing:
            raise RuntimeError(f"阿里云 ASR 上传凭证缺少字段: {missing}")

        file_name = self._file_name()
        key = f"{data['upload_dir']}/{file_name}"
        form = {
            "OSSAccessKeyId": data["oss_access_key_id"],
            "Signature": data["signature"],
            "policy": data["policy"],
            "x-oss-object-acl": data.get("x_oss_object_acl", "private"),
            "x-oss-forbid-overwrite": data.get("x_oss_forbid_overwrite", "true"),
            "key": key,
            "success_action_status": "200",
        }
        files = {"file": (file_name, self.file_binary or b"")}
        resp = requests.post(
            data["upload_host"], data=form, files=files, timeout=_REQUEST_TIMEOUT
        )
        if resp.status_code not in (200, 203, 204):
            raise RuntimeError(f"阿里云 ASR 上传文件失败: HTTP {resp.status_code}, {resp.text}")
        return f"oss://{key}"

    def _submit_task(self, oss_url: str) -> str:
        """提交异步转写任务, 返回 task_id。"""
        headers = self._auth_headers()
        headers["Content-Type"] = "application/json"
        headers["X-DashScope-Async"] = "enable"
        # 使用 oss:// URL 时必带此头
        headers["X-DashScope-OssResourceResolve"] = "enable"

        body: dict[str, Any] = {
            "model": self.model,
            "input": {"file_urls": [oss_url]},
            "parameters": {},
        }
        if self.language:
            body["parameters"]["language_hints"] = [self.language]

        resp = requests.post(
            f"{self.BASE_URL}/services/audio/asr/transcription",
            headers=headers,
            json=body,
            timeout=_REQUEST_TIMEOUT,
        )
        self._raise_for_status(resp, "提交转写任务")
        task_id = (resp.json().get("output") or {}).get("task_id")
        if not task_id:
            raise RuntimeError(f"阿里云 ASR 提交任务未返回 task_id: {resp.text}")
        return task_id

    def _wait_task(
        self,
        task_id: str,
        callback: Optional[Callable[[int, str], None]] = None,
    ) -> dict:
        """轮询任务状态直至完成, 返回任务 output。"""
        url = f"{self.BASE_URL}/tasks/{task_id}"
        deadline = time.time() + _POLL_TIMEOUT

        while time.time() < deadline:
            resp = requests.get(
                url, headers=self._auth_headers(), timeout=_REQUEST_TIMEOUT
            )
            self._raise_for_status(resp, "查询任务状态")
            output = resp.json().get("output") or {}
            status = output.get("task_status", "")

            if status == "SUCCEEDED":
                return output
            if status in ("FAILED", "CANCELED"):
                code = output.get("code", "")
                message = output.get("message", "")
                raise RuntimeError(f"阿里云 ASR 任务{status}: code={code}, message={message}")

            if callback:
                callback(60, "云端转写中，请稍候...")
            logger.debug(f"DashScope 任务 {task_id} 状态: {status}")
            time.sleep(_POLL_INTERVAL)

        raise RuntimeError("阿里云 ASR 转写超时(超过30分钟)")

    def _get_transcription_url(self, output: dict) -> str:
        """从任务结果中取出转写结果 JSON 下载地址(24 小时有效)。"""
        results = output.get("results") or []
        for result in results:
            url = result.get("transcription_url")
            if url:
                return url
        raise RuntimeError(f"阿里云 ASR 任务结果中未找到 transcription_url: {output}")

    def _download_json(self, url: str) -> dict:
        """下载并解析转写结果 JSON。"""
        resp = requests.get(url, timeout=_REQUEST_TIMEOUT)
        self._raise_for_status(resp, "下载转写结果")
        return resp.json()
