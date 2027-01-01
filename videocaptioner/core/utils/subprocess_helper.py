"""子进程输出流处理与生命周期追踪工具模块。

核心能力：
- ``StreamReader``：异步读取 stdout/stderr，避免管道满缓冲死锁。
- ``ProcessTracker`` / ``track_subprocesses`` / ``managed_popen``：
  按任务作用域追踪活跃子进程，取消任务时立即递归终止整棵进程树（含 Windows
  下 ``faster-whisper-xxl.exe`` / ``ffmpeg.exe`` 孙进程），避免超时触发
  ``QThread.terminate()`` 留下僵尸进程耗尽页面文件或占用临时文件（WinError 32）。
"""

from __future__ import annotations

import queue
import subprocess
import threading
from contextlib import contextmanager
from typing import Callable, Iterator, Optional, Tuple

try:
    import psutil
except ImportError:
    psutil = None  # type: ignore[assignment]

from ..utils.logger import setup_logger

logger = setup_logger("subprocess_helper")


class SubprocessCancelled(RuntimeError):
    """当前任务作用域已被取消，拒绝继续启动或执行子进程。"""


def terminate_process_tree(proc: subprocess.Popen, timeout: float = 2.0) -> None:
    """递归终止子进程及其全部后代进程（Windows/POSIX 通用，不抛异常）。

    注意：``psutil`` 只负责枚举与清理孙/后代进程；直接子进程 ``proc`` 始终通过
    ``Popen.terminate/kill/wait`` 回收，避免 ``psutil.wait_procs`` 抢走 POSIX
    ``waitpid`` 导致 ``Popen`` 误把被杀进程的 ``returncode`` 置为 0。
    """
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
    except OSError:
        return

    children = []
    if psutil is not None:
        try:
            children = psutil.Process(proc.pid).children(recursive=True)
        except psutil.NoSuchProcess:
            return
        except Exception as exc:
            logger.debug("psutil 枚举子进程树失败: %s", exc)

    for child in children:
        try:
            child.terminate()
        except Exception:
            pass

    try:
        proc.terminate()
    except OSError:
        pass

    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
            proc.wait(timeout=1.0)
        except (OSError, subprocess.SubprocessError):
            pass
    except OSError:
        pass

    if children and psutil is not None:
        try:
            _gone, alive = psutil.wait_procs(children, timeout=min(timeout, 1.0))
            for p in alive:
                try:
                    p.kill()
                except psutil.Error:
                    pass
            if alive:
                psutil.wait_procs(alive, timeout=1.0)
        except Exception as exc:
            logger.debug("psutil 清理后代进程失败: %s", exc)


