"""qfluentwidgets InfoBarManager 生命周期守护。

qfluentwidgets 的 InfoBarManager 子类（TopRightInfoBarManager 等）是无 parent 的
QObject 单例，通过 ``parent.installEventFilter(self)`` 监听窗口尺寸变化以重排
InfoBar。在弹窗关闭或应用退出销毁 C++ 对象时，挂起的 Resize/WindowStateChange
事件仍可能回调到 Python ``InfoBarManager.eventFilter``，触发：

    RuntimeError: wrapped C/C++ object of type TopRightInfoBarManager has been deleted

本模块做两件事：
1. ``install_infobar_guard()``：幂等地保护 ``InfoBarManager`` 的 ``__new__``、
   ``eventFilter``、``add``、``remove``，遇到已销毁的 C++ 包装对象安全返回而非抛异常；
2. ``cleanup_infobar_managers(target=None)``：在主窗口/弹窗关闭或 ``aboutToQuit``
   前主动摘除事件过滤器、停掉动画组并清空引用，从源头避免销毁期回调。
"""

from __future__ import annotations

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QObject
from PyQt5.QtWidgets import QWidget

_INSTALLED = False


def install_infobar_guard() -> None:
    """幂等安装 InfoBarManager 生命周期守护。"""
    global _INSTALLED
    if _INSTALLED:
        return

    from qfluentwidgets.components.widgets.info_bar import InfoBarManager

    orig_new = InfoBarManager.__new__
    orig_add = InfoBarManager.add

    def _safe_new(cls, *args, **kwargs):
        instance = getattr(cls, "_instance", None)
        if instance is not None and sip.isdeleted(instance):
            cls._instance = None
        return orig_new(cls, *args, **kwargs)

    def _safe_add(self, infoBar):
        if sip.isdeleted(self) or infoBar is None or sip.isdeleted(infoBar):
            return
        try:
            orig_add(self, infoBar)
        except RuntimeError:
            return

    def _safe_remove(self, infoBar):
        if sip.isdeleted(self) or infoBar is None or sip.isdeleted(infoBar):
            return
        try:
            parent = infoBar.parent()
            if parent is None or sip.isdeleted(parent) or parent not in self.infoBars:
                return
            bars = self.infoBars[parent]
            if infoBar not in bars:
                return
            bars.remove(infoBar)

            drop_ani = infoBar.property("dropAni")
            group = self.aniGroups.get(parent)
            if drop_ani is not None:
                if group is not None and not sip.isdeleted(group):
                    group.removeAnimation(drop_ani)
                if drop_ani in self.dropAnis:
                    self.dropAnis.remove(drop_ani)

            slide_ani = infoBar.property("slideAni")
            if slide_ani is not None and slide_ani in self.slideAnis:
                self.slideAnis.remove(slide_ani)

            self.infoBars[parent] = [bar for bar in bars if not sip.isdeleted(bar)]
            self._updateDropAni(parent)
            if group is not None and not sip.isdeleted(group):
                group.start()
        except RuntimeError:
            return

    def _safe_event_filter(self, obj, event):
        if sip.isdeleted(self) or obj is None or sip.isdeleted(obj):
            return False
        try:
            bars = self.infoBars.get(obj)
            if bars is None:
                return False
            if event.type() in (QEvent.Resize, QEvent.WindowStateChange):
                size = event.size() if event.type() == QEvent.Resize else None
                alive = [bar for bar in list(bars) if not sip.isdeleted(bar)]
                if len(alive) != len(bars):
                    self.infoBars[obj] = alive
                for bar in alive:
                    bar.move(self._pos(bar, size))
            return QObject.eventFilter(self, obj, event)
        except RuntimeError:
            return False

    InfoBarManager.__new__ = _safe_new  # type: ignore[method-assign]
    InfoBarManager.add = _safe_add  # type: ignore[method-assign]
    InfoBarManager.remove = _safe_remove  # type: ignore[method-assign]
    InfoBarManager.eventFilter = _safe_event_filter  # type: ignore[method-assign]
    _INSTALLED = True


def cleanup_infobar_managers(target: QWidget | None = None) -> None:
    """摘除指定窗口（或全部窗口）上挂载的 InfoBarManager 事件过滤器与动画。"""
    from qfluentwidgets.components.widgets.info_bar import InfoBarManager

    for manager_cls in list(InfoBarManager.managers.values()):
        mgr = getattr(manager_cls, "_instance", None)
        if mgr is None or sip.isdeleted(mgr):
            continue
        try:
            widgets = [target] if target is not None else list(mgr.infoBars.keys())
        except RuntimeError:
            continue
        for widget in widgets:
            if widget is None:
                continue
            try:
                if not sip.isdeleted(widget):
                    widget.removeEventFilter(mgr)
            except RuntimeError:
                pass
            try:
                group = mgr.aniGroups.pop(widget, None)
                if group is not None and not sip.isdeleted(group):
                    group.stop()
            except RuntimeError:
                pass
            try:
                mgr.infoBars.pop(widget, None)
            except RuntimeError:
                pass
