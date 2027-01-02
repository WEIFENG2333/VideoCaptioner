import atexit
import os
import shutil
from pathlib import Path

import psutil
from PyQt5.QtCore import QEvent, QSize, Qt, QUrl
from PyQt5.QtGui import QColor, QDesktopServices, QIcon
from PyQt5.QtWidgets import QApplication
from qfluentwidgets import (
    FluentWindow,
    InfoBar,
    InfoBarPosition,
    PushButton,
    SplashScreen,
)

from videocaptioner.config import ASSETS_PATH, CACHE_PATH, GITHUB_REPO_URL, LOG_PATH, VERSION
from videocaptioner.core.constant import INFOBAR_DURATION_FOREVER
from videocaptioner.core.update import (
    apply_update,
    can_self_update,
    cleanup_update_cache,
    consume_update_error,
    detect_version_transition,
    install_root,
    record_pending_update,
)
from videocaptioner.core.utils.cache import get_version_state_cache
from videocaptioner.core.utils.crash import consume_pending_crash
from videocaptioner.ui.common.app_icons import AppIcon
from videocaptioner.ui.common.config import cfg
from videocaptioner.ui.common.infobar_guard import (
    cleanup_infobar_managers,
    install_infobar_guard,
)
from videocaptioner.ui.common.theme_tokens import BG_DARK, BG_LIGHT
from videocaptioner.ui.components.app_dialog import ConfirmDialog
from videocaptioner.ui.components.donate_dialog import DonateDialog
from videocaptioner.ui.components.feedback_dialog import FeedbackDialog
from videocaptioner.ui.components.sidebar import EXPANDED_WIDTH, Sidebar
from videocaptioner.ui.components.update_center import UpdateCenter, UpdateDialog
from videocaptioner.ui.i18n import tr
from videocaptioner.ui.thread.update_thread import UpdateCheckThread
from videocaptioner.ui.view.batch_process_interface import BatchProcessInterface
from videocaptioner.ui.view.doctor_interface import DoctorInterface
from videocaptioner.ui.view.dubbing_interface import DubbingInterface
from videocaptioner.ui.view.hardsub_interface import HardsubInterface
from videocaptioner.ui.view.home_interface import HomeInterface
from videocaptioner.ui.view.live_caption_interface import LiveCaptionInterface
from videocaptioner.ui.view.llm_logs_interface import LLMLogsInterface
from videocaptioner.ui.view.setting_interface import SettingsDialog
from videocaptioner.ui.view.subtitle_style_interface import SubtitleStyleInterface

LOGO_PATH = ASSETS_PATH / "logo.png"
# 字幕样式页是三栏布局，最窄需约 950px；窗口最小宽要容纳它 + 导航栏，否则右栏被切。
WINDOW_MINIMUM_WIDTH = 1020
TITLEBAR_GAP = 12  # 标题栏文字与侧栏右缘的间隙
# 内容区 < 该宽度时自动收纳侧栏（展开态侧栏挤压三栏页面）；再变宽且非手动收纳时自动还原
SIDEBAR_AUTO_COLLAPSE_WIDTH = WINDOW_MINIMUM_WIDTH + EXPANDED_WIDTH - 64


