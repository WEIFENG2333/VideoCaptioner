"""桌面端未捕获异常与原生闪退（segfault）记录 + 下次启动崩溃感知。无 PyQt。

- ``faulthandler`` 将 C++/Qt/onnxruntime/PortAudio 原生崩溃栈写入 ``logs/crash.log``；
- ``sys.excepthook`` 与 ``threading.excepthook`` 记录未捕获 Python 异常到主日志，同时落一份
  脱敏后的 ``logs/last_crash.json`` 标记；
- 下次启动时 ``consume_pending_crash`` 消费该标记，由 UI 弹出非侵入式「上次异常退出 → 一键反馈」提示。
"""

from __future__ import annotations

import faulthandler
import json
import sys
import threading
import time
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Optional

from videocaptioner.core.feedback.logs import scrub_log_text

_CRASH_MARKER = "last_crash.json"
_CRASH_LOG = "crash.log"
_MAX_TRACEBACK_CHARS = 4000
_fault_log_handle: Optional[IO[str]] = None


@dataclass(frozen=True)
class CrashReport:
    timestamp: float
    version: str
    source: str
    summary: str
    traceback_text: str


def _write_crash_marker(
    log_dir: Path,
    version: str,
    source: str,
    exctype: type[BaseException],
    value: BaseException,
    tb,
) -> None:
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        formatted = "".join(traceback.format_exception(exctype, value, tb))
        scrubbed = scrub_log_text(formatted)
        summary = scrub_log_text(f"{exctype.__name__}: {value}").strip()[:300]
        payload = {
            "timestamp": time.time(),
            "version": version,
            "source": source,
            "summary": summary,
            "traceback": scrubbed[-_MAX_TRACEBACK_CHARS:],
        }
        (log_dir / _CRASH_MARKER).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        # 崩溃记录绝对不能二次抛异常
        pass


def install_crash_handlers(log_dir: Path, version: str, logger=None) -> None:
    """安装主线程异常钩子、后台线程异常钩子与原生 faulthandler。"""
    global _fault_log_handle
    log_dir.mkdir(parents=True, exist_ok=True)

    # 1. 原生崩溃栈（C++ / Qt / onnxruntime / PortAudio）
    try:
        if _fault_log_handle is None or _fault_log_handle.closed:
            _fault_log_handle = (log_dir / _CRASH_LOG).open("a", encoding="utf-8")
        faulthandler.enable(file=_fault_log_handle, all_threads=True)
    except Exception:
        pass

    # 2. 主线程未捕获异常
    prev_excepthook = sys.__excepthook__

    def _sys_hook(exctype, value, tb):
        if issubclass(exctype, (KeyboardInterrupt, SystemExit)):
            prev_excepthook(exctype, value, tb)
            return
        if logger is not None:
            logger.error("Uncaught exception:\n%s", "".join(traceback.format_exception(exctype, value, tb)))
        _write_crash_marker(log_dir, version, "main", exctype, value, tb)
        prev_excepthook(exctype, value, tb)

    sys.excepthook = _sys_hook

    # 3. 后台线程未捕获异常（Python 3.8+）
    prev_thread_hook = getattr(threading, "__excepthook__", None)

    def _thread_hook(args: threading.ExceptHookArgs):
        if args.exc_type is None or issubclass(args.exc_type, (KeyboardInterrupt, SystemExit)):
            return
        if logger is not None and args.exc_value is not None:
            logger.error(
                "Uncaught thread exception (%s):\n%s",
                args.thread.name if args.thread else "unknown",
                "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)),
            )
        if args.exc_value is not None:
            _write_crash_marker(
                log_dir,
                version,
                f"thread:{args.thread.name if args.thread else 'unknown'}",
                args.exc_type,
                args.exc_value,
                args.exc_traceback,
            )
        if prev_thread_hook is not None:
            prev_thread_hook(args)

    threading.excepthook = _thread_hook


def consume_pending_crash(log_dir: Path) -> Optional[CrashReport]:
    """读取并清除上次未捕获崩溃标记；无标记或损坏时返回 None。"""
    marker = log_dir / _CRASH_MARKER
    if not marker.is_file():
        return None
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        marker.unlink(missing_ok=True)
        return None
    marker.unlink(missing_ok=True)
    if not isinstance(data, dict):
        return None
    summary = str(data.get("summary") or "").strip()
    tb_text = str(data.get("traceback") or "").strip()
    if not summary and not tb_text:
        return None
    return CrashReport(
        timestamp=float(data.get("timestamp") or 0.0),
        version=str(data.get("version") or ""),
        source=str(data.get("source") or "main"),
        summary=summary,
        traceback_text=tb_text,
    )
