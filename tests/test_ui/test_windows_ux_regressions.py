"""窗口尺寸、弹窗 Esc/遮罩同步、空文件校验、无 Key 断句预检与样式切换同步回归测试。"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault(
    "VIDEOCAPTIONER_CONFIG_FILE",
    str(Path(tempfile.gettempdir()) / "vc-test-ux-regressions.toml"),
)

from PyQt5.QtCore import QRect, Qt  # noqa: E402
from PyQt5.QtTest import QTest  # noqa: E402
from PyQt5.QtWidgets import QApplication, QPushButton  # noqa: E402

from videocaptioner.core.entities import SubtitleRenderModeEnum  # noqa: E402
from videocaptioner.ui.common.config import cfg  # noqa: E402
from videocaptioner.ui.view import live_caption_interface as lci  # noqa: E402
from videocaptioner.ui.view.live_caption_interface import LiveCaptionInterface  # noqa: E402
from videocaptioner.ui.view.main_window import MainWindow  # noqa: E402
from videocaptioner.ui.view.subtitle_interface import SubtitleInterface  # noqa: E402
from videocaptioner.ui.view.subtitle_style_interface import (  # noqa: E402
    SubtitleStyleInterface,
)
from videocaptioner.ui.view.task_creation_interface import (  # noqa: E402
    InputKind,
    classify_input,
)
from videocaptioner.ui.view.video_synthesis_interface import (  # noqa: E402
    VideoSynthesisInterface,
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


def _stub_main_window_startup(monkeypatch):
    monkeypatch.setattr(MainWindow, "_handle_startup_lifecycle", lambda self: None)
    monkeypatch.setattr(MainWindow, "_check_updates", lambda self: None)
    monkeypatch.setattr(MainWindow, "_check_ffmpeg", lambda self: None)


def test_main_window_fits_1024x768_and_settings_dialog_esc_and_mask(app, monkeypatch):
    _stub_main_window_startup(monkeypatch)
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


def test_main_window_minimum_width_respects_narrow_work_area(app, monkeypatch):
    _stub_main_window_startup(monkeypatch)

    class _NarrowDesktop:
        @staticmethod
        def availableGeometry():
            return QRect(0, 0, 960, 720)

    monkeypatch.setattr(QApplication, "desktop", staticmethod(lambda: _NarrowDesktop()))
    window = MainWindow()
    app.processEvents()
    assert window.minimumWidth() <= 960
    assert window.width() <= 960
    assert window.height() <= 720
    window.close()
    window.deleteLater()


def test_video_synthesis_preserves_track_aware_ass_after_task_dir_cleanup(
    app, tmp_path, monkeypatch
):
    monkeypatch.setattr(cfg.keep_intermediates, "value", False)
    task_dir = tmp_path / "work" / "transcribe" / "20270102-000000-demo"
    task_dir.mkdir(parents=True)
    ass_path = task_dir / "subtitle.ass"
    ass_content = (
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,Hello\n"
        "Dialogue: 0,0:00:00.00,0:00:01.00,Secondary,,0,0,0,,你好\n"
    )
    ass_path.write_text(ass_content, encoding="utf-8")

    iface = VideoSynthesisInterface()
    iface.subtitle_path = str(ass_path)
    iface._active_task_dir = str(task_dir)
    iface._on_completed([])

    assert not task_dir.exists()
    assert iface.subtitle_path is not None
    preserved = Path(iface.subtitle_path)
    assert preserved.exists()
    assert preserved.suffix == ".ass"
    assert "Secondary" in preserved.read_text(encoding="utf-8")

    iface.close()
    iface.deleteLater()
    assert not preserved.exists()


def test_video_synthesis_cancel_preserves_track_aware_ass(app, tmp_path, monkeypatch):
    monkeypatch.setattr(cfg.keep_intermediates, "value", True)
    task_dir = tmp_path / "work" / "transcribe" / "20270102-000001-demo"
    task_dir.mkdir(parents=True)
    ass_path = task_dir / "subtitle.ass"
    ass_path.write_text(
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,Hello\n"
        "Dialogue: 0,0:00:00.00,0:00:01.00,Secondary,,0,0,0,,你好\n",
        encoding="utf-8",
    )

    iface = VideoSynthesisInterface()
    iface.subtitle_path = str(ass_path)
    iface._active_task_dir = str(task_dir)
    iface._cancel()

    assert not task_dir.exists()
    assert iface.subtitle_path is not None
    preserved = Path(iface.subtitle_path)
    assert preserved.exists()
    assert preserved.suffix == ".ass"
    assert "Secondary" in preserved.read_text(encoding="utf-8")

    iface.close()
    iface.deleteLater()
    assert not preserved.exists()


def test_live_caption_error_action_is_focusable_button_and_only_for_missing_voxgate(
    app, monkeypatch
):
    iface = LiveCaptionInterface()
    btn = iface.session._error_action_btn
    assert isinstance(btn, QPushButton)
    assert btn.focusPolicy() == Qt.StrongFocus

    # 已安装 voxgate 意外退出：不显示「下载 voxgate」入口
    monkeypatch.setattr(lci, "find_voxgate_binary", lambda _p="": "C:/bin/voxgate.exe")
    iface._on_error("voxgate 进程意外退出（code=1）：boom")
    assert not iface.session._error_action_row.isVisible()

    # 确实缺失 voxgate：显示「下载 voxgate」入口
    monkeypatch.setattr(lci, "find_voxgate_binary", lambda _p="": None)
    iface._on_error("未找到 voxgate 可执行文件。请在设置中指定其路径。")
    assert not iface.session._error_action_row.isHidden()

    iface.close()
    iface.deleteLater()


def test_subtitle_interface_preserves_original_ass_file_and_keeps_all_segments(
    app, tmp_path, monkeypatch
):
    """VC-0043: 导入 .ass 点运行绝不能把 SRT 写回原 .ass 文件，且下游能完整读到全部字幕。"""
    from videocaptioner.core.asr.asr_data import ASRData

    ass_content = (
        "[Script Info]\nScriptType: v4.00+\n\n[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,神师请留步\n"
        "Dialogue: 0,0:00:04.00,0:00:06.00,Default,,0,0,0,,前辈多谢指教\n"
    )
    ass_file = tmp_path / "episode1.ass"
    ass_file.write_text(ass_content, encoding="utf-8")

    monkeypatch.setattr(cfg.need_split, "value", False)
    monkeypatch.setattr(cfg.need_optimize, "value", False)
    monkeypatch.setattr(cfg.need_translate, "value", False)

    captured = {}

    def fake_start(task, custom_prompt):
        captured["task"] = task
        return False

    iface = SubtitleInterface()
    monkeypatch.setattr(iface.controller, "start_processing", fake_start)
    iface.load_subtitle_file(str(ass_file))
    assert iface.model.rowCount() == 2

    # 模拟用户在表格编辑过第一行后再点运行
    first_key = next(iter(iface.model.raw().keys()))
    iface.model.raw()[first_key]["original_subtitle"] = "神师请留步！"

    iface._start_processing()

    # 原 .ass 文件必须丝毫未动，不能被覆写成 SRT
    assert ass_file.read_text(encoding="utf-8") == ass_content
    task = captured["task"]
    assert Path(task.output_path).parent == tmp_path
    assert Path(task.subtitle_path) != ass_file
    assert Path(task.subtitle_path).suffix == ".json"

    loaded = ASRData.from_subtitle_file(task.subtitle_path)
    assert [seg.text for seg in loaded.segments] == ["神师请留步！", "前辈多谢指教"]

    iface.close()
    iface.deleteLater()


def test_settings_page_switching_does_not_trigger_quadratic_style_storm(app, monkeypatch):
    """#1244: 切换设置分类页不得触发 SettingsGroup 的 O(N^2) setStyleSheet 重算风暴。"""
    from videocaptioner.ui.components.settings_controls import SettingRow, SettingsGroup

    _stub_main_window_startup(monkeypatch)
    window = MainWindow()
    dialog = window.settingsDialog
    dialog.show()
    app.processEvents()

    calls = {"edges": 0, "row_sync": 0, "row_style": 0}
    orig_edges = SettingsGroup._refresh_row_edges
    orig_sync = SettingRow.syncStyle
    orig_style = SettingRow._apply_row_style

    def count_edges(self):
        calls["edges"] += 1
        return orig_edges(self)

    def count_sync(self):
        calls["row_sync"] += 1
        return orig_sync(self)

    def count_style(self):
        calls["row_style"] += 1
        return orig_style(self)

    monkeypatch.setattr(SettingsGroup, "_refresh_row_edges", count_edges)
    monkeypatch.setattr(SettingRow, "syncStyle", count_sync)
    monkeypatch.setattr(SettingRow, "_apply_row_style", count_style)

    pages = ("llm", "translate-service", "translate", "dubbing", "live-caption", "transcribe")
    for key in pages:
        dialog.settingInterface.setCurrentPage(key)
        app.processEvents()

    assert calls["row_sync"] == 0, f"Unexpected row syncStyle storm on page switch: {calls}"
    assert calls["row_style"] == 0, f"Unexpected row setStyleSheet storm on page switch: {calls}"

    # 二次切换不应再触发任何边线重算
    calls["edges"] = 0
    for key in pages:
        dialog.settingInterface.setCurrentPage(key)
        app.processEvents()
    assert calls["edges"] == 0, f"Unexpected edge recomputes on repeat page switch: {calls}"

    window.close()
    window.deleteLater()


def test_error_card_wraps_long_unbreakable_path_without_widening_panel(app):
    """#1244: 超长无空格路径报错不得把右侧合成面板或内部卡片撑出边界。"""
    from videocaptioner.config import RESOURCE_PATH
    from videocaptioner.ui import i18n

    i18n.init(RESOURCE_PATH / "i18n", "zh_Hans")
    vs = VideoSynthesisInterface()
    vs.resize(1020, 680)
    vs.show()
    app.processEvents()

    panel = vs.generatePanel
    vp_before = panel.bodyScroll.viewport().width()
    host_before = panel.bodyScroll.widget().width()
    long_error = (
        "无法获取视频画面分辨率（该文件可能为纯音频或缺少视频轨）："
        "D:/Tools/PiggyLyrics-windows-x64-cuda/data/stems/"
        "8aff2466db25b246_bs_roformer_karaoke/vocals.wav"
    )
    panel.setError(long_error)
    app.processEvents()

    assert panel.errorCard.text() == long_error
    assert panel.bodyScroll.widget().width() <= vp_before + 2
    assert panel.bodyScroll.widget().width() == host_before
    assert panel.errorCard.width() < panel.width()
    assert panel.subtitleCard.width() < panel.width()

    vs.close()
    vs.deleteLater()
