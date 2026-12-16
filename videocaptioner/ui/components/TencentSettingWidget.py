# coding: utf-8
"""腾讯云语音识别在线设置卡片。"""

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


class TencentSettingWidget(QWidget):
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

        self.setting_group = SettingCardGroup(self.tr("腾讯云语音识别设置"), self)

        self.secret_id_card = LineEditSettingCard(
            cfg.tencent_secret_id,
            FIF.FINGERPRINT,
            self.tr("SecretId"),
            self.tr("腾讯云 API 密钥管理页面创建"),
            "AKID...",
            self.setting_group,
        )
        self.secret_key_card = LineEditSettingCard(
            cfg.tencent_secret_key,
            FIF.FINGERPRINT,
            self.tr("SecretKey"),
            self.tr("与 SecretId 配对"),
            "",
            self.setting_group,
        )
        self.appid_card = LineEditSettingCard(
            cfg.tencent_appid,
            FIF.INFO,
            self.tr("AppID"),
            self.tr("极速版识别需要；账号信息页面可查"),
            "",
            self.setting_group,
        )
        for card in (self.secret_id_card, self.secret_key_card, self.appid_card):
            card.lineEdit.setMinimumWidth(200)

        self.help_card = PushSettingCard(
            self.tr("开通服务"),
            FIF.LINK,
            self.tr("去哪获取密钥/开通服务"),
            self.tr("控制台开通「语音识别」+ API 密钥管理创建密钥（按音频时长计费）"),
            self.setting_group,
        )
        self.help_card.clicked.connect(self._open_console)

        self.setting_group.addSettingCard(self.secret_id_card)
        self.setting_group.addSettingCard(self.secret_key_card)
        self.setting_group.addSettingCard(self.appid_card)
        self.setting_group.addSettingCard(self.help_card)

        self.containerLayout.addWidget(self.setting_group)
        self.containerLayout.addStretch(1)

        self.scrollArea.setWidget(self.container)
        self.scrollArea.setWidgetResizable(True)
        self.main_layout.addWidget(self.scrollArea)

    def _open_console(self):
        import webbrowser

        webbrowser.open("https://console.cloud.tencent.com/asr")