class ProcessTracker:
    """线程安全的活跃子进程注册表，用于将取消信号即时传导到所有运行中的子进程。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._processes: set[subprocess.Popen] = set()
        self._cancelled = threading.Event()

    def reset(self) -> None:
        with self._lock:
            self._cancelled.clear()
            self._processes.clear()

    def is_cancelled(self) -> bool:
        return self._cancelled.is_set()

    def register(self, proc: subprocess.Popen) -> None:
        should_kill = False
        with self._lock:
            if self._cancelled.is_set():
                should_kill = True
            else:
                self._processes.add(proc)
        if should_kill:
            terminate_process_tree(proc)
            raise SubprocessCancelled("任务已取消")

    def unregister(self, proc: subprocess.Popen) -> None:
        with self._lock:
            self._processes.discard(proc)

    def terminate_all(self) -> None:
        self._cancelled.set()
        with self._lock:
            active = list(self._processes)
            self._processes.clear()
        for proc in active:
            terminate_process_tree(proc)


_tracker_local = threading.local()


def current_process_tracker() -> Optional[ProcessTracker]:
    """返回当前线程绑定的 ProcessTracker（未绑定时返回 None）。"""
    return getattr(_tracker_local, "tracker", None)


@contextmanager
def track_subprocesses(tracker: Optional[ProcessTracker]) -> Iterator[Optional[ProcessTracker]]:
    """把指定 ProcessTracker 绑定到当前线程作用域，支持嵌套与线程池传递。"""
    prev = getattr(_tracker_local, "tracker", None)
    _tracker_local.tracker = tracker
    try:
        yield tracker
    finally:
        _tracker_local.tracker = prev


@contextmanager
def managed_popen(cmd, **kwargs) -> Iterator[subprocess.Popen]:
    """受当前 ProcessTracker 托管的 subprocess.Popen 上下文管理器。

    - 若当前任务已取消，直接抛 ``SubprocessCancelled``，不再拉起新进程；
    - 进程退出或发生异常/取消时自动反注册，并确保进程树被彻底清理。
    """
    tracker = current_process_tracker()
    if tracker is not None and tracker.is_cancelled():
        raise SubprocessCancelled("任务已取消")
    proc = subprocess.Popen(cmd, **kwargs)
    if tracker is not None:
        tracker.register(proc)
    try:
        yield proc
    except BaseException:
        terminate_process_tree(proc)
        raise
    finally:
        if tracker is not None:
            tracker.unregister(proc)
        if proc.poll() is None:
            terminate_process_tree(proc)


class StreamReader:
    """通用的子进程输出流Reading器"""

    def __init__(self, process: subprocess.Popen):
        """
        初始化流Reading器

        Args:
            process: 子进程对象
        """
        self.process = process
        self.output_queue = queue.Queue()
        self.threads = []

    def start_reading(self) -> None:
        """启动异步Readingstdout和stderr"""
        # 启动stdoutReading线程
        if self.process.stdout:
            stdout_thread = threading.Thread(
                target=self._read_stream,
                args=(self.process.stdout, "stdout"),
                daemon=True,
            )
            stdout_thread.start()
            self.threads.append(stdout_thread)

        # 启动stderrReading线程
        if self.process.stderr:
            stderr_thread = threading.Thread(
                target=self._read_stream,
                args=(self.process.stderr, "stderr"),
                daemon=True,
            )
            stderr_thread.start()
            self.threads.append(stderr_thread)

    def _read_stream(self, stream, stream_name: str) -> None:
        """Reading流并放入队列"""
        try:
            for line in iter(stream.readline, ""):
                if line:
                    self.output_queue.put((stream_name, line))
        except Exception as e:
            logger.debug(f"Reading {stream_name} ended: {e}")
        finally:
            try:
                stream.close()
            except OSError:
                pass

    def get_output(self, timeout: float = 0.1) -> Optional[Tuple[str, str]]:
        """
        获取输出

        Args:
            timeout: 等待超时时间

        Returns:
            (stream_name, line) 或 None
        """
        try:
            return self.output_queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def get_remaining_output(self) -> list:
        """获取队列中剩余的All输出"""
        output = []
        while not self.output_queue.empty():
            try:
                output.append(self.output_queue.get_nowait())
            except queue.Empty:
                break
        return output

    def is_empty(self) -> bool:
        """检查队列是否为空"""
        return self.output_queue.empty()


def run_process_with_stream_reader(
    cmd: list,
    stdout_handler: Optional[Callable[[str], None]] = None,
    stderr_handler: Optional[Callable[[str], None]] = None,
    **popen_kwargs,
) -> subprocess.Popen:
    """运行子进程并使用StreamReader处理输出。"""
    default_kwargs = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",  # 坏字节降级为占位符，不让解码错误杀掉读取线程
        "bufsize": 1,  # 行缓冲
    }
    default_kwargs.update(popen_kwargs)

    process = subprocess.Popen(cmd, **default_kwargs)

    reader = StreamReader(process)
    reader.start_reading()

    def process_output():
        while True:
            if process.poll() is not None:
                for stream_name, line in reader.get_remaining_output():
                    if stream_name == "stdout" and stdout_handler:
                        stdout_handler(line)
                    elif stream_name == "stderr" and stderr_handler:
                        stderr_handler(line)
                break

            output = reader.get_output()
            if output:
                stream_name, line = output
                if stream_name == "stdout" and stdout_handler:
                    stdout_handler(line)
                elif stream_name == "stderr" and stderr_handler:
                    stderr_handler(line)

    if stdout_handler or stderr_handler:
        handler_thread = threading.Thread(target=process_output, daemon=True)
        handler_thread.start()

    return process
