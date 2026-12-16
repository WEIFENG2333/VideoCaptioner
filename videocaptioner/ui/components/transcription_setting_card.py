from typing import Optional

from PyQt5.QtWidgets import (
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from videocaptioner.core.entities import (
    TranscribeModelEnum,
)
from videocaptioner.core.utils.platform_utils import is_macos

from .AliyunSettingWidget import AliyunSettingWidget
from .FasterWhisperSettingWidget import FasterWhisperSettingWidget
from .SherpaOnnxSettingWidget import SherpaOnnxSettingWidget
from .TencentSettingWidget import TencentSettingWidget
from .WhisperAPISettingWidget import WhisperAPISettingWidget
from .WhisperCppSettingWidget import WhisperCppSettingWidget


class TranscriptionSettingCard(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setup_ui()

    def setup_ui(self):
        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(0, 0, 0, 0)

        # 设置界面堆叠
        self.stacked_widget = QStackedWidget(self)

        # 添加各个设置界面
        self.empty_widget = QWidget(self)  # 添加空白页面作为默认显示
        self.whisper_cpp_widget = WhisperCppSettingWidget(self)
        self.whisper_api_widget = WhisperAPISettingWidget(self)

        # FasterWhisper 在 macOS 上不可用
        self.faster_whisper_widget: Optional[FasterWhisperSettingWidget] = None
        if not is_macos():
            self.faster_whisper_widget = FasterWhisperSettingWidget(self)

        # 本地扩展引擎设置页
        self.aliyun_widget = AliyunSettingWidget(self)
        self.tencent_widget = TencentSettingWidget(self)
        self.sherpa_widget = SherpaOnnxSettingWidget(self)

        self.stacked_widget.addWidget(self.empty_widget)  # 添加空白页面
        self.stacked_widget.addWidget(self.whisper_cpp_widget)
        self.stacked_widget.addWidget(self.whisper_api_widget)
        if self.faster_whisper_widget is not None:
            self.stacked_widget.addWidget(self.faster_whisper_widget)
        self.stacked_widget.addWidget(self.aliyun_widget)
        self.stacked_widget.addWidget(self.tencent_widget)
        self.stacked_widget.addWidget(self.sherpa_widget)

        self.main_layout.addWidget(self.stacked_widget)

    def on_model_changed(self, value):
        # 切换对应的设置界面
        if value == TranscribeModelEnum.WHISPER_CPP.value:
            self.stacked_widget.setCurrentWidget(self.whisper_cpp_widget)
        elif value == TranscribeModelEnum.WHISPER_API.value:
            self.stacked_widget.setCurrentWidget(self.whisper_api_widget)
        elif value == TranscribeModelEnum.FASTER_WHISPER.value:
            self.stacked_widget.setCurrentWidget(self.faster_whisper_widget)
        elif value == TranscribeModelEnum.ALIYUN.value:
            self.stacked_widget.setCurrentWidget(self.aliyun_widget)
        elif value == TranscribeModelEnum.TENCENT.value:
            self.stacked_widget.setCurrentWidget(self.tencent_widget)
        elif value == TranscribeModelEnum.SHERPA_ONNX.value:
            self.stacked_widget.setCurrentWidget(self.sherpa_widget)
        else:
            self.stacked_widget.setCurrentWidget(self.empty_widget)
