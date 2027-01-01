"""窗口尺寸、弹窗 Esc/遮罩同步、空文件校验、无 Key 断句预检与样式切换同步回归测试。"""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("VIDEOCAPTIONER_CONFIG_FILE", "/tmp/vc-test-ux-regressions.toml")

from PyQt5.QtCore import Qt  # noqa: E402
from PyQt5.QtTest import QTest  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

from videocaptioner.core.entities import SubtitleRenderModeEnum  # noqa: E402
from videocaptioner.ui.common.config import cfg  # noqa: E402
from videocaptioner.ui.view.main_window import MainWindow  # noqa: E402
from videocaptioner.ui.view.subtitle_interface import SubtitleInterface  # noqa: E402
from videocaptioner.ui.view.subtitle_style_interface import (  # noqa: E402
    SubtitleStyleInterface,
)
from videocaptioner.ui.view.task_creation_interface import (  # noqa: E402
    InputKind,
    classify_input,
)


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    yield instance


def test_classify_input_rejects_zero_byte_media_file(tmp_path):
    empty_mp4 = tmp_path / "empty.mp4"
    empty_mp4.write_bytes(b"")
    assert classify_input(str(empty_mp4)) == InputKind.INVALID

    valid_mp4 = tmp_path / "demo.mp4"
    valid_mp4.write_bytes(b"0000ftyp")
    assert classify_input(str(valid_mp4)) == InputKind.FILE


def test_subtitle_preflight_allows_need_split_without_llm_key(app, tmp_path, monkeypatch):
    srt = tmp_path / "sample.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nhello\n", encoding="utf-8")

    monkeypatch.setattr(cfg.need_split, "value", True)
    monkeypatch.setattr(cfg.need_optimize, "value", False)
    monkeypatch.setattr(cfg.need_translate, "value", False)
    monkeypatch.setattr(cfg.openai_api_key, "value", "")
    monkeypatch.setattr(cfg.silicon_cloud_api_key, "value", "")
    monkeypatch.setattr(cfg.deepseek_api_key, "value", "")
    monkeypatch.setattr(cfg.official_api_key, "value", "")

    iface = SubtitleInterface()
    iface.subtitle_path = str(srt)
    assert iface._preflight_error() is None
    iface.close()
    iface.deleteLater()


def test_subtitle_style_external_mode_change_syncs_mode_tabs(app):
    cfg.set(cfg.subtitle_render_mode, SubtitleRenderModeEnum.ASS_STYLE, save=False)
    iface = SubtitleStyleInterface()
    assert iface.modeTabs.current() == "ass"

    cfg.set(cfg.subtitle_render_mode, SubtitleRenderModeEnum.ROUNDED_BG, save=False)
    app.processEvents()
    assert iface.modeTabs.current() == "rounded"

    cfg.set(cfg.subtitle_render_mode, SubtitleRenderModeEnum.ASS_STYLE, save=False)
    app.processEvents()
    assert iface.modeTabs.current() == "ass"

    iface.close()
    iface.deleteLater()


def test_main_window_fits_1024x768_and_settings_dialog_esc_and_mask(app):
    window = MainWindow()
    app.processEvents()
    assert window.minimumSizeHint().height() <= 700

    # 设置弹窗打开后：遮罩跟随主窗尺寸、toast parent 落在弹窗层、按 Esc 关闭
    window.resize(1120, 700)
    app.processEvents()
    dialog = window.settingsDialog
    dialog.show()
    app.processEvents()

    assert dialog.size() == window.size()
    assert dialog.windowMask.size() == window.size()
    assert window._toast_parent() is dialog

    results = []
    dialog.finished.connect(results.append)
    QTest.keyClick(dialog, Qt.Key_Escape)
    QTest.qWait(350)
    assert results == [0]

    window.close()
    window.deleteLater()
