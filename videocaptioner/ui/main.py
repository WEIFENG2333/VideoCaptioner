"""GUI entry point — launchable via `videocaptioner` (no args) or `python -m videocaptioner.ui.main`."""

import os
import platform
import sys


def _install_app_font(app):
    """配置清晰易读的全局 UI 字体，并同步替换 qfluent 的 getFont 字族表。

    Windows 1080p 非高分屏上，手写体（霞鹜文楷）在 12-14px 下笔画偏细发虚，
    因此 Windows 优先使用系统 ClearType 清晰渲染的 Microsoft YaHei UI / Segoe UI，
    仅将内置霞鹜文楷保留为兜底字族（字幕渲染样式不受此影响）。
    """
    import qfluentwidgets
    from PyQt5.QtGui import QFont, QFontDatabase
    from qfluentwidgets.common import font as fluent_font

    from videocaptioner.config import FONTS_PATH

    wenkai_families = []
    font_id = QFontDatabase.addApplicationFont(str(FONTS_PATH / "LXGWWenKai-Regular.ttf"))
    if font_id != -1:
        wenkai_families = list(QFontDatabase.applicationFontFamilies(font_id))

    if platform.system() == "Windows":
        families = [
            "Microsoft YaHei UI",
            "Segoe UI",
            "Microsoft YaHei",
            *wenkai_families,
            "Arial",
        ]
    elif platform.system() == "Darwin":
        families = [
            "PingFang SC",
            "Helvetica Neue",
            *wenkai_families,
            "Arial",
        ]
    else:
        families = [
            *wenkai_families,
            "Noto Sans CJK SC",
            "Segoe UI",
            "Microsoft YaHei UI",
            "Helvetica Neue",
            "Arial",
        ]

    font = app.font()
    font.setFamilies(families)
    app.setFont(font)

    def get_font(fontSize=14, weight=QFont.Normal):
        font = QFont()
        font.setFamilies(families)
        font.setPixelSize(fontSize)
        font.setWeight(weight)
        return font

    fluent_font.getFont = get_font
    qfluentwidgets.getFont = get_font


def _suppress_subprocess_console_windows():
    """GUI 进程的所有子进程统一不弹控制台窗口（Windows）。

    打包版主程序无控制台，任何缺 CREATE_NO_WINDOW 的子进程调用（含 pydub、
    yt-dlp 等三方库内部）都会闪黑框；在入口统一注入，覆盖全部调用点。
    """
    if os.name != "nt":
        return
    import subprocess

    original_init = subprocess.Popen.__init__

    def patched_init(self, *args, **kwargs):
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
        original_init(self, *args, **kwargs)

    subprocess.Popen.__init__ = patched_init


def main():
    _suppress_qt_font_alias_warning()
    _suppress_subprocess_console_windows()

    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QApplication

    from videocaptioner.config import I18N_PATH, LOG_PATH, VERSION
    from videocaptioner.core.utils.cache import disable_cache, enable_cache
    from videocaptioner.core.utils.crash import install_crash_handlers
    from videocaptioner.core.utils.logger import setup_logger
    from videocaptioner.ui.common.single_instance import SingleInstanceGuard
    from videocaptioner.ui.i18n import init as init_i18n

    # Suppress qfluentwidgets ad
    with open(os.devnull, "w") as _devnull:
        sys.stdout, _stdout = _devnull, sys.stdout
        from qfluentwidgets import FluentTranslator, Theme, setTheme, setThemeColor
        sys.stdout = _stdout

    from videocaptioner.ui.common.config import ThemeMode, cfg
    from videocaptioner.ui.common.infobar_guard import (
        cleanup_infobar_managers,
        install_infobar_guard,
    )

    install_infobar_guard()

    def _to_qfluent_theme(theme: ThemeMode) -> Theme:
        if theme == ThemeMode.LIGHT:
            return Theme.LIGHT
        if theme == ThemeMode.AUTO:
            return Theme.AUTO
        return Theme.DARK

    # Qt platform plugin path
    lib_folder = "Lib" if platform.system() == "Windows" else "lib"
    plugin_path = os.path.join(
        sys.prefix, lib_folder, "site-packages", "PyQt5", "Qt5", "plugins"
    )
    os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = plugin_path

    # Logger + global crash handlers (sys.excepthook + threading.excepthook + faulthandler)
    logger = setup_logger("VideoCaptioner")
    install_crash_handlers(LOG_PATH, VERSION, logger=logger)

    # Cache
    if cfg.get(cfg.cache_enabled):
        enable_cache()
    else:
        disable_cache()

    # 一次性把旧 APPDATA 的实时字幕历史迁入工作目录（仅真实启动时，避免 widget 构造/测试误触发）。
    from videocaptioner.core.realtime.recording.history import default_root, migrate_legacy_root

    migrate_legacy_root(default_root(cfg.get(cfg.work_dir)))

    # DPI scaling
    if cfg.get(cfg.dpiScale) == "Auto":
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough  # type: ignore
        )
        QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)  # type: ignore
    else:
        os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "0"
        os.environ["QT_SCALE_FACTOR"] = str(cfg.get(cfg.dpiScale))
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)  # type: ignore

    app = QApplication(sys.argv)
    app.setAttribute(Qt.AA_DontCreateNativeWidgetSiblings, True)  # type: ignore
    app.aboutToQuit.connect(cleanup_infobar_managers)

    # 单实例保护：重复双击桌面图标时唤醒已有主窗口，防止双开争抢配置与缓存。
    allow_multi = (
        os.environ.get("VIDEOCAPTIONER_ALLOW_MULTI_INSTANCE") == "1"
        or os.environ.get("QT_QPA_PLATFORM") == "offscreen"
    )
    instance_guard: SingleInstanceGuard | None = None
    if not allow_multi:
        instance_guard = SingleInstanceGuard(parent=app)
        if not instance_guard.try_acquire():
            sys.exit(0)
        app.aboutToQuit.connect(instance_guard.release)

    _install_app_font(app)
    setTheme(_to_qfluent_theme(cfg.themeMode.value))
    setThemeColor(cfg.themeColor.value)

    # i18n：UI 走 key-based gettext（core/CLI 不翻译）；FluentTranslator 负责 qfluent 自带控件。
    # 必须在 import 页面模块之前装载语言——模块级常量若含 tr()/N_() key 求值发生在 import 时。
    locale = cfg.get(cfg.language).value
    app.installTranslator(FluentTranslator(locale))
    init_i18n(I18N_PATH, locale.name())

    from videocaptioner.ui.view.main_window import MainWindow

    w = MainWindow()
    if instance_guard is not None:
        instance_guard.activated.connect(w.bring_to_front)
    w.show()
    sys.exit(app.exec_())


def _suppress_qt_font_alias_warning():
    rule = "qt.qpa.fonts=false;qt.qpa.fonts.warning=false"
    current = os.environ.get("QT_LOGGING_RULES", "").strip()
    if not current:
        os.environ["QT_LOGGING_RULES"] = rule
    elif rule not in current:
        separator = "\n" if "\n" in current else ";"
        os.environ["QT_LOGGING_RULES"] = f"{current}{separator}{rule}"


if __name__ == "__main__":
    main()
