# coding: utf-8
"""本地开源模型（sherpa-onnx）设置卡片：模型选择 + 下载解压 + 目录配置。"""

import tarfile
from pathlib import Path

from PyQt5.QtCore import Qt, QThread, pyqtSignal
from PyQt5.QtWidgets import QVBoxLayout, QWidget
from qfluentwidgets import (
    ComboBoxSettingCard,
    InfoBar,
    InfoBarPosition,
    PushSettingCard,
    SettingCardGroup,
    SingleDirectionScrollArea,
)
from qfluentwidgets import FluentIcon as FIF

from videocaptioner.config import MODEL_PATH
from videocaptioner.core.constant import INFOBAR_DURATION_ERROR, INFOBAR_DURATION_SUCCESS

from ..common.config import cfg
from ..thread.file_download_thread import FileDownloadThread
from .LineEditSettingCard import LineEditSettingCard

# 模型包名与说明（sherpa-onnx 官方 asr-models 发布页，阿里开源模型的 ONNX 导出）
SHERPA_MODELS = {
    "sensevoice": (
        "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09.tar.bz2",
        "SenseVoice-Small int8 · 中/英/日/韩/粤 · 约 158MB",
    ),
    "paraformer": (
        "sherpa-onnx-paraformer-zh-int8-2025-10-07.tar.bz2",
        "Paraformer 中文 int8 · 约 218MB",
    ),
    "qwen3-asr": (
        "sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25.tar.bz2",
        "Qwen3-ASR 0.6B int8 · 约 838MB",
    ),
}
RELEASE_BASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
# GitHub 直连失败时自动改走的国内镜像前缀（实测可用）
MIRROR_PREFIX = "https://gh-proxy.com/"


class _ExtractThread(QThread):
    """tar.bz2 解压线程（模型包解压较慢，放后台）。"""

    done = pyqtSignal(bool, str)

    def __init__(self, archive: Path, target: Path):
        super().__init__()
        self.archive = archive
        self.target = target

    def run(self):
        try:
            with tarfile.open(self.archive, "r:bz2") as tf:
                tf.extractall(self.target)
            self.archive.unlink(missing_ok=True)
            self.done.emit(True, "模型解压完成")
        except Exception as e:  # noqa: BLE001
            self.done.emit(False, str(e))


