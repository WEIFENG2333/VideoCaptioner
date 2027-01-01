"""InfoBarManager 生命周期守护回归测试（offscreen Qt）。

覆盖 VC-0035 / VC-0037：退出或弹窗销毁期间，qfluentwidgets 的 TopRightInfoBarManager
C++ 包装对象已被销毁时，pending Resize / WindowStateChange / closedSignal 不再抛出
``RuntimeError: wrapped C/C++ object of type ...InfoBarManager has been deleted``。
"""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("VIDEOCAPTIONER_CONFIG_FILE", "/tmp/vc-test-infobar-guard.toml")

from PyQt5 import sip  # noqa: E402
from PyQt5.QtCore import QSize  # noqa: E402
from PyQt5.QtGui import QResizeEvent  # noqa: E402
from PyQt5.QtTest import QTest  # noqa: E402
from PyQt5.QtWidgets import QApplication, QWidget  # noqa: E402
from qfluentwidgets import InfoBar, InfoBarPosition  # noqa: E402
from qfluentwidgets.components.widgets.info_bar import InfoBarManager  # noqa: E402

from videocaptioner.ui.common.infobar_guard import (  # noqa: E402
    cleanup_infobar_managers,
    install_infobar_guard,
)


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    install_infobar_guard()
    yield instance


def test_deleted_infobar_manager_does_not_crash_on_event_or_recreate(app):
    host = QWidget()
    host.resize(600, 400)
    host.show()
    app.processEvents()

    bar = InfoBar.success(
        title="OK",
        content="saved",
        duration=-1,
        position=InfoBarPosition.TOP_RIGHT,
        parent=host,
    )
    app.processEvents()

    mgr_cls = InfoBarManager.managers[InfoBarPosition.TOP_RIGHT]
    mgr = mgr_cls._instance
    assert mgr is not None and not sip.isdeleted(mgr)

    # 模拟应用退出 / teardown 期间 C++ QObject 先被销毁，挂起事件仍回调 Python 包装层
    sip.delete(mgr)
    assert sip.isdeleted(mgr)

    resize_event = QResizeEvent(QSize(700, 500), QSize(600, 400))
    assert mgr.eventFilter(host, resize_event) is False
    mgr.remove(bar)  # 不抛 RuntimeError

    # 再次创建 InfoBar 应自动重建单例而非复用已删除的僵尸包装对象
    bar2 = InfoBar.warning(
        title="Again",
        content="recreated",
        duration=-1,
        position=InfoBarPosition.TOP_RIGHT,
        parent=host,
    )
    app.processEvents()
    fresh_mgr = mgr_cls._instance
    assert fresh_mgr is not None and not sip.isdeleted(fresh_mgr)
    assert host in fresh_mgr.infoBars

    cleanup_infobar_managers(host)
    assert host not in fresh_mgr.infoBars
    bar2.close()
    host.close()


def test_app_dialog_done_cleans_up_infobar_manager(app):
    from videocaptioner.ui.components.app_dialog import AppDialog

    window = QWidget()
    window.resize(800, 600)
    window.show()
    app.processEvents()

    dialog = AppDialog("测试弹窗", parent=window)
    dialog.show()
    app.processEvents()

    InfoBar.error(
        title="失败",
        content="示例提示",
        duration=-1,
        position=InfoBarPosition.TOP_RIGHT,
        parent=dialog,
    )
    app.processEvents()

    mgr = InfoBarManager.managers[InfoBarPosition.TOP_RIGHT]._instance
    assert mgr is not None and dialog in mgr.infoBars

    dialog.done(0)
    assert dialog not in mgr.infoBars
    QTest.qWait(250)
    dialog.deleteLater()
    window.close()


def test_settings_dialog_resize_card_safe_without_close_button(app):
    """VC-0039 回归：构造期若尚未创建 closeButton，_resize_card 不抛 AttributeError。"""
    from videocaptioner.ui.view.setting_interface import SettingsDialog

    window = QWidget()
    window.resize(1020, 760)
    dialog = SettingsDialog(window)
    del dialog.closeButton
    dialog._resize_card()  # 不抛 AttributeError
    dialog.deleteLater()
    window.close()
