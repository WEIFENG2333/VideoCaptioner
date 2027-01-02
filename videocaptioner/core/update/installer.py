"""下载更新包并在退出后原子替换+重启（onedir 运行中无法原地覆盖自身，故走 helper 脚本）。

- 下载：复用 core/download/downloader（镜像兜底 + 续传 + sha256 校验 + 进度 + 取消 + 系统代理）。
- 应用：优先解压到安装目录同父级（确保同盘原子改名），写平台 helper：
  等本进程退出 → 将旧目录改名备份（.vc-backup）→ 移入新目录 → 失败则立刻回滚备份 → 成功则清备份并重启。
  Windows：替换 onedir 目录（VideoCaptioner/）并保留 Inno Setup 卸载器 unins000.*；
  macOS：用 ditto 保留软链与签名、替换 .app 包并清 com.apple.quarantine。

纯逻辑 + 子进程，无 PyQt 依赖（UI 通过 ui/thread/update_thread.py 接入）。
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from videocaptioner.core.download.downloader import download_file
from videocaptioner.core.update.client import UpdateInfo
from videocaptioner.core.utils.logger import setup_logger

logger = setup_logger("update_installer")

STAGING_PREFIX = ".vc-update-staging-"
BACKUP_SUFFIX = ".vc-backup"
UPDATE_ERROR_FILENAME = "apply_update.error"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def install_root() -> Path | None:
    """运行中的安装位置（可替换的根）：

    - macOS .app：返回 .app 包目录（…/VideoCaptioner.app）。
    - Windows / Linux onedir：返回可执行文件所在目录（…/VideoCaptioner/）。
    - 开发态（非 frozen）：返回 None（不能自更新）。
    """
    if not is_frozen():
        return None
    exe = Path(sys.executable).resolve()
    if platform.system() == "Darwin":
        for parent in exe.parents:
            if parent.suffix == ".app":
                return parent
        return None
    return exe.parent


def _is_dir_writable(path: Path) -> bool:
    """实际探测目录可写性（Windows 上 os.access 只看只读位、忽略 NTFS ACL，对 Program Files 会误报 True）。"""
    if not path.is_dir():
        return False
    try:
        fd, probe = tempfile.mkstemp(prefix=".vc-wprobe-", dir=str(path))
        os.close(fd)
        Path(probe).unlink(missing_ok=True)
        return True
    except OSError:
        return False


def can_self_update() -> bool:
    """frozen + 能定位安装根 + 安装根及其父目录均真正可写（不可写需提权，视为不可自更新）。"""
    root = install_root()
    return bool(root and _is_dir_writable(root.parent) and _is_dir_writable(root))


def download_update(
    info: UpdateInfo,
    dest_dir: Path,
    *,
    on_progress=None,
    should_cancel=None,
) -> Path:
    """下载更新资产到 dest_dir，sha256 校验通过后返回 zip 路径。"""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"VideoCaptioner-{info.version}.zip"
    return download_file(
        info.urls,
        dest,
        sha256=info.sha256 or None,
        on_progress=on_progress,
        should_cancel=should_cancel,
    )


def _choose_staging_dir(target: Path, zip_path: Path, pid: int) -> Path:
    """优先与 target 放同父目录，保证 move/mv 为同卷原子改名（避免 C:/D: 跨盘失败）。"""
    if _is_dir_writable(target.parent):
        return target.parent / f"{STAGING_PREFIX}{pid}"
    return zip_path.parent / "staging"


def _extract(zip_path: Path, into: Path) -> Path:
    """解压更新包，返回顶层产物路径（Windows: VideoCaptioner/；macOS: VideoCaptioner.app/）。"""
    into.mkdir(parents=True, exist_ok=True)
    if platform.system() == "Darwin":
        # 与打包侧 ditto 对应：保留 .app 的符号链接/可执行位/代码签名。zipfile 会把软链拍平、
        # 丢可执行位，解压出的 .app 无法启动 —— 这是 macOS 更新换装必须用 ditto 的原因。
        subprocess.run(["ditto", "-x", "-k", str(zip_path), str(into)], check=True)
    else:
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(into)
    want = "VideoCaptioner.app" if platform.system() == "Darwin" else "VideoCaptioner"
    cand = into / want
    if cand.exists():
        return cand
    # 兜底：取唯一顶层目录
    tops = [p for p in into.iterdir() if p.is_dir()]
    if len(tops) == 1:
        return tops[0]
    raise FileNotFoundError(f"更新包结构异常，未找到 {want} 于 {into}")


def _win_helper(
    new_dir: Path,
    target: Path,
    pid: int,
    staging: Path | None = None,
    error_log: Path | None = None,
) -> str:
    """Windows 原子备份+回滚换装脚本：

    1. 立即切离安装目录（cd /d "%TEMP%"），防止 helper 自身持有 target 目录句柄导致 move 必败。
    2. 等待原进程退出（加文件锁释放重试，应对杀软/资源管理器短暂占用）。
    3. 先将旧目录改名为 .vc-backup（绝不先 rmdir 删旧版），若始终被锁则记录错误并拉回旧版。
    4. 保留 Inno Setup 卸载器 unins000.* 到新目录。
    5. 移入新目录；若失败立即把 .vc-backup 改回原名并记录错误，确保永不变砖且不陷入循环下载。
    6. 成功后清理备份与临时目录并启动新版。
    """
    exe = target / "VideoCaptioner.exe"
    backup = Path(f"{target}{BACKUP_SUFFIX}")
    staging_cleanup = f'rmdir /s /q "{staging}" >nul 2>&1\r\n' if staging else ""
    write_backup_err = (
        f'echo swap_failed:target_locked_or_permission_denied > "{error_log}"\r\n'
        if error_log is not None
        else ""
    )
    write_rollback_err = (
        f'echo swap_failed:move_new_dir_failed_rolled_back > "{error_log}"\r\n'
        if error_log is not None
        else ""
    )
    return (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        "setlocal enabledelayedexpansion\r\n"
        'cd /d "%TEMP%" >nul 2>&1\r\n'
        ":wait\r\n"
        f'tasklist /FI "PID eq {pid}" 2>nul | find "{pid}" >nul && (timeout /t 1 /nobreak >nul & goto wait)\r\n'
        f'if exist "{backup}" rmdir /s /q "{backup}" >nul 2>&1\r\n'
        "set RETRIES=0\r\n"
        ":backup_loop\r\n"
        f'move "{target}" "{backup}" >nul 2>&1\r\n'
        "if not errorlevel 1 goto swap_new\r\n"
        "set /a RETRIES+=1\r\n"
        "if !RETRIES! GEQ 15 goto abort_keep_old\r\n"
        "timeout /t 1 /nobreak >nul\r\n"
        "goto backup_loop\r\n"
        ":swap_new\r\n"
        f'if exist "{backup}\\unins000.exe" copy /y "{backup}\\unins000.*" "{new_dir}\\" >nul 2>&1\r\n'
        f'move "{new_dir}" "{target}" >nul 2>&1\r\n'
        "if errorlevel 1 goto rollback\r\n"
        f'rmdir /s /q "{backup}" >nul 2>&1\r\n'
        f"{staging_cleanup}"
        f'start "" /D "{target}" "{exe}"\r\n'
        '(goto) 2>nul & del "%~f0"\r\n'
        ":rollback\r\n"
        f'move "{backup}" "{target}" >nul 2>&1\r\n'
        f"{write_rollback_err}"
        f"{staging_cleanup}"
        f'start "" /D "{target}" "{exe}"\r\n'
        '(goto) 2>nul & del "%~f0"\r\n'
        ":abort_keep_old\r\n"
        f"{write_backup_err}"
        f"{staging_cleanup}"
        f'start "" /D "{target}" "{exe}"\r\n'
        '(goto) 2>nul & del "%~f0"\r\n'
    )


def _unix_helper(
    new_app: Path,
    target: Path,
    pid: int,
    *,
    is_mac: bool,
    staging: Path | None = None,
    error_log: Path | None = None,
) -> str:
    """macOS/Linux 原子备份+回滚换装脚本。"""
    backup = Path(f"{target}{BACKUP_SUFFIX}")
    relaunch = f'open "{target}"' if is_mac else f'"{target}/VideoCaptioner" &'
    quarantine = f'xattr -dr com.apple.quarantine "{target}" 2>/dev/null || true\n' if is_mac else ""
    staging_cleanup = f'rm -rf "{staging}"\n' if staging else ""
    write_rollback_err = (
        f'    echo "swap_failed:move_new_dir_failed_rolled_back" > "{error_log}"\n'
        if error_log is not None
        else ""
    )
    write_backup_err = (
        f'  echo "swap_failed:target_locked_or_permission_denied" > "{error_log}"\n'
        if error_log is not None
        else ""
    )
    return (
        "#!/bin/bash\n"
        "set -u\n"
        'cd /tmp 2>/dev/null || cd "$HOME" || true\n'
        f"while kill -0 {pid} 2>/dev/null; do sleep 0.5; done\n"
        f'rm -rf "{backup}"\n'
        f'if mv "{target}" "{backup}"; then\n'
        f'  if mv "{new_app}" "{target}"; then\n'
        f'    rm -rf "{backup}"\n'
        f"    {quarantine.strip()}\n"
        "  else\n"
        f'    mv "{backup}" "{target}" || true\n'
        f"{write_rollback_err}"
        "  fi\n"
        "else\n"
        f"{write_backup_err}"
        "fi\n"
        f"{staging_cleanup}"
        f"{relaunch}\n"
        'rm -- "$0"\n'
    )


def apply_update(zip_path: Path, *, staging_dir: Path | None = None) -> None:
    """解压更新包并启动 helper（等本进程退出后原子替换安装目录并重启）。

    调用方必须在本函数返回后立即退出应用（QApplication.quit / sys.exit），
    否则 helper 会一直等待本进程结束。不能自更新（非 frozen / 不可写）时抛 RuntimeError。
    """
    target = install_root()
    if target is None:
        raise RuntimeError("非打包运行，无法自更新")
    if not _is_dir_writable(target.parent):
        raise RuntimeError(f"安装目录不可写（可能需要管理员权限）：{target.parent}")
    pid = os.getpid()
    staging = staging_dir or _choose_staging_dir(target, zip_path, pid)
    if staging.exists():
        _rmtree(staging)
    new_artifact = _extract(zip_path, staging)
    error_log = zip_path.parent / UPDATE_ERROR_FILENAME
    error_log.unlink(missing_ok=True)
    system = platform.system()

    if system == "Windows":
        # Helper 脚本放在 staging 外（zip_path.parent），并以该目录为 cwd 直接执行脚本名：
        # 1) 子进程永不继承 target 为当前目录（否则 Windows move target 必然被自身锁死）；
        # 2) 不经 cmd /c start 传带空格的绝对路径，避免用户名含空格时的引号解析坑与弹窗闪烁。
        helper = zip_path.parent / f"apply_update_{pid}.cmd"
        helper.write_text(
            _win_helper(new_artifact, target, pid, staging=staging, error_log=error_log),
            encoding="utf-8",
        )
        subprocess.Popen(
            ["cmd", "/c", helper.name],
            cwd=str(zip_path.parent),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0),
            close_fds=True,
        )
    else:
        helper = zip_path.parent / f"apply_update_{pid}.sh"
        helper.write_text(
            _unix_helper(
                new_artifact,
                target,
                pid,
                is_mac=system == "Darwin",
                staging=staging,
                error_log=error_log,
            ),
            encoding="utf-8",
        )
        helper.chmod(0o755)
        subprocess.Popen(
            ["/bin/bash", str(helper)],
            cwd=str(zip_path.parent),
            start_new_session=True,
            close_fds=True,
        )
    logger.info("update helper launched: %s → %s", new_artifact, target)


def _rmtree(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)
