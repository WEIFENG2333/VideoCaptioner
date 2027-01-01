"""哔哩哔哩 JSON API 直连回退引擎（无 Qt 依赖）。

当网页端（yt-dlp 默认入口）触发 412 风控、且本机无可用浏览器登录态时，
改走 B 站公开接口 ``web-interface/view`` + ``player/playurl``（带 spi
匿名 buvid3/buvid4）获取直链 mp4，并在主 CDN 超时时自动切换 ``backup_url``。
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import parse_qs, urlparse

import requests

from videocaptioner.core.download import net
from videocaptioner.core.utils.logger import setup_logger

logger = setup_logger("download_bilibili")

_BVID_RE = re.compile(r"(BV[0-9A-Za-z]{10})")
_AID_RE = re.compile(r"(?i)(?:^|/)av(\d+)")

_VIEW_API = "https://api.bilibili.com/x/web-interface/view"
_PLAYURL_API = "https://api.bilibili.com/x/player/playurl"

_QN_TO_HEIGHT = {
    127: 4320,
    126: 2160,
    125: 2160,
    120: 2160,
    116: 1080,
    112: 1080,
    80: 1080,
    74: 720,
    64: 720,
    32: 480,
    16: 360,
}

# 按清晰度从高到低映射 playurl qn 档位（匿名直链最高通常到 720p/1080p，后端会自动降档）
_HEIGHT_TO_QN = (
    (1080, 80),
    (720, 64),
    (480, 32),
    (360, 16),
)

ProgressCallback = Callable[[int, str], None]
StatsCallback = Callable[[str, str], None]
InfoCallback = Callable[[dict], None]
CancelCheck = Callable[[], None]


def _make_session(url: str, timeout: int = 8) -> requests.Session:
    """构造带 B 站直连代理策略与匿名 buvid 设备指纹的 Session。"""
    session = requests.Session()
    proxy = net.proxy_for_url(url)
    if proxy:
        session.proxies.update({"http": proxy, "https": proxy})
    elif proxy == "":
        session.trust_env = False
    session.headers.update(
        {
            "User-Agent": net._BROWSER_UA,
            "Referer": "https://www.bilibili.com/",
            "Origin": "https://www.bilibili.com",
            "Accept": "application/json, text/plain, */*",
        }
    )
    for name, value in net.fetch_bilibili_buvid(timeout=timeout).items():
        session.cookies.set(name, value, domain=".bilibili.com")
    return session


def extract_video_ref(
    url: str,
    *,
    session: Optional[requests.Session] = None,
    timeout: int = 10,
) -> tuple[Optional[str], Optional[int], int]:
    """从 B 站链接提取 (bvid, aid, page_num)。支持 b23.tv 短链重定向与 ?p=N。"""
    resolved_url = url
    parsed = urlparse(url)
    if parsed.netloc.lower().endswith("b23.tv"):
        own = session is None
        sess = session or _make_session(url, timeout=min(timeout, 8))
        try:
            with sess.get(url, allow_redirects=True, stream=True, timeout=timeout) as resp:
                resolved_url = resp.url or url
        finally:
            if own:
                sess.close()
        parsed = urlparse(resolved_url)

    bvid_match = _BVID_RE.search(parsed.path)
    aid_match = _AID_RE.search(parsed.path)
    bvid = bvid_match.group(1) if bvid_match else None
    aid = int(aid_match.group(1)) if (not bvid and aid_match) else None

    page = 1
    p_values = parse_qs(parsed.query).get("p")
    if p_values:
        try:
            page = max(1, int(p_values[0]))
        except ValueError:
            page = 1
    return bvid, aid, page


def _desired_qn(max_height: Optional[int]) -> int:
    if not max_height:
        return 80
    for height, qn in _HEIGHT_TO_QN:
        if max_height >= height:
            return qn
    return 16


def _format_duration(seconds: int) -> str:
    minutes, secs = divmod(max(0, int(seconds)), 60)
    if minutes >= 60:
        hours, minutes = divmod(minutes, 60)
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _format_speed(bytes_per_sec: float) -> str:
    if bytes_per_sec <= 0:
        return "--"
    if bytes_per_sec >= 1024 * 1024:
        return f"{bytes_per_sec / (1024 * 1024):.1f} MiB/s"
    if bytes_per_sec >= 1024:
        return f"{bytes_per_sec / 1024:.0f} KiB/s"
    return f"{bytes_per_sec:.0f} B/s"


def _format_eta(seconds: float) -> str:
    if seconds < 0 or seconds > 86400:
        return "--"
    return _format_duration(int(seconds))


def fetch_video_info(
    url: str,
    *,
    session: Optional[requests.Session] = None,
    timeout: int = 15,
) -> dict:
    """调用 web-interface/view 获取视频元数据与目标分 P 的 cid。"""
    own = session is None
    sess = session or _make_session(url, timeout=min(timeout, 8))
    try:
        bvid, aid, page = extract_video_ref(url, session=sess, timeout=timeout)
        if not bvid and aid is None:
            raise RuntimeError("无法从链接中识别哔哩哔哩视频编号（BV/av）。")
        params: dict[str, str | int] = {"bvid": bvid} if bvid else {"aid": aid}  # type: ignore[dict-item]
        resp = sess.get(_VIEW_API, params=params, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("code") != 0 or not payload.get("data"):
            msg = payload.get("message") or f"code={payload.get('code')}"
            raise RuntimeError(f"哔哩哔哩视频信息获取失败: {msg}")
        data = payload["data"]
        pages = data.get("pages") or []
        page_idx = min(max(page - 1, 0), max(len(pages) - 1, 0))
        page_info = pages[page_idx] if pages else {}
        cid = int(page_info.get("cid") or data.get("cid") or 0)
        if not cid:
            raise RuntimeError("哔哩哔哩视频缺少 cid，无法获取播放地址。")

        title = str(data.get("title") or bvid or f"av{aid}").strip()
        if len(pages) > 1:
            part = str(page_info.get("part") or "").strip()
            if part and part != title:
                title = f"{title} P{page_idx + 1} {part}"
            else:
                title = f"{title} P{page_idx + 1}"

        duration = int(page_info.get("duration") or data.get("duration") or 0)
        uploader = str((data.get("owner") or {}).get("name") or "").strip()
        return {
            "bvid": data.get("bvid") or bvid,
            "aid": data.get("aid") or aid,
            "cid": cid,
            "title": title,
            "uploader": uploader,
            "duration": duration,
            "page": page_idx + 1,
        }
    finally:
        if own:
            sess.close()


def probe_bilibili_title(url: str, timeout: int = 15) -> str:
    """轻量解析 B 站标题（供 source_check 连通性检查与下载兜底对齐）。"""
    info = fetch_video_info(url, timeout=timeout)
    title = str(info.get("title") or "").strip()
    if not title:
        raise RuntimeError("解析成功但没有取到视频信息")
    return title


def fetch_play_info(
    bvid: Optional[str],
    aid: Optional[int],
    cid: int,
    *,
    session: requests.Session,
    max_height: Optional[int] = None,
    timeout: int = 15,
) -> tuple[list[str], list[int]]:
    """调用 player/playurl 取 mp4 直链列表（主链 + backup_url）及可选清晰度。"""
    params: dict[str, str | int] = {
        "cid": cid,
        "qn": _desired_qn(max_height),
        "fnval": 1,
        "fourk": 0,
    }
    if bvid:
        params["bvid"] = bvid
    elif aid is not None:
        params["aid"] = aid
    else:
        raise RuntimeError("缺少 bvid/aid，无法查询播放地址。")

    resp = session.get(_PLAYURL_API, params=params, timeout=timeout)
    resp.raise_for_status()
    payload = resp.json()
    if payload.get("code") != 0 or not payload.get("data"):
        msg = payload.get("message") or f"code={payload.get('code')}"
        raise RuntimeError(f"哔哩哔哩播放地址获取失败: {msg}")
    data = payload["data"]

    qualities = sorted(
        {_QN_TO_HEIGHT[q] for q in (data.get("accept_quality") or []) if q in _QN_TO_HEIGHT},
        reverse=True,
    )
    durls = data.get("durl") or []
    candidates: list[str] = []
    if durls:
        first = durls[0]
        if first.get("url"):
            candidates.append(str(first["url"]))
        for backup in first.get("backup_url") or []:
            if backup and str(backup) not in candidates:
                candidates.append(str(backup))
    if not candidates:
        raise RuntimeError("哔哩哔哩未返回可下载的直链地址（可能需要大会员或登录）。")
    return candidates, qualities


def download_bilibili_via_api(
    url: str,
    target_dir: Optional[str] = None,
    *,
    probe_only: bool = False,
    max_height: Optional[int] = None,
    on_progress: Optional[ProgressCallback] = None,
    on_stats: Optional[StatsCallback] = None,
    on_media: Optional[InfoCallback] = None,
    on_probed: Optional[InfoCallback] = None,
    cancel_check: Optional[CancelCheck] = None,
    timeout: int = 15,
) -> tuple[Optional[str], Optional[str]]:
    """通过 B 站公开 JSON API 下载视频（含主/备 CDN 自动故障转移）。"""
    from videocaptioner.core.download.media import sanitize_filename

    _progress = on_progress or (lambda _v, _m: None)
    _stats = on_stats or (lambda _s, _e: None)
    _media = on_media or (lambda _info: None)
    _probed = on_probed or (lambda _info: None)
    _cancel = cancel_check or (lambda: None)

    if not probe_only and not target_dir:
        raise ValueError("target_dir is required unless probe_only")

    with _make_session(url, timeout=min(timeout, 8)) as session:
        _progress(0, "切换 B 站接口解析视频信息")
        info = fetch_video_info(url, session=session, timeout=timeout)
        _cancel()

        summary: dict = {"title": info["title"], "site": "BiliBili"}
        if info.get("uploader"):
            summary["uploader"] = info["uploader"]
        if info.get("duration"):
            summary["duration"] = _format_duration(info["duration"])
        _media(summary)

        stream_urls, qualities = fetch_play_info(
            info.get("bvid"),
            info.get("aid"),
            info["cid"],
            session=session,
            max_height=max_height,
            timeout=timeout,
        )
        _cancel()

        if probe_only:
            probed = dict(summary)
            probed["qualities"] = qualities
            probed["has_subtitle"] = False
            _probed(probed)
            return None, None

        dest_dir = Path(target_dir)  # type: ignore[arg-type]
        dest_dir.mkdir(parents=True, exist_ok=True)
        filename = sanitize_filename(info["title"])[:200] + ".mp4"
        final_path = dest_dir / filename
        part_path = dest_dir / f"{filename}.part"

        last_exc: Optional[Exception] = None
        for idx, stream_url in enumerate(stream_urls):
            _cancel()
            try:
                _stream_to_file(
                    session,
                    stream_url,
                    part_path,
                    on_progress=_progress,
                    on_stats=_stats,
                    cancel_check=_cancel,
                    connect_timeout=min(timeout, 4),
                    read_timeout=max(timeout, 30),
                )
                part_path.replace(final_path)
                logger.info(
                    "B 站 API 回退下载完成（线路 %d/%d）: %s",
                    idx + 1,
                    len(stream_urls),
                    final_path,
                )
                return str(final_path), None
            except Exception as exc:
                part_path.unlink(missing_ok=True)
                _cancel()  # 若是取消导致的异常，立即冒泡不再换线路
                last_exc = exc
                host = urlparse(stream_url).hostname or stream_url[:60]
                logger.warning(
                    "B 站直链线路 %d/%d（%s）失败，尝试下一线路: %s",
                    idx + 1,
                    len(stream_urls),
                    host,
                    type(exc).__name__,
                )

        raise RuntimeError(f"哔哩哔哩直链下载失败: {last_exc}") from last_exc


def _stream_to_file(
    session: requests.Session,
    stream_url: str,
    part_path: Path,
    *,
    on_progress: ProgressCallback,
    on_stats: StatsCallback,
    cancel_check: CancelCheck,
    connect_timeout: int = 10,
    read_timeout: int = 30,
) -> None:
    """分块拉流落盘，实时上报进度与网速，在数据块边界响应取消。"""
    headers = {
        "User-Agent": net._BROWSER_UA,
        "Referer": "https://www.bilibili.com/",
        "Origin": "https://www.bilibili.com",
    }
    with session.get(
        stream_url,
        headers=headers,
        stream=True,
        timeout=(connect_timeout, read_timeout),
    ) as resp:
        resp.raise_for_status()
        total = int(resp.headers.get("Content-Length") or 0)
        downloaded = 0
        started = time.monotonic()
        last_report = 0.0
        with part_path.open("wb") as fh:
            for chunk in resp.iter_content(chunk_size=128 * 1024):
                cancel_check()
                if not chunk:
                    continue
                fh.write(chunk)
                downloaded += len(chunk)
                now = time.monotonic()
                if now - last_report >= 0.15 or (total and downloaded >= total):
                    elapsed = max(now - started, 1e-3)
                    speed = downloaded / elapsed
                    pct = int(downloaded * 100 / total) if total > 0 else 0
                    eta = (total - downloaded) / speed if (total > 0 and speed > 0) else -1
                    on_progress(min(pct, 100), "正在下载媒体")
                    on_stats(_format_speed(speed), f"剩余 {_format_eta(eta)}")
                    last_report = now
        if downloaded <= 0:
            raise RuntimeError("响应体为空")
        if total > 0 and downloaded < total:
            raise RuntimeError(f"下载不完整（{downloaded}/{total} 字节）")
