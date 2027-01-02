"""应用版本跃迁生命周期与更新缓存清理（无 PyQt）。

解决桌面端更新闭环的三个关键问题：
1. 升级感知：记录 last_launched_version，升级重启后识别出 prev -> current，提示用户「已更新到新版」并展示说明。
2. 服务端升级回执：把 prev_version 暂存为 pending_prev_version，直到下一次 /api/update/check 成功上报后再清除，
   确保离线重启后的下一次联网启动仍能把升级转化率统计到 Analytics Engine。
3. 磁盘卫生：启动时自动清理残留的旧更新包（~200MB zip / .part / staging / .vc-backup / helper 脚本）。
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from videocaptioner.core.update.installer import (
    BACKUP_SUFFIX,
    STAGING_PREFIX,
    UPDATE_ERROR_FILENAME,
)
from videocaptioner.core.utils.cache import get_version_state_cache
from videocaptioner.core.utils.logger import setup_logger

logger = setup_logger("update_lifecycle")

_UPDATE_ARCHIVE_RE = re.compile(r"^VideoCaptioner-v?(\d+(?:\.\d+)+)\.zip(?:\.part)?$")

_KEY_LAST_VERSION = "last_launched_version"
_KEY_PENDING_PREV = "pending_prev_version"
_KEY_PENDING_NOTES_VERSION = "pending_update_notes_version"
_KEY_PENDING_NOTES_TEXT = "pending_update_notes_text"


@dataclass(frozen=True)
class VersionTransition:
    previous_version: str
    current_version: str
    is_upgrade: bool
    is_first_run: bool
    release_notes: str = ""


def _is_dev_version(version: str) -> bool:
    return not version or version.startswith("0.0.0")


def record_pending_update(target_version: str, notes: str = "", *, cache=None) -> None:
    """在执行 apply_update 重启前保存目标版本与更新说明，供新版首次启动展示。"""
    store = cache if cache is not None else get_version_state_cache()
    store.set(_KEY_PENDING_NOTES_VERSION, target_version.strip().lstrip("vV"))
    store.set(_KEY_PENDING_NOTES_TEXT, (notes or "").strip())


def detect_version_transition(current_version: str, *, cache=None) -> VersionTransition:
    """在应用启动时检测版本变化，并在确认升级时记下待上报的 prev_version。"""
    store = cache if cache is not None else get_version_state_cache()
    current = current_version.strip().lstrip("vV")
    previous = str(store.get(_KEY_LAST_VERSION, default="") or "").strip().lstrip("vV")

    if not previous:
        if not _is_dev_version(current):
            store.set(_KEY_LAST_VERSION, current)
        return VersionTransition(
            previous_version="",
            current_version=current,
            is_upgrade=False,
            is_first_run=True,
        )

    if previous == current or _is_dev_version(current) or _is_dev_version(previous):
        if not _is_dev_version(current) and previous != current:
            store.set(_KEY_LAST_VERSION, current)
        return VersionTransition(
            previous_version=previous,
            current_version=current,
            is_upgrade=False,
            is_first_run=False,
        )

    # 版本号发生变化（真实升级或降级）
    store.set(_KEY_LAST_VERSION, current)
    store.set(_KEY_PENDING_PREV, previous)

    notes_ver = str(store.get(_KEY_PENDING_NOTES_VERSION, default="") or "")
    notes = str(store.get(_KEY_PENDING_NOTES_TEXT, default="") or "") if notes_ver == current else ""
    store.delete(_KEY_PENDING_NOTES_VERSION)
    store.delete(_KEY_PENDING_NOTES_TEXT)

    logger.info("检测到版本变化：%s → %s", previous, current)
    return VersionTransition(
        previous_version=previous,
        current_version=current,
        is_upgrade=True,
        is_first_run=False,
        release_notes=notes,
    )


def peek_pending_prev_version(*, cache=None) -> str:
    """读取尚未成功上报给后端的升级前版本号。"""
    store = cache if cache is not None else get_version_state_cache()
    return str(store.get(_KEY_PENDING_PREV, default="") or "").strip()


def clear_pending_prev_version(*, cache=None) -> None:
    """在 /api/update/check 成功返回后清除待上报标记。"""
    store = cache if cache is not None else get_version_state_cache()
    store.delete(_KEY_PENDING_PREV)


def _parse_semver(version: str) -> tuple[int, ...] | None:
    cleaned = version.strip().lstrip("vV").split("-", 1)[0].split("+", 1)[0]
    parts = cleaned.split(".")
    if not parts or not all(p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)


def consume_update_error(update_dir: Path) -> str:
    """读取并清除上次自更新替换失败留下的错误标记（若有），避免静默陷入循环下载。"""
    err_file = update_dir / UPDATE_ERROR_FILENAME
    if not err_file.is_file():
        return ""
    try:
        text = err_file.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        text = "swap_failed"
    try:
        err_file.unlink(missing_ok=True)
    except OSError:
        pass
    return text or "swap_failed"


def cleanup_update_cache(
    update_dir: Path,
    *,
    install_parent: Path | None = None,
    keep_part: bool = False,
    keep_newer_than: str | None = None,
) -> int:
    """清理已完成或中断残留的更新包与临时目录，返回删除条目数。

    传入 ``keep_newer_than``（通常为当前运行版本）时，会保留比当前版本更新的
    ``VideoCaptioner-<ver>.zip``（或其 ``.part`` 断点续传文件）中的最高版本，
    避免用户未重启安装就再次打开应用时反复重下 ~200MB 更新包。
    """
    removed = 0
    keep_names: set[str] = set()
    min_ver = _parse_semver(keep_newer_than) if keep_newer_than else None
    if min_ver is not None and update_dir.is_dir():
        newer_entries: list[tuple[tuple[int, ...], str]] = []
        for entry in update_dir.iterdir():
            if not entry.is_file():
                continue
            m = _UPDATE_ARCHIVE_RE.match(entry.name)
            if not m:
                continue
            ver = _parse_semver(m.group(1))
            if ver is not None and ver > min_ver:
                newer_entries.append((ver, entry.name))
        if newer_entries:
            highest = max(ver for ver, _ in newer_entries)
            keep_names = {name for ver, name in newer_entries if ver == highest}

    if update_dir.is_dir():
        for entry in list(update_dir.iterdir()):
            if entry.name in keep_names:
                continue
            if keep_part and entry.name.endswith(".part"):
                continue
            try:
                if entry.is_dir():
                    shutil.rmtree(entry, ignore_errors=True)
                else:
                    entry.unlink(missing_ok=True)
                removed += 1
            except OSError:
                pass

    if install_parent is not None and install_parent.is_dir():
        for entry in list(install_parent.iterdir()):
            if entry.name.startswith(STAGING_PREFIX) or entry.name.endswith(BACKUP_SUFFIX):
                try:
                    if entry.is_dir():
                        shutil.rmtree(entry, ignore_errors=True)
                    else:
                        entry.unlink(missing_ok=True)
                    removed += 1
                except OSError:
                    pass

    if removed:
        logger.info("清理历史更新残留：%d 项", removed)
    return removed
