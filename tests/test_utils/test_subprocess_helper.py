"""ProcessTracker / managed_popen 子进程生命周期与取消清理测试。"""

from __future__ import annotations

import sys
import threading
import time

import pytest

from videocaptioner.core.utils.subprocess_helper import (
    ProcessTracker,
    SubprocessCancelled,
    managed_popen,
    track_subprocesses,
)


def test_managed_popen_terminates_active_process_on_cancel():
    tracker = ProcessTracker()
    started = threading.Event()
    finished = threading.Event()
    exit_codes: list[int | None] = []

    def runner():
        with track_subprocesses(tracker):
            with managed_popen([sys.executable, "-c", "import time; time.sleep(30)"]) as proc:
                started.set()
                exit_codes.append(proc.wait())
        finished.set()

    t = threading.Thread(target=runner, daemon=True)
    t.start()
    assert started.wait(timeout=5)

    t0 = time.monotonic()
    tracker.terminate_all()
    assert finished.wait(timeout=5), "子进程未在取消后及时退出"
    assert time.monotonic() - t0 < 4.0
    assert exit_codes and exit_codes[0] != 0


def test_managed_popen_refuses_spawn_when_already_cancelled():
    tracker = ProcessTracker()
    tracker.terminate_all()

    with track_subprocesses(tracker):
        with pytest.raises(SubprocessCancelled):
            with managed_popen([sys.executable, "-c", "print('never')"]):
                pass
