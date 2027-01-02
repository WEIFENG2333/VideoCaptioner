"""更新生命周期（升级感知 / 缓存清理）、崩溃捕获与单实例守护测试。"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

from videocaptioner.core.update import installer
from videocaptioner.core.update.lifecycle import (
    cleanup_update_cache,
    clear_pending_prev_version,
    detect_version_transition,
    peek_pending_prev_version,
    record_pending_update,
)
from videocaptioner.core.utils.crash import _write_crash_marker, consume_pending_crash


class _MemCache:
    def __init__(self):
        self._data: dict[str, object] = {}

    def get(self, key: str, default=None):
        return self._data.get(key, default)

    def set(self, key: str, value) -> None:
        self._data[key] = value

    def delete(self, key: str) -> None:
        self._data.pop(key, None)


def test_version_transition_first_run_upgrade_and_pending_prev():
    cache = _MemCache()

    # First run records version without flagging upgrade
    first = detect_version_transition("2.0.0", cache=cache)
    assert first.is_first_run is True
    assert first.is_upgrade is False
    assert peek_pending_prev_version(cache=cache) == ""

    # Same version launch is not an upgrade
    same = detect_version_transition("2.0.0", cache=cache)
    assert same.is_first_run is False
    assert same.is_upgrade is False

    # Simulate pending update right before restart, then boot into 2.1.0
    record_pending_update("2.1.0", "修复了若干问题\n新增功能", cache=cache)
    upgraded = detect_version_transition("2.1.0", cache=cache)
    assert upgraded.is_upgrade is True
    assert upgraded.previous_version == "2.0.0"
    assert upgraded.current_version == "2.1.0"
    assert "修复了若干问题" in upgraded.release_notes

    # Pending prev version persists until backend check acknowledges it
    assert peek_pending_prev_version(cache=cache) == "2.0.0"
    clear_pending_prev_version(cache=cache)
    assert peek_pending_prev_version(cache=cache) == ""


def test_dev_version_never_triggers_fake_upgrade():
    cache = _MemCache()
    detect_version_transition("2.0.0", cache=cache)
    dev_run = detect_version_transition("0.0.0-dev", cache=cache)
    assert dev_run.is_upgrade is False
    assert peek_pending_prev_version(cache=cache) == ""


def test_cleanup_update_cache_removes_old_zips_and_staging_leftovers(tmp_path: Path):
    update_dir = tmp_path / "cache_update"
    update_dir.mkdir()
    (update_dir / "VideoCaptioner-2.0.0.zip").write_bytes(b"zip")
    (update_dir / "staging").mkdir()
    (update_dir / "staging" / "x").write_text("leftover", encoding="utf-8")
    (update_dir / "apply_update_123.sh").write_text("#!/bin/bash", encoding="utf-8")

    install_parent = tmp_path / "apps"
    install_parent.mkdir()
    (install_parent / "VideoCaptioner").mkdir()  # real app — MUST survive
    (install_parent / f"{installer.STAGING_PREFIX}999").mkdir()
    (install_parent / f"VideoCaptioner{installer.BACKUP_SUFFIX}").mkdir()

    removed = cleanup_update_cache(update_dir, install_parent=install_parent)
    assert removed == 5
    assert list(update_dir.iterdir()) == []
    assert [p.name for p in install_parent.iterdir()] == ["VideoCaptioner"]


def test_cleanup_update_cache_keeps_highest_newer_archive_when_requested(tmp_path: Path):
    update_dir = tmp_path / "cache_update"
    update_dir.mkdir()
    (update_dir / "VideoCaptioner-2.0.1.zip").write_bytes(b"current")
    (update_dir / "VideoCaptioner-2.0.3.zip").write_bytes(b"older-newer")
    (update_dir / "VideoCaptioner-2.0.5.zip").write_bytes(b"newest")
    (update_dir / "VideoCaptioner-2.0.5.zip.part").write_bytes(b"part")
    (update_dir / "apply_update_99.cmd").write_text("@echo off", encoding="utf-8")

    removed = cleanup_update_cache(update_dir, keep_newer_than="2.0.1")
    assert removed == 3
    remaining = sorted(p.name for p in update_dir.iterdir())
    assert remaining == ["VideoCaptioner-2.0.5.zip", "VideoCaptioner-2.0.5.zip.part"]


def test_consume_update_error_reads_and_deletes_once(tmp_path: Path):
    from videocaptioner.core.update.lifecycle import consume_update_error

    assert consume_update_error(tmp_path) == ""
    err = tmp_path / installer.UPDATE_ERROR_FILENAME
    err.write_text("swap_failed:target_locked_or_permission_denied\n", encoding="utf-8")
    assert consume_update_error(tmp_path) == "swap_failed:target_locked_or_permission_denied"
    assert not err.exists()
    assert consume_update_error(tmp_path) == ""


def test_crash_marker_scrubs_secrets_and_consumes_once(tmp_path: Path):
    try:
        raise RuntimeError("boom with key sk-supersecret123456 and pk-abcdefgh1234567890")
    except RuntimeError as exc:
        _write_crash_marker(tmp_path, "2.0.0", "main", type(exc), exc, exc.__traceback__)

    report = consume_pending_crash(tmp_path)
    assert report is not None
    assert report.version == "2.0.0"
    assert report.source == "main"
    assert "sk-supersecret123456" not in report.summary
    assert "pk-abcdefgh1234567890" not in report.summary
    assert "sk-supersecret123456" not in report.traceback_text
    assert "sk-***" in report.summary
    assert "pk-***" in report.summary

    # Consumed once — second call returns None
    assert consume_pending_crash(tmp_path) is None


_HELD_QAPP = None


def test_single_instance_guard_blocks_duplicate_and_signals_primary():
    global _HELD_QAPP
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt5.QtWidgets import QApplication

    from videocaptioner.ui.common.single_instance import SingleInstanceGuard

    # 持有进程级强引用，防止测试返回后 GC 销毁 QApplication 连带破坏跨模块 Qt 单例（如 SettingField / qconfig）。
    app = QApplication.instance() or QApplication([])
    _HELD_QAPP = app
    key = f"vc-test-{uuid.uuid4().hex[:10]}"
    primary = SingleInstanceGuard(key)
    secondary = SingleInstanceGuard(key)
    activated = []
    primary.activated.connect(lambda: activated.append(True))

    try:
        assert primary.try_acquire() is True
        assert secondary.try_acquire() is False
        app.processEvents()
        assert activated == [True]
    finally:
        secondary.release()
        primary.release()
