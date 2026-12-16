# coding: utf-8
"""阿里百炼 DashScope 在线识别设置卡片。"""

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QVBoxLayout, QWidget
from qfluentwidgets import FluentIcon as FIF
from qfluentwidgets import (
    PushSettingCard,
    SettingCardGroup,
    SingleDirectionScrollArea,
)

from ..common.config import cfg
from .LineEditSettingCard import LineEditSettingCard


class AliyunSettingWidget(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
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

        self.setting_group = SettingCardGroup(self.tr("阿里百炼（Qwen/Paraformer）设置"), self)

        self.api_key_card = LineEditSettingCard(
            cfg.aliyun_api_key,
            FIF.FINGERPRINT,
            self.tr("DashScope API Key"),
            self.tr(
                "在阿里云百炼控制台创建；识别走 paraformer-v2，"
                "本地文件会先临时上传再转写"
            ),
            "sk-",
            self.setting_group,
        )
        self.api_key_card.lineEdit.setMinimumWidth(200)

        self.help_card = PushSettingCard(
            self.tr("打开控制台"),
            FIF.LINK,
            self.tr("去哪获取 API Key"),
            self.tr("bailian.console.aliyun.com → 右上角头像 → API-KEY"),
            self.setting_group,
        )
        self.help_card.clicked.connect(self._open_console)

        self.setting_group.addSettingCard(self.api_key_card)
        self.setting_group.addSettingCard(self.help_card)

        self.containerLayout.addWidget(self.setting_group)
        self.containerLayout.addStretch(1)

        self.scrollArea.setWidget(self.container)
        self.scrollArea.setWidgetResizable(True)
        self.main_layout.addWidget(self.scrollArea)

    def _open_console(self):
        import webbrowser

        webbrowser.open("https://bailian.console.aliyun.com/")