class MainWindow(FluentWindow):
    def __init__(self):
        install_infobar_guard()
        super().__init__()
        self.initWindow()
        # 窗口底色与调色板对齐：否则 qfluent 默认窗口底与页面自绘的
        # palette.bg 形成两层颜色，页面区域看起来像浮在窗口上的色块。
        self.setCustomBackgroundColor(QColor(BG_LIGHT), QColor(BG_DARK))

        # 创建子界面
        self.homeInterface = HomeInterface(self)
        # 设置不再是导航 tab，而是定制大弹窗；SettingInterface 内嵌在弹窗里（长生命周期单例）
        self.settingsDialog = SettingsDialog(self)
        self.settingInterface = self.settingsDialog.settingInterface
        self.subtitleStyleInterface = SubtitleStyleInterface(self)
        self.hardsubInterface = HardsubInterface(self)
        self.dubbingInterface = DubbingInterface(self)
        self.liveCaptionInterface = LiveCaptionInterface(self)
        self.doctorInterface = DoctorInterface(self)
        self.batchProcessInterface = BatchProcessInterface(self)
        self.llmLogsInterface = LLMLogsInterface(self)

        # 硬字幕提取「送入字幕优化」：切到主页字幕优化 tab 并载入提取出的字幕
        self.hardsubInterface.sendToOptimize.connect(self._on_hardsub_to_optimize)

        # 设置页「检查更新」按钮 → 主动走同一套更新流程
        self.settingInterface.checkUpdateRequested.connect(self._on_manual_update_check)

        # 启动时后台检查更新；有新版时静默后台下载 + 点亮侧栏底部更新入口
        self.updateCenter = None
        self.updateCheckThread = None

        # 初始化导航界面
        self.initNavigation()
        self.splashScreen.finish()

        # 版本升级感知 + 清理历史更新包残留 + 上次异常崩溃一键反馈 + 后台检查更新
        self._handle_startup_lifecycle()
        self._check_updates()

        # 检查系统依赖
        self._check_ffmpeg()

        # 注册退出处理， 清理进程
        atexit.register(self.stop)

    def initNavigation(self):
        """初始化导航：自研 Sidebar 替代 qfluent NavigationInterface（后者隐藏不用）。"""
        self.navigationInterface.hide()

        pages = [
            ("home", self.homeInterface, AppIcon.HOME, tr("app.nav.home")),
            ("batch", self.batchProcessInterface, AppIcon.VIDEO, tr("app.nav.batch")),
            ("substyle", self.subtitleStyleInterface, AppIcon.SUBTITLE, tr("app.nav.subtitle_style")),
            ("dubbing", self.dubbingInterface, AppIcon.VOLUME, tr("app.nav.dubbing")),
            ("live", self.liveCaptionInterface, AppIcon.MICROPHONE, tr("app.nav.live_caption")),
            ("hardsub", self.hardsubInterface, AppIcon.HARDSUB, tr("app.nav.hardsub")),
            ("logs", self.llmLogsInterface, AppIcon.HISTORY, tr("app.nav.request_logs")),
            ("doctor", self.doctorInterface, AppIcon.DIAGNOSTIC, tr("app.nav.doctor")),
        ]
        self._page_by_key = {key: page for key, page, _, _ in pages}

        self.sidebar = Sidebar(self, top_inset=self.titleBar.height())
        for key, page, icon, label in pages:
            self.stackedWidget.addWidget(page)
            self.sidebar.add_page(key, icon, label)
        # 更新入口放底部动作区最上方：默认隐藏，检查到新版本后点亮（文案随下载状态刷新）
        self.updateItem = self.sidebar.add_update_action(self._open_update_dialog)
        self.sidebar.add_action("github", AppIcon.GITHUB, "GitHub", self.onGithubDialog)
        self.sidebar.add_action(
            "settings", AppIcon.SETTING, tr("app.nav.settings"),
            lambda: self.openSettingsPage("transcribe"),
        )
        self.hBoxLayout.insertWidget(0, self.sidebar)
        self.sidebar.installEventFilter(self)  # 宽度动画期间标题栏持续跟随
        self._place_titlebar()

        self.sidebar.currentChanged.connect(
            lambda key: self.switchTo(self._page_by_key[key])
        )
        # 程序化 switchTo（如硬字幕→字幕优化）也要同步侧栏高亮
        self.stackedWidget.currentChanged.connect(self._sync_sidebar_highlight)
        self._sidebar_user_collapsed = False  # 手动收纳后窗口变宽不自动展开
        self.sidebar.expandedChanged.connect(self._on_sidebar_toggled)

        # 设置默认界面（home 是 index 0，currentChanged 不触发，需显式点亮）
        self.switchTo(self.homeInterface)
        self.sidebar.set_current("home")

    def _sync_sidebar_highlight(self, _index: int) -> None:
        widget = self.stackedWidget.currentWidget()
        for key, page in self._page_by_key.items():
            if page is widget:
                self.sidebar.set_current(key)
                return

    def _on_sidebar_toggled(self, expanded: bool) -> None:
        # 只把「窗口够宽时的手动收纳」记为用户意愿；窄窗自动收纳不算
        if self.width() >= SIDEBAR_AUTO_COLLAPSE_WIDTH:
            self._sidebar_user_collapsed = not expanded

    def _auto_fit_sidebar(self) -> None:
        """窄窗自动收纳，变宽且非手动收纳时还原（展开态侧栏会挤压三栏页面）。"""
        if self.width() < SIDEBAR_AUTO_COLLAPSE_WIDTH:
            if self.sidebar.is_expanded():
                self.sidebar.set_expanded(False)
        elif not self._sidebar_user_collapsed and not self.sidebar.is_expanded():
            self.sidebar.set_expanded(True)

    def _on_hardsub_to_optimize(self, subtitle_path: str, video_path: str) -> None:
        """硬字幕提取 → 主页字幕优化页（载入提取出的字幕，等用户配置优化/翻译）。"""
        self.switchTo(self.homeInterface)
        self.homeInterface.load_subtitle_for_optimize(subtitle_path, video_path)

    def switchTo(self, interface):
        if interface.windowTitle():
            self.setWindowTitle(interface.windowTitle())
        else:
            self.setWindowTitle(tr("app.window_title"))
        self.stackedWidget.setCurrentWidget(interface, popOut=False)

    def openSettingsPage(self, page_key: str) -> bool:  # noqa: N802
        """弹出设置 modal 并切到指定分类；分类无效返回 False。"""
        return self.settingsDialog.open_at(page_key)

    def initWindow(self):
        """初始化窗口"""
        # 初始尺寸与最小宽度自适应屏幕：默认 1050x760，但绝不超过可用屏幕（留出菜单栏/Dock/任务栏余量）。
        # 窄屏（如 1024px 配侧边任务栏）时同步下调 minimumWidth，避免 setMinimumWidth 把窗口撑出屏幕。
        avail = QApplication.desktop().availableGeometry()
        min_w = min(WINDOW_MINIMUM_WIDTH, avail.width()) if avail.width() > 0 else WINDOW_MINIMUM_WIDTH
        win_w = max(min_w, min(1050, avail.width() - 80)) if avail.width() > 0 else 1050
        win_h = max(560, min(760, avail.height() - 48)) if avail.height() > 0 else 760
        self.setMinimumWidth(min_w)
        self.resize(win_w, win_h)
        # 窗口最大尺寸交给系统管理：Qt 的固定最大尺寸会连「最大化」一起 clamp，
        # 最大化铺不满屏幕、边缘露出底层窗口。
        self.setWindowIcon(QIcon(str(LOGO_PATH)))
        self.setWindowTitle(tr("app.window_title"))

        self.setMicaEffectEnabled(cfg.get(cfg.micaEnabled))

        # 创建启动画面
        self.splashScreen = SplashScreen(self.windowIcon(), self)
        self.splashScreen.setIconSize(QSize(106, 106))
        self.splashScreen.raise_()

        # 设置窗口位置, 居中（用可用区原点偏移，避开菜单栏/任务栏，多屏也正确）
        self.move(
            avail.x() + (avail.width() - self.width()) // 2,
            avail.y() + (avail.height() - self.height()) // 2,
        )

        self.show()
        QApplication.processEvents()

    def onGithubDialog(self):
        """打开GitHub"""
        w = ConfirmDialog(
            tr("app.github.title"),
            tr("app.github.body"),
            self,
            confirm_text=tr("app.github.open"),
            cancel_text=tr("app.github.support_author"),
            icon=AppIcon.GITHUB,
        )
        # 「支持作者」是动作而非放弃：点它打开捐赠弹窗，Esc/关闭则什么都不做
        open_donate = []
        assert w.cancelButton is not None
        w.cancelButton.clicked.connect(lambda: open_donate.append(True))
        if w.exec():
            QDesktopServices.openUrl(QUrl(GITHUB_REPO_URL))
        elif open_donate:
            DonateDialog(self).exec_()

    def _check_updates(self, *, manual=False):
        """启动后台检查更新。manual=True 时（设置页按钮触发）额外提示「已是最新/检查失败」。"""
        if self.updateCheckThread is not None and self.updateCheckThread.isRunning():
            return
        self._manual_update_check = manual
        self.updateCheckThread = UpdateCheckThread(self)
        self.updateCheckThread.resultReady.connect(self._on_check_result)
        self.updateCheckThread.checkFailed.connect(self._on_check_failed)
        self.updateCheckThread.start()

    def _on_check_result(self, result):
        """一次检查的结果：公告（去重弹）+ 封禁/更新（提示条）。"""
        if result.announcement is not None:
            self._on_announcement(result.announcement)
        if result.block or result.update is not None:
            self._show_update_entry(result.update, result.block)
        elif getattr(self, "_manual_update_check", False):
            self._on_up_to_date()

    def bring_to_front(self) -> None:
        """单实例被次进程唤醒时恢复最小化并置顶主窗口。"""
        if self.windowState() & Qt.WindowMinimized:  # type: ignore[operator]
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()

    def _handle_startup_lifecycle(self) -> None:
        """启动后处理：版本升级提示、清理旧更新包残留、检测上次换装失败与未捕获崩溃。"""
        self._auto_update_failed = False
        update_dir = CACHE_PATH / "update"
        root = install_root()
        transition = detect_version_transition(VERSION)
        update_error = "" if transition.is_upgrade else consume_update_error(update_dir)
        cleanup_update_cache(
            update_dir,
            install_parent=root.parent if root is not None else None,
            keep_newer_than=None if transition.is_upgrade else VERSION,
        )

        if update_error:
            self._auto_update_failed = True
            InfoBar.warning(
                title=tr("app.update.install_failed"),
                content="上次自动替换安装目录未成功（可能被安全软件占用或缺少目录写入权限），已暂停自动下载，请手动下载安装包覆盖安装。",
                isClosable=True,
                position=InfoBarPosition.TOP,
                duration=10000,
                parent=self,
            )

        if transition.is_upgrade:
            body = transition.release_notes.splitlines()[0] if transition.release_notes else tr(
                "app.update.upgraded_body",
                prev=transition.previous_version,
                version=transition.current_version,
            )
            InfoBar.success(
                title=tr("app.update.upgraded_title", version=transition.current_version),
                content=body,
                isClosable=True,
                position=InfoBarPosition.TOP,
                duration=6000,
                parent=self,
            )

        crash = consume_pending_crash(LOG_PATH)
        if crash is not None:
            bar = InfoBar.warning(
                title=tr("app.crash.title"),
                content=tr("app.crash.body"),
                isClosable=True,
                position=InfoBarPosition.TOP,
                duration=12000,
                parent=self,
            )
            btn = PushButton(tr("app.crash.send_feedback"))
            prefill = f"[自动崩溃报告 v{crash.version or VERSION}]\n{crash.summary}\n\n{crash.traceback_text[:1500]}"

            def _open_crash_feedback() -> None:
                bar.close()
                FeedbackDialog(self, initial_category="bug", initial_message=prefill).exec()

            btn.clicked.connect(_open_crash_feedback)
            bar.addWidget(btn)

    def _on_announcement(self, ann):
        """展示线上公告（按 id 去重，只弹一次；支持可选跳转链接）。公告与是否有新版无关。"""
        cache = get_version_state_cache()
        key = f"announcement_shown_{ann.id}"
        if cache.get(key, default=False):
            return
        cache.set(key, True)
        if ann.url:
            dialog = ConfirmDialog(
                ann.title or tr("app.announcement.title"),
                ann.content,
                self,
                confirm_text=ann.action_label or tr("app.announcement.view_detail"),
                cancel_text=tr("app.announcement.got_it"),
                icon=AppIcon.DOCUMENT,
            )
            if dialog.exec():
                QDesktopServices.openUrl(QUrl(ann.url))
            return
        ConfirmDialog(
            ann.title or tr("app.announcement.title"),
            ann.content,
            self,
            confirm_text=tr("app.announcement.got_it"),
            cancel_text=None,
            icon=AppIcon.DOCUMENT,
        ).exec()

    def _toast_parent(self):
        """设置弹窗打开时把提示挂载到弹窗层，避免被遮罩盖在后面。"""
        if getattr(self, "settingsDialog", None) is not None and self.settingsDialog.isVisible():
            return self.settingsDialog
        return self

    def _on_manual_update_check(self):
        if self.updateCenter is not None:  # 已知有新版本：直接打开详情弹窗
            self._open_update_dialog()
            return
        if self.updateCheckThread is not None and self.updateCheckThread.isRunning():
            # 启动检查还没跑完就点了「检查更新」：给反馈，别让按钮像没反应（死点击）
            InfoBar.info(
                title=tr("app.update.checking"),
                content="",
                isClosable=True,
                position=InfoBarPosition.TOP,
                duration=2000,
                parent=self._toast_parent(),
            )
            return
        self._check_updates(manual=True)

    def _show_update_entry(self, info, block):
        """发现新版本：静默后台下载 + 点亮侧栏更新入口（下载完一键重启安装）。"""
        if self.updateCenter is not None:  # 防重复（手动检查叠加自动检查）
            return
        self.updateCenter = UpdateCenter(
            info,
            CACHE_PATH / "update",
            self._install_update,
            blocked=block,
            auto_download=not getattr(self, "_auto_update_failed", False),
            parent=self,
        )
        self.updateCenter.stateChanged.connect(self._sync_update_item)
        self.updateCenter.start()
        self._sync_update_item()
        # 版本被封禁：始终立即弹出封禁说明与更新/下载入口（避免只读目录/DMG/pip 静默忽略）。
        # 仅在可自更新时锁死主界面，避免不能自更新的环境把用户卡在死胡同。
        if block:
            if can_self_update():
                self.stackedWidget.setEnabled(False)
            self._open_update_dialog()

    def _sync_update_item(self):
        """把 UpdateCenter 的状态映射到侧栏更新入口的文案/色调。"""
        center = self.updateCenter
        if center is None:
            return
        state = center.state
        if state == "downloading":
            label, tone = tr("app.update.downloading", percent=center.percent), "accent"
        elif state == "ready":
            label, tone = tr("app.update.nav_ready"), "accent"
        elif state == "failed":
            label, tone = tr("app.update.nav_failed"), "danger"
        else:
            label, tone = tr("app.update.nav_available"), "accent"
        self.updateItem.set_label(label)
        self.updateItem.set_tone(tone)
        self.updateItem.show()

    def _open_update_dialog(self):
        if self.updateCenter is None:
            return
        UpdateDialog(self.updateCenter, self).exec()

    def _on_up_to_date(self):
        InfoBar.success(
            title=tr("app.update.up_to_date"),
            content="",
            isClosable=True,
            position=InfoBarPosition.TOP,
            duration=3000,
            parent=self._toast_parent(),
        )

    def _on_check_failed(self, message):
        # 仅手动「检查更新」时提示失败；启动自动检查失败静默忽略，不打扰
        if not getattr(self, "_manual_update_check", False):
            return
        InfoBar.warning(
            title=tr("app.update.check_failed"),
            content=message,
            isClosable=True,
            position=InfoBarPosition.TOP,
            duration=4000,
            parent=self._toast_parent(),
        )

    def _install_update(self, zip_path):
        """下载完成、用户点「重启并安装」：记录待展示的版本说明，启动原子换装 helper 并退出本进程。"""
        if self.updateCenter is not None and self.updateCenter.info is not None:
            record_pending_update(self.updateCenter.info.version, self.updateCenter.info.notes)
        try:
            apply_update(Path(zip_path))
        except Exception as exc:  # noqa: BLE001 — 安装失败提示用户手动更新
            InfoBar.error(
                title=tr("app.update.install_failed"),
                content=str(exc),
                isClosable=True,
                position=InfoBarPosition.TOP,
                duration=-1,
                parent=self,
            )
            return
        QApplication.quit()

    def _place_titlebar(self) -> None:
        """标题栏从侧栏右缘开始（侧栏宽度动画期间经 eventFilter 持续跟随）。"""
        inset = (self.sidebar.width() if hasattr(self, "sidebar") else 0) + TITLEBAR_GAP
        self.titleBar.move(inset, 0)
        self.titleBar.resize(self.width() - inset, self.titleBar.height())

    def eventFilter(self, obj, event):
        if hasattr(self, "sidebar") and obj is self.sidebar and event.type() == QEvent.Resize:
            self._place_titlebar()
        return super().eventFilter(obj, event)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place_titlebar()
        if hasattr(self, "splashScreen"):
            self.splashScreen.resize(self.size())
        if hasattr(self, "sidebar"):
            self._auto_fit_sidebar()

    def closeEvent(self, event):
        # 退出前关停所有子界面：各页 closeEvent/shutdown 会取消正在跑的
        # QThread。Qt 只给顶层窗口派发 closeEvent，子 widget 必须显式
        # close()，否则解释器 teardown 销毁 running QThread 会触发
        # "QThread: Destroyed while thread is still running" abort。
        for interface in (
            self.homeInterface,
            self.batchProcessInterface,
            self.hardsubInterface,
            self.subtitleStyleInterface,
            self.dubbingInterface,
            self.liveCaptionInterface,
            self.doctorInterface,
            self.settingInterface,
        ):
            interface.close()

        # 停掉更新检查/下载线程，避免退出时销毁运行中的 QThread 触发 abort
        if self.updateCenter is not None:
            self.updateCenter.stop()
        if self.updateCheckThread is not None and self.updateCheckThread.isRunning():
            self.updateCheckThread.wait(2000)

        # 退出前摘除所有挂在主窗口/弹窗上的 InfoBarManager 事件过滤器，
        # 避免 C++ teardown 阶段 pending Resize 触发 wrapped object deleted。
        cleanup_infobar_managers()

        super().closeEvent(event)
        QApplication.quit()

    def stop(self):
        # 找到 FFmpeg 进程并关闭
        process = psutil.Process(os.getpid())
        for child in process.children(recursive=True):
            child.kill()

    def _check_ffmpeg(self):
        """检查 FFmpeg 是否已安装"""
        if shutil.which("ffmpeg") is None:
            InfoBar.warning(
                tr("app.ffmpeg.missing_title"),
                tr("app.ffmpeg.missing_body"),
                duration=INFOBAR_DURATION_FOREVER,
                position=InfoBarPosition.BOTTOM,
                parent=self,
            )