class SherpaOnnxSettingWidget(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.download_thread = None
        self.extract_thread = None
        self.setup_ui()

    def setup_ui(self):
        self.main_layout = QVBoxLayout(self)

        self.scrollArea = SingleDirectionScrollArea(orient=Qt.Vertical, parent=self)  # type: ignore
        self.scrollArea.setStyleSheet(
            "QScrollArea{background: transparent; border: none}"
        )

        self.container = QWidget(self)
        self.container.setStyleSheet("QWidget{background: transparent}")
        self.containerLayout = QVBoxLayout(self.container)

        self.setting_group = SettingCardGroup(
            self.tr("本地开源模型（离线识别）"), self
        )

        self.model_type_card = ComboBoxSettingCard(
            cfg.sherpa_model_type,
            FIF.ROBOT,  # type: ignore
            self.tr("模型"),
            self.tr("SenseVoice / Paraformer / Qwen3-ASR（均为阿里开源模型，CPU 本地推理）"),
            list(SHERPA_MODELS),
            self.setting_group,
        )

        self.model_dir_card = LineEditSettingCard(
            cfg.sherpa_model_dir,
            FIF.FOLDER,
            self.tr("模型目录"),
            self.tr("留空则使用默认目录；下载按钮会解压到该目录"),
            str(MODEL_PATH / "sherpa-onnx"),
            self.setting_group,
        )

        self.device_card = ComboBoxSettingCard(
            cfg.sherpa_device,
            FIF.ROBOT,  # type: ignore
            self.tr("推理设备"),
            self.tr("cpu = CPU 推理；cuda = NVIDIA 显卡加速（非 NVIDIA 机器自动回退 CPU；AMD 暂不支持）"),
            ["cpu", "cuda"],
            self.setting_group,
        )

        self.download_card = PushSettingCard(
            self.tr("下载模型"),
            FIF.DOWNLOAD,
            self.tr("下载当前模型包并解压"),
            self.tr("从 GitHub 发布页下载（国内慢时可手动下载后填目录）"),
            self.setting_group,
        )

        self.model_type_card.comboBox.setMinimumWidth(200)
        self.model_dir_card.lineEdit.setMinimumWidth(200)

        self.device_card.comboBox.setMinimumWidth(200)
        self.setting_group.addSettingCard(self.model_type_card)
        self.setting_group.addSettingCard(self.model_dir_card)
        self.setting_group.addSettingCard(self.device_card)
        self.setting_group.addSettingCard(self.download_card)

        self.download_card.clicked.connect(self._on_download)

        self.containerLayout.addWidget(self.setting_group)
        self.containerLayout.addStretch(1)

        self.scrollArea.setWidget(self.container)
        self.scrollArea.setWidgetResizable(True)
        self.main_layout.addWidget(self.scrollArea)

    # ---------------- 下载/解压 ----------------

    def _target_dir(self) -> Path:
        custom = cfg.sherpa_model_dir.value.strip()
        if custom:
            return Path(custom)
        model_type = cfg.sherpa_model_type.value
        return MODEL_PATH / "sherpa-onnx" / model_type

    def _on_download(self, use_mirror: bool = False):
        self._used_mirror = use_mirror
        model_type = cfg.sherpa_model_type.value
        archive_name, desc = SHERPA_MODELS[model_type]
        url = RELEASE_BASE + archive_name
        if use_mirror:
            url = MIRROR_PREFIX + url
        target = self._target_dir()
        target.mkdir(parents=True, exist_ok=True)
        save_path = target / archive_name

        self.download_card.button.setEnabled(False)
        self.download_card.button.setText(self.tr("下载中..."))
        InfoBar.success(
            self.tr("开始下载"),
            self.tr(f"{desc}\n保存到: {target}"),
            duration=INFOBAR_DURATION_SUCCESS,
            position=InfoBarPosition.BOTTOM,
            parent=self.window(),
        )

        self.download_thread = FileDownloadThread(url, str(save_path))
        self.download_thread.progress.connect(self._on_progress)
        self.download_thread.finished.connect(
            lambda: self._on_downloaded(save_path, target)
        )
        self.download_thread.error.connect(self._on_error)
        self.download_thread.start()

    def _on_progress(self, percent: float, message: str):
        self.download_card.button.setText(self.tr(f"下载中 {percent:.0f}%"))

    def _on_downloaded(self, save_path: Path, target: Path):
        self.download_card.button.setText(self.tr("解压中..."))
        self.extract_thread = _ExtractThread(Path(save_path), target)
        self.extract_thread.done.connect(self._on_extracted)
        self.extract_thread.start()

    def _on_extracted(self, ok: bool, message: str):
        self.download_card.button.setEnabled(True)
        self.download_card.button.setText(self.tr("下载模型"))
        if ok:
            InfoBar.success(
                self.tr("模型就绪"), message, duration=INFOBAR_DURATION_SUCCESS,
                position=InfoBarPosition.BOTTOM, parent=self.window(),
            )
        else:
            InfoBar.error(
                self.tr("解压失败"), message, duration=INFOBAR_DURATION_ERROR,
                position=InfoBarPosition.BOTTOM, parent=self.window(),
            )

    def _on_error(self, message: str):
        # GitHub 直连失败时自动换国内镜像重试一次
        if not getattr(self, "_used_mirror", False):
            self.download_card.button.setText(self.tr("直连失败，切镜像重试..."))
            InfoBar.warning(
                self.tr("切换镜像"),
                f"{message}\nGitHub 直连失败，自动改用国内镜像重试",
                duration=INFOBAR_DURATION_ERROR,
                position=InfoBarPosition.BOTTOM,
                parent=self.window(),
            )
            self._on_download(use_mirror=True)
            return
        self.download_card.button.setEnabled(True)
        self.download_card.button.setText(self.tr("下载模型"))
        InfoBar.error(
            self.tr("下载失败"), message, duration=INFOBAR_DURATION_ERROR,
            position=InfoBarPosition.BOTTOM, parent=self.window(),
        )
