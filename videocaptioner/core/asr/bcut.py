import json
import time
from typing import Any, Callable, List, Optional, Union

import requests

from videocaptioner.core.download import net
from videocaptioner.core.utils.logger import setup_logger

from .asr_data import ASRDataSeg
from .base import BaseASR
from .status import ASRStatus

__version__ = "0.0.4"

logger = setup_logger("bcut_asr")

API_BASE_URL = "https://member.bilibili.com/x/bcut/rubick-interface"
API_REQ_UPLOAD = API_BASE_URL + "/resource/create"
API_COMMIT_UPLOAD = API_BASE_URL + "/resource/create/complete"
API_CREATE_TASK = API_BASE_URL + "/task"
API_QUERY_RESULT = API_BASE_URL + "/task/result"

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_POLL_INTERVAL_SECONDS = 1.5
_MAX_POLL_ATTEMPTS = 350
_RISK_CONTROL_412_MSG = (
    "B 接口触发哔哩哔哩风控（412），请稍后重试，或切换为 J 接口 / 本地 Whisper 模型。"
)


class BcutASR(BaseASR):
    """Bilibili Bcut ASR API implementation.

    Uses Bilibili's cloud ASR service with multipart upload support.
    """

    headers = {
        "User-Agent": _BROWSER_UA,
        "Content-Type": "application/json",
        "Referer": "https://member.bilibili.com/",
        "Origin": "https://member.bilibili.com",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }

    def __init__(
        self,
        audio_input: Union[str, bytes],
        use_cache: bool = True,
        need_word_time_stamp: bool = False,
    ):
        super().__init__(audio_input, use_cache=use_cache)
        self.session = requests.Session()
        # 与视频下载一致：B 站接口直连，避开海外全局代理出口触发 412 风控。
        if net.proxy_for_url(API_BASE_URL) == "":
            self.session.trust_env = False
        self._buvid_ready = False

        self.task_id: Optional[str] = None
        self.__etags: List[str] = []

        self.__in_boss_key: Optional[str] = None
        self.__resource_id: Optional[str] = None
        self.__upload_id: Optional[str] = None
        self.__upload_urls: List[str] = []
        self.__per_size: Optional[int] = None
        self.__clips: Optional[int] = None

        self.__etags_final: Optional[List[str]] = []
        self.__download_url: Optional[str] = None

        self.need_word_time_stamp = need_word_time_stamp

    def _ensure_buvid(self, *, force: bool = False) -> None:
        """向 session 注入匿名 buvid3/buvid4 设备指纹，降低 B 站 412 风控拦截概率。"""
        if self._buvid_ready and not force:
            return
        cookies = net.fetch_bilibili_buvid()
        for name, value in cookies.items():
            self.session.cookies.set(name, value, domain=".bilibili.com", path="/")
        self._buvid_ready = True

    def _request_json(
        self,
        method: str,
        url: str,
        *,
        retries_on_412: int = 2,
        timeout: int = 30,
        **kwargs: Any,
    ) -> dict:
        """通过持久 Session 调 B 站接口；遇到 412 自动刷新 buvid 指纹并退避重试。"""
        self._ensure_buvid()
        headers = dict(self.headers)
        extra_headers = kwargs.pop("headers", None)
        if extra_headers:
            headers.update(extra_headers)

        for attempt in range(retries_on_412 + 1):
            resp = self.session.request(
                method, url, headers=headers, timeout=timeout, **kwargs
            )
            if resp.status_code == 412:
                if attempt < retries_on_412:
                    delay = 1.5 * (attempt + 1)
                    logger.warning(
                        "B 接口遇到 412 风控，刷新 buvid 后 %.1fs 重试（%d/%d）: %s",
                        delay,
                        attempt + 1,
                        retries_on_412,
                        url,
                    )
                    time.sleep(delay)
                    self._ensure_buvid(force=True)
                    continue
                raise RuntimeError(_RISK_CONTROL_412_MSG)
            resp.raise_for_status()
            payload = resp.json()
            code = payload.get("code")
            if code not in (None, 0):
                msg = payload.get("message") or f"code={code}"
                raise RuntimeError(f"B 接口返回错误：{msg}")
            if "data" not in payload or payload["data"] is None:
                raise RuntimeError(f"B 接口返回格式异常：{payload}")
            return payload["data"]

        raise RuntimeError(_RISK_CONTROL_412_MSG)

    def upload(self) -> None:
        """Request upload authorization and upload audio file."""
        if not self.file_binary:
            raise ValueError("No audio data to upload")
        payload = json.dumps(
            {
                "type": 2,
                "name": "audio.mp3",
                "size": len(self.file_binary),
                "ResourceFileType": "mp3",
                "model_id": "8",
            }
        )

        resp_data = self._request_json("POST", API_REQ_UPLOAD, data=payload)

        self.__in_boss_key = resp_data["in_boss_key"]
        self.__resource_id = resp_data["resource_id"]
        self.__upload_id = resp_data["upload_id"]
        self.__upload_urls = resp_data["upload_urls"]
        self.__per_size = resp_data["per_size"]
        self.__clips = len(resp_data["upload_urls"])

        self.__upload_part()
        self.__commit_upload()

    def __upload_part(self) -> None:
        """Upload audio data in multiple parts."""
        if (
            self.__clips is None
            or self.__per_size is None
            or self.__upload_urls is None
            or self.file_binary is None
        ):
            raise ValueError("Upload parameters not initialized")

        # 预签名对象存储 PUT 不附带 B 站 Referer/Origin，避免签名校验失败。
        put_headers = {"User-Agent": _BROWSER_UA}
        for clip in range(self.__clips):
            start_range = clip * self.__per_size
            end_range = (clip + 1) * self.__per_size
            resp = self.session.put(
                self.__upload_urls[clip],
                data=self.file_binary[start_range:end_range],
                headers=put_headers,
                timeout=60,
            )
            resp.raise_for_status()
            etag = resp.headers.get("Etag")
            if etag is not None:
                self.__etags.append(etag)

    def __commit_upload(self) -> None:
        """Commit the upload and get download URL."""
        data = json.dumps(
            {
                "InBossKey": self.__in_boss_key,
                "ResourceId": self.__resource_id,
                "Etags": ",".join(self.__etags) if self.__etags else "",
                "UploadId": self.__upload_id,
                "model_id": "8",
            }
        )
        resp_data = self._request_json("POST", API_COMMIT_UPLOAD, data=data)
        self.__download_url = resp_data["download_url"]

    def create_task(self) -> str:
        """Create ASR task."""
        resp_data = self._request_json(
            "POST",
            API_CREATE_TASK,
            json={"resource": self.__download_url, "model_id": "8"},
        )
        self.task_id = resp_data["task_id"]
        return self.task_id or ""

    def result(self, task_id: Optional[str] = None):
        """Query ASR result."""
        return self._request_json(
            "GET",
            API_QUERY_RESULT,
            params={"model_id": 7, "task_id": task_id or self.task_id},
        )

    def _run(
        self, callback: Optional[Callable[[int, str], None]] = None, **kwargs: Any
    ) -> dict:
        """Execute ASR workflow: upload -> create task -> poll result."""

        self._check_rate_limit()

        def _default_callback(x, y):
            pass

        if callback is None:
            callback = _default_callback

        callback(*ASRStatus.UPLOADING.callback_tuple())
        self.upload()

        callback(*ASRStatus.CREATING_TASK.callback_tuple())
        self.create_task()

        callback(*ASRStatus.TRANSCRIBING.callback_tuple())

        # Poll task status until complete
        task_resp = None
        for _ in range(_MAX_POLL_ATTEMPTS):
            task_resp = self.result()
            state = task_resp.get("state")
            if state == 4:
                break
            if state == 3:
                remark = task_resp.get("remark") or "任务执行失败"
                raise RuntimeError(f"B 接口识别失败：{remark}")
            time.sleep(_POLL_INTERVAL_SECONDS)

        if task_resp is None or task_resp.get("state") != 4:
            raise RuntimeError("B 接口识别超时，请稍后重试")

        callback(*ASRStatus.COMPLETED.callback_tuple())
        return json.loads(task_resp["result"])

    def _make_segments(self, resp_data: dict) -> List[ASRDataSeg]:
        if self.need_word_time_stamp:
            return [
                ASRDataSeg(w["label"].strip(), w["start_time"], w["end_time"])
                for u in resp_data["utterances"]
                for w in u["words"]
            ]
        else:
            return [
                ASRDataSeg(u["transcript"], u["start_time"], u["end_time"])
                for u in resp_data["utterances"]
            ]


if __name__ == "__main__":
    # Example usage
    audio_file = r"test.mp3"
    asr = BcutASR(audio_file)
    asr_data = asr.run()
    print(asr_data)
