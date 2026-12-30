"""哔哩哔哩 JSON API 回退下载模块（core.download.bilibili）离线契约测试。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import requests

import videocaptioner.core.download.bilibili as bili
import videocaptioner.core.download.media as media
from videocaptioner.core.download.media import MediaDownloader


class _FakeResponse:
    def __init__(
        self,
        *,
        json_data: Any = None,
        chunks: list[bytes] | None = None,
        url: str = "",
        status_code: int = 200,
        headers: dict[str, str] | None = None,
        raise_on_enter: Exception | None = None,
    ):
        self._json = json_data
        self._chunks = chunks or []
        self.url = url
        self.status_code = status_code
        self.headers = headers or {}
        self._raise_on_enter = raise_on_enter

    def __enter__(self):
        if self._raise_on_enter:
            raise self._raise_on_enter
        return self

    def __exit__(self, *args):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        return self._json

    def iter_content(self, chunk_size: int = 1024):
        yield from self._chunks


class _FakeSession:
    def __init__(self, handler):
        self._handler = handler
        self.headers: dict[str, str] = {}
        self.proxies: dict[str, str] = {}
        self.trust_env = True
        self.cookies = requests.cookies.RequestsCookieJar()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def close(self):
        pass

    def get(self, url: str, **kwargs):
        return self._handler(url, kwargs)


class TestExtractVideoRef:
    def test_parses_bvid_and_page(self):
        assert bili.extract_video_ref("https://www.bilibili.com/video/BV1jsZ4Y9Exi?p=3") == (
            "BV1jsZ4Y9Exi",
            None,
            3,
        )

    def test_parses_aid_case_insensitive(self):
        assert bili.extract_video_ref("https://www.bilibili.com/video/AV170001") == (
            None,
            170001,
            1,
        )

    def test_resolves_b23_short_link(self):
        sess = _FakeSession(
            lambda _url, _kw: _FakeResponse(
                url="https://www.bilibili.com/video/BV1hQoQYEEr7?p=2"
            )
        )
        assert bili.extract_video_ref("https://b23.tv/abc123", session=sess) == (
            "BV1hQoQYEEr7",
            None,
            2,
        )


class TestDownloadViaApi:
    def test_backup_cdn_failover_and_progress(self, tmp_path, monkeypatch):
        """主 CDN 超时时自动切换 backup_url，完整落盘并上报进度与元数据。"""
        tried_streams: list[str] = []

        def handler(url: str, kwargs: dict):
            if "web-interface/view" in url:
                return _FakeResponse(
                    json_data={
                        "code": 0,
                        "data": {
                            "bvid": "BV1jsZ4Y9Exi",
                            "aid": 12345,
                            "cid": 999,
                            "title": "液压机/科普:测试",
                            "duration": 50,
                            "owner": {"name": "科普君"},
                            "pages": [{"cid": 999, "part": "P1", "duration": 50}],
                        },
                    }
                )
            if "player/playurl" in url:
                return _FakeResponse(
                    json_data={
                        "code": 0,
                        "data": {
                            "accept_quality": [80, 64, 32],
                            "durl": [
                                {
                                    "url": "https://bad-cdn.bilivideo.com/v.mp4",
                                    "backup_url": ["https://good-cdn.bilivideo.com/v.mp4"],
                                }
                            ],
                        },
                    }
                )
            tried_streams.append(url)
            if "bad-cdn" in url:
                raise requests.ConnectTimeout("primary CDN timed out")
            body = b"0123456789" * 10
            return _FakeResponse(
                chunks=[body[:40], body[40:]],
                headers={"Content-Length": str(len(body))},
            )

        monkeypatch.setattr(bili, "_make_session", lambda _url, timeout=8: _FakeSession(handler))

        medias: list[dict] = []
        progresses: list[int] = []
        video_path, subtitle_path = bili.download_bilibili_via_api(
            "https://www.bilibili.com/video/BV1jsZ4Y9Exi",
            str(tmp_path),
            on_media=medias.append,
            on_progress=lambda p, _m: progresses.append(p),
        )

        assert tried_streams == [
            "https://bad-cdn.bilivideo.com/v.mp4",
            "https://good-cdn.bilivideo.com/v.mp4",
        ]
        assert subtitle_path is None
        assert video_path is not None and Path(video_path).exists()
        assert Path(video_path).read_bytes() == b"0123456789" * 10
        assert not Path(f"{video_path}.part").exists()
        assert medias[0] == {
            "title": "液压机/科普:测试",
            "site": "BiliBili",
            "uploader": "科普君",
            "duration": "00:50",
        }
        assert 100 in progresses

    def test_probe_only_returns_qualities_without_downloading(self, monkeypatch):
        def handler(url: str, kwargs: dict):
            if "web-interface/view" in url:
                return _FakeResponse(
                    json_data={
                        "code": 0,
                        "data": {
                            "bvid": "BV1hQoQYEEr7",
                            "aid": 1,
                            "cid": 2,
                            "title": "易中天",
                            "duration": 143,
                            "owner": {"name": "易中天"},
                        },
                    }
                )
            if "player/playurl" in url:
                return _FakeResponse(
                    json_data={
                        "code": 0,
                        "data": {
                            "accept_quality": [80, 64, 32, 16],
                            "durl": [{"url": "https://cdn.example/v.mp4", "backup_url": []}],
                        },
                    }
                )
            raise AssertionError(f"probe_only should not fetch stream: {url}")

        monkeypatch.setattr(bili, "_make_session", lambda _url, timeout=8: _FakeSession(handler))
        probed: list[dict] = []
        v, s = bili.download_bilibili_via_api(
            "https://www.bilibili.com/video/BV1hQoQYEEr7",
            probe_only=True,
            on_probed=probed.append,
        )
        assert v is None and s is None
        assert probed[0]["qualities"] == [1080, 720, 480, 360]
        assert probed[0]["title"] == "易中天"

    def test_media_downloader_uses_bilibili_api_on_412_when_no_browser(
        self, tmp_path, monkeypatch
    ):
        """无浏览器且 yt-dlp 遇 B 站 412 时，MediaDownloader 自动回退 JSON API。"""

        class FailingYdl:
            def __init__(self, params):
                self.params = params

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=False):
                raise Exception("BiliBili: HTTP Error 412 Precondition Failed")

        out_mp4 = tmp_path / "fallback.mp4"
        out_mp4.write_bytes(b"mp4data")

        monkeypatch.setattr(media.yt_dlp, "YoutubeDL", FailingYdl)
        monkeypatch.setattr(
            "videocaptioner.core.download.net.detect_cookie_browsers", lambda: []
        )
        monkeypatch.setattr(
            "videocaptioner.core.download.net.cookies_file", lambda: tmp_path / "no.txt"
        )
        monkeypatch.setattr(
            "videocaptioner.core.download.net.fetch_bilibili_buvid", lambda **kw: {}
        )
        monkeypatch.setattr(
            bili,
            "download_bilibili_via_api",
            lambda url, target_dir, **kw: (str(out_mp4), None),
        )

        video, sub = MediaDownloader(
            "https://www.bilibili.com/video/BV1jsZ4Y9Exi", str(tmp_path)
        ).run()
        assert video == str(out_mp4)
        assert sub is None
